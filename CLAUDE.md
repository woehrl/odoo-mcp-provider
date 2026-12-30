# Odoo MCP Provider — AI Agent Guide

Odoo module `odoo_mcp_provider`: an MCP (Model Context Protocol) server for Odoo
18 and 19. AI clients call tools on `/mcp` with an Odoo API key that is valid
for the MCP server only, and work with records with the rights of that user,
limited further by what an administrator exposes. Start with `README.md`, `docs/architecture.md`, `docs/security.md` and
`docs/tools.md`.

## Current State

- **New** (2026-12-30): not installed on a production or staging database.
- **Runs on Odoo 18.0 and 19.0**: 71 Odoo tests pass on each, in the official
  Docker images, also with `sale_management` installed.
- **The protocol core is verified**: `pytest` (448 tests), ruff, bandit and
  pip-audit pass.
- **Checked with real clients**: Claude Code 2.1.358 and the MCP Inspector
  2.21.0 against Odoo 18 and 19 in Docker over plain http; Claude Code, Claude
  Desktop and claude.ai against Odoo 19 over https without a proxy (by the
  maintainer). Not part of the repository; repeat it after changes to the
  protocol core or the tool schemas.
- **Reviewed** for security and for protocol and correctness. The findings are
  fixed and tested; `docs/security.md` records what is deliberately left open.
- **Views opened in a browser on Odoo 18 and 19**: settings, exposed models,
  events, the API key dialog; the access group on 18 only.
- **Store pages** (`static/description/index.html` in both modules, English, for
  the Odoo Apps store, which reads both branches daily: a push goes live): images from the module only, links only to `mailto:` addresses. The
  screenshots show demo data of the branch's own series; do not overwrite them
  when merging forward.
- **Changed after a third review (2026-12-30)**: the pre-commit hooks of a
  failed tool are dropped; more sensitive field names (`_key` at the end, `pwd`,
  `passphrase`, `passkey`, `authorization_code`); fields that hold code cannot
  be written; every returned value passes `policy.hide_sensitive`; a record out
  of the user's reach is answered like a missing one. The Odoo suite passed on
  18.0 and 19.0 afterwards.
- **Hidden Fields** (`odoo_mcp.model.hidden_fields`): an administrator hides
  single fields of an exposed model. `_check_field` treats them like sensitive
  fields; there is no second place that decides this. A search by name is kept
  from reaching them in `_check_name_search`: by the fields Odoo lists, and by
  refusing it on a model that has hidden fields and defines
  `_search_display_name` itself (`_searches_names_itself`; contacts excepted,
  see `LISTED_FIELDS_NAME_SEARCHES`).
- **Names**: module `odoo_mcp_provider`, repository and server name told to
  clients `odoo-mcp-provider`, app and menu *MCP Server* (what users look for),
  models, system parameters and the scope of the keys `odoo_mcp`.
- **GitHub Actions** runs all checks on both branches, Odoo tests included.
- **Ten translations** (`odoo_mcp_provider/i18n/*.po`: ar, de, es, fr, it, nl, pl,
  pt_BR, tr, zh_CN), 122 terms each, loaded on 18.0 and 19.0 with nothing left
  untranslated (see *Conventions*). Not looked at in a browser, not reviewed by
  native speakers.
- **OAuth sign-in** (2026-12-30): the second module of this repository,
  `odoo_mcp_oidc`, accepts access tokens of `odoo_oidc_provider` (other
  repository) that were issued for this server. `odoo_mcp_provider` itself only
  got the two methods it extends, `_user_of_token()` and `_challenge()` in
  `models/server.py`. Its tests need both repositories on the addons path and
  `PyJWT`; GitHub Actions does not run them. Not tried with a real client. See
  `docs/oauth.md`.
- **Not verified**: a TLS proxy with `proxy_mode`, multi-database hosts, real
  parallel load.
- There is no `20.0` branch on purpose: Odoo 20 Enterprise ships its own MCP
  server.

## Hard Constraints

- **No features beyond what was asked.** No tools, arguments, settings or
  protocol methods "while we are at it". Propose additions separately.
- **No new dependencies** (Python packages or Odoo `depends`) without asking.
  The protocol core uses the Python standard library only.
- **No security-behaviour changes as a side effect.** Anything touching
  authentication, the policy lists, the permission checks, the domain-path walk,
  the checks of written values, `call_method`, Origin / CORS, the rate limit or
  the audit log must be the explicit subject of the task.
- **No schema changes without asking** — model fields, access rules, groups,
  data.
- **Never log, display or persist API keys, field values, domains or tool
  results.**
- **A token of another application never opens the endpoint.** `odoo_mcp_oidc`
  accepts an OAuth access token only with the scope `mcp` and from a client whose
  audience is this server (`_oauth_clients()`); keep both conditions.
- **The session cookie is never a credential.** The route stays `auth="none"`,
  `save_session=False`; only the bearer credential identifies a user (an API key, or
  with `odoo_mcp_oidc` an OAuth access token).
- **MCP keys only by default.** Keys are checked with the scope `odoo_mcp`; a
  general key (no scope, also valid for Odoo's external API) is refused unless
  *Accept General API Keys* is on. A general key lets an agent that can read its
  own configuration go around everything this module restricts.
- **Every tool goes through the permission checks before it touches the ORM**:
  `_check_model` first, then `_check_field`, `_check_domain_leaves` and
  `_check_values` for every name, domain and value it is given.
- **`sudo()` only for the lookups listed in `docs/architecture.md`.** Records a
  client asks for are read and written as the user of the key.

## Divergence Protocol

If instructions conflict with this document, the docs, or the code's observed
behaviour: stop, explain the conflict concretely, and wait for a decision.

## Branches

`18.0` and `19.0` — one per Odoo series, identical sources. Only the version in
`__manifest__.py` and the screenshots in `static/description/` differ. Change `18.0` first, then merge forward. Version
differences in Python belong in `compat.py`, nowhere else; the one exception is
the `models.Constraint` / `_sql_constraints` conditional in the class body of
`odoo_mcp.model`.

## Quality Gate

```
ruff check .
bandit -r . -c pyproject.toml -ll
pip-audit -r requirements-dev.txt
pytest                                   # protocol core, no Odoo needed
odoo-bin -d <db> -i odoo_mcp_provider --test-enable --test-tags /odoo_mcp_provider --stop-after-init
```

Codify lint exceptions in `pyproject.toml` with a comment, not inline.

`requirements.txt` stays empty: Odoo.sh pip-installs it when the repository is a
submodule, and a minimum for a package Odoo ships installs a second copy next to
the system packages. Tools for tests outside Odoo go into
`requirements-dev.txt`.

### Odoo tests in the official Docker images

From the repository root (the root is the addons directory):

```
docker network create mcp-test
docker run -d --name mcp-test-db --network mcp-test \
  -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres postgres:16

docker run --rm --network mcp-test \
  -e HOST=mcp-test-db -e USER=odoo -e PASSWORD=odoo \
  -v "$PWD:/mnt/extra-addons:ro" odoo:18.0 \
  odoo -d mcp_test_18 -i odoo_mcp_provider --test-enable --test-tags /odoo_mcp_provider \
  --stop-after-init --log-level=test
```

- Use a new database name for every run.
- The manifest version must match the image. For `odoo:19.0` run from the `19.0`
  branch, or from a copy with `19.0.` as the version prefix.
- Look for `0 failed, 0 error(s) of N tests` in the log, and check that `N` is
  not 0.

## Layout

The repository root is an **addons directory**: the module lives in
`odoo_mcp_provider/`.

| Path | Purpose |
|------|---------|
| `odoo_mcp_provider/mcpcore/` | Protocol core, plain Python, **no Odoo imports** (JSON-RPC and HTTP, argument schema, domain parsing, Origin check, fixed policy lists) |
| `odoo_mcp_provider/compat.py` | Odoo 18/19 API differences |
| `odoo_mcp_provider/models/server.py` | `odoo_mcp.server`: configuration, authentication, permission checks, rate limit, audit around a call |
| `odoo_mcp_provider/models/mcp_tools.py` | Tool definitions and implementations |
| `odoo_mcp_provider/models/model_access.py` | `odoo_mcp.model`: exposed models and their permissions |
| `odoo_mcp_provider/models/event.py` | `odoo_mcp.event`: audit log |
| `odoo_mcp_provider/models/settings.py` | `res.config.settings` fields |
| `odoo_mcp_provider/models/api_keys.py` | *For the MCP server only* in the dialog for a new API key (scope `odoo_mcp`) |
| `odoo_mcp_provider/models/res_partner.py` | Refuses a new e-mail address for a contact of a user account while a tool call runs |
| `odoo_mcp_oidc/` | Optional module: OAuth access tokens as a credential (`models/server.py`), protected resource metadata (`controllers/main.py`), the scope `mcp`, tests |
| `odoo_mcp_provider/controllers/main.py` | The `/mcp` endpoint — transport only |
| `odoo_mcp_provider/views/`, `security/` | Menus and views; the group *MCP Access*, access rights |
| `odoo_mcp_provider/i18n/*.po` | Translations, written by hand |
| `odoo_mcp_provider/tests/` | Odoo `HttpCase` tests (the test plays the client) |
| `tests/` | pytest suite for `mcpcore` |
| `docs/` | architecture, security, tools, clients |

## Conventions

- **Changelog**: `CHANGELOG.md` in the repository root, the same file on both
  branches. Every version gets an entry; anything an existing installation or a
  connected client can notice goes under *Changed behaviour*.
- Protocol logic goes into `mcpcore` (with a pytest test); what needs Odoo goes
  into the models. The controller only decides whether a request may be answered
  and translates HTTP.
- **The route has `readonly=False`**: `auth="none"` routes get a read-only
  cursor by default, and even a reading tool writes its audit event.
- **Every tool call runs in a savepoint.** The endpoint answers HTTP 200 for a
  failed tool, so Odoo commits the request; only the savepoint undoes a
  half-done tool.
- **Concurrency errors (`compat.RETRY_EXCEPTIONS`) pass every `except`.** Odoo
  rolls back and runs the request again only if the error reaches it. A new
  `except Exception` needs `except compat.RETRY_EXCEPTIONS: raise` before it; in
  the core this is `propagate`.
- **Booleans stored as system parameters default to off**: Odoo deletes a
  parameter when it is set to False.
- **Write protection has one entry point**: `write_protected()` in
  `models/model_access.py` (the fixed list of `mcpcore.policy` plus every model
  that inherits `mail.render.mixin`). Do not call `policy.model_write_protected`
  directly from the Odoo layer.
- **"A tool call is running"** is a context variable of the thread
  (`tool_call_running()` in `models/server.py`), set and reset by `_call_tool`.
  Guards inside the ORM, such as the one in `res.partner.write`, use it: context
  keys get dropped by business code, and Odoo 19 empties the cursor's cache on
  every commit and savepoint rollback.
- **Tools that change data never run in a JSON-RPC batch**: Odoo retries a
  request as a whole after a concurrency error.
- **Integer parameters**: a missing one reads as `False`, and `int(False)` would
  be a valid 0, so defaults are applied in code: `odoo_mcp.max_records` 200
  (1 to 1000), `odoo_mcp.rate_limit_per_minute` 120 (0 is off),
  `odoo_mcp.event_retention_days` 180 (0 keeps events).
- **Method names on models**: Odoo's `BaseModel` owns names such as
  `_check_access`, `_check_field_access`, `_check_company`. A method of ours
  with such a name silently replaces Odoo's.
- **Tests run as superuser** unless they use `with_user()`, which skips access
  rights. Whatever an administrator does in the user interface needs a test with
  `with_user()`.
- **Refusals**: raise `Denied` for policy and configuration, `Refusal` for a
  call that cannot work. Pass `audit=` whenever the message quotes something the
  client sent: the message goes to the client, the audit text into the log.
- Errors of Odoo reach the client with their message; the audit log stores only
  the kind of error.
- Two places log an exception with its traceback (unexpected errors in the core,
  refused values at debug level), and Odoo's text may quote data. Do not add
  more, and do not add arguments or results to log lines.
- Results go through `json_safe` and `policy.hide_sensitive`, binary fields
  through `binary_size`. Content of a binary field never leaves Odoo.
- Tools that take IDs get their records from `_existing`, which answers a record
  out of the user's reach like a missing one.
- A new tool needs a schema, permission checks, an audit summary, tests and a
  row in `docs/tools.md`.
- **Translations** (`i18n/*.po`, no `.pot` in the repository; a changed term changes in all ten files): Odoo extracts a
  whole block of a view, with its inline tags and the whitespace of the XML
  source, as one term; a `msgid` written from reading the sources matches
  nothing and nothing reports it. After changing a label, help text, view text
  or a message in `_()`, export the terms from a database with the module
  installed and copy the `msgid` from there:
  - 18.0: `odoo -d <db> --modules=odoo_mcp_provider --i18n-export=/out/x.pot --stop-after-init`
    (add `-l de_DE` for the German file)
  - 19.0: `odoo i18n export -d <db> -o /out/x.pot odoo_mcp_provider` (add
    `-l de_DE`); in the Docker image pass the database as `PGHOST`, `PGUSER`,
    `PGPASSWORD` instead of `HOST`, `USER`, `PASSWORD`.

  Check with a fresh database installed with `--load-language=de_DE`: in the
  German export only terms that read the same in both languages (`ID`,
  `action_confirm`, ...) may have an empty `msgstr`. What a tool tells an AI
  client is English on purpose and is not wrapped in `_()`; a text for the
  administrator is. `method_problem()` serves both, so `_problem_texts()` holds
  its reasons once more for translation.

## Adding a tool

1. Add a `Tool` to `TOOLS` in `models/mcp_tools.py`, with the operation an
   exposed model must permit for it to be listed (`None`, `create`, `write`,
   `unlink` or `call`). The schema may use the keywords of `mcpcore.schema`
   only, and sets `additionalProperties: False` (the `_schema` helper does).
   Set `read_only`, `destructive` and `idempotent` honestly: clients see them.
2. Write `_tool_<name>` in the same file. Start with
   `self._check_model(model, operation)`, check every field, domain and value,
   and work with the records the returned model gives you.
3. Keep the audit entry useful and free of data (`_audit_summary`,
   `_audit_result` in `models/server.py`): names, IDs, counts.
4. Check `_tool_failure`: it treats wrong value types as a tool error for every
   tool except `call_method`.
5. Add tests in `odoo_mcp_provider/tests`, including the refusals, and extend the
   tool lists there.
6. Document it in `docs/tools.md`, `README.md` and `docs/architecture.md`.

## Adding a blocked model

This changes security behaviour: it needs to be the task.

1. Add the name to `BLOCKED_MODELS`, or a prefix to `BLOCKED_PREFIXES`, in
   `mcpcore/policy.py`, with a comment saying why. For a model that may be read
   but never changed use `WRITE_PROTECTED_MODELS` / `WRITE_PROTECTED_PREFIXES`.
2. Add it to the lists in `tests/test_policy.py`.
3. Update the lists in `docs/security.md` and `docs/architecture.md`.

An existing *Exposed Models* entry for such a model stays in the database and has
no effect (or read effect only): the policy is checked on every call, not just
when the entry is saved.
