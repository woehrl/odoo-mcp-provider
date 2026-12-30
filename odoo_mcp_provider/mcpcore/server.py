"""One HTTP request in, one HTTP response out: the Streamable HTTP transport.

Two eras of the protocol share the endpoint. *Modern* requests (2026-07-28)
carry their version in ``params._meta`` and repeat it, the method and the tool
name in HTTP headers. *Legacy* requests (2025-03-26 to 2025-11-25) follow an
``initialize`` handshake. Nothing is remembered between requests in either
era, so no session ID is ever issued.
"""

import base64
import binascii
import json
import logging
import math
from dataclasses import dataclass, field

from . import errors
from .errors import McpError, ToolError
from .schema import validate

_logger = logging.getLogger(__name__)

MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS
# The only version with JSON-RPC batches, and the one a request without version header has.
BATCH_VERSION = "2025-03-26"

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

VERSION_HEADER = "MCP-Protocol-Version"
METHOD_HEADER = "Mcp-Method"
NAME_HEADER = "Mcp-Name"

MAX_BODY_BYTES = 1024 * 1024
MAX_BATCH = 50

# How long a client may reuse an answer. The tool list follows the permissions
# an administrator sets, hence the short time.
DISCOVER_TTL_MS = 60 * 60 * 1000
TOOLS_TTL_MS = 5 * 60 * 1000


@dataclass
class HttpRequest:
    method: str = "POST"
    headers: dict = field(default_factory=dict)
    body: bytes = b""

    def header(self, name, default=None):
        """Return a header value; the name is case-insensitive."""
        name = name.lower()
        for key, value in self.headers.items():
            if key.lower() == name:
                return value.strip(" \t")
        return default


@dataclass
class HttpResponse:
    status: int
    headers: list = field(default_factory=list)
    body: bytes = b""


class McpServer:
    def __init__(self, name, version, title=None, instructions=None, max_result_chars=150_000, propagate=()):
        self.server_info = {"name": name, "version": version}
        if title:
            self.server_info["title"] = title
        self.instructions = instructions
        self.max_result_chars = max_result_chars
        self.propagate = tuple(propagate)

    def handle(self, request, list_tools, call_tool):
        """Answer one HTTP request.

        ``list_tools()`` returns the tools of the caller, ``call_tool(tool,
        arguments)`` runs one and returns a JSON-serialisable value. Both may
        raise ``McpError``; ``call_tool`` raises ``ToolError`` for what the
        model should read. Only the classes in ``propagate`` leave this method.
        """
        if request.method.upper() != "POST":
            return self.error_response(
                405, errors.INVALID_REQUEST, "Only POST is supported", headers=[("Allow", "POST")]
            )
        try:
            payload = _parse_body(request.body)
            if isinstance(payload, list):
                answer = self._handle_batch(request, payload, list_tools, call_tool)
                status = 200
            else:
                status, answer = self._handle_message(request, payload, list_tools, call_tool)
        except McpError as error:
            status, answer = error.status, _error_body(error)
        if not answer:
            return HttpResponse(202)
        return _json_response(status, answer)

    def error_response(self, status, code, message, headers=()):
        """Return a JSON-RPC error without ``id``, for a request refused before it is read."""
        return _json_response(status, _error_body(McpError(code, message)), headers)

    # ------------------------------------------------------------------
    # Messages

    def _handle_batch(self, request, messages, list_tools, call_tool):
        """Return the list of answers, empty if the batch held no request."""
        if request.header(VERSION_HEADER, BATCH_VERSION) != BATCH_VERSION:
            raise McpError(errors.INVALID_REQUEST, "JSON-RPC batches are not supported in this version", 400)
        if not messages:
            raise McpError(errors.INVALID_REQUEST, "The batch is empty", 400)
        if len(messages) > MAX_BATCH:
            raise McpError(errors.INVALID_REQUEST, f"A batch may hold at most {MAX_BATCH} messages", 400)
        answers = []
        for message in messages:
            _status, answer = self._handle_message(request, message, list_tools, call_tool, batch=True)
            if answer:
                answers.append(answer)
        return answers

    def _handle_message(self, request, message, list_tools, call_tool, batch=False):
        """Return (HTTP status, JSON-RPC answer); the answer is None for a notification."""
        request_id = _readable_id(message)
        try:
            kind = _classify(message)
            modern = _is_modern(request, message)
            if modern and (batch or kind == "response"):
                what = "batches" if batch else "responses from the client"
                raise McpError(errors.INVALID_REQUEST, f"This version does not support JSON-RPC {what}", 400)
            if not modern and message.get("method") != "initialize":
                # initialize negotiates the version, whatever the header asks for.
                _check_legacy_version(request)
            if kind != "request":
                # There is no notification that would change anything here. For the
                # modern era the specification defines no headers on notifications.
                return 202, None
            if batch and message["method"] == "initialize":
                raise McpError(errors.INVALID_REQUEST, "initialize must not be part of a batch", 400)
            params = message.get("params")
            if params is None:
                params = {}
            if modern:
                _check_modern_request(request, message["method"], params)
            elif not isinstance(params, dict):
                raise McpError(errors.INVALID_PARAMS, "params must be an object")
            result = self._dispatch(message["method"], params, modern, list_tools, call_tool, batch)
            return 200, {"jsonrpc": "2.0", "id": request_id, "result": result}
        except self.propagate:
            raise
        except McpError as error:
            return error.status, _error_body(error, request_id)
        except Exception:
            _logger.exception("An MCP request failed")
            return 200, _error_body(McpError(errors.INTERNAL_ERROR, "Internal error"), request_id)

    def _dispatch(self, method, params, modern, list_tools, call_tool, batch):
        if method == "tools/list":
            result = self._tools_list(params, list_tools)
            caching = {"ttlMs": TOOLS_TTL_MS, "cacheScope": "private"}
        elif method == "tools/call":
            result = self._tools_call(params, list_tools, call_tool, batch)
            caching = {}
        elif method == "server/discover" and modern:
            result = self._describe({"supportedVersions": list(SUPPORTED_VERSIONS)})
            caching = {"ttlMs": DISCOVER_TTL_MS, "cacheScope": "private"}
        elif method == "initialize" and not modern:
            return self._initialize(params)
        elif method == "ping" and not modern:
            return {}
        else:
            raise McpError(errors.METHOD_NOT_FOUND, f"Method not found: {method[:100]}", 404 if modern else 200)
        if modern:
            result = {"resultType": "complete", **result, **caching, "_meta": {META_SERVER_INFO: self.server_info}}
        return result

    # ------------------------------------------------------------------
    # Methods

    def _describe(self, result):
        result["capabilities"] = {"tools": {}}
        if self.instructions:
            result["instructions"] = self.instructions
        return result

    def _initialize(self, params):
        requested = params.get("protocolVersion")
        if not isinstance(requested, str):
            raise McpError(errors.INVALID_PARAMS, "protocolVersion is required")
        version = requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
        return self._describe({"protocolVersion": version, "serverInfo": self.server_info})

    def _tools_list(self, params, list_tools):
        if params.get("cursor") is not None:
            raise McpError(errors.INVALID_PARAMS, "Invalid cursor: the tool list has one page")
        return {"tools": [tool.definition() for tool in list_tools()]}

    def _tools_call(self, params, list_tools, call_tool, batch):
        name = params.get("name")
        if not isinstance(name, str):
            raise McpError(errors.INVALID_PARAMS, "name must be a string")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise McpError(errors.INVALID_PARAMS, "arguments must be an object")
        tool = next((tool for tool in list_tools() if tool.name == name), None)
        if tool is None:
            raise McpError(errors.INVALID_PARAMS, f"Unknown tool: {name[:128]}")
        if batch and not tool.read_only:
            # The caller may run a failed request again, and with it every call of the batch.
            raise McpError(errors.INVALID_REQUEST, "Tools that change data must be called one request at a time")
        arguments = _without_null(arguments, tool.input_schema)
        problems = validate(arguments, tool.input_schema)
        if problems:
            return _tool_result("The arguments are not valid:\n" + "\n".join(problems), is_error=True)
        try:
            value = call_tool(tool, arguments)
        except self.propagate:
            raise
        except ToolError as error:
            return _tool_result(error.message, is_error=True)
        text = _dump(value)
        if len(text) > self.max_result_chars:
            # The model must not repeat a call that has already changed something.
            done = "" if tool.read_only else "The call was carried out, do not repeat it. "
            return _tool_result(
                f"{done}The result is too long ({len(text)} characters, at most {self.max_result_chars} are "
                f"possible). Ask for fewer fields or fewer records.",
                is_error=True,
            )
        return _tool_result(text)


# ----------------------------------------------------------------------
# Reading the request


def _parse_body(body):
    if len(body) > MAX_BODY_BYTES:
        raise McpError(errors.INVALID_REQUEST, f"The request body is larger than {MAX_BODY_BYTES} bytes", 413)
    try:
        payload = json.loads(body.decode("utf-8"), parse_constant=_refuse_constant, parse_float=_parse_float)
        if b"\\u" in body:
            # An escaped lone surrogate is a str that can be neither stored nor sent back.
            _dump(payload).encode("utf-8")
    except (ValueError, RecursionError) as error:
        raise McpError(errors.PARSE_ERROR, "The request body is not valid JSON in UTF-8", 400) from error
    return payload


def _refuse_constant(name):
    raise ValueError(f"{name} is not JSON")


def _parse_float(text):
    """Read 5.0 as 5: JSON has one number type, and Odoo wants int for ids and limits."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Number out of range")
    return int(value) if value.is_integer() and abs(value) <= 2**53 else value


def _without_null(arguments, schema):
    """Drop optional arguments that are null, so that the tool sees its default."""
    optional = set(schema.get("properties", ())) - set(schema.get("required", ()))
    return {name: value for name, value in arguments.items() if value is not None or name not in optional}


def _is_id(value):
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def _readable_id(message):
    request_id = message.get("id") if isinstance(message, dict) else None
    return request_id if _is_id(request_id) else None


def _classify(message):
    """Return "request", "notification" or "response"."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise McpError(errors.INVALID_REQUEST, "The body is not a JSON-RPC 2.0 message", 400)
    if "method" not in message and ("result" in message or "error" in message):
        return "response"
    if not isinstance(message.get("method"), str):
        raise McpError(errors.INVALID_REQUEST, "method must be a string", 400)
    if "id" not in message:
        return "notification"
    if not _is_id(message["id"]):
        raise McpError(errors.INVALID_REQUEST, "id must be a string or an integer", 400)
    return "request"


def _meta(message):
    params = message.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    return meta if isinstance(meta, dict) else {}


def _is_modern(request, message):
    if META_VERSION in _meta(message):
        return True
    # initialize exists in the legacy era only, whatever version the header names.
    return request.header(VERSION_HEADER) in MODERN_VERSIONS and message.get("method") != "initialize"


def _check_legacy_version(request):
    version = request.header(VERSION_HEADER, BATCH_VERSION)
    if version not in SUPPORTED_VERSIONS:
        raise _unsupported_version(version)


def _check_modern_request(request, method, params):
    meta = _meta({"params": params})
    version = meta.get(META_VERSION)
    if not isinstance(version, str):
        raise McpError(errors.INVALID_PARAMS, f"_meta must contain {META_VERSION}", 400)
    _check_header(request, VERSION_HEADER, version)
    if version not in MODERN_VERSIONS:
        raise _unsupported_version(version)
    if not isinstance(meta.get(META_CLIENT_CAPABILITIES), dict):
        raise McpError(errors.INVALID_PARAMS, f"_meta must contain {META_CLIENT_CAPABILITIES}", 400)
    _check_header(request, METHOD_HEADER, method)
    if method == "tools/call":
        _check_header(request, NAME_HEADER, params.get("name"), decode=_decode_header)


def _check_header(request, name, expected, decode=None):
    value = request.header(name)
    if value is None:
        raise McpError(errors.HEADER_MISMATCH, f"Header mismatch: the {name} header is missing", 400)
    if decode:
        value = decode(value)
    if value is None or value != expected:
        raise McpError(
            errors.HEADER_MISMATCH, f"Header mismatch: the {name} header does not match the request body", 400
        )


def _decode_header(value):
    """Decode ``=?base64?...?=``; None if it is malformed."""
    prefix, suffix = "=?base64?", "?="
    if not (value.startswith(prefix) and value.endswith(suffix)):
        return value
    try:
        return base64.b64decode(value[len(prefix) : -len(suffix)], validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        return None


def _unsupported_version(version):
    message, supported = "Unsupported protocol version", SUPPORTED_VERSIONS
    if version in LEGACY_VERSIONS:
        message = f"Protocol version {version} is available after an initialize request only"
        supported = MODERN_VERSIONS
    data = {"supported": list(supported), "requested": version}
    return McpError(errors.UNSUPPORTED_PROTOCOL_VERSION, message, 400, data)


# ----------------------------------------------------------------------
# Writing the response


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _tool_result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _error_body(error, request_id=None):
    body = {"jsonrpc": "2.0"}
    if request_id is not None:
        body["id"] = request_id
    body["error"] = {"code": error.code, "message": error.message}
    if error.data is not None:
        body["error"]["data"] = error.data
    return body


def _json_response(status, body, headers=()):
    # "replace": a tool result with a lone surrogate must not break the response.
    content = _dump(body).encode("utf-8", "replace")
    return HttpResponse(status, [("Content-Type", "application/json"), *headers], content)
