"""The MCP endpoint: transport only.

The controller decides whether a request may be answered at all (https,
origin, method, API key, group, content type), switches to the user of the API
key and hands the body to ``McpServer``. What the tools do, and what they may
touch, is in ``odoo_mcp.server``.

The Odoo session is never looked at (``auth="none"``, ``save_session=False``):
a browser that is signed in to Odoo gets no further than anybody else.
"""

import logging
import re

from odoo import http
from odoo.http import request

from ..mcpcore import HttpRequest, errors, origin_allowed
from ..mcpcore.server import MAX_BODY_BYTES

_logger = logging.getLogger(__name__)

_BEARER = re.compile(r"bearer +(\S+) *", re.IGNORECASE)

# Every method is routed so that a wrong one gets a JSON answer as well.
_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_PREFLIGHT_HEADERS = [
    ("Access-Control-Allow-Methods", "POST"),
    ("Access-Control-Allow-Headers", "Authorization, Content-Type, Accept, MCP-Protocol-Version, Mcp-Method, "
     "Mcp-Name, Mcp-Session-Id"),
    ("Access-Control-Max-Age", "3600"),
]


def _bearer_token():
    match = _BEARER.fullmatch(request.httprequest.headers.get("Authorization", ""))
    return match[1] if match else None


class McpController(http.Controller):

    # readonly=False: auth="none" routes get a read-only cursor by default.
    # A larger body is refused by Odoo before it is read, and by the core where werkzeug is too old for that.
    @http.route(
        "/mcp", type="http", auth="none", methods=_METHODS, csrf=False, save_session=False, readonly=False,
        max_content_length=MAX_BODY_BYTES,
    )
    def mcp(self, **kw):
        provider = request.env["odoo_mcp.server"]
        server, config = provider._mcp_server(), provider._config()
        http_request = request.httprequest
        origin = http_request.headers.get("Origin")

        if http_request.scheme != "https" and not config.allow_http:
            return self._refuse(server, 403, "The MCP endpoint must be used over https. Behind a TLS proxy, "
                                "Odoo needs proxy_mode = True")
        own_origin = f"{http_request.scheme}://{http_request.host}"
        if not origin_allowed(origin, [own_origin, *config.allowed_origins]):
            return self._refuse(server, 403, "Origin not allowed")
        if http_request.method == "OPTIONS":
            return self._respond(204, _PREFLIGHT_HEADERS, b"", origin)
        if http_request.method != "POST":
            return self._refuse(server, 405, "Only POST is supported", [("Allow", "POST")], origin)
        user, general_key = provider._user_of_token(_bearer_token())
        if not user:
            return self._refuse(
                server, 401, "A valid Odoo API key is required", [("WWW-Authenticate", provider._challenge())], origin
            )
        if general_key and not config.accept_general_keys:
            return self._refuse(
                server, 401, "This is a general API key, which also opens Odoo's external API. Create one for the MCP "
                'server: in the Odoo preferences, under (Account) Security, add an API key and tick "For the MCP server '
                'only"', [("WWW-Authenticate", provider._challenge())], origin
            )
        if not provider._may_connect(user):
            return self._refuse(
                server, 403, 'Only internal users in the group "MCP Access" may use the MCP server', origin=origin
            )
        if http_request.mimetype != "application/json":
            return self._refuse(server, 415, "The content type must be application/json", origin=origin)

        # From here on everything runs as the user, in their language and time zone.
        request.update_env(user=user.id)
        request.update_env(context=dict(request.env["res.users"].context_get()))
        provider = request.env["odoo_mcp.server"]
        response = server.handle(
            HttpRequest(method="POST", headers=dict(http_request.headers), body=http_request.get_data()),
            provider._tools, provider._call_tool,
        )
        return self._respond(response.status, response.headers, response.body, origin)

    def _refuse(self, server, status, message, headers=(), origin=None):
        _logger.info("MCP request from %s refused: %s", request.httprequest.remote_addr, message)
        response = server.error_response(status, errors.INVALID_REQUEST, message, headers)
        return self._respond(response.status, response.headers, response.body, origin)

    def _respond(self, status, headers, body, origin=None):
        """``origin`` is the checked Origin header; None when it was refused or absent."""
        headers = [*headers, ("Cache-Control", "no-store")]
        if origin:
            headers += [
                ("Access-Control-Allow-Origin", origin),
                ("Access-Control-Expose-Headers", "WWW-Authenticate"),
                ("Vary", "Origin"),
            ]
        return request.make_response(body, headers=headers, status=status)
