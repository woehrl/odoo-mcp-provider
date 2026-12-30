# Connecting clients

Every client needs two things:

- the URL `https://odoo.example.com/mcp` (shown under *Settings → MCP Server →
  Settings → Endpoint URL*),
- the header `Authorization: Bearer <API_KEY>`, with an MCP key of a user who is
  a member of *MCP Access*. An MCP key is an Odoo API key created with
  **For the MCP server only** ticked (see *Installation* in the README). A
  general API key is refused unless **Accept General API Keys** is on.

Replace `odoo.example.com` and `<API_KEY>` below.

**Tried against this module** (2026-12-30, Odoo 18.0 and 19.0 in Docker, plain
http on localhost): Claude Code 2.1.358 with the `.mcp.json` form below, and the
MCP Inspector 2.21.0 (`npx @modelcontextprotocol/inspector --cli <url>
--transport http --method tools/list --header "Authorization: Bearer <API_KEY>"`).
Claude Code, Claude Desktop and claude.ai were also connected to an Odoo 19.0 over
https with OAuth (`docs/oauth.md`), without a reverse proxy.
**The other configurations have not been tried**, among them Claude Desktop and
claude.ai with an API key. They follow the vendors'
documentation as read on 2026-12-30. Clients change quickly; where a snippet
does not work, check the vendor's current page.

A configuration file that holds the key is as sensitive as a password. Do not
commit it. Prefer an environment variable or the client's secret store where it
has one.

## Claude Code

```
claude mcp add --transport http odoo https://odoo.example.com/mcp \
  --header "Authorization: Bearer <API_KEY>"
```

For a project, `.mcp.json`, with the key in the environment variable `API_KEY`:

```json
{"mcpServers": {"odoo": {
  "type": "http",
  "url": "https://odoo.example.com/mcp",
  "headers": {"Authorization": "Bearer ${API_KEY}"}
}}}
```

Claude Code limits the size of a tool result (25,000 tokens by default,
`MAX_MCP_OUTPUT_TOKENS`). Ask for fewer fields or records if it does.

## claude.ai and Claude Desktop: custom connector

Add a custom connector with the URL `https://odoo.example.com/mcp`. The module
has no OAuth, so the key goes into a fixed header: choose *No sign-in* and add,
under **Request headers**, the header `authorization` with the value
`Bearer <API_KEY>`. The value is sent as entered. If your dialog offers
*API key* instead, make sure that what it sends is
`Authorization: Bearer <API_KEY>`.

- The connection is made **from Anthropic's cloud**: Odoo must be reachable from
  the internet over https with a certificate a public client accepts.
- On Team and Enterprise plans an owner adds the connector, and everybody in the
  organization then uses that one key, and so that one Odoo user. Use a dedicated
  user with read-only rights.
- For every member to work with their own Odoo account, install `odoo_mcp_oidc`
  and add the connector with *OAuth* instead (`docs/oauth.md`).

## Claude Desktop through `mcp-remote`

For a local configuration, and for any client that starts stdio servers only,
[`mcp-remote`](https://www.npmjs.com/package/mcp-remote) (needs Node.js) bridges
to the endpoint. `claude_desktop_config.json` is in
`%APPDATA%\Claude\` on Windows and `~/Library/Application Support/Claude/` on
macOS:

```json
{"mcpServers": {"odoo": {
  "command": "npx",
  "args": ["-y", "mcp-remote", "https://odoo.example.com/mcp",
           "--header", "Authorization:${AUTH_HEADER}", "--no-oauth"],
  "env": {"AUTH_HEADER": "Bearer <API_KEY>"}
}}}
```

There is no space after `Authorization:` on purpose: some clients do not escape
spaces in arguments. `mcp-remote` is a third-party package that sees your key.

## Cursor

`~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project), with the
key in the environment variable `ODOO_KEY`:

```json
{"mcpServers": {"odoo": {
  "url": "https://odoo.example.com/mcp",
  "headers": {"Authorization": "Bearer ${env:ODOO_KEY}"}
}}}
```

## VS Code

`.vscode/mcp.json` (or the user's `mcp.json`). VS Code asks for the key and keeps
it:

```json
{
  "inputs": [{"type": "promptString", "id": "odoo-key", "password": true}],
  "servers": {"odoo": {
    "type": "http",
    "url": "https://odoo.example.com/mcp",
    "headers": {"Authorization": "Bearer ${input:odoo-key}"}
  }}
}
```

VS Code's documentation calls this format the editor-managed one of its
deprecated local harness. For new Copilot setups it points to `.mcp.json` in the
workspace or `~/.copilot/mcp-config.json`, which use `mcpServers` and
environment variables instead of prompts:

```json
{"mcpServers": {"odoo": {
  "type": "http",
  "url": "https://odoo.example.com/mcp",
  "headers": {"Authorization": "Bearer ${ODOO_KEY}"},
  "tools": ["*"]
}}}
```

## Gemini CLI

```
gemini mcp add --transport http --header "Authorization: Bearer <API_KEY>" \
  odoo https://odoo.example.com/mcp
```

The default scope is the project: the key is written to `.gemini/settings.json`
in the current folder. Add `--scope user` to keep it in `~/.gemini/settings.json`.

## ChatGPT

Not with an API key: ChatGPT offers OAuth or no authentication for MCP servers.
With the module `odoo_mcp_oidc` (`docs/oauth.md`) the server offers OAuth; this was
not tried with ChatGPT.

## Testing with curl

Set `ODOO_KEY` to the MCP key first.

A request as older clients start (protocol 2025-06-18):

```bash
curl -i https://odoo.example.com/mcp \
  -H "Authorization: Bearer $ODOO_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

Expected: HTTP 200 with `result.serverInfo.name` = `odoo-mcp-provider`.

A tool list in the current protocol (2026-07-28). The two `_meta` keys and the
two `Mcp-` headers are required, and the headers must match the body:

```bash
curl -i https://odoo.example.com/mcp \
  -H "Authorization: Bearer $ODOO_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2026-07-28" \
  -H "Mcp-Method: tools/list" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}}}'
```

Expected: HTTP 200 with `result.tools`.

## Troubleshooting

### HTTP status

| Status | Message or code | Cause |
|--------|-----------------|-------|
| 400 | `-32700` | the body is not valid JSON in UTF-8 |
| 400 | `-32600` | not a JSON-RPC 2.0 message; a batch where none is allowed, an empty one or more than 50 messages |
| 400 | `-32602` | a 2026-07-28 request without the required `_meta` keys |
| 400 | `-32020` | `MCP-Protocol-Version`, `Mcp-Method` or `Mcp-Name` missing or not matching the body |
| 400 | `-32022` | protocol version not supported; `error.data.supported` lists the supported ones |
| 401 | `A valid Odoo API key is required` | no `Authorization: Bearer` header, wrong, expired or deleted key, deactivated user, key of another database or with another scope; also a proxy that drops the header |
| 401 | `This is a general API key, which also opens Odoo's external API. …` | the key was created without **For the MCP server only**; create an MCP key, or switch **Accept General API Keys** on |
| 403 | `The MCP endpoint must be used over https. Behind a TLS proxy, Odoo needs proxy_mode = True` | plain http, or a proxy without `proxy_mode = True` in Odoo (the proxy must send `X-Forwarded-Proto` and `X-Forwarded-Host`) |
| 403 | `Origin not allowed` | a browser application whose origin is not in **Allowed Origins** |
| 403 | `Only internal users in the group "MCP Access" may use the MCP server` | the key is valid, but the user is not in *MCP Access* or is not an internal user |
| 404 | an HTML page | the host name selects no database (several databases without a matching `dbfilter`), or the module is not installed in it, or the URL is wrong |
| 404 | `-32601` | a 2026-07-28 request for a method the server does not have, such as `resources/list` |
| 405 | `Only POST is supported` | `GET`, `DELETE` and so on. Some clients try `GET` for a server stream; the answer is expected |
| 413 | an HTML page from Odoo | the request body is larger than 1 MiB (refused before every other check) |
| 415 | `The content type must be application/json` | wrong or missing `Content-Type` |
| 500 | an HTML page from Odoo | Odoo gave up after repeated concurrency errors, or the database connection was lost; see the server log |

Status 200 can still carry an error: a JSON-RPC `error`, or a tool result with
`isError: true` (see `docs/tools.md`). Notifications are answered with 202, a
CORS preflight with 204. Requests refused before the protocol is read (plain
http, origin, method, key, user, content type) are written to the server log with
the client's address.

### Other symptoms

| Symptom | Cause |
|---------|-------|
| `list_models` returns no models | nothing under *Exposed Models*, or the user has no rights on those models |
| no write tools | no exposed model grants Create, Update, Delete or a method; clients may show an old list for up to five minutes |
| `The model '…' is not available` | not exposed, blocked, or misspelt |
| `The limit of … calls per minute is reached` | raise *Rate Limit per Minute* or wait |
| the client starts an OAuth sign-in | it received a 401: check the header and the key |
| the key works for `/mcp` but not for XML-RPC or `/json/2` | intended: an MCP key opens the MCP server only |
| the client cannot connect from the cloud | Odoo is not reachable from the internet |
