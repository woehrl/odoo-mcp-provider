import pytest
from mcpcore import origin_allowed

ALLOWED = ["https://app.example.com", "http://localhost:8069", "https://[::1]:8443"]


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "",
        "https://app.example.com",
        "https://app.example.com:443",
        "HTTPS://App.Example.COM",
        "http://localhost:8069",
        "https://[::1]:8443",
    ],
)
def test_allowed(origin):
    assert origin_allowed(origin, ALLOWED)


@pytest.mark.parametrize(
    "origin",
    [
        "null",
        "http://app.example.com",
        "https://app.example.com:8443",
        "https://app.example.com:80",
        "https://app.example.com.evil.test",
        "https://evil.test/https://app.example.com",
        "https://evil.test?https://app.example.com",
        "https://app.example.com@evil.test",
        "https://user@app.example.com",
        "https://evilapp.example.com",
        "https://example.com",
        "https://app.example.com.",
        "https://app.example.com:",
        "https://app.example.com:443x",
        "https://app.example.com https://evil.test",
        "https://app.example.com\n",
        "https://\u212application.example.com",
        "app.example.com",
        "//app.example.com",
        "http://localhost",
        " ",
    ],
)
def test_refused(origin):
    assert not origin_allowed(origin, ALLOWED)


def test_default_ports_and_trailing_slash_of_entries():
    assert origin_allowed("https://app.example.com", ["https://APP.example.com:443/"])
    assert origin_allowed("http://app.example.com", ["http://app.example.com:80"])
    assert origin_allowed("vscode-webview://abc123", ["vscode-webview://abc123"])


@pytest.mark.parametrize("entry", ["*", "https://*", "https://*.example.com", "null", "", None, "app.example.com"])
def test_malformed_entries_match_nothing(entry):
    for origin in ("https://app.example.com", "null", "*"):
        assert not origin_allowed(origin, [entry])
    assert origin_allowed("https://a.example.com", [entry, "https://a.example.com"])


def test_nothing_allowed():
    assert not origin_allowed("https://app.example.com", [])
