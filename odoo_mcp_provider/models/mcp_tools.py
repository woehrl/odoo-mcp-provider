"""The tools: what the language model is told about them, and what they do.

Every tool passes ``_check_model`` before anything else, and every field name,
domain and value it is given passes the matching check of server.py before the
ORM sees it. The ORM then runs as the user of the API key.
"""

import inspect
import math
import re
from datetime import date, datetime
from decimal import Decimal

from odoo import api, fields, models

from .. import compat
from ..mcpcore import Tool, policy, query
from .model_access import method_problem
from .server import Denied, Refusal, once_per_call

DEFAULT_LIMIT = 20
MAX_WRITE_RECORDS = 100
MAX_SELECTION = 100

NUMERIC = ("integer", "float", "monetary")
ORDERED = NUMERIC + ("date", "datetime")
# What PostgreSQL can compute; the other aggregates take any stored field.
AGGREGATE_TYPES = {
    "sum": NUMERIC, "avg": NUMERIC, "min": ORDERED, "max": ORDERED, "bool_and": ("boolean",), "bool_or": ("boolean",),
}

# ``bin_size`` makes Odoo report a binary value like this instead of sending it.
_SIZE = re.compile(r"[0-9.]+ (bytes|[kKMGT][bB])")

ACTION_NOTE = (
    "Odoo wants to open a dialog or view here. The operation may not be complete: check the records, and tell the user if "
    "something has to be confirmed in Odoo."
)

# ----------------------------------------------------------------------
# Definitions
# ----------------------------------------------------------------------
_MODEL = {"type": "string", "maxLength": 128, "description": "Technical model name from list_models, e.g. res.partner."}
_IDS = {
    "type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1, "maxItems": MAX_WRITE_RECORDS,
    "description": f"Record IDs, at most {MAX_WRITE_RECORDS}.",
}
_FIELDS = {
    "type": "array", "items": {"type": "string"}, "minItems": 1,
    "description": 'Field names to return (no paths), e.g. ["name", "email"]. Default: display_name only.',
}
_DOMAIN = {
    "type": "array", "items": {},
    "description": "Conditions [field, operator, value] in prefix notation; [] matches everything. Consecutive "
    'conditions are combined with AND, "|" and "!" stand before their operands, e.g. '
    '[["active", "=", true], "|", ["name", "ilike", "abc"], ["country_id.code", "=", "DE"]]. Operators: =, !=, >, '
    ">=, <, <=, like, ilike, not like, not ilike, =like, =ilike, in, not in, child_of, parent_of.",
}
_LIMIT = {
    "type": "integer", "minimum": 1,
    "description": f"Default {DEFAULT_LIMIT}. The server lowers it to its configured maximum (usually 200).",
}
_OFFSET = {"type": "integer", "minimum": 0, "description": "Number of results to skip, for the next page."}
_VALUES = {"type": "object", "description": "Field names and values."}

_VALUE_SYNTAX = (
    "Values: a many2one takes the ID of a record (false empties it); dates are YYYY-MM-DD, datetimes "
    "YYYY-MM-DD HH:MM:SS in UTC. One2many and many2many fields take a list of commands: [0, 0, {values}] creates a "
    "related record, [1, id, {values}] updates it, [2, id] deletes it, [3, id] unlinks it, [4, id] links it, [5] "
    "unlinks all, [6, 0, [ids]] replaces all links. Commands that change related records, and fields that are stored in "
    "another model, need the permission for that model. Binary fields cannot be written."
)


def _schema(required=(), **properties):
    return {
        "type": "object", "properties": properties, "required": list(required), "additionalProperties": False,
    }


# (tool, operation an exposed model must permit for the tool to be listed, None = always)
TOOLS = (
    (Tool(
        name="list_models", title="List available models",
        description="List the Odoo models (kinds of records) you can work with, with label, permitted operations "
        "(read, create, update, delete) and the methods call_method may call. Start here.",
        input_schema=_schema(filter={
            "type": "string", "description": 'Only models whose name or label contains this text, e.g. "invoice".',
        }),
        read_only=True, destructive=False, idempotent=True,
    ), None),
    (Tool(
        name="describe_model", title="Describe a model",
        description="Describe the fields of a model: name, label, type, related model, selection values, help. "
        "required and readonly appear when true; stored and searchable appear when false (a field that is not stored "
        "cannot be sorted or grouped by, one that is not searchable cannot be used in a domain). Large models have "
        "hundreds of fields: pass filter or fields to describe only some.",
        input_schema=_schema(["model"], model=_MODEL, fields={
            "type": "array", "items": {"type": "string"}, "minItems": 1,
            "description": "Describe only these fields. Default: all.",
        }, filter={
            "type": "string", "description": 'Only fields whose name or label contains this text, e.g. "date".',
        }),
        read_only=True, destructive=False, idempotent=True,
    ), None),
    (Tool(
        name="search_records", title="Search records",
        description="Find records by a domain and return chosen fields. The result has records and has_more; if it is "
        "true, call again with a higher offset. Archived records are left out unless the domain has a condition on "
        "active. Many2one values are [id, name], one2many and many2many values are lists of IDs, empty values are "
        "false, datetimes are UTC, binary fields only show their size. Passwords, keys and tokens inside text, such "
        "as access_token=... in a link, are replaced by [hidden].",
        input_schema=_schema(
            ["model"], model=_MODEL, domain=_DOMAIN, fields=_FIELDS, limit=_LIMIT, offset=_OFFSET,
            order={
                "type": "string",
                "description": 'Stored fields to sort by, e.g. "date_order desc, id". A many2one sorts by the related '
                "model, which must be readable.",
            },
        ),
        read_only=True, destructive=False, idempotent=True,
    ), None),
    (Tool(
        name="read_records", title="Read records",
        description="Return chosen fields of records whose IDs you know. Values look as in search_records. The number "
        "of IDs per call is limited by the server (usually 200).",
        input_schema=_schema(["model", "ids"], model=_MODEL, fields=_FIELDS, ids={
            "type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1, "description": "Record IDs.",
        }),
        read_only=True, destructive=False, idempotent=True,
    ), None),
    (Tool(
        name="count_records", title="Count records",
        description="Return the number of records that match a domain. Cheaper than searching when only the number "
        "matters. Archived records are left out unless the domain has a condition on active.",
        input_schema=_schema(["model"], model=_MODEL, domain=_DOMAIN),
        read_only=True, destructive=False, idempotent=True,
    ), None),
    (Tool(
        name="aggregate_records", title="Aggregate records",
        description="Compute sums, averages, counts and the like over all records that match a domain, optionally per "
        "group. Use it for totals and rankings instead of reading records. Each group is an object with one entry per "
        'groupby and aggregate, e.g. groupby ["partner_id"], aggregates ["amount_total:sum", "__count"], order '
        '"amount_total:sum desc", limit 10. Date groups are the first day of the period as YYYY-MM-DD. The periods of '
        "a datetime field are formed in UTC.",
        input_schema=_schema(
            ["model"], model=_MODEL, domain=_DOMAIN, limit=_LIMIT, offset=_OFFSET,
            groupby={
                "type": "array", "items": {"type": "string"},
                "description": "Stored fields to group by. Date fields need a period: field:day, field:week, "
                "field:month, field:quarter or field:year. Default: one total.",
            },
            aggregates={
                "type": "array", "items": {"type": "string"}, "minItems": 1,
                "description": '"__count" (default) or "field:function" with a stored field and one of sum, avg, min, '
                "max, count, count_distinct, bool_and, bool_or.",
            },
            order={
                "type": "string",
                "description": "Entries of groupby or aggregates, each with asc or desc, separated by commas.",
            },
        ),
        read_only=True, destructive=False, idempotent=True,
    ), None),
    (Tool(
        name="create_records", title="Create records",
        description=f"Create up to {MAX_WRITE_RECORDS} records of one model and return their IDs. Either all are "
        f"created or none. {_VALUE_SYNTAX}",
        input_schema=_schema(["model", "records"], model=_MODEL, records={
            "type": "array", "items": _VALUES, "minItems": 1, "maxItems": MAX_WRITE_RECORDS,
            "description": 'One object of field names and values per record, e.g. [{"name": "ACME", "is_company": true}].',
        }),
        destructive=False,
    ), "create"),
    (Tool(
        name="update_records", title="Update records",
        description="Write the same values to all given records; fields that are not named keep their value. "
        f"Set active to false to archive a record. {_VALUE_SYNTAX}",
        input_schema=_schema(["model", "ids", "values"], model=_MODEL, ids=_IDS, values=_VALUES),
    ), "write"),
    (Tool(
        name="delete_records", title="Delete records",
        description="Delete records for good; this cannot be undone. Prefer archiving (update_records with active "
        "false) when the model has the field active. Ask the user before you delete anything they did not name.",
        input_schema=_schema(["model", "ids"], model=_MODEL, ids=_IDS),
        idempotent=True,
    ), "unlink"),
    (Tool(
        name="call_method", title="Call a method",
        description="Run a business method, e.g. action_confirm on a sales order. Only the methods list_models shows "
        "for the model can be called. A method may change other records, send e-mails or start processes that cannot be "
        "undone. Returned records appear as IDs. If the result has a note, Odoo wants to open a dialog or view and the "
        "operation may not be complete. Passwords, keys and tokens in the result are replaced by [hidden].",
        input_schema=_schema(
            ["model", "method"], model=_MODEL,
            method={"type": "string", "maxLength": 128, "description": "Name of the method."},
            ids=dict(_IDS, description=f"IDs of the records to call it on, at most {MAX_WRITE_RECORDS}. Leave out only "
                     "for methods that do not work on records."),
            arguments={"type": "object", "description": "Keyword arguments of the method, if it takes any."},
        ),
    ), "call"),
)

# Operations as list_models names them.
OPERATION_NAMES = (("read", "read"), ("create", "create"), ("write", "update"), ("unlink", "delete"))


# ----------------------------------------------------------------------
# Results
# ----------------------------------------------------------------------
def json_safe(value):
    """Turn what Odoo returns into plain JSON types."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        return str.__str__(value)  # a Markup becomes a plain string
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        return json_safe(float(value))
    if isinstance(value, datetime):
        return fields.Datetime.to_string(value.replace(microsecond=0))
    if isinstance(value, date):
        return fields.Date.to_string(value)
    if isinstance(value, models.BaseModel):
        return value.ids
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"{len(value)} bytes"
    if isinstance(value, dict):
        return {key if isinstance(key, str) else str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item) for item in value]
    return str(value)


def binary_size(value):
    """The size Odoo reports for a binary field. Content never passes, whatever a compute method returned."""
    if not value:
        return False
    text = value.decode("ascii", "replace") if isinstance(value, bytes) else str(value)
    return text if _SIZE.fullmatch(text) else "present"


class OdooMcpServer(models.AbstractModel):
    _inherit = "odoo_mcp.server"

    @api.model
    def _tools(self):
        """The tools the configuration allows: a read-only setup shows no tool that writes."""
        granted = set()
        for model, exposure in self.env["odoo_mcp.model"]._exposures().items():
            granted |= self._operations(model, exposure)
        return [tool for tool, needs in TOOLS if needs is None or needs in granted]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @api.model
    def _existing(self, Model, ids):
        """The records, each once, or a refusal that names those the user cannot work with.

        A record the user may not see gets the answer of one that does not
        exist, so that nobody learns from the answer which IDs are in use.
        """
        records = Model.browse(dict.fromkeys(ids))
        existing = records.exists()
        # Archived records can be read by ID. The search applies the record rules of the user.
        visible = Model.with_context(active_test=False).search([("id", "in", existing.ids)]) if existing else existing
        unavailable = records - visible
        if unavailable:
            message = f"{Model._name} has no records with these IDs: {', '.join(map(str, unavailable.ids[:20]))}"
            if unavailable & existing:
                raise Denied(message, audit="Records the user may not read")
            raise Refusal(message)
        return records

    @api.model
    def _read_values(self, records, names):
        """Values of checked fields, ready for JSON."""
        binary = {name for name in names if records._fields[name].type == "binary"}
        return [
            {
                # A link in a text may carry the token that the field of that name would not give away.
                name: binary_size(value) if name in binary else policy.hide_sensitive(json_safe(value))
                for name, value in row.items()
            }
            for row in records.with_context(bin_size=True).read(names)
        ]

    @api.model
    def _field_names(self, Model, names):
        names = query.check_field_names(names or ["display_name"])
        for name in names:
            self._check_field(Model, name)
        return names

    @api.model
    def _in_utc(self, Model):
        """The model with UTC as time zone, for searching and grouping.

        Everything a client gets and gives is UTC. Odoo forms date groups in
        the time zone of the user, and Odoo 19 also reads a date that is
        compared with a datetime field as midnight there.
        """
        return Model.with_context(tz="UTC")

    @api.model
    def _page(self, limit):
        return min(limit or DEFAULT_LIMIT, self._config().max_records)

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------
    @api.model
    def _tool_list_models(self, filter=None):
        unlisted = self._config().allow_unlisted_read
        exposures = once_per_call("exposures", self.env["odoo_mcp.model"]._exposures)
        operations = {
            model: self._operations(model, exposures.get(model), unlisted)
            for model in (list(self.env) if unlisted else exposures)
        }
        names = [model for model, allowed in operations.items() if allowed]
        labels = {
            record.model: record.name for record in self.env["ir.model"].sudo().search([("model", "in", names)])
        }
        wanted = (filter or "").strip().lower()
        result = []
        for model in sorted(names):
            label = labels.get(model) or model
            if wanted and wanted not in model.lower() and wanted not in label.lower():
                continue
            entry = {"model": model, "label": label, "operations": [
                name for operation, name in OPERATION_NAMES
                if operation in operations[model] and self.env[model].has_access(operation)
            ]}
            if "call" in operations[model]:
                entry["methods"] = exposures[model]._method_names()
            if entry["operations"] or "methods" in entry:
                result.append(entry)
        return {"models": result}

    @api.model
    def _tool_describe_model(self, model, fields=None, filter=None):
        Model = self._check_model(model, "read")
        Model.browse().check_access("read")
        names = self._field_names(Model, fields) if fields else None
        descriptions = Model.fields_get(names, [
            "string", "type", "help", "required", "readonly", "store", "relation", "selection", "searchable",
        ])
        wanted = (filter or "").strip().lower()
        result = []
        for name, description in sorted(descriptions.items()):
            field = Model._fields.get(name)
            # res.users adds virtual fields to fields_get on Odoo 18.
            if field is None or policy.field_sensitive(name) or self._origin_refused(field):
                continue
            if self._field_hidden(model, name):
                continue
            if wanted and wanted not in name.lower() and wanted not in str(description["string"]).lower():
                continue
            entry = {"name": name, "label": description["string"], "type": description["type"]}
            if description.get("relation"):
                entry["relation"] = description["relation"]
            if "selection" in description:
                options = description["selection"] or []
                entry["selection"] = json_safe(options[:MAX_SELECTION])
                if len(options) > MAX_SELECTION:
                    entry["selection_truncated"] = True
            entry.update({key: True for key in ("required", "readonly") if description.get(key)})
            if not description.get("store"):
                entry["stored"] = False
            if not description.get("searchable"):
                entry["searchable"] = False
            if description.get("help"):
                entry["help"] = str(description["help"])
            result.append(entry)
        label = self.env["ir.model"].sudo().search([("model", "=", model)], limit=1).name
        return {"model": model, "label": label or model, "fields": result}

    @api.model
    def _tool_search_records(self, model, domain=None, fields=None, limit=None, offset=0, order=None):
        Model = self._check_model(model, "read")
        names = self._field_names(Model, fields)
        domain = self._check_domain_leaves(Model, domain)
        terms = query.check_order(order or "")
        for name, _direction in terms:
            field = self._check_field(Model, name)
            if field.type == "binary" or not field._description_sortable(self.env):
                raise Refusal(f"{name} of {model} is not stored and cannot be sorted by.")
            self._check_order_field(field)
        if terms and "id" not in dict(terms):
            terms.append(("id", "asc"))  # pages need an order without ties
        limit = self._page(limit)
        records = self._in_utc(Model).search(
            domain, offset=offset, limit=limit + 1, order=", ".join(" ".join(term) for term in terms) or None
        ).with_env(self.env)
        return {"records": self._read_values(records[:limit], names), "has_more": len(records) > limit}

    @api.model
    def _check_order_field(self, field):
        if field.type == "many2one":
            # Odoo sorts by the order of the related model, which tells something about its records.
            self._check_model(field.comodel_name, "read")

    @api.model
    def _tool_read_records(self, model, ids, fields=None):
        Model = self._check_model(model, "read")
        names = self._field_names(Model, fields)
        maximum = self._config().max_records
        if len(ids) > maximum:
            raise Refusal(f"At most {maximum} records can be read per call.")
        return {"records": self._read_values(self._existing(Model, ids), names)}

    @api.model
    def _tool_count_records(self, model, domain=None):
        Model = self._check_model(model, "read")
        return {"count": self._in_utc(Model).search_count(self._check_domain_leaves(Model, domain))}

    @api.model
    def _tool_aggregate_records(
        self, model, domain=None, groupby=None, aggregates=None, order=None, limit=None, offset=0
    ):
        Model = self._check_model(model, "read")
        domain = self._check_domain_leaves(Model, domain)
        groups = self._groupby_specs(Model, groupby or [])
        values = self._aggregate_specs(Model, aggregates or ["__count"])
        specs = groups + values
        limit = self._page(limit)
        rows = self._in_utc(Model)._read_group(
            domain, groupby=groups, aggregates=values, order=self._aggregate_order(Model, order, groups, values),
            offset=offset if groups else 0, limit=limit + 1 if groups else None,
        )
        periods = {spec for spec in groups if ":" in spec}
        return {
            "groups": [
                {spec: self._group_value(value, spec in periods) for spec, value in zip(specs, row, strict=True)}
                for row in rows[:limit]
            ],
            "has_more": len(rows) > limit,
        }

    @api.model
    def _groupby_specs(self, Model, groupby):
        specs = []
        for name, granularity in query.check_groupby(groupby):
            field = self._check_field(Model, name)
            is_date = field.type in ("date", "datetime")
            if field.type in ("binary", "properties") or not field._description_groupable(self.env):
                raise Refusal(f"{name} of {Model._name} is not stored or cannot be grouped by.")
            if is_date and not granularity:
                raise Refusal(f"{name} is a date: group by {name}:day, :week, :month, :quarter or :year.")
            if granularity and not is_date:
                raise Refusal(f"{name} is not a date and takes no period.")
            specs.append(f"{name}:{granularity}" if granularity else name)
        return list(dict.fromkeys(specs))

    @api.model
    def _aggregate_specs(self, Model, aggregates):
        specs = []
        for name, function in query.check_aggregates(aggregates):
            if name == "__count":
                specs.append(name)
                continue
            field = self._check_field(Model, name)
            if not (field.store and field.column_type) or field.type in ("binary", "properties", "json"):
                raise Refusal(f"{name} of {Model._name} is not stored in a column and cannot be aggregated.")
            if field.type not in AGGREGATE_TYPES.get(function, (field.type,)):
                raise Refusal(f"{function} cannot be computed for {name}, which is of the type {field.type}.")
            specs.append(f"{name}:{function}")
        return list(dict.fromkeys(specs))

    @api.model
    def _aggregate_order(self, Model, order, groups, aggregates):
        """Order by what the call computes anyway, so no unchecked name gets through."""
        terms = []
        for term in (order or "").split(",") if (order or "").strip() else ():
            spec, _space, direction = term.strip().partition(" ")
            direction = direction.strip().lower() or "asc"
            if spec not in groups + aggregates or direction not in ("asc", "desc"):
                raise Refusal("order takes entries of groupby or aggregates, each with asc or desc.")
            if spec in groups and ":" not in spec:
                self._check_order_field(Model._fields[spec])
            terms.append(f"{spec} {direction}")
        if not terms:
            return None  # Odoo orders by all groups
        # Pages need an order without ties. A many2one sorts by the names of the
        # related records, which may be equal: its ID decides then.
        many2ones = {spec for spec in groups if ":" not in spec and Model._fields[spec].type == "many2one"}
        ordered = {term.split(" ")[0] for term in terms}
        terms += [f"{spec}:min" if spec in many2ones else spec for spec in groups if spec in many2ones or spec not in ordered]
        return ", ".join(terms)

    @api.model
    def _group_value(self, value, is_period=False):
        if is_period:
            return fields.Date.to_string(value) if value else False  # a datetime at midnight for a datetime field
        if isinstance(value, models.BaseModel):
            # As in the web client, the name is shown even if the record itself is out of reach.
            return [value.id, value.with_env(self.env).sudo().display_name] if value else False
        return policy.hide_sensitive(json_safe(value))

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    @api.model
    def _tool_create_records(self, model, records):
        Model = self._check_model(model, "create")
        values = [self._check_values(Model, record) for record in records]
        return {"created_ids": Model.create(values).ids}

    @api.model
    def _tool_update_records(self, model, ids, values):
        Model = self._check_model(model, "write")
        values = self._check_values(Model, values)
        if not values:
            raise Refusal("There are no values to write.")
        records = self._existing(Model, ids)
        records.write(values)
        return {"updated": len(records)}

    @api.model
    def _tool_delete_records(self, model, ids):
        Model = self._check_model(model, "unlink")
        records = self._existing(Model, ids)
        count = len(records)
        records.unlink()
        return {"deleted": count}

    @api.model
    def _tool_call_method(self, model, method, ids=None, arguments=None):
        Model = self._check_model(model, "call")
        allowed = once_per_call("exposures", self.env["odoo_mcp.model"]._exposures)[model]._method_names()
        if method not in allowed:
            raise Denied(
                f"The method {method!r} of {model} is not permitted. Permitted: {', '.join(allowed)}.",
                audit="Method not permitted",
            )
        # The code may have changed since the administrator listed the method.
        problem = method_problem(Model, method)
        if problem:
            raise Denied(f"The method {method} of {model} {problem}.")
        arguments = arguments or {}
        if "context" in arguments:
            raise Denied("A context cannot be passed.")
        function = compat.public_method(Model, method)
        if compat.is_model_method(function):
            if ids:
                raise Refusal(f"The method {method} does not work on records: call it without ids.")
            records = Model
        else:
            if not ids:
                raise Refusal(f"The method {method} works on records: pass their ids.")
            records = self._existing(Model, ids)
            # Some methods switch to sudo() inside; they start from records the user can see.
            records.check_access("read")
        try:
            inspect.signature(function).bind(records, **arguments)
        except TypeError as exc:
            raise Refusal(f"Wrong arguments for {method}: {exc}.", audit="Wrong arguments") from exc
        result = function(records, **arguments)
        answer = {"result": policy.hide_sensitive(json_safe(result))}
        if isinstance(result, dict) and str(result.get("type")).startswith("ir.actions."):
            answer["note"] = ACTION_NOTE
        return answer
