{
    "name": "MCP Server: OAuth Sign-In",
    "summary": "AI clients sign in to the MCP server with the Odoo account of their user (OAuth 2.1, through the OpenID Connect Provider)",
    "version": "19.0.1.0.0",
    "author": "Florian Wöhrl",
    "website": "https://github.com/woehrl/odoo-mcp-provider",
    "support": "fw@woehrl.biz",
    "images": ["static/description/cover.png"],
    "license": "LGPL-3",
    "category": "Productivity",
    "depends": ["odoo_mcp_provider", "odoo_oidc_provider"],
    "data": [
        "data/oauth_scope.xml",
    ],
    "installable": True,
    "application": False,
}
