# Architecture

`odoo_mcp_provider` makes an Odoo 18 or 19 database a remote
[Model Context Protocol](https://modelcontextprotocol.io) server: an AI client
(Claude, Cursor, VS Code, ...) calls tools that read and change Odoo records
with the rights of one Odoo user.

## Layers

```
odoo_mcp_provider/
  mcpcore/         Plain Python (standard library only), no Odoo imports.
    errors.py        McpError, ToolError, JSON-RPC error codes
    schema.py        validation of tool arguments (a JSON Schema subset)
    tools.py         Tool: one tool definition
    server.py        McpServer: one HTTP request in, one HTTP response out
    origin.py        Origin header check
    query.py         strict parsing of domains, order, group-by, aggregates
    policy.py        models and field names that never leave Odoo
  compat.py        The few API differences between Odoo 18 and 19
  models/
    server.py        odoo_mcp.server (abstract): configuration,
                     authentication, policy checks, rate limit, audit
    mcp_tools.py     the tool definitions and implementations
                     (extends odoo_mcp.server)
    model_access.py  odoo_mcp.model: which models are exposed, and how
    event.py         odoo_mcp.event: audit log
    settings.py      res.config.settings fields
    api_keys.py      API keys for this endpoint only
    res_partner.py   e-mail addresses of user accounts are off limits
  controllers/main.py  the /mcp endpoint; transport only
  security/        the group MCP Access, access rights
  views/           menus, views, settings block
```

`mcpcore` is tested on its own with pytest (`tests/` at the repository root).
The Odoo layer is tested with `HttpCase` (`odoo_mcp_provider/tests`), the test
playing the MCP client.

## The endpoint

One route: `/mcp` (`type="http"`, `auth="none"`, `csrf=False`,
`save_session=False`, `readonly=False`). The Odoo session is never a credential:
the only one is an Odoo API key with the scope `odoo_mcp` in
`Authorization: Bearer <key>`. Odoo's own RPC refuses a key with a scope. Users
create one in Odoo's dialog for a new API key, which has a field for it
(`odoo_mcp_only`).

- `readonly=False`, because `auth="none"` routes get a read-only cursor by
  default and every tool call writes an audit event.
- `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE` and `OPTIONS` are routed, so
  that a wrong method gets a JSON answer too.
- `max_content_length` is 1 MiB. Odoo answers a larger body with its own HTTP 413,
  before any of the checks below.
- Odoo selects the database, by host name. Without one the route does not exist
  (Odoo's HTML 404).

A request passes these checks in this order; the first that fails answers.

| # | Check | Answer when it fails |
|---|-------|----------------------|
| 1 | https, unless *Allow Plain HTTP* is on | 403 |
| 2 | `Origin` header absent, equal to the request's own origin (scheme and `Host`), or listed in *Allowed Origins* | 403 |
| 3 | `OPTIONS` (CORS preflight) | 204 with the `Access-Control-Allow-*` headers, no further checks |
| 4 | method is `POST` | 405 with `Allow: POST` |
| 5 | Bearer token is a valid API key (`res.users.apikeys`) of an active user with the scope `odoo_mcp`, or, if *Accept General API Keys* is on, without scope; tokens longer than 200 characters are not looked up. Both come from `odoo_mcp.server` (`_user_of_token()`, `_challenge()`), which the module `odoo_mcp_oidc` extends by OAuth access tokens (`docs/oauth.md`) | 401 with `WWW-Authenticate: Bearer` |
| 6 | the user is internal and member of `odoo_mcp_provider.group_mcp_user` | 403 |
| 7 | `Content-Type: application/json` | 415 |
| 8 | everything else | `mcpcore.McpServer.handle()` |

The error bodies of checks 1 to 7 are JSON-RPC error objects without `id`
(code `-32600`); each refusal is logged at level `info` with the client address.
All responses carry `Cache-Control: no-store`. When the request has an allowed
`Origin`, responses also carry `Access-Control-Allow-Origin`,
`Access-Control-Expose-Headers: WWW-Authenticate` and `Vary: Origin`; never
`Access-Control-Allow-Credentials`. No session ID is ever issued; an incoming
`Mcp-Session-Id` is ignored. All answers are `application/json`; there are no SSE
streams and no server-initiated messages.

After step 6 the environment is switched to the user with the user's own context
(language, time zone); nothing runs with `sudo()` on behalf of the client except
the lookups named below.

## Protocol (mcpcore.server)

The server speaks two eras of MCP on the same endpoint and tells them apart
per message:

- **Modern** (`2026-07-28`): stateless. The message has
  `params._meta["io.modelcontextprotocol/protocolVersion"]` (whatever its value),
  or the header `MCP-Protocol-Version` names a modern version and the method is
  not `initialize`.
- **Legacy** (`2025-03-26`, `2025-06-18`, `2025-11-25`): `initialize`
  handshake. Everything that is not modern; `initialize` with a modern header but
  without that `_meta` key is legacy. The server does not remember the handshake
  and does not require it.

| | Modern | Legacy |
|---|---|---|
| Methods | `server/discover`, `tools/list`, `tools/call` | `initialize`, `ping`, `tools/list`, `tools/call` |
| Unknown method | HTTP 404, `-32601` | HTTP 200, `-32601` |
| Unsupported version | HTTP 400, `-32022` with `data.supported` / `data.requested`; this includes a legacy version in `_meta`, for which `data.supported` lists the modern versions only | `initialize` answers with `2025-11-25`, whatever the header says; for other methods an unsupported `MCP-Protocol-Version` header is HTTP 400, `-32022` |
| Required headers | `MCP-Protocol-Version`, `Mcp-Method`, on `tools/call` `Mcp-Name` (may be `=?base64?...?=`); they must match the body, else HTTP 400, `-32020` | none; a missing version header means `2025-03-26` |
| Required `_meta` | protocol version and client capabilities, else HTTP 400, `-32602` | none |
| Results | `resultType: "complete"`, `_meta` with server info; `server/discover` and `tools/list` also `ttlMs` (1 hour, 5 minutes) and `cacheScope: "private"` | plain |
| Notifications | HTTP 202, empty body, headers not checked | HTTP 202, empty body |
| Responses sent by the client | refused (HTTP 400, `-32600`) | HTTP 202 |
| JSON-RPC batch | refused | accepted without version header or with `2025-03-26`: 1 to 50 messages, no `initialize`, and `tools/call` only for tools that are `read_only` (else `-32600`): Odoo may repeat the whole request |

A body over 1 MiB is HTTP 413. A body that is not JSON in UTF-8 is HTTP 400,
`-32700`; JSON that is not a JSON-RPC 2.0 message is HTTP 400, `-32600`. Numbers
without a fraction (`5.0`) are read as integers. Optional tool arguments that are
`null` are dropped before validation.

Capabilities are `{"tools": {}}`. `tools/list` is one page (a cursor is
`-32602`). A tool result is one text block holding the JSON serialisation of the
tool's return value; there is no `structuredContent` and no `outputSchema`.

Errors of a tool call:

| Situation | Answer |
|-----------|--------|
| unknown tool name, `name` not a string, `arguments` not an object | JSON-RPC error `-32602` |
| arguments do not match the tool's `inputSchema` | result with `isError: true` and the list of problems (at most 20; the tool is not run) |
| the tool raises `ToolError` (access denied, validation, business rule) | result with `isError: true` and the message |
| the result is longer than 150,000 characters | result with `isError: true` asking for fewer fields or records; for a tool that is not read-only it says first that the call was carried out |
| any other exception | logged, JSON-RPC error `-32603` without details |

### Interface of the core

This is what the Odoo layer codes against.

```python
from .mcpcore import (
    HttpRequest, HttpResponse, McpServer, Tool, ToolError, McpError,
    origin_allowed, policy, query,
)

Tool(
    name="search_records", title="Search records", description="...",
    input_schema={"type": "object", "properties": {...}, "required": [...], "additionalProperties": False},
    read_only=True, destructive=False, idempotent=True,   # defaults: False, True, False
)
tool.definition()            # dict for tools/list, with annotations (openWorldHint is always False)

HttpRequest(method="POST", headers={...}, body=b"...")   # .header(name, default) is case-insensitive
HttpResponse                 # .status: int, .headers: list[tuple[str, str]], .body: bytes

server = McpServer(
    name="odoo-mcp-provider", version="18.0.1.0.0", title="Odoo",   # the manifest version
    instructions="...",            # text for the model, optional
    max_result_chars=150_000,      # longer tool results become an error result
    propagate=(SomeError, ...),    # exception classes handle() must let through
)
response = server.handle(request, list_tools, call_tool)
#   list_tools() -> sequence of Tool          (may depend on the caller)
#   call_tool(tool, arguments) -> any value json.dumps takes without default=; raises ToolError
#   handle() validates `arguments` against tool.input_schema before call_tool runs.
#   handle() raises only the classes in `propagate`.
server.error_response(status, code, message, headers=())   # -> HttpResponse, for the checks 1-7 above
# McpError(code, message, status=200, data=None), ToolError(message)
# The core sets no Cache-Control or CORS headers; the controller does.

origin_allowed(origin, allowed)   # origin: header value or None; allowed: iterable of origins

query.check_domain(domain)        # -> normalised domain (list, implicit "&" written out); raises ToolError
query.domain_fields(domain)       # -> list of the field paths a checked domain uses
query.check_order(order)          # "name asc, id desc" -> [("name", "asc"), ("id", "desc")]
query.check_groupby(specs)        # ["partner_id", "date_order:month"] -> [("partner_id", None), ("date_order", "month")]
query.check_aggregates(specs)     # ["amount_total:sum", "__count"] -> [("amount_total", "sum"), ("__count", None)]
query.check_field_names(names)    # plain field names, no dots; -> list of str, each once

policy.model_blocked(model)            # never through MCP
policy.model_write_protected(model)    # readable at most
policy.field_sensitive(field_name)     # never read, written, filtered, sorted or grouped on
policy.field_holds_code(field_name)    # readable, never written: Odoo runs its text as code
policy.hide_sensitive(value)           # JSON data with what stands under such names replaced by "[hidden]"
```

`query` accepts only what the policy checks can follow:

- Domain: a list of `&`, `|`, `!` and leaves `[field, operator, value]`
  (prefix notation, arity checked). Operators: `=`, `!=`, `>`, `>=`, `<`, `<=`,
  `=?`, `like`, `not like`, `ilike`, `not ilike`, `=like`, `=ilike`, `in`,
  `not in`, `child_of`, `parent_of`. No `any` / `not any`: a nested domain
  would name fields the checks do not see. Values are JSON scalars or flat
  lists of scalars; `in` / `not in` need a list, comparison operators a single
  value, like operators a string.
- Field paths: `a.b.c`, every segment `[a-z_][a-z0-9_]*`.
- Order, group-by and aggregates name single fields, never paths. Date
  granularities: `day`, `week`, `month`, `quarter`, `year`. Aggregate
  functions: `sum`, `avg`, `min`, `max`, `count`, `count_distinct`,
  `bool_and`, `bool_or`.
- Limits: 200 domain items, 16 nesting levels, 1000 values in a list, 255
  characters of a path, 20 order, group-by or aggregate entries, 1000 field
  names.

## Who may do what

Three layers, all of which must allow an operation:

1. **`mcpcore.policy`, fixed in code.**
   - *Blocked models* cannot be reached at all: `ir.config_parameter`,
     `res.config.settings`, `ir.mail_server`, `fetchmail.server`,
     `payment.provider`, `iap.account`, `ir.logging`, `ir.profile`,
     `change.password.wizard`, `change.password.user`, `change.password.own`,
     `res.users.identitycheck`, `auth.oauth.provider`, `res.company.ldap`,
     `certificate.key`, `certificate.certificate`, `res.device`,
     `res.device.log`, `mail.mail`, `base.automation`, and everything starting
     with `res.users.apikeys`, `auth_totp.`, `auth.passkey.`, `auth_oidc.`,
     `saml_idp.`, `odoo_mcp.`, `base.module.`, `mail.push`.
   - *Write-protected models* can be read at most: everything starting with
     `ir.`, `res.users.`, `res.groups.` or `server.action.`, and `res.users`,
     `res.groups`, `res.groups.privilege`. They define code, access rights or
     accounts; a model that follows instructions hidden in a record must not be
     able to change them, even for an administrator's key. The same goes for
     every model that inherits `mail.render.mixin` (templates). That needs the
     registry, so everything asks `write_protected()` in
     `models/model_access.py`, which includes the fixed list.
   - *Sensitive fields*: any field whose name contains `password`, `passwd`,
     `pwd`, `passphrase`, `passkey`, `secret`, `token`, `api_key`, `apikey`,
     `private_key`, `credential`, `authorization_code`, `signup_url` or `webhook`,
     ends in `_key`, or is `pin` or `index_content`. They are left out of
     `describe_model` and refused in field lists, domains, order, group-by,
     aggregates and written values.
   - *Fields that hold code*: any field whose name contains `python` or is
     `compute_code`. They are read like any other field and refused in written
     values (`_check_value`), also behind a related field.
   - *Text*: every value a tool returns passes `policy.hide_sensitive`, which
     replaces query parameters with a sensitive name inside text.

   `docs/security.md` gives the reason for each entry.
2. **`odoo_mcp.model`, set by the administrator.** One record per exposed
   model with `perm_read`, `perm_create`, `perm_write`, `perm_unlink`,
   `allowed_methods` (method names for `call_method`, one per line) and
   `hidden_fields` (field names, one per line, which `_check_field` refuses
   like sensitive ones, also behind a related field of another model, and
   which `_check_name_search` keeps a search by name from reaching: by the
   fields Odoo lists for it, and by refusing the search altogether where the
   model has hidden fields and defines `_search_display_name` itself,
   `_searches_names_itself`; contacts are known to search the listed fields
   only). A model
   without a record is not available, unless *Read Unlisted Models* is on:
   then it is readable (never more), except transient models. A record always
   wins, so one without Read hides a model. A record cannot be saved for a
   blocked or abstract model, with a write permission or method for a
   write-protected model, or with a method that is private or defined on Odoo's
   `base` model (`BaseModel` and what modules add to it, such as `web_save` and
   `onchange`). The policy is applied again on every call.
3. **Odoo itself.** Every ORM call runs as the user of the API key: access
   rights, record rules and field groups apply as in the web client.

Unknown, blocked and unlisted models get the same refusal.

Rules that follow from this:

- A domain path such as `partner_id.country_id.code` is checked segment by
  segment: every field must exist, be searchable and not be sensitive, and every
  model the path crosses must be readable through MCP. Otherwise a search on an
  exposed model would answer questions about one that is not.
- A condition on a relational field needs read permission on the related model,
  because Odoo may search that model's name-search fields, unless it is `=`,
  `!=`, `in` or `not in` with ids or `false` only.
- Sorting by a many2one, in a search or among groups, needs read permission on
  the related model: Odoo sorts by that model's order.
- Related and inherited fields are judged by the fields they stand for:
  sensitive or of a blocked model means unavailable. Writing one needs the update
  permission of each model behind it, and is refused if one is write-protected.
- The e-mail address of a contact that belongs to a user account cannot be
  written while a tool call is running: password resets are sent to it. `write`
  of `res.partner` refuses it, so nested commands, inverse methods and business
  methods are covered.
- Fields of the type `properties_definition` cannot be written.
- Values written to an x2many field may carry commands. Commands that create
  (`0`), update (`1`) or delete (`2`) records of the other model need that
  model's permission, and their values are checked like top-level values. On a
  many2many, the link commands (`3`, `4`, `5`, `6`) need none, but are refused
  when the relation has a reverse side and the other model is write-protected or
  blocked. On a one2many the link is a field of the other record: `4` needs its
  update permission, `3` and `5` its delete permission (Odoo may delete the
  lines), `6` delete, and update too when ids are given. A list of ids counts as
  `6`, `false` as `5`; an empty list is refused.
- Display names of related records (`[id, "name"]` for a many2one) are
  returned whether or not the other model is exposed, as in the web client.
- Binary fields are never transferred; they are reported by size
  (`bin_size`). They cannot be written, and a domain can only compare them with
  `false`. Properties fields take only an object (or `false`).
- No context is accepted from the client.

## Tools

| Tool | Needs | Purpose |
|------|-------|---------|
| `list_models` | — | models available to the caller, with the permitted operations; optional `filter` |
| `describe_model` | read | fields of a model (name, label, type, relation, selection, required, readonly, stored, searchable, help); optional `fields` and `filter` |
| `search_records` | read | domain search; returns the chosen fields, `has_more` |
| `read_records` | read | chosen fields of records by id |
| `count_records` | read | number of records matching a domain |
| `aggregate_records` | read | grouped sums, averages, counts (`_read_group`); `order` takes entries of the call's own group-by and aggregates |
| `create_records` | create | create up to 100 records |
| `update_records` | write | write the same values to records by id |
| `delete_records` | unlink | delete records by id |
| `call_method` | method listed | call a business method such as `action_confirm` on records |

`tools/list` shows the read tools always and each of the other four only when
at least one exposed model grants it, so a read-only setup presents no write
tools. Limits: `limit` defaults to 20 and is capped by *Maximum Records per
Call* (default 200, at most 1000), which also caps the ids of `read_records`; at
most 100 ids or records per write or method call.

`call_method` needs `ids` for a method that works on records, and checks the
user's read access to them first; a method decorated with `@api.model` takes
none. A `context` argument is refused. The method name is checked against the
list and again for being public and not generic. In its result, what stands under
a sensitive name is hidden. If the result is an action (`ir.actions.*`), a `note`
says that the operation may not be complete.

Dates and datetimes are strings in Odoo's format; datetimes are UTC. Searching,
counting and grouping run with UTC as time zone, whatever the user's is: Odoo
would form the periods of a datetime field in the user's zone, and Odoo 19 would
read a date compared with one as midnight there. A period is returned as the date
of its first day.

`docs/tools.md` is the reference of arguments and results.

## A tool call

```
tools/call ─▶ tool looked up in the caller's list, arguments validated (mcpcore)
              rate limit (events of this user in the last 60 s)
              savepoint ─▶ policy checks ─▶ ORM as the user ─▶ JSON-safe result
                           ─▶ audit event "success"
              on error: savepoint rolled back, message becomes the tool error,
                        audit event "error" or "denied"
```

- Validation comes first, so calls with invalid arguments are neither counted
  nor recorded. Calls refused by the rate limit are not recorded either.
- The savepoint matters: the endpoint answers HTTP 200 for a failed tool, so
  Odoo commits the request; without it a half-done tool would be committed.
- The event of a successful call is written inside the savepoint: if it cannot be
  written, the changes are undone.
- After a failed tool the post-commit hooks are cleared, so it sends no
  e-mails. The pre-commit hooks are cleared too: the tracking of changes leaves
  work for the commit, which would then run on records the savepoint has taken
  back and could make the whole request fail. Creating the savepoint flushes,
  and flushing runs the hooks from before the call, so only those of the failed
  tool are dropped.
- Tools that take IDs look the records up as the user (`_existing`): a record
  out of the user's reach is refused with the message for a missing one.
- If the called code commits or rolls back the transaction itself, the savepoint
  is gone and releasing it fails. Whatever is left is rolled back, the event says
  that the call was carried out at least in part, and so does the tool error. Such
  a call is never run again, even after a concurrency error.
- Concurrency errors (`LockNotAvailable`, `SerializationFailure`,
  `DeadlockDetected`, read-only transaction, `ConcurrencyError` on 19) pass
  through every `except`: Odoo rolls back and runs the request again only if the
  error reaches it. Any other `OperationalError`, such as a statement timeout, is
  a tool error.
- While a tool runs, a context variable of the thread says so
  (`tool_call_running()`) and holds the configuration, the exposed models and the
  visible fields of each model, so that they are looked up once per call. A
  context key would be dropped by business code, and Odoo 19 empties the cache of
  the cursor on every commit and savepoint rollback.
- `AccessError` (outcome *Denied*), `UserError` and its subclasses
  (`ValidationError`, `MissingError`), `RedirectWarning` and
  `psycopg2.IntegrityError` become tool errors with their message. So do
  `ValueError`, `TypeError`, `psycopg2.DataError` and `ProgrammingError` (wrong
  value types) for every tool except `call_method`, where they mean a defect.
  Anything else is logged and answered as `-32603`.
- The audit event never holds field values, domains or results: tool, model,
  record ids (the first 20), names of the written fields, method name, counts.
  For an error raised by Odoo or the database it stores the kind only, such as
  `Refused by Odoo (ValidationError)`; the client gets the full message.

## Models

| Model | Purpose |
|-------|---------|
| `odoo_mcp.model` | An exposed model and what may be done with it |
| `odoo_mcp.event` | Audit log of tool calls |
| `odoo_mcp.server` | Abstract: configuration, authentication, policy, tools |

Both stored models are accessible to `base.group_system` only; events are
read-only there. The group `odoo_mcp_provider.group_mcp_user` ("MCP Access")
decides who may connect; nobody is a member after installation.

`sudo()` is used for exactly these lookups: system parameters, the user an API
key belongs to, the exposure records, the audit log (writing, counting for the
rate limit), whether a contact belongs to a user, the model labels (`ir.model` is
not readable by ordinary users) and display names of grouped relational values.

System parameters: `odoo_mcp.allow_http`,
`odoo_mcp.allow_unlisted_read`, `odoo_mcp.allowed_origins`,
`odoo_mcp.max_records`, `odoo_mcp.rate_limit_per_minute`,
`odoo_mcp.event_retention_days`, `odoo_mcp.accept_general_keys`. Booleans are off
when missing; a missing or unusable number means the default, one that is too high
the highest possible. The settings show the value that applies.

## Version branches

`18.0` and `19.0` carry the same sources. They differ only in the version in
`__manifest__.py` (`18.0.x`, `19.0.x`). Everything else that changed between
the series is handled in `compat.py` (retried exceptions, detection of
`@api.model`, remotely callable methods, messages of database constraints, the
users field of a group) or by a conditional in the model class body
(`models.Constraint`).

There is no `20.0` branch: Odoo 20 Enterprise ships its own MCP server
(`/mcp`, tools defined as server actions).
