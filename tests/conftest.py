"""Tests for the Odoo-independent protocol core (``odoo_mcp_provider/mcpcore``).

These run with plain pytest, without Odoo. The module package itself cannot
be imported outside Odoo, so its directory is put on ``sys.path`` and the
core is imported as the top-level package ``mcpcore``.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "odoo_mcp_provider"))

from mcpcore import HttpRequest, McpServer, Tool, ToolError

MODERN = "2026-07-28"


class Conflict(Exception):
    """Stands for a database error the caller has to see."""


class Client:
    """Plays the MCP client and the layer behind the core."""

    def __init__(self):
        self.server = McpServer(
            name="test-server",
            version="1.2.3",
            title="Test",
            instructions="Read before you write.",
            max_result_chars=1000,
            propagate=(Conflict,),
        )
        self.calls = []
        self.outcome = {"ok": True}
        self.list_error = None
        self.tools = [
            Tool(
                name="search",
                title="Search",
                description="Search records",
                input_schema={
                    "type": "object",
                    "properties": {"model": {"type": "string"}, "limit": {"type": "integer", "minimum": 1}},
                    "required": ["model"],
                    "additionalProperties": False,
                },
                read_only=True,
                destructive=False,
                idempotent=True,
            ),
            Tool("write", "Write", "Write records", {"type": "object"}),
        ]

    def list_tools(self):
        if self.list_error:
            raise self.list_error
        return self.tools

    def call_tool(self, tool, arguments):
        self.calls.append((tool.name, arguments))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    def send(self, body, headers=None, method="POST"):
        """Send raw bytes or a JSON value; return (status, decoded body or None, headers)."""
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        response = self.server.handle(HttpRequest(method, headers or {}, body), self.list_tools, self.call_tool)
        answer = json.loads(response.body) if response.body else None
        headers = dict(response.headers)
        assert headers.get("Content-Type") == ("application/json" if response.body else None)
        return response.status, answer, headers

    def legacy(self, method, params=None, version="2025-11-25", request_id=1):
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        status, answer, _headers = self.send(message, {"MCP-Protocol-Version": version} if version else {})
        return status, answer

    def modern(self, method, params=None, headers=None, meta=None, request_id=1):
        """Send a correct modern request; a None in ``headers`` or ``meta`` removes the entry."""
        params = dict(params or {})
        params["_meta"] = _merge(
            {
                "io.modelcontextprotocol/protocolVersion": MODERN,
                "io.modelcontextprotocol/clientCapabilities": {},
            },
            meta,
        )
        standard = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
        if "name" in params:
            standard["Mcp-Name"] = params["name"]
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        status, answer, _headers = self.send(message, _merge(standard, headers))
        return status, answer


def _merge(base, changes):
    merged = {**base, **(changes or {})}
    return {key: value for key, value in merged.items() if value is not None}


@pytest.fixture
def client():
    return Client()


@pytest.fixture
def refused():
    """Return the message of the ToolError a call raises."""

    def call(function, *args):
        with pytest.raises(ToolError) as caught:
            function(*args)
        return caught.value.message

    return call


@pytest.fixture
def conflict():
    return Conflict("serialization failure")
