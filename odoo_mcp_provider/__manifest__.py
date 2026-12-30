{
    "name": "MCP Server",
    "summary": "Connect Claude and other AI assistants to Odoo through the Model Context Protocol (MCP), limited to what you allow",
    "version": "18.0.1.0.0",
    "author": "Florian Wöhrl",
    "website": "https://github.com/woehrl/odoo-mcp-provider",
    "support": "fw@woehrl.biz",
    "images": ["static/description/cover.png"],
    "license": "LGPL-3",
    "category": "Productivity",
    "depends": ["base", "web"],
    "data": [
        "security/odoo_mcp_security.xml",
        "security/ir.model.access.csv",
        "views/odoo_mcp_views.xml",
    ],
    "installable": True,
    "application": False,
}
