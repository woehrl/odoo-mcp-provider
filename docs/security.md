# Security

## Threat model

An MCP server hands business data and the power to change it to a program that is
steered by a language model. The module is built around four risks.

- **A model that follows instructions hidden in data.** A record can hold text
  written by anybody: an e-mail from a stranger, a lead from a web form, a
  product description from a supplier. A language model may treat such text as an
  instruction. Assume that a call can be made by whoever wrote a record the
  assistant reads.
- **Data leaving for the AI provider.** Everything a tool returns goes to the
  client and from there to the provider of the model: field values, display
  names, field labels and help texts, and Odoo's error messages.
- **A stolen key.** Whoever holds the API key is the user.
- **A browser.** A web page must not be able to use the endpoint with the
  signed-in session of a user who visits it.

The tool descriptions and server instructions tell the model that text in records
is data. That is a request to the model, not a control. The controls are the
permissions below, and the client's own confirmation of tool calls.

## The boundary that counts: the Odoo user

The API key identifies an Odoo user. There are two kinds of keys:

- An **MCP key** (scope `odoo_mcp`) opens the MCP endpoint and nothing else.
  Users create one in their preferences: *New API Key* (Odoo 19: *Add API Key*),
  with **For the MCP server only** ticked.
- A **general key** (no scope) is what Odoo creates otherwise. **It also works
  with Odoo's external API (XML-RPC, JSON-RPC and, on Odoo 19, JSON-2), where
  nothing in this module applies**: no exposed models, no blocked models, no
  audit log of this module. An AI client with shell or file access on the machine
  where the key is stored could use it that way. The endpoint refuses general
  keys (HTTP 401) unless **Accept General API Keys** is on. Leave it off.

Exposed models and the fixed policy narrow what the endpoint does. The access
rights and record rules of the key's user are the boundary underneath: give that
user no more than the assistant needs.

## Who may connect

A request is answered only if the API key is valid and its user is active,
internal and a member of **MCP Access** (*Settings → MCP Server → Users with
Access*). Nobody is a member after installation. Removing a user from the group
takes effect with the next request.

## Three permission layers

All three must allow an operation.

1. A fixed policy in the code (`mcpcore/policy.py`). No setting loosens it.
2. The **Exposed Models** an administrator configures: what may be done with a
   model, which methods may be called, and which of its fields are hidden.
3. Odoo's access rights, record rules and field groups for the user of the key.

### 1a. Blocked models

These cannot be reached at all: not listed, not read, not exposable.

| Model | Reason |
|-------|--------|
| `ir.config_parameter` | system parameters hold secrets such as `database.secret` and API keys of services |
| `res.config.settings` | the settings form shows and writes those parameters |
| `ir.mail_server` | passwords of the outgoing mail servers |
| `fetchmail.server` | passwords of the incoming mail servers |
| `payment.provider` | credentials of payment providers |
| `iap.account` | tokens of the in-app purchase accounts |
| `ir.logging` | tracebacks and messages may contain anything |
| `ir.profile` | profiling results hold SQL statements with their parameters |
| `change.password.wizard`, `change.password.user`, `change.password.own` | the wizards take new passwords in plain text |
| `res.users.identitycheck` | the wizard that confirms a user's identity |
| `auth.oauth.provider` | sign-in configuration of external identity providers |
| `res.company.ldap` | sign-in configuration of directories |
| `certificate.key`, `certificate.certificate` | private keys and certificates; field names such as `pem_key` match no pattern below |
| `res.device`, `res.device.log` | session identifiers of signed-in browsers |
| `mail.mail` | the outgoing mail queue: invitations and password resets carry sign-in links |
| `base.automation` | automation rules run code, and whoever knows the URL of a webhook can trigger one |

Every model whose name starts with one of these:

| Prefix | Reason |
|--------|--------|
| `res.users.apikeys` | API keys and the wizards that create them: a key must not beget keys |
| `auth_totp.` | second factors |
| `auth.passkey.` | passkeys |
| `auth_oidc.` | clients, keys and tokens of the OIDC provider module |
| `saml_idp.` | keys and signing certificates of the SAML provider module |
| `odoo_mcp.` | this module: exposure rules and audit log |
| `base.module.` | installing, upgrading and removing modules |
| `mail.push` | queued push messages and the keys of the browsers that receive them |

### 1b. Write-protected models

These can be read at most. They define code, access rights or accounts, and a
model that follows instructions hidden in a record must not be able to change
them, even with an administrator's key. `call_method` is refused on them too.

| Model or prefix | Reason |
|-----------------|--------|
| `res.users` | accounts |
| `res.groups`, `res.groups.privilege` | access rights |
| `ir.` (prefix) | server actions, scheduled jobs, views, access rights, record rules, modules |
| `res.users.` (prefix) | what belongs to accounts, such as `res.users.deletion`: a scheduled job deletes the users listed there |
| `res.groups.` (prefix) | what belongs to groups |
| `server.action.` (prefix) | wizards that write the code of server actions |
| every model that inherits `mail.render.mixin` (`mail.template`, `sms.template`, `mailing.mailing`, `mail.compose.message`, ...) | its templates are evaluated with the rights of whoever renders them, so editing one can mean running code |

### 1c. Sensitive fields

A field whose name contains one of these (upper or lower case) is never
available, on any model: not described, read, written, filtered, sorted or
grouped on.

| Part of the name | Reason |
|------------------|--------|
| `password`, `passwd`, `pwd`, `passphrase` | passwords, including `new_password`, `smtp_password`, `password_crypt` |
| `passkey` | keys that sign in without a password, such as `ups_passkey` |
| `secret` | shared secrets, including `client_secret` and `totp_secret` |
| `token` | access, refresh and signup tokens; `access_token` opens portal documents without login |
| `api_key`, `apikey` | keys of external services |
| `private_key` | private keys |
| `credential` | credentials |
| `authorization_code` | what an OAuth sign-in returns before it is exchanged for a token |
| `signup_url` | contains the signup token |
| `webhook` | whoever knows the URL can trigger what is behind it |

A field whose name **ends in `_key`** is refused as well: `developer_key`,
`merchant_key`, `shared_key`, `license_key`. A field called just `key` is the name
of something, such as the key of a view, and stays available.

Two more are refused by their exact name: `pin` (the PIN of an employee) and
`index_content` (the text of an attachment; its binary content is not transferred
either).

The match is on the name only. A secret in a field whose name gives no hint is
not recognised: the reference of a stored payment method (`provider_ref`), the
code of a gift card (`code`), the badge of an employee (`barcode`). Hide such a
field yourself: list its technical name under **Hidden Fields** of the model's
entry in *Exposed Models* (see below). Or do not expose the model, or, with
**Read Unlisted Models** on, list it without **Read**.

**Hidden Fields.** An entry in *Exposed Models* can name fields of its model,
one technical name per line. A hidden field is treated exactly like a field
with a sensitive name: it is left out of `describe_model` and refused in field
lists, domains (also at the end or in the middle of a path from another model),
order, group-by, aggregates and written values, including nested commands. A
related field of another model that stands for a hidden field is refused too
(`res.company.vat` when `vat` of `res.partner` is hidden). The audit log records
the refusal as *Denied* with "Hidden field" and the name.

A search by name is refused when it would look into such a field. Odoo searches
several fields when a condition names a record by text (`["partner_id", "ilike",
"..."]`, or a condition on `display_name`): for a contact these are the name,
the e-mail address, the reference, the tax ID and the company registry number.
If one of them is hidden or has a sensitive name, the condition is refused with
a hint to filter on one field instead (`partner_id.name`); otherwise the answer
would tell whether the hidden field contains a text.

Some models search by name in code of their own instead of a list of fields:
a product also matches by its internal reference and its barcode. Which fields
such code reads cannot be told from outside. A model **with hidden fields and a
name search of its own** therefore gets no search by name at all (*Denied*, "Search
by name on a model with hidden fields and a name search of its own"); conditions
on single fields and on IDs work as usual. Without hidden fields nothing changes.
Contacts are the exception that is known to be harmless: their own code searches
the listed fields only (and adds the contacts below a match), so they keep the
search by name. A module that changes the name search of contacts again brings
code of its own, and the rule applies.
A field with a sensitive name is not covered by this rule: it is only kept out of
a search by name where Odoo lists the fields.

What it does not cover:

- Values Odoo derives from the field stay visible: the display name, computed
  fields that are not declared as related, and whatever an allowed method
  returns.
- The order of records can depend on a hidden field: the default order of the
  model itself, and the order of a related model when records are sorted by a
  many2one. The values are not returned, but which record comes first is.
- `id` and `display_name` cannot be hidden.
- The list belongs to the entry. A model that is only readable because **Read
  Unlisted Models** is on has no entry and so no hidden fields: list it.
- A field added to a model later is visible until it is listed.

**Text is searched for what such a field would hold.** In every value a tool
returns, a query parameter with a sensitive name is replaced by `[hidden]`:
`/my/orders/7?access_token=...` in the body of a message, for example. The same
goes for entries with such a name in JSON values. A token that is part of a path
(`/survey/start/<token>`) or stands in a text without its name is not
recognised.

### 1d. Fields that hold code

A field whose name contains `python`, or is `compute_code`, can be read but never
written, on any model: `python_compute` of a tax, `condition_python` and
`amount_python_compute` of a salary rule, `compute_code` of a goal definition.
Odoo runs their text as code, with the rights of whoever triggers it later. This
complements the write-protected models above, whose code lives under other
names. Code in a field whose name gives no hint is not recognised.

### 2. Exposed models

*Settings → MCP Server → Exposed Models*: one entry per model with **Read**,
**Create**, **Update**, **Delete** and **Allowed Methods**.

- A model without an entry is not available. Unknown, blocked and unlisted
  models get the same answer.
- With **Read Unlisted Models** on, unlisted models are readable, never more.
  Transient models (wizards) without an entry stay unavailable. An entry always
  wins, so an entry without **Read** hides a model.
- An entry cannot be saved for a blocked or abstract model, with a write
  permission or method for a write-protected model, or with a method that is
  private or that every model has (anything defined on Odoo's `base` model, such
  as `write`, `unlink`, `sudo`, `web_save`).
- The entries apply to all users with access. Differences between users come
  from Odoo's access rights.

### 3. Odoo's access rights

Every record is read and written as the user of the key, without `sudo()`. Field
groups apply as well: a field the user may not see does not exist for the tools.

A record the user may not see is answered like one that does not exist (`... has
no records with these IDs`), for every tool that takes IDs, so the answer does
not tell which IDs are in use. The audit log tells the two apart: *Denied* with
"Records the user may not read", or *Failed*. A consequence: a record a user may
change but not read cannot be changed through this server.

## Rules that follow

### Domains

A domain can answer questions about data it never returns, so every condition is
checked.

- Only plain conditions are accepted. `any` and `not any` are refused: a nested
  domain would name fields the checks do not see.
- A path such as `partner_id.country_id.code` is checked step by step: every
  field must exist, be searchable and not be sensitive, and every model the path
  crosses must be readable through MCP.
- Comparing a relation by `=`, `!=`, `in` or `not in` with record IDs or `false`
  needs no further permission. Any other operator (`like` and its variants,
  comparisons, `=?`, `child_of`, `parent_of`) and any other value (a string,
  `true`, `null`, `0`, a negative number or one with a fraction) needs read
  permission on the related model, because Odoo may then search that model's names
  (and whatever else it searches by name, such as e-mail or VAT number).
- A binary field can only be compared with `false`.
- Order, group-by and aggregates name single fields, never paths. Sorting by a
  many2one needs read permission on the related model: Odoo sorts by whatever that
  model is sorted by.

### x2many commands

Commands on one2many and many2many fields change other records, so each needs
the permission of the related model:

| Command | many2many | one2many |
|---------|-----------|----------|
| `[0, 0, values]` create | Create | Create |
| `[1, id, values]` update | Update | Update |
| `[2, id]` delete | Delete | Delete |
| `[3, id]` unlink | none | Delete (Odoo may delete the line) |
| `[4, id]` link | none | Update (the link is a field of the other record) |
| `[5]` unlink all | none | Delete |
| `[6, 0, ids]` replace | none | Delete, and Update if `ids` is not empty |

A list of IDs counts as `[6, 0, ids]`, `false` as `[5]`. Values inside commands
are checked like top-level values.

Where a many2many has a reverse side and the related model is write-protected or
blocked, `[3]` to `[6]` are refused: `res.company.user_ids` is the other side of
`res.users.company_ids`, so linking a user to a company would change the user.

### Related fields

A related or inherited field stands for a field of another model.

- **Reading**: it belongs to the model it is defined on, so exposing that model is
  enough. It is not available if the field it stands for is sensitive or belongs
  to a blocked model.
- **Writing** changes the other model, so it also needs **Update** on every model
  the value passes through. `res.company.email`, for example, is stored in
  `res.partner`. If one of these models is write-protected, the field cannot be
  written.

**Computed fields that write elsewhere cannot be detected.** A computed field can
have an inverse method that changes any record of any model; `work_email` of an
employee, for example, may change a contact. Odoo's access rights apply as far as
the method does not switch them off, and the rule for e-mail addresses below
applies in every case.

### E-mail addresses of user accounts

Odoo sends the link that resets a password to the e-mail address of the user's
contact. Whoever can change that address can take over the account, whatever
protects `res.users`. So while a tool call is running, the field `email` of a
contact that belongs to a user account (internal, portal or archived, and the
owner of the key too) cannot be changed. This is enforced where Odoo writes
contacts, not in the arguments of a tool: it covers commands inside x2many fields,
related and computed fields of other models, and methods run by `call_method`.
Outside of MCP nothing changes.

**The other fields of such a contact stay writable** (name, phone, address, ...)
if contacts are exposed with **Update** and the user's access rights allow it. Not
covered either: code that changes the database by SQL, and work a call leaves to a
scheduled job.

### Properties

The values of a properties field can be written, its definition cannot: a
definition may name any model as the target of a property, and reading it back
would return the names of that model's records.

### Binary fields

Binary content is never transferred. Reading returns the size, writing is
refused.

### `call_method`

A listed method runs whatever it runs. This is the widest permission in the
module.

- It may change other models, post entries, send e-mails or start processes that
  cannot be undone, whether or not those models are exposed.
- **Its arguments are passed on unchecked**, except that `context` is refused.
  A method that takes values, recipients or record IDs gets what the client sent.
- **Its return value is not filtered** by the exposed models. Records come back as
  IDs and binary data as its size. What stands under a sensitive name (the list
  above) is replaced by `[hidden]`: entries of an object, and query parameters in
  text, such as `access_token=...` in a link to the portal. Everything else is
  returned as the method produced it.
- **The values it is given are not checked either**: the rules for sensitive
  fields and for fields that hold code apply to the tools that write records, not
  to what a method does with its arguments.
- **A method that ends the database transaction itself** (`cr.commit()`) cannot be
  undone when something fails afterwards. Such a call is always reported as an
  error that says so, and recorded as *Failed* with "Carried out at least in
  part".
- For methods that work on records, the user's read access to the records is
  checked first. The method must be listed, public and not a generic method;
  this is checked again at run time.
- Methods that use `sudo()` inside do so as usual.

## What remains visible on purpose

- **Display names of related records** (`[id, "name"]` for a many2one, also in
  grouped results) are returned whether or not the other model is exposed, as in
  the web client.
- **Related and computed fields** of an exposed model are readable even if the
  data comes from a model that is not exposed.
- IDs of related records in one2many and many2many fields.
- Text fields are text fields. Server action code or free-text notes are returned
  if their model is readable.

## Authentication and transport

- The only credential of this module is `Authorization: Bearer <API key>`, with an
  MCP key (see above). The optional module `odoo_mcp_oidc` adds OAuth access tokens
  made for this server; what it checks is in `docs/oauth.md`. Keys with any other scope are refused, general keys unless **Accept
  General API Keys** is on.
- **API keys bypass two-factor authentication.** That is how Odoo API keys work.
- Keys expire as Odoo dictates. A user who is not an administrator must give an
  expiry date, at most the longest duration any of their groups allows (90 days
  for internal users by default). Administrators can create keys without expiry.
  Delete a key in the user's account security settings to revoke it; the key of
  a deactivated user stops working.
- The endpoint refuses plain http (HTTP 403) unless **Allow Plain HTTP** is on.
  A key that was sent over plain http has crossed the network even though the
  request was refused: delete it. Behind a TLS-terminating proxy this needs
  `proxy_mode = True`.
- **Origin.** A request without an `Origin` header is not from a browser page and
  is let through to authentication. With the header, it must be the request's own
  origin or one listed in **Allowed Origins**, otherwise HTTP 403. The "own
  origin" is derived from the `Host` header of the request, so this is no real
  protection against DNS rebinding: the API key is.
- **No cookies.** The endpoint never accepts the Odoo session as a credential and
  never creates one. CORS answers never allow credentials.
- No context is accepted from the client.

## Audit log

*Settings → MCP Server → Events* holds one entry per tool call:

| Field | Content |
|-------|---------|
| Time, user, tool, model | who did what |
| Outcome | *Success*, *Failed* or *Denied* |
| Summary | record IDs (the first 20), names of the written fields, method name, counts |
| Error message | why it failed; for an error raised by Odoo or the database only its kind, because the text may quote data |
| Duration, IP address, user agent | |

Field values, domains and results are never recorded. Control characters are
removed from what a client sends about itself.

The entry of a successful call is written together with its changes: if it cannot
be written, the changes are undone.

Not recorded: requests refused before a tool runs (bad key, origin, content
type; these go to the server log), calls of unknown or unlisted tools, calls with
invalid arguments, calls refused by the rate limit, and `initialize`,
`server/discover`, `tools/list` and `ping`. A request that fails as a whole, and
is therefore rolled back, leaves no entry.

System administrators can read the entries; no access right lets anybody change
or delete them. The daily cleanup deletes entries older than
`odoo_mcp.event_retention_days` (*Keep Events*, default 180 days; 0 keeps them
for good, 36500 is the most). IP addresses and user agents are personal data.

**The server log is not the audit log.** An unexpected error is logged with its
traceback, and Odoo itself logs failed database statements. Both may contain
values. Protect the log like the database.

## Rate limit

**Rate Limit per Minute** (default 120, 0 switches it off) is the number of tool
calls one user can make in 60 seconds, over all keys and clients of that user.
It has limits of its own:

- It counts recorded events, which count once committed. Parallel requests can
  slightly exceed the limit.
- It applies to tool calls only, and only after authentication. Unauthenticated
  requests, `tools/list` and calls with invalid arguments are not limited. Limit
  `/mcp` in the reverse proxy.
- It limits calls, not data: one call may return up to **Maximum Records per
  Call** records.

## Copies of the database

A copy of the production database contains the API keys and the exposure rules.
A reachable copy accepts the production keys, and returns production data as of
the copy. Delete the keys on the copy, or keep it unreachable.

## Advice for administrators

- **Start read-only.** Add write permissions when a real task needs them.
- **One Odoo user per assistant**, with narrow rights, not a person's account and
  not an administrator. The events then name the assistant.
- **Expose few models.** Every exposed model is data that can leave, and text the
  model will read.
- **Think before exposing models whose records carry text written by
  outsiders**: e-mails and chatter (`mail.message`), leads, tickets, applications,
  web form submissions, attachments. This is where hidden instructions come from.
  Do not combine such reading with write or method permissions in one assistant
  without a reason.
- **`mail.message` can hold more than a conversation.** An e-mail made from a
  template may leave a copy of its body there until the mail is deleted, and with
  it whatever the template contains, such as links to sign in or to a document.
  Think before exposing it.
- Consider what else the AI client can do. A client that can also browse the web
  or send messages can carry out of Odoo what it read there.
- **Read Unlisted Models** with an administrator's key makes nearly the whole
  database readable. Leave it off.
- **Update is more than the form.** Odoo applies `readonly` in its forms, not in
  the ORM: a client with **Update** may write fields such as a state that no form
  lets a user type.
- **The contact of a user is an ordinary contact, except for its e-mail address.**
  `res.users` is write-protected, but the name, phone number and address of an
  account live on its `res.partner`. If an assistant may update contacts, Odoo's
  access rights of its user decide whether that includes the contacts of users.
- Read the code of a method before listing it, and prefer methods without
  parameters.
- Review the events, above all *Denied* entries and *Changes* (both are filters).
- Limit the request rate in the reverse proxy.

## Not covered

- OAuth, scoped or short-lived tokens of this module's own.
- Binding a key to an address or a client.
- Confirmation by a human before a write: that is the client's job.
- Detection of prompt injection.
- Secrets in fields whose names give no hint, including those of third-party
  modules. Do not expose such models; the blocked list is part of the code
  (`mcpcore/policy.py`), not a setting.
