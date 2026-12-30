"""Strict parsing of domains, order, group-by and aggregates.

Only forms whose fields the policy checks can see are accepted. The messages
of the ``ToolError`` are written for a language model that has to correct its
call.
"""

import math
import re

from .errors import ToolError

# A hostile request must not make the checks, or the SQL Odoo builds, expensive.
MAX_DOMAIN_ITEMS = 200
MAX_DOMAIN_DEPTH = 16
MAX_VALUES = 1000
MAX_PATH_LENGTH = 255
MAX_SPECS = 20
MAX_FIELDS = 1000

ARITY = {"&": 2, "|": 2, "!": 1}
LIST_OPERATORS = ("in", "not in")
LIST_OR_SCALAR_OPERATORS = ("=", "!=", "child_of", "parent_of")
TEXT_OPERATORS = ("like", "not like", "ilike", "not ilike", "=like", "=ilike")
SCALAR_OPERATORS = (">", ">=", "<", "<=", "=?") + TEXT_OPERATORS
OPERATORS = LIST_OR_SCALAR_OPERATORS + SCALAR_OPERATORS + LIST_OPERATORS

GRANULARITIES = ("day", "week", "month", "quarter", "year")
AGGREGATES = ("sum", "avg", "min", "max", "count", "count_distinct", "bool_and", "bool_or")

_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_PATH = re.compile(r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*")


def check_domain(domain):
    """Return the domain with explicit operators and leaves as 3-item lists.

    Odoo joins complete expressions that stand next to each other with an
    implicit ``&``: ``[leaf, leaf]`` or ``["|", leaf, leaf, leaf]``. That is
    accepted, and the ``&`` is written out in the result, so
    ``[a, b, c]`` becomes ``["&", "&", a, b, c]``.
    """
    if not isinstance(domain, (list, tuple)):
        raise ToolError('domain: must be a list such as [["name", "ilike", "abc"]]')
    if len(domain) > MAX_DOMAIN_ITEMS:
        raise ToolError(f"domain: has {len(domain)} items, at most {MAX_DOMAIN_ITEMS} are allowed")
    result = []
    expressions = 0
    # Operators that still miss operands: [operator, missing operands, depth]
    pending = []
    for index, item in enumerate(domain):
        if not pending:
            expressions += 1
        if isinstance(item, str):
            if item not in ARITY:
                raise ToolError(
                    f'domain[{index}]: {_short(item)} is not a logical operator; use "&", "|" or "!", '
                    f"or a condition [field, operator, value]"
                )
            depth = 1
            if pending:
                parent, _missing, depth = pending[-1]
                # A chain of the same operator is one flat condition.
                depth += item != parent or item == "!"
            if depth > MAX_DOMAIN_DEPTH:
                raise ToolError(f"domain: is nested more than {MAX_DOMAIN_DEPTH} levels deep")
            pending.append([item, ARITY[item], depth])
            result.append(item)
            continue
        result.append(_check_leaf(item, f"domain[{index}]"))
        while pending:
            pending[-1][1] -= 1
            if pending[-1][1]:
                break
            pending.pop()
    if pending:
        operator, missing, _depth = pending[-1]
        raise ToolError(
            f'domain: the operator "{operator}" misses {missing} operand(s). Operators stand before their '
            f'operands: "&" and "|" take two, "!" takes one'
        )
    return ["&"] * (expressions - 1) + result


def _check_leaf(leaf, label):
    if not isinstance(leaf, (list, tuple)) or len(leaf) != 3:
        raise ToolError(f"{label}: must be a condition [field, operator, value]")
    path, operator, value = leaf
    if not isinstance(path, str) or len(path) > MAX_PATH_LENGTH or not _PATH.fullmatch(path):
        raise ToolError(f'{label}: {_short(path)} is not a field name or a path such as "partner_id.country_id"')
    if not isinstance(operator, str) or operator not in OPERATORS:
        hint = ""
        if operator in ("any", "not any"):
            hint = '. Use a field path such as "partner_id.name" instead of a nested domain'
        raise ToolError(
            f"{label}: {_short(operator)} is not a supported operator; use one of {', '.join(OPERATORS)}{hint}"
        )
    if isinstance(value, (list, tuple)):
        if operator in SCALAR_OPERATORS:
            raise ToolError(f'{label}: "{operator}" takes a single value, not a list')
        if len(value) > MAX_VALUES:
            raise ToolError(f"{label}: the list has {len(value)} values, at most {MAX_VALUES} are allowed")
        if not all(_is_scalar(item) for item in value):
            raise ToolError(f"{label}: the list may contain strings, numbers, true, false and null only")
        value = list(value)
    elif operator in LIST_OPERATORS:
        raise ToolError(f'{label}: "{operator}" needs a list of values')
    elif operator in TEXT_OPERATORS and not isinstance(value, str):
        raise ToolError(f'{label}: "{operator}" needs a string')
    elif not _is_scalar(value):
        raise ToolError(f"{label}: the value must be a string, a number, true, false, null or a list of these")
    return [path, operator, value]


def domain_fields(domain):
    """Return the field paths of a checked domain, each once, in order of appearance."""
    return list(dict.fromkeys(item[0] for item in domain if not isinstance(item, str)))


def check_order(order):
    """Parse ``"name asc, id desc"`` into (field, direction) pairs."""
    if not isinstance(order, str):
        raise ToolError('order: must be a string such as "name asc, id desc"')
    if not order.strip():
        return []
    result = []
    for part in _limited(order.split(","), "order", MAX_SPECS):
        words = part.split()
        direction = words[1].lower() if len(words) == 2 else "asc"
        if len(words) not in (1, 2) or direction not in ("asc", "desc"):
            raise ToolError(f'order: {_short(part.strip())} must be a field name, optionally with "asc" or "desc"')
        result.append((_check_name(words[0], "order"), direction))
    return result


def check_groupby(specs):
    """Parse ``["partner_id", "date_order:month"]`` into (field, granularity or None) pairs."""
    result = []
    for spec in _check_strings(specs, "groupby", MAX_SPECS):
        name, colon, granularity = spec.partition(":")
        if colon and granularity not in GRANULARITIES:
            raise ToolError(
                f"groupby: {_short(spec)} has an unknown date granularity; use one of {', '.join(GRANULARITIES)}"
            )
        result.append((_check_name(name, "groupby"), granularity or None))
    return result


def check_aggregates(specs):
    """Parse ``["amount_total:sum", "__count"]`` into (field, function) pairs; ``__count`` has none."""
    result = []
    for spec in _check_strings(specs, "aggregates", MAX_SPECS):
        if spec == "__count":
            result.append((spec, None))
            continue
        name, _colon, function = spec.partition(":")
        if name == "__count" or function not in AGGREGATES:
            raise ToolError(
                f'aggregates: {_short(spec)} must be "__count" or "field:function" with one of {", ".join(AGGREGATES)}'
            )
        result.append((_check_name(name, "aggregates"), function))
    return result


def check_field_names(names):
    """Return the names, each once. Paths are refused: related records are read on their own."""
    checked = [_check_name(name, "fields") for name in _check_strings(names, "fields", MAX_FIELDS)]
    return list(dict.fromkeys(checked))


def _check_strings(items, label, maximum):
    if not isinstance(items, (list, tuple)) or not all(isinstance(item, str) for item in items):
        raise ToolError(f"{label}: must be a list of strings")
    return _limited(items, label, maximum)


def _limited(items, label, maximum):
    if len(items) > maximum:
        raise ToolError(f"{label}: has {len(items)} entries, at most {maximum} are allowed")
    return items


def _check_name(name, label):
    if len(name) > MAX_PATH_LENGTH or not _NAME.fullmatch(name):
        hint = ". Paths over relations are allowed in the domain only" if "." in name else ""
        raise ToolError(f"{label}: {_short(name)} is not a field name{hint}")
    return name


def _is_scalar(value):
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, (str, int))


def _short(value):
    """Quote a refused value; it may be of any type and any length."""
    if not isinstance(value, str):
        return f"a value of type {type(value).__name__}"
    return f'"{value[:80]}..."' if len(value) > 80 else f'"{value}"'
