import json

import pytest
from mcpcore import McpError, ToolError

VERSION = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
ALL_VERSIONS = ["2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26"]
CALL = {"name": "search", "arguments": {"model": "res.partner"}}


@pytest.fixture(params=["legacy", "modern"])
def send(request, client):
    """The same request in both eras."""
    return getattr(client, request.param)


def error_code(answer):
    assert "result" not in answer
    return answer["error"]["code"]


def tool_text(answer, is_error=False):
    result = answer["result"]
    assert result["isError"] is is_error
    assert "structuredContent" not in result
    (block,) = result["content"]
    assert block["type"] == "text"
    return block["text"]


# --- both eras: tools ---------------------------------------------------


def test_list_tools(send):
    status, answer = send("tools/list")
    assert status == 200
    assert [tool["name"] for tool in answer["result"]["tools"]] == ["search", "write"]
    assert "nextCursor" not in answer["result"]


def test_list_tools_has_one_page(send):
    status, answer = send("tools/list", {"cursor": "abc"})
    assert (status, error_code(answer)) == (200, -32602)


def test_call_tool(send, client):
    client.outcome = {"names": ["Käse"], "count": 1}
    status, answer = send("tools/call", CALL, request_id="abc")
    assert status == 200
    assert answer["id"] == "abc"
    assert tool_text(answer) == '{"names":["Käse"],"count":1}'
    assert client.calls == [("search", {"model": "res.partner"})]


@pytest.mark.parametrize("value", ["text", 5, None, [], True])
def test_every_json_value_is_serialised(send, client, value):
    client.outcome = value
    assert json.loads(tool_text(send("tools/call", CALL)[1])) == value


def test_integral_floats_reach_the_tool_as_integers(send, client):
    send("tools/call", {"name": "search", "arguments": {"model": "a", "limit": 5.0}})
    limit = client.calls[0][1]["limit"]
    assert limit == 5
    assert isinstance(limit, int)


@pytest.mark.parametrize("params", [{"name": "write"}, {"name": "write", "arguments": None}])
def test_arguments_are_optional(send, client, params):
    send("tools/call", params)
    assert client.calls == [("write", {})]


def test_null_stands_for_a_missing_optional_argument(send, client):
    send("tools/call", {"name": "search", "arguments": {"model": "a", "limit": None}})
    assert client.calls == [("search", {"model": "a"})]
    for arguments, problem in (
        ({"model": None}, "model: must be a string"),
        ({"model": "a", "limt": None}, "limt: is not a known argument"),
    ):
        text = tool_text(send("tools/call", {"name": "search", "arguments": arguments})[1], is_error=True)
        assert problem in text
    assert len(client.calls) == 1


def test_unknown_tool(send, client):
    status, answer = send("tools/call", {"name": "drop_table", "arguments": {}})
    assert (status, error_code(answer)) == (200, -32602)
    assert "drop_table" in answer["error"]["message"]
    assert not client.calls


def test_arguments_must_be_an_object(send):
    status, answer = send("tools/call", {"name": "search", "arguments": []})
    assert (status, error_code(answer)) == (200, -32602)


def test_invalid_arguments_do_not_reach_the_tool(send, client):
    status, answer = send("tools/call", {"name": "search", "arguments": {"limit": "x"}})
    assert status == 200
    text = tool_text(answer, is_error=True)
    assert "model: is required" in text
    assert "limit: must be an integer" in text
    assert not client.calls


def test_tool_error(send, client):
    client.outcome = ToolError("You may not read this")
    status, answer = send("tools/call", CALL)
    assert status == 200
    assert tool_text(answer, is_error=True) == "You may not read this"


def test_result_limit(send, client):
    client.outcome = "x" * 998  # 1000 with the quotes
    assert len(tool_text(send("tools/call", CALL)[1])) == 1000
    client.outcome = "x" * 999
    text = tool_text(send("tools/call", CALL)[1], is_error=True)
    assert "too long" in text
    assert "carried out" not in text
    # A model that repeats a write because its result was too long writes twice.
    assert "carried out" in tool_text(send("tools/call", {"name": "write"})[1], is_error=True)


@pytest.mark.parametrize("outcome", [RuntimeError("secret detail"), object()])
def test_internal_error_is_logged_without_details(send, client, caplog, outcome):
    client.outcome = outcome
    status, answer = send("tools/call", CALL)
    assert (status, error_code(answer)) == (200, -32603)
    assert "secret detail" not in json.dumps(answer)
    assert caplog.records[0].exc_info


def test_mcp_error_from_the_tool_layer(send, client):
    client.outcome = McpError(-32602, "No", status=429, data={"a": 1})
    status, answer = send("tools/call", CALL)
    assert status == 429
    assert answer["error"] == {"code": -32602, "message": "No", "data": {"a": 1}}


def test_propagated_exceptions(send, client, conflict):
    client.outcome = conflict
    with pytest.raises(type(conflict)) as caught:
        send("tools/call", CALL)
    assert caught.value is conflict
    client.list_error = conflict
    for method, params in (("tools/list", None), ("tools/call", CALL)):
        with pytest.raises(type(conflict)):
            send(method, params)


def test_lone_surrogates_do_not_break_the_response(send, client):
    client.outcome = "a\ud800"
    assert send("tools/call", CALL)[0] == 200


# --- modern era ---------------------------------------------------------


def test_discover(client):
    status, answer = client.modern("server/discover")
    result = answer["result"]
    assert status == 200
    assert result["resultType"] == "complete"
    assert result["supportedVersions"] == ALL_VERSIONS
    assert result["capabilities"] == {"tools": {}}
    assert result["instructions"] == "Read before you write."
    assert result["cacheScope"] == "private"
    assert result["ttlMs"] >= 0
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"] == {
        "name": "test-server",
        "version": "1.2.3",
        "title": "Test",
    }


def test_modern_result_fields(client):
    listed = client.modern("tools/list")[1]["result"]
    assert (listed["resultType"], listed["cacheScope"]) == ("complete", "private")
    assert isinstance(listed["ttlMs"], int)
    called = client.modern("tools/call", CALL)[1]["result"]
    assert called["resultType"] == "complete"
    assert "ttlMs" not in called
    assert called["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "test-server"


@pytest.mark.parametrize("method", ["ping", "initialize", "resources/list", "subscriptions/listen"])
def test_modern_unknown_method(client, method):
    status, answer = client.modern(method)
    assert (status, error_code(answer), answer["id"]) == (404, -32601, 1)


@pytest.mark.parametrize(
    "headers",
    [
        {"MCP-Protocol-Version": None},
        {"MCP-Protocol-Version": "2025-11-25"},
        {"MCP-Protocol-Version": ""},
        {"Mcp-Method": None},
        {"Mcp-Method": "tools/list"},
        {"Mcp-Method": "TOOLS/CALL"},
        {"Mcp-Name": None},
        {"Mcp-Name": "write"},
        {"Mcp-Name": "Search"},
        {"Mcp-Name": "=?base64?d3JpdGU=?="},  # write
        {"Mcp-Name": "=?base64?not base64?="},
        {"Mcp-Name": "=?base64?/w==?="},  # not UTF-8
        {"Mcp-Name": "=?BASE64?c2VhcmNo?="},  # the marker is case-sensitive
    ],
)
def test_header_mismatch(client, headers):
    status, answer = client.modern("tools/call", CALL, headers=headers)
    assert (status, error_code(answer), answer["id"]) == (400, -32020, 1)
    assert not client.calls


def test_malformed_name_header_does_not_match_a_missing_name(client):
    status, answer = client.modern("tools/call", headers={"Mcp-Name": "=?base64?!?="})
    assert (status, error_code(answer)) == (400, -32020)


def test_encoded_name_header(client):
    status, answer = client.modern("tools/call", CALL, headers={"Mcp-Name": "=?base64?c2VhcmNo?="})
    assert status == 200
    tool_text(answer)


def test_header_names_are_case_insensitive(client):
    lower = {"MCP-Protocol-Version": None, "mcp-protocol-version": "2026-07-28", "Mcp-Method": None}
    status, _answer = client.modern("tools/list", headers={**lower, "MCP-METHOD": "tools/list"})
    assert status == 200


@pytest.mark.parametrize(
    "meta",
    [{VERSION: None}, {VERSION: 1}, {CAPABILITIES: None}, {CAPABILITIES: "none"}, {VERSION: None, CAPABILITIES: None}],
)
def test_required_meta(client, meta):
    status, answer = client.modern("tools/list", meta=meta)
    assert (status, error_code(answer)) == (400, -32602)


@pytest.mark.parametrize(
    ("version", "supported"),
    # A legacy version is no answer to a request in the modern form, so it is not offered.
    [("1900-01-01", ALL_VERSIONS), ("2099-01-01", ALL_VERSIONS), ("2025-11-25", ["2026-07-28"])],
)
def test_modern_unsupported_version(client, version, supported):
    status, answer = client.modern("tools/list", headers={"MCP-Protocol-Version": version}, meta={VERSION: version})
    assert (status, error_code(answer)) == (400, -32022)
    assert answer["error"]["data"] == {"supported": supported, "requested": version}


def test_modern_header_alone_selects_the_modern_era(client):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/list"}
    for params in ({}, {"params": {}}, {"params": []}, {"params": {"_meta": []}}):
        status, answer, _headers = client.send({**message, **params}, headers)
        assert (status, error_code(answer)) == (400, -32602)


def test_modern_client_must_not_send_responses(client):
    message = {"jsonrpc": "2.0", "id": 1, "result": {}}
    status, answer, _headers = client.send(message, {"MCP-Protocol-Version": "2026-07-28"})
    assert (status, error_code(answer)) == (400, -32600)


# --- legacy era ---------------------------------------------------------


@pytest.mark.parametrize(
    ("requested", "answered"),
    [
        ("2025-03-26", "2025-03-26"),
        ("2025-06-18", "2025-06-18"),
        ("2025-11-25", "2025-11-25"),
        ("2024-11-05", "2025-11-25"),
        ("2026-07-28", "2025-11-25"),
        ("nonsense", "2025-11-25"),
    ],
)
def test_initialize(client, requested, answered):
    params = {"protocolVersion": requested, "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    status, answer = client.legacy("initialize", params, version=None)
    assert status == 200
    assert answer["result"] == {
        "protocolVersion": answered,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "test-server", "version": "1.2.3", "title": "Test"},
        "instructions": "Read before you write.",
    }


def test_initialize_is_legacy_even_with_a_modern_header(client):
    status, answer = client.legacy("initialize", {"protocolVersion": "2025-06-18"}, version="2026-07-28")
    assert (status, answer["result"]["protocolVersion"]) == (200, "2025-06-18")


@pytest.mark.parametrize("header", ["2024-11-05", "nonsense", ""])
def test_initialize_negotiates_whatever_the_header_says(client, header):
    message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
    status, answer, _headers = client.send(message, {"MCP-Protocol-Version": header})
    assert (status, answer["result"]["protocolVersion"]) == (200, "2025-11-25")


def test_initialize_needs_a_version(client):
    status, answer = client.legacy("initialize", {})
    assert (status, error_code(answer)) == (200, -32602)


def test_ping(client):
    assert client.legacy("ping") == (200, {"jsonrpc": "2.0", "id": 1, "result": {}})


@pytest.mark.parametrize("version", [None, "2025-03-26", "2025-06-18", "2025-11-25"])
def test_legacy_results_are_plain(client, version):
    assert set(client.legacy("tools/list", version=version)[1]["result"]) == {"tools"}
    assert set(client.legacy("tools/call", CALL, version=version)[1]["result"]) == {"content", "isError"}


@pytest.mark.parametrize("method", ["server/discover", "resources/list", "logging/setLevel"])
def test_legacy_unknown_method(client, method):
    status, answer = client.legacy(method)
    assert (status, error_code(answer)) == (200, -32601)


@pytest.mark.parametrize("version", ["1900-01-01", "2024-11-05", ""])
def test_legacy_unsupported_version_header(client, version):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    status, answer, _headers = client.send(message, {"MCP-Protocol-Version": version})
    assert (status, error_code(answer)) == (400, -32022)


def test_legacy_params_must_be_an_object(client):
    status, answer = client.legacy("tools/list", [])
    assert (status, error_code(answer)) == (200, -32602)


@pytest.mark.parametrize("body", [{"id": 7, "result": {}}, {"id": 7, "error": {"code": 1, "message": "x"}}])
def test_response_from_a_legacy_client(client, body):
    assert client.send({"jsonrpc": "2.0", **body})[:2] == (202, None)


# --- notifications and batches ------------------------------------------


@pytest.mark.parametrize("version", [None, "2025-03-26", "2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("method", ["notifications/initialized", "notifications/cancelled", "tools/call"])
def test_notification(client, version, method):
    headers = {"MCP-Protocol-Version": version} if version else {}
    status, answer, headers = client.send({"jsonrpc": "2.0", "method": method, "params": CALL}, headers)
    assert (status, answer, headers) == (202, None, {})
    assert not client.calls


def test_notification_with_an_unsupported_version(client):
    message = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    status, answer, _headers = client.send(message, {"MCP-Protocol-Version": "1900-01-01"})
    assert status == 400
    assert "id" not in answer


@pytest.mark.parametrize("headers", [{}, {"MCP-Protocol-Version": "2025-03-26"}])
def test_batch(client, headers):
    status, answer, _headers = client.send(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": "b", "method": "tools/call", "params": CALL},
            {"jsonrpc": "2.0", "id": 3, "method": "nonsense"},
            {"jsonrpc": "2.0", "id": 4, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {"_meta": {VERSION: "2026-07-28"}}},
            7,
        ],
        headers,
    )
    assert status == 200
    assert [item.get("id") for item in answer] == [1, "b", 3, 4, 5, None]
    assert answer[0]["result"] == {}
    tool_text(answer[1])
    assert [error_code(item) for item in answer[2:]] == [-32601, -32600, -32600, -32600]


def test_batch_runs_only_tools_that_read(client):
    """The caller may repeat a failed request as a whole."""
    messages = [
        {"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": params}
        for index, params in enumerate([{"name": "write"}, CALL, {"name": "nonsense"}])
    ]
    status, answer, _headers = client.send(messages)
    assert status == 200
    assert (error_code(answer[0]), error_code(answer[2])) == (-32600, -32602)
    assert "one request at a time" in answer[0]["error"]["message"]
    tool_text(answer[1])
    assert client.calls == [("search", {"model": "res.partner"})]


def test_batch_without_requests(client):
    message = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert client.send([message, {"jsonrpc": "2.0", "id": 1, "result": {}}])[:2] == (202, None)


@pytest.mark.parametrize("version", ["2025-06-18", "2025-11-25", "2026-07-28"])
def test_batch_refused(client, version):
    body = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": CALL}]
    status, answer, _headers = client.send(body, {"MCP-Protocol-Version": version})
    assert (status, error_code(answer)) == (400, -32600)
    assert not client.calls


@pytest.mark.parametrize("count", [0, 51])
def test_batch_size(client, count):
    status, answer, _headers = client.send([{"jsonrpc": "2.0", "id": 1, "method": "ping"}] * count)
    assert (status, error_code(answer)) == (400, -32600)


def test_batch_propagates(client, conflict):
    client.outcome = conflict
    with pytest.raises(type(conflict)):
        client.send([{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": CALL}])


# --- malformed requests -------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{",
        b'{"jsonrpc": "2.0", "id": 1, "method": "ping\xff"}',
        '{"jsonrpc": "2.0"}'.encode("utf-16"),
        b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"a": NaN}}',
        b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"a": 1e999}}',
        b'{"jsonrpc": "2.0", "id": "\\ud800", "method": "ping"}',
        b"[" * 500_000,
    ],
)
def test_not_json(client, body):
    status, answer, _headers = client.send(body)
    assert (status, error_code(answer)) == (400, -32700)
    assert "id" not in answer


@pytest.mark.parametrize(
    "body",
    [
        None,
        "ping",
        5,
        {},
        {"id": 1, "method": "ping"},
        {"jsonrpc": "1.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1},
        {"jsonrpc": "2.0", "id": 1, "method": 5},
        {"jsonrpc": "2.0", "id": None, "method": "ping"},
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1.5, "method": "ping"},
        {"jsonrpc": "2.0", "id": [1], "method": "ping"},
    ],
)
def test_not_json_rpc(client, body):
    status, answer, _headers = client.send(body)
    assert (status, error_code(answer)) == (400, -32600)
    has_id = isinstance(body, dict) and type(body.get("id")) is int
    assert answer.get("id") == (1 if has_id else None)


@pytest.mark.parametrize("request_id", [0, -1, 2**60, "", "ä"])
def test_id_is_echoed(send, request_id):
    answer = send("tools/list", request_id=request_id)[1]
    assert answer["id"] == request_id
    assert type(answer["id"]) is type(request_id)


def test_body_size(client):
    status, answer, _headers = client.send(b" " * (1024 * 1024 + 1))
    assert (status, error_code(answer)) == (413, -32600)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
    assert client.send(body.ljust(1024 * 1024))[0] == 200


@pytest.mark.parametrize("method", ["GET", "DELETE", "PUT", "OPTIONS"])
def test_other_http_methods(client, method):
    status, answer, headers = client.send(b"", method=method)
    assert status == 405
    assert headers["Allow"] == "POST"
    assert "id" not in answer


def test_error_response(client):
    response = client.server.error_response(401, -32600, "Größe", headers=[("WWW-Authenticate", "Bearer")])
    assert response.status == 401
    assert response.headers == [("Content-Type", "application/json"), ("WWW-Authenticate", "Bearer")]
    assert json.loads(response.body) == {"jsonrpc": "2.0", "error": {"code": -32600, "message": "Größe"}}
