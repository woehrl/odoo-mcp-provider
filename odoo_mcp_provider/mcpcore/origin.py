"""The check of the ``Origin`` header.

It keeps web pages of other origins from using the endpoint in a browser. It is
no protection against DNS rebinding where the caller takes the allowed origin
from the ``Host`` header of the request, as the Odoo controller does: there the
API key is the protection.
"""

import re

# One trailing slash is accepted because administrators copy origins from the
# address bar; a path is not part of an origin.
_ORIGIN = re.compile(
    r"(?P<scheme>[a-z][a-z0-9+.-]*)://(?P<host>\[[0-9a-f:.]+\]|[a-z0-9._-]+)(?::(?P<port>[0-9]{1,5}))?/?",
    re.ASCII | re.IGNORECASE,
)
_DEFAULT_PORTS = {"http": 80, "https": 443}


def origin_allowed(origin, allowed):
    """Tell whether a request with this ``Origin`` header may be answered.

    Without the header no browser is involved and there is nothing to check.
    Malformed entries of ``allowed`` match nothing.
    """
    if not origin:
        return True
    parsed = _parse(origin)
    return parsed is not None and any(_parse(entry) == parsed for entry in allowed)


def _parse(origin):
    """Return (scheme, host, port), or None if it is not an origin (such as ``null``)."""
    match = _ORIGIN.fullmatch(origin) if isinstance(origin, str) else None
    if not match:
        return None
    scheme = match["scheme"].lower()
    port = int(match["port"]) if match["port"] else _DEFAULT_PORTS.get(scheme)
    return scheme, match["host"].lower(), port
