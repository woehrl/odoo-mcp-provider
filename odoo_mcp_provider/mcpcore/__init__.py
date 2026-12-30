"""MCP protocol core: plain Python, standard library only, no Odoo imports."""

from . import policy, query
from .errors import McpError, ToolError
from .origin import origin_allowed
from .server import HttpRequest, HttpResponse, McpServer
from .tools import Tool

__all__ = [
    "HttpRequest",
    "HttpResponse",
    "McpError",
    "McpServer",
    "Tool",
    "ToolError",
    "origin_allowed",
    "policy",
    "query",
]
