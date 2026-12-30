# Odoo MCP Provider

Use an Odoo 18 or 19 database as a
[Model Context Protocol](https://modelcontextprotocol.io) (MCP) server: AI
clients such as Claude connect to `https://<odoo>/mcp` with an Odoo API key and
work with Odoo records through ten tools, with the rights of the key's user,
limited further by what an administrator exposes.

The module is called `odoo_mcp_provider`. It depends on `base` and `web` only,
needs no Python packages beyond what Odoo ships, and needs no changes to
`odoo.conf` other than `proxy_mode = True` behind a TLS-terminating reverse
proxy.

## Status

**New, not yet used in production.** As of 2026-12-30:

- The module installs on Odoo 18.0 and 19.0 and its test suite passes there
  (71 tests each, the endpoint called over HTTP, official Docker images), also
  with `sale_management` installed, and an earlier state with `mail`,
  `auth_signup` and `hr`.
- The protocol core has its own suite (448 tests, see *Development*). ruff,
  bandit and pip-audit pass.
- Two clients were connected to a running Odoo 18.0 and 19.0 (Docker, plain
  http on localhost): Claude Code 2.1.358 and the MCP Inspector 2.21.0. They
  listed the tools, searched, aggregated, created and changed contacts, and got
  the expected refusals; the calls appeared in the audit log.
- Claude Code, Claude Desktop and claude.ai were connected to an Odoo 19.0 with
  OAuth (`odoo_mcp_oidc`), over https without a reverse proxy in front of Odoo,
  and worked.
- The code was reviewed three times, for security and for protocol conformance
  and correctness; the findings are fixed and covered by tests.
- GitHub Actions runs all checks on both branches, including the Odoo tests in
  the official images.
- The settings, the exposed models, the event list and the dialog for a new API
  key were opened in a browser on Odoo 18 and 19, the access group on Odoo 18.

What has not happened yet:

- Installation on a production or staging database, and use by people.
- Operation behind a TLS proxy with `proxy_mode` (a test simulates the proxy
  headers).
- The clients in `docs/clients.md` other than those above; Claude Desktop and
  claude.ai with an API key; OAuth with a real client on Odoo 18.0.
- The MCP conformance suite, a server with several databases and real parallel
  load.

Try it on a staging database first.

## Supported Odoo versions

One branch per Odoo series, as usual for Odoo modules:

| Branch | Odoo |
|--------|------|
| `18.0` | 18.0 |
| `19.0` | 19.0 |

The sources are identical on both branches apart from the version in
`__manifest__.py` and the screenshots of the store page; `compat.py` hides the
API differences. Fix bugs on `18.0` and merge forward.

There is no `20.0` branch: Odoo 20 Enterprise ships its
[own MCP server](https://www.odoo.com/documentation/20.0/applications/productivity/ai/mcp_server.html).

## Installation

1. Put this repository on Odoo's addons path (it contains the module folder
   `odoo_mcp_provider`) and check out the branch for your Odoo series.
   `requirements.txt` is empty on purpose: there is nothing to install.
2. Install **MCP Server** from Apps. It is not flagged as an application,
   so remove the *Apps* filter in the search bar to find it.
3. Serve Odoo over https. Behind a reverse proxy set `proxy_mode = True`. The
   host name must select exactly one database.
4. *Settings → MCP Server → Users with Access*: add the users who may connect.
   Nobody is a member after installation, administrators included. Only
   internal users can connect.
5. *Settings → MCP Server → Exposed Models*: add the models AI clients may work
   with. A new entry allows **Read** only. Without an entry `list_models`
   returns nothing.
6. Signed in as that user, create an API key and tick **For the MCP server
   only**. Odoo asks for the password and shows the key once.
   - Odoo 18: user menu → *Preferences* → *Account Security* → *New API Key*.
   - Odoo 19: user menu → *My Preferences* → *Security* → *Add API Key*.

   Odoo decides how long a key may live. With its default settings, keys of
   users who are not administrators expire after at most 90 days.
7. Configure the client with the URL and the header
   `Authorization: Bearer <API_KEY>`. The URL is shown under
   *Settings → MCP Server → Settings → Endpoint URL*. For Claude Code:

   ```
   claude mcp add --transport http odoo https://odoo.example.com/mcp \
     --header "Authorization: Bearer <API_KEY>"
   ```

   Other clients, a `curl` test and troubleshooting: `docs/clients.md`.
8. Ask the assistant which Odoo models it can work with, then look at
   *Settings → MCP Server → Events*.

A key created with **For the MCP server only** opens the MCP endpoint and
nothing else: Odoo's external API (XML-RPC, JSON-RPC, `/json/2`) refuses it. A
general API key would open that API with all rights of the user, past everything
this module restricts, so the endpoint refuses general keys unless **Accept
General API Keys** is switched on. Use a dedicated Odoo user with narrow rights
for an assistant (see `docs/security.md`).

## Sign-in with OAuth (optional)

The module `odoo_mcp_oidc` in this repository lets AI clients sign in with the Odoo
account of each user instead of an API key (OAuth 2.1, with the module
`odoo_oidc_provider` as authorization server). It is what a connector shared by an
organization needs if every member is to work with their own rights. See
`docs/oauth.md`.

## Endpoint

| Path | Method | Purpose |
|------|--------|---------|
| `/mcp` | `POST` | MCP Streamable HTTP, one JSON answer per request |
| `/mcp` | `OPTIONS` | CORS preflight for allowed origins |

Every other method is answered with HTTP 405.

## Tools

| Tool | Needs | Purpose |
|------|-------|---------|
| `list_models` | — | available models, permitted operations and methods |
| `describe_model` | Read | fields of a model |
| `search_records` | Read | find records by a domain and return chosen fields |
| `read_records` | Read | chosen fields of records by ID |
| `count_records` | Read | number of records that match a domain |
| `aggregate_records` | Read | grouped sums, averages, counts and the like |
| `create_records` | Create | create up to 100 records |
| `update_records` | Update | write the same values to records |
| `delete_records` | Delete | delete records |
| `call_method` | method listed | call a business method such as `action_confirm` |

The last four are offered only when at least one exposed model permits them.
Arguments, results and errors: `docs/tools.md`.

## What is implemented

- **MCP over Streamable HTTP**, stateless, for the revisions 2026-07-28
  (`server/discover`, `tools/list`, `tools/call`) and 2025-03-26, 2025-06-18 and
  2025-11-25 (`initialize`, `ping`, `tools/list`, `tools/call`).
- **API key authentication** (`Authorization: Bearer`) with keys that are valid
  for the MCP server only. The Odoo session cookie is never a credential.
- **Three permission layers**: a fixed list of models and field names that are
  never available or only readable, the *Exposed Models* an administrator
  configures (permissions, allowed methods and hidden fields per model), and
  Odoo's own access rights, record rules and field groups.
- **Strict parsing** of domains, order, group-by and written values, so that the
  permission checks see every field and model a call uses.
- **Audit log** of tool calls with user, tool, model, outcome, IP address and
  user agent, without field values; entries are deleted after 180 days
  (configurable).
- **Rate limit** per user (120 tool calls per minute by default).
- **Origin check** and CORS for listed web applications.

## What is not implemented

- **OAuth** in `odoo_mcp_provider` itself: its only credential is an API key. The
  optional module `odoo_mcp_oidc` adds a sign-in with OAuth (`docs/oauth.md`); it has
  no dynamic client registration.
- MCP resources, prompts, sampling, elicitation, completions, tasks,
  server-initiated messages, SSE streams and session IDs. The protocol revision
  2024-11-05 and its SSE transport are not supported.
- Structured tool output (`structuredContent`, `outputSchema`): a result is one
  text block holding JSON.
- **File contents.** Binary fields cannot be written, and reading one returns
  its size only. No uploads or downloads of attachments.
- **Client context.** A client cannot pick a company or a language. Calls use
  the user's language and time zone, records are created for the user's default
  company.
- **Portal and public users** cannot connect.
- Exposed Models apply to all users with access. There is no exposure per user
  or group, and no record-level setting beyond Odoo's own access rights. Single
  fields of a model can be hidden (*Hidden Fields*), for everybody alike.
- Domains without `any` / `not any` and without property values; order,
  group-by and aggregates name single fields, not paths.
- **One database per host name.** Without a database selected by the host name
  the endpoint does not exist (HTTP 404). Odoo 19 also accepts the header
  `X-Odoo-Database`; this was not tested with the module.
- The **rate limit is approximate**: parallel requests can exceed it slightly,
  and it does not cover requests without a valid key.
- Translated tool descriptions: they and the messages tools return to AI clients
  are English in every language, because they are written for the model, not for
  the user. The administration is translated into Arabic, Brazilian Portuguese,
  Chinese (simplified), Dutch, French, German, Italian, Polish, Spanish and
  Turkish (`i18n/`), without a review by native speakers.

## Production checklist

- Run behind TLS with `proxy_mode = True`; keep **Allow Plain HTTP** off.
- Make sure each host name selects one database (`dbfilter`).
- Give every assistant its own Odoo user with only the rights it needs, never an
  administrator.
- Start read-only and expose few models. Keep **Read Unlisted Models** off.
- Add Create, Update, Delete and *Allowed Methods* only where needed. Read what
  a method does before you list it.
- Set an expiry date on keys and delete keys that are no longer used.
- Limit the request rate on `/mcp` in the reverse proxy: the module's limit
  starts after authentication.
- Check that *Events* show the real client addresses (`proxy_mode`).
- Review *Settings → MCP Server → Events*, and set *Keep Events* to what your
  data protection rules allow.
- A copy of the database (staging, test) contains the API keys. Do not assume a
  copy has lost them: delete them there or keep the copy unreachable.
- Decide what may be sent to the provider of the AI model: everything a tool
  returns goes there.

## Development

```
ruff check .                          # style + security lint
bandit -r . -c pyproject.toml -ll     # SAST, medium+ severity
pip-audit -r requirements-dev.txt     # known CVEs in dependencies
pytest                                # protocol core, no Odoo needed
odoo-bin -d <db> -i odoo_mcp_provider --test-enable --test-tags /odoo_mcp_provider --stop-after-init
```

`pytest` covers `odoo_mcp_provider/mcpcore` (the protocol, argument validation,
domain parsing, the Origin check and the fixed policy lists). The Odoo tests in
`odoo_mcp_provider/tests` play the client's part against a running Odoo. They run
in the official Docker images (`odoo:18.0`, `odoo:19.0`); the commands are in
`CLAUDE.md`. `.github/workflows/ci.yml` runs ruff, bandit, pip-audit, pytest and
the Odoo tests of the branch's series.

Further reading: `docs/clients.md`, `docs/tools.md`, `docs/security.md`,
`docs/architecture.md`.

## Support

Questions, or help with the setup: [fw@woehrl.biz](mailto:fw@woehrl.biz).

If this module is useful to you, you can support its development:

[![Donate](https://img.shields.io/badge/Donate-PayPal-blue.svg)](https://www.paypal.me/FWoehrl)

## License

LGPL-3
