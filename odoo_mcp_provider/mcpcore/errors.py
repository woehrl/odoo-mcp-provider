"""Error codes and exceptions of the protocol core."""

# JSON-RPC 2.0
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# MCP 2026-07-28
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022


class McpError(Exception):
    """A request that is answered with a JSON-RPC error.

    The client software sees it, the language model usually does not. A
    problem the model can solve is a ``ToolError``.
    """

    def __init__(self, code, message, status=200, data=None):
        message = str(message)  # may be a lazy translation
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.data = data


class ToolError(Exception):
    """A tool call that failed for a reason the language model should read.

    It becomes a tool result with ``isError: true`` and this message.
    """

    def __init__(self, message):
        message = str(message)  # may be a lazy translation
        super().__init__(message)
        self.message = message
