"""Validation of tool arguments against the JSON Schema subset the tools use.

An unknown keyword is ignored by ``validate`` and refused by ``check_schema``,
which every tool definition passes: a misspelt keyword is an error there, not
a check that silently does not happen.
"""

import math

_TYPES = {
    "string": ("a string", lambda value: isinstance(value, str)),
    "integer": ("an integer", lambda value: _is_integer(value)),
    "number": ("a number", lambda value: _is_number(value)),
    "boolean": ("true or false", lambda value: isinstance(value, bool)),
    "array": ("an array", lambda value: isinstance(value, list)),
    "object": ("an object", lambda value: isinstance(value, dict)),
    "null": ("null", lambda value: value is None),
}
_ANNOTATIONS = {"description", "default", "title", "examples"}
_LENGTHS = {"minLength", "maxLength", "minItems", "maxItems"}
_BOUNDS = {"minimum", "maximum"}
_KEYWORDS = (
    {"type", "properties", "required", "additionalProperties", "items", "enum"} | _ANNOTATIONS | _LENGTHS | _BOUNDS
)

# Enough for a model to correct its call; a bad list of 100 records would
# otherwise repeat the same message 100 times.
MAX_PROBLEMS = 20


def validate(instance, schema):
    """Return the problems of ``instance`` as messages; empty when it is valid."""
    problems = []
    _validate(instance, schema, "", problems)
    if len(problems) > MAX_PROBLEMS:
        more = len(problems) - MAX_PROBLEMS
        problems = [*problems[:MAX_PROBLEMS], f"... and {more} more problems"]
    return problems


def _validate(value, schema, path, problems):
    label = path or "arguments"
    types = _type_list(schema)
    if types and not any(_TYPES[name][1](value) for name in types):
        problems.append(f"{label}: must be {' or '.join(_TYPES[name][0] for name in types)}")
        return
    if "enum" in schema and not any(_same(value, option) for option in schema["enum"]):
        problems.append(f"{label}: must be one of {', '.join(repr(option) for option in schema['enum'])}")
        return
    if isinstance(value, dict):
        _validate_object(value, schema, path, problems)
    elif isinstance(value, list):
        _check_length(value, schema, "Items", "items", label, problems)
        if "items" in schema:
            for index, item in enumerate(value):
                _validate(item, schema["items"], f"{path}[{index}]", problems)
    elif isinstance(value, str):
        _check_length(value, schema, "Length", "characters", label, problems)
    elif _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"{label}: must be at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            problems.append(f"{label}: must be at most {schema['maximum']}")


def _validate_object(value, schema, path, problems):
    prefix = f"{path}." if path else ""
    properties = schema.get("properties", {})
    for name in schema.get("required", ()):
        if name not in value:
            problems.append(f"{prefix}{name}: is required")
    for name, item in value.items():
        if name in properties:
            _validate(item, properties[name], prefix + name, problems)
        elif schema.get("additionalProperties", True) is False:
            known = ", ".join(properties) or "none"
            problems.append(f"{prefix}{name[:100]}: is not a known argument (known: {known})")


def _check_length(value, schema, suffix, unit, label, problems):
    minimum, maximum = schema.get(f"min{suffix}"), schema.get(f"max{suffix}")
    if minimum is not None and len(value) < minimum:
        problems.append(f"{label}: must have at least {minimum} {unit}")
    if maximum is not None and len(value) > maximum:
        problems.append(f"{label}: must have at most {maximum} {unit}, has {len(value)}")


def _type_list(schema):
    types = schema.get("type", ())
    return [types] if isinstance(types, str) else types


def _is_number(value):
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, int) and not isinstance(value, bool)


def _is_integer(value):
    return _is_number(value) and (isinstance(value, int) or value.is_integer())


def _same(left, right):
    # In JSON true and 1 differ, in Python they are equal.
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def check_schema(schema):
    """Raise ``ValueError`` unless ``schema`` can be the input schema of a tool."""
    _check_schema(schema, "inputSchema")
    if schema.get("type") != "object":
        raise ValueError('inputSchema: the root needs "type": "object"')


def _check_schema(schema, path):
    if not isinstance(schema, dict):
        raise ValueError(f"{path}: must be a dict")
    unknown = sorted(set(schema) - _KEYWORDS)
    if unknown:
        raise ValueError(f"{path}: unknown keyword {', '.join(unknown)}")
    if "type" in schema:
        types = _type_list(schema)
        if not isinstance(types, (list, tuple)) or not types or any(name not in _TYPES for name in types):
            raise ValueError(f"{path}: unknown type {schema['type']!r}")
    if "enum" in schema and (not isinstance(schema["enum"], (list, tuple)) or not schema["enum"]):
        raise ValueError(f"{path}: enum must be a list with at least one value")
    if not isinstance(schema.get("additionalProperties", True), bool):
        raise ValueError(f"{path}: additionalProperties must be true or false")
    for keyword in _LENGTHS & set(schema):
        if not _is_integer(schema[keyword]) or schema[keyword] < 0:
            raise ValueError(f"{path}: {keyword} must be a non-negative integer")
    for keyword in _BOUNDS & set(schema):
        if not _is_number(schema[keyword]):
            raise ValueError(f"{path}: {keyword} must be a number")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError(f"{path}: properties must be a dict")
    required = schema.get("required", ())
    if not isinstance(required, (list, tuple)):
        raise ValueError(f"{path}: required must be a list")
    undefined = [name for name in required if name not in properties]
    if undefined:
        raise ValueError(f"{path}: required but not defined: {', '.join(map(str, undefined))}")
    for name, subschema in properties.items():
        _check_schema(subschema, f"{path}.{name}")
    if "items" in schema:
        _check_schema(schema["items"], f"{path}[]")
    elif "array" in _type_list(schema):
        # Clients refuse the whole tool list over this. {} means: anything.
        raise ValueError(f"{path}: an array needs items")
