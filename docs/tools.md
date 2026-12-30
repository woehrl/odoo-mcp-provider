# Tools

Reference of the ten tools. The definitions are in
`odoo_mcp_provider/models/mcp_tools.py`.

## Common to all tools

- A result is one text block holding JSON. There is no `structuredContent`.
- A failure the model can do something about is a result with `isError: true` and
  a message. Some failures are JSON-RPC errors instead (see the table below).
- Arguments are validated against the tool's JSON Schema before the tool runs.
  Unknown arguments are refused. `null` for an optional argument counts as leaving
  it out. A number without a fraction, such as `5.0`, counts as an integer.
- `model` is the technical name (`res.partner`), at most 128 characters.
- Values in results: a many2one is `[id, "display name"]` or `false`; one2many and
  many2many are lists of IDs; empty values are `false`; dates are `YYYY-MM-DD`;
  datetimes are `YYYY-MM-DD HH:MM:SS` in UTC; binary fields show their size only,
  for example `"12.50 Kb"`; HTML fields are HTML strings. Inside text, a query
  parameter whose name suggests a password, key or token is replaced by
  `[hidden]`: `/my/orders/7?access_token=[hidden]`.
- Labels, selection labels and Odoo's messages are in the user's language. The
  module's own messages are English.

### Which tools are listed

`list_models`, `describe_model`, `search_records`, `read_records`,
`count_records` and `aggregate_records` are always listed. `create_records`,
`update_records`, `delete_records` and `call_method` are listed only if at least
one exposed model permits the operation, whatever the user's own rights. A tool
that is not listed cannot be called. Clients may cache the list for up to five
minutes.

Tools that change data (the last four) cannot be called inside a JSON-RPC batch.

### Errors every tool can return

| Message | Cause |
|---------|-------|
| `The arguments are not valid:` followed by a list | arguments do not match the schema |
| `The model 'x' is not available. Use list_models to see the available models.` | unknown, blocked or not exposed |
| `Reading res.partner records is not permitted by the administrator.` (also *Creating*, *Updating*, *Deleting*, *Calling methods of*) | the exposed model does not grant the operation |
| `res.users is write-protected: it can only be read through this server.` | a write or method call on a write-protected model |
| `The field 'password' of res.users is not available: it may hold a password, key or token.` | sensitive field name |
| `The field 'vat' of res.partner is not available: the administrator has hidden it.` | the field is listed under *Hidden Fields* of the model's entry in *Exposed Models* |
| `A search by the name of res.partner also looks into its field 'vat', which is not available. Filter on one field instead, for example partner_id.name.` | a condition that names a record by text (`["partner_id", "ilike", "x"]` or one on `display_name`) while one of the fields Odoo searches for a name is hidden or sensitive |
| `A search by the name of product.product is not available: this model looks into fields of its own choice for it, and the administrator has hidden some of its fields. Filter on one field instead, for example product_id.name.` | a condition that names a record by text on a model that has *Hidden Fields* and searches by name in code of its own (products also match by reference and barcode) |
| `res.partner has no field 'x'. Use describe_model to see its fields.` | unknown field, or one the user may not see |
| `The limit of 120 calls per minute is reached. Wait a minute before the next call.` | rate limit |
| an Odoo error message | access rights, record rules, validation, business rules, database constraints |
| `The database refused a value: …` / `Odoo could not use the arguments: …` | a value of the wrong type or format |
| `The database gave up: …` | the database stopped the work, for example because of a time limit |
| `The code this call ran ended the database transaction itself, …` | see `call_method`; the call was carried out at least in part |
| `The result is too long (N characters, at most 150000 are possible). Ask for fewer fields or fewer records.` | the JSON result is too large. For a tool that changes data the message starts with `The call was carried out, do not repeat it.` |

| JSON-RPC error | Cause |
|----------------|-------|
| `-32602` `Unknown tool: x` | no such tool, or not listed for this configuration |
| `-32602` | `name` or `arguments` of `tools/call` have the wrong type |
| `-32600` `Tools that change data must be called one request at a time` | such a call inside a batch |
| `-32603` `Internal error` | anything else; details are in the server log |

A call that fails inside the tool is rolled back (for the one exception see
`call_method`). A result that is too long is not such a failure: the call was
carried out.

### Limits

| Limit | Value |
|-------|-------|
| `limit` | default 20, capped at *Maximum Records per Call* (default 200, at most 1000) |
| IDs per `read_records` | *Maximum Records per Call* |
| records or IDs per write or method call | 100 |
| characters of a result | 150,000 |
| request body | 1 MiB |
| field names per list | 1000 |
| items in a domain | 200 |
| values in one list of a domain | 1000 |
| nesting of logical operators | 16 |
| entries in `order`, `groupby`, `aggregates` | 20 each |
| commands per x2many field | 100 |
| nesting of x2many commands | 5 levels |
| tool calls per user per minute | 120 (configurable, 0 is off) |

## `list_models`

The models available to the caller. **Needs** nothing.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `filter` | string | none | only models whose name or label contains this text, ignoring case |

`operations` lists what the configuration and the user's access rights both
allow, out of `read`, `create`, `update`, `delete`. `methods` appears if methods
are listed for the model. A model with neither is left out.

```json
{"models": [
  {"model": "res.country", "label": "Country", "operations": ["read"]},
  {"model": "res.partner", "label": "Contact", "operations": ["read", "create"],
   "methods": ["create_company"]}
]}
```

**Typical errors:** none beyond the common ones. An empty list means that nothing
is exposed, or that the user has no rights on what is.

## `describe_model`

The fields of a model. **Needs** Read, and the user's read access to the model.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `fields` | array of strings, at least 1 | all fields | describe only these |
| `filter` | string | none | only fields whose name or label contains this text, ignoring case |

Each field has `name`, `label` and `type`. The rest appears only when it applies:
`relation` (related model), `selection` (pairs of value and label, at most 100,
then `selection_truncated: true`), `required: true`, `readonly: true`,
`stored: false` (cannot be sorted or grouped by), `searchable: false` (cannot be
used in a domain) and `help`. Sensitive fields and fields the user may not see
are absent. Fields are sorted by name.

```json
{"model": "res.partner", "label": "Contact", "fields": [
  {"name": "country_id", "label": "Country", "type": "many2one", "relation": "res.country"},
  {"name": "display_name", "label": "Display Name", "type": "char", "readonly": true,
   "stored": false},
  {"name": "type", "label": "Address Type", "type": "selection",
   "selection": [["contact", "Contact"], ["invoice", "Invoice Address"]]}
]}
```

`readonly` describes the forms. Odoo's ORM may still accept a value.

**Typical errors:** model not available; a named field that is unknown or
sensitive; access refused by Odoo.

## `search_records`

Records that match a domain, with the chosen fields. **Needs** Read.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `domain` | array | `[]` (everything) | see *Domains* |
| `fields` | array of strings, at least 1 | `["display_name"]` | field names, no paths |
| `limit` | integer, at least 1 | 20 | capped at *Maximum Records per Call* |
| `offset` | integer, at least 0 | 0 | records to skip |
| `order` | string | the model's own order | stored fields, `"date_order desc, id"`; a many2one needs read permission on the related model |

`id` is always returned. `has_more` says whether more records match; fetch them
with a higher `offset`. With an `order` that does not name `id`, `id asc` is
appended so that pages do not overlap. Archived records are left out unless the
domain has a condition on `active`.

```json
{"records": [
  {"id": 42, "name": "Ada Example", "color": 3, "parent_id": [17, "ACME"]},
  {"id": 41, "name": "Bob Example", "color": 2, "parent_id": [17, "ACME"]}
], "has_more": true}
```

**Typical errors:** a refused domain or field; `contact_address of res.partner is
not stored and cannot be sorted by.`

## `read_records`

Chosen fields of records whose IDs are known. **Needs** Read.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `ids` | array of positive integers, at least 1 | required | at most *Maximum Records per Call* |
| `fields` | array of strings, at least 1 | `["display_name"]` | field names, no paths |

Records come in the order of `ids`, each once. Archived records are returned too.

```json
{"records": [{"id": 17, "name": "ACME", "is_company": true}]}
```

**Typical errors:** `res.partner has no records with these IDs: 99999999` (the
whole call fails; a record the user may not see gets the same answer);
`At most 200 records can be read per call.`

## `count_records`

The number of records that match a domain. **Needs** Read.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `domain` | array | `[]` | see *Domains* |

Archived records are left out unless the domain has a condition on `active`.

```json
{"count": 128}
```

**Typical errors:** a refused domain.

## `aggregate_records`

Sums, averages, counts and the like over all records that match a domain,
optionally per group. **Needs** Read.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `domain` | array | `[]` | see *Domains* |
| `groupby` | array of strings, at most 20 | one total | stored fields; a date or datetime needs `:day`, `:week`, `:month`, `:quarter` or `:year` |
| `aggregates` | array of strings, 1 to 20 | `["__count"]` | `"__count"` or `"field:function"` |
| `order` | string | Odoo's order of the groups | entries of `groupby` or `aggregates`, spelled the same, each with optional `asc` / `desc`; a many2one needs read permission on the related model |
| `limit` | integer, at least 1 | 20 | number of groups, capped at *Maximum Records per Call* |
| `offset` | integer, at least 0 | 0 | groups to skip; ignored without `groupby` |

| Function | Field types |
|----------|-------------|
| `sum`, `avg` | integer, float, monetary |
| `min`, `max` | integer, float, monetary, date, datetime |
| `bool_and`, `bool_or` | boolean |
| `count`, `count_distinct` | any field stored in a column, except binary, properties and JSON |

Each group is an object with one entry per `groupby` and `aggregates` string. A
relational group is `[id, "display name"]` or `false`; a date group is the first
day of the period as a date, `"2026-01-01"`, also for a datetime field. Periods of
a datetime field are formed in UTC, not in the user's time zone, so the value can
be used as a bound in a domain. Groups that are equal by `order` are sorted by the
other groups, so that pages do not overlap. Monetary sums are not converted
between currencies: group by the currency as well where records differ.

```json
{"groups": [
  {"partner_id": [17, "ACME"], "amount_total:sum": 1250.0, "__count": 3},
  {"partner_id": [23, "Globex"], "amount_total:sum": 900.0, "__count": 1}
], "has_more": true}
```

**Typical errors:** `create_date is a date: group by create_date:day, :week,
:month, :quarter or :year.`; `name is not a date and takes no period.`;
`child_ids of res.partner is not stored or cannot be grouped by.`;
`sum cannot be computed for name, which is of the type char.`;
`display_name of res.partner is not stored in a column and cannot be
aggregated.`; `order takes entries of groupby or aggregates, each with asc or
desc.`

## `create_records`

Creates records of one model. **Needs** Create.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `records` | array of objects, 1 to 100 | required | field names and values per record, see *Values* |

All records are created or none.

```json
{"created_ids": [101, 102]}
```

**Typical errors:** a refused field or value; Odoo's validation and access
errors; a database constraint, such as a duplicate code.

## `update_records`

Writes the same values to all given records. **Needs** Update.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `ids` | array of positive integers, 1 to 100 | required | records to change |
| `values` | object | required, not empty | field names and values, see *Values* |

Fields that are not named keep their value. Archive with `{"active": false}`.

```json
{"updated": 2}
```

**Typical errors:** `There are no values to write.`; missing IDs; a refused field
or value; Odoo's validation and access errors.

## `delete_records`

Deletes records for good. **Needs** Delete.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `ids` | array of positive integers, 1 to 100 | required | records to delete |

```json
{"deleted": 2}
```

**Typical errors:** missing IDs; Odoo's refusal, for example because other
records depend on them.

## `call_method`

Calls a business method. **Needs** the method in *Allowed Methods* of the exposed
model; `list_models` shows the names.

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `model` | string | required | technical model name |
| `method` | string, at most 128 | required | a listed method |
| `ids` | array of positive integers, 1 to 100 | none | required for methods that work on records, forbidden for the others (`@api.model`) |
| `arguments` | object | `{}` | keyword arguments of the method; `context` is refused |

The user needs read access to the records. The result of the method is turned
into JSON: records become lists of IDs, dates and datetimes strings, binary data
its size, other objects their text form. Values under a sensitive name, and query
parameters with one inside text, are replaced by `[hidden]`. The method runs with
whatever it does, including e-mails; see `docs/security.md`.

```json
{"result": {"contact": 17}}
```

Some methods return an action (an object whose `type` starts with
`ir.actions.`) instead of finishing the work: Odoo would open a dialog or a view
now. The answer then has a `note` next to `result` saying that the operation may
not be complete.

A failed call is rolled back. The exception is a method that commits the database
transaction itself: what it did until then is permanent. Such a call always ends
with the error `The code this call ran ended the database transaction itself, …`,
even if the method reported no problem, and must not be repeated without checking
the records.

**Typical errors:** `The method 'x' of sale.order is not permitted. Permitted:
action_confirm.`; `The method x works on records: pass their ids.`; `The method x
does not work on records: call it without ids.`; `Wrong arguments for x: …`;
`A context cannot be passed.`; Odoo's business and access errors.

## Domains

A domain is a list of conditions `[field, operator, value]` in prefix notation,
as in Odoo. `[]` matches everything.

```json
[["is_company", "=", true],
 "|", ["name", "ilike", "abc"], ["country_id.code", "=", "DE"]]
```

- `&` and `|` take two operands, `!` takes one; they stand before them.
  Conditions standing next to each other are combined with AND.
- A field may be a path over relations (`partner_id.country_id.code`), at most
  255 characters.
- Values are strings, numbers, `true`, `false`, `null`, or a flat list of these.
- Everything is UTC: a date compared with a datetime field, such as
  `"2026-01-01"`, means midnight UTC.

| Operators | Value |
|-----------|-------|
| `=`, `!=`, `child_of`, `parent_of` | single value or list |
| `>`, `>=`, `<`, `<=`, `=?` | single value |
| `like`, `not like`, `ilike`, `not ilike`, `=like`, `=ilike` | string |
| `in`, `not in` | list |

| Refused | Why |
|---------|-----|
| `any`, `not any` | the nested domain would name fields the permission checks do not see; use a path |
| a path through a model that is not readable through MCP | the search would answer questions about it |
| a path through a field that is not a relation (also into properties) | no such thing |
| sensitive or unknown fields | see `docs/security.md` |
| computed fields without a search method | Odoo would ignore the condition |
| a binary field compared with anything but `false` (`=` or `!=`) | content must not leak |
| a relation compared in any other way than described below, without read permission on the related model | Odoo may search that model |
| `child_of`, `parent_of` on a model without a hierarchy | no parent field |

`=`, `!=`, `in` and `not in` on a relation with record IDs or `false` need no
permission on the related model. Every other operator does, and so does every
other value: strings, `true`, `null`, zero, negative numbers and fractions.

## Values

| Field type | Value |
|------------|-------|
| many2one | the ID of a record as an integer, or `false` |
| date, datetime | `YYYY-MM-DD`, `YYYY-MM-DD HH:MM:SS` in UTC |
| one2many, many2many | commands, a list of IDs, or `false` |
| properties | an object of property names and values, or `false` |
| JSON | any JSON value |
| binary, properties definition | cannot be written |
| a field that holds code (its name contains `python`, or is `compute_code`) | cannot be written |
| others | a single value |

A related or inherited field is stored in another model: writing it needs Update
on that model too, and is refused if that model is write-protected. The e-mail
address of a contact that belongs to a user account cannot be changed, see
`docs/security.md`.

### x2many commands

| Command | Meaning | Permission on the related model: many2many | one2many |
|---------|---------|--------------------------------------------|----------|
| `[0, 0, {values}]` | create a related record | Create | Create |
| `[1, id, {values}]` | update a related record | Update | Update |
| `[2, id]` | delete it | Delete | Delete |
| `[3, id]` | unlink it | none | Delete |
| `[4, id]` | link it | none | Update |
| `[5]` | unlink all | none | Delete |
| `[6, 0, [ids]]` | replace all links | none | Delete; also Update if `ids` is not empty |

- A plain list of IDs, `[1, 2]`, means `[6, 0, [1, 2]]`. `false` means `[5]`. An
  empty list would change nothing and is refused.
- Link commands on a many2many are refused if the relation has a reverse side and
  the related model is write-protected or blocked.
- "Permission" means the permission of the related model under *Exposed Models*,
  in addition to the user's access rights.
- Values inside `[0, …]` and `[1, …]` are checked like top-level values.

Example:

```json
{"name": "ACME", "category_id": [[4, 7]],
 "child_ids": [[0, 0, {"name": "Ada Example"}]]}
```
