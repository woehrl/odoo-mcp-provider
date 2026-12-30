"""Where an MCP client learns how to sign in (RFC 9728, protected resource metadata)."""

import json

from odoo import http
from odoo.http import request

from ..models.server import METADATA_PATH, RESOURCE_PATH, SCOPE

_HEADERS = [("Content-Type", "application/json"), ("Access-Control-Allow-Origin", "*")]


class McpOAuthController(http.Controller):

    # Clients try the path with the resource appended first, then the bare one.
    @http.route(
        [METADATA_PATH + RESOURCE_PATH, METADATA_PATH], type="http", auth="none", methods=["GET"], csrf=False,
        save_session=False,
    )
    def protected_resource(self, **kw):
        provider = request.env["odoo_mcp.server"]
        if not provider._oauth_clients():
            # No application is registered for the MCP server: there is nothing to sign in to.
            return request.make_response(json.dumps({"error": "not_found"}), headers=_HEADERS, status=404)
        document = {
            "resource": provider._oauth_resource(),
            "authorization_servers": [provider._oauth_issuer()],
            "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"],
            "resource_name": "Odoo",
        }
        return request.make_response(json.dumps(document), headers=_HEADERS)
