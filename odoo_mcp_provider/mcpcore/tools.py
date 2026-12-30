"""The definition of one tool."""

import re
from dataclasses import dataclass

from .schema import check_schema

_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")


# Compared by identity: the schema is a dict, which has no hash.
@dataclass(frozen=True, eq=False)
class Tool:
    """A tool as the client sees it. What it does is up to ``call_tool``.

    The defaults of the three flags are those of the specification: a tool
    that says nothing about itself is taken to be destructive.
    """

    name: str
    title: str
    description: str
    input_schema: dict
    read_only: bool = False
    destructive: bool = True
    idempotent: bool = False

    def __post_init__(self):
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name):
            raise ValueError(f"Invalid tool name: {self.name!r}")
        try:
            check_schema(self.input_schema)
        except ValueError as error:
            raise ValueError(f"Tool {self.name}: {error}") from error

    def definition(self):
        """Return the entry of this tool in the ``tools/list`` result."""
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive and not self.read_only,
                "idempotentHint": self.idempotent,
                "openWorldHint": False,
            },
        }
