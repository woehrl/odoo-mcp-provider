import pytest
from mcpcore import Tool
from mcpcore.schema import MAX_PROBLEMS, check_schema, validate


@pytest.mark.parametrize(
    ("schema", "valid", "invalid"),
    [
        ({"type": "string"}, ["", "a"], [1, None, ["a"]]),
        ({"type": "integer"}, [0, -5, 5.0, 10**400], [True, 5.5, "5", None, float("inf")]),
        ({"type": "number"}, [1, 1.5, 10**400], [False, "1", float("nan")]),
        ({"type": "boolean"}, [True, False], [0, 1, "true", None]),
        ({"type": "null"}, [None], [0, "", False]),
        ({"type": "array", "items": {}}, [[], [1, "a", None, [[]]]], [{}, "[]"]),
        ({"type": "object"}, [{}, {"a": 1}], [[], "{}"]),
        ({"type": ["string", "null"]}, ["a", None], [1, []]),
        ({}, [None, 1, "a", [], {}], []),
        ({"enum": ["asc", 1]}, ["asc", 1], ["desc", True, None]),
        ({"minimum": 1, "maximum": 3}, [1, 3, 2.5, "text"], [0, 3.1]),
        ({"minLength": 1, "maxLength": 2}, ["a", "ab", 5], ["", "abc"]),
        ({"minItems": 1, "maxItems": 2}, [[1], [1, 2]], [[], [1, 2, 3]]),
        ({"items": {"type": "integer"}}, [[], [1]], [["a"], [1, None]]),
        ({"required": ["a"], "properties": {"a": {}}}, [{"a": None}, {"a": 1, "b": 2}], [{}, {"b": 1}]),
        ({"properties": {"a": {}}, "additionalProperties": False}, [{}, {"a": 1}], [{"b": 1}]),
        ({"type": "string", "description": "x", "default": 1, "title": "x", "examples": [1]}, ["a"], []),
    ],
)
def test_validate(schema, valid, invalid):
    check_schema({"type": "object", "properties": {"x": schema}})
    for value in valid:
        assert validate(value, schema) == [], value
    for value in invalid:
        assert validate(value, schema), value


def test_messages_name_the_path():
    schema = {
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "maximum": 200},
            "records": {
                "type": "array",
                "items": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
            },
            "value": {"type": ["string", "null"]},
        },
        "required": ["model"],
        "additionalProperties": False,
    }
    arguments = {"limit": "5", "records": [{"id": 1}, {"id": "x"}, {}], "value": 1, "modell": "a"}
    assert validate(arguments, schema) == [
        "model: is required",
        "limit: must be an integer",
        "records[1].id: must be an integer",
        "records[2].id: is required",
        "value: must be a string or null",
        "modell: is not a known argument (known: limit, records, value)",
    ]
    assert validate([], schema) == ["arguments: must be an object"]
    assert validate({"model": 1, "limit": 201}, {**schema, "additionalProperties": True}) == [
        "limit: must be at most 200"
    ]


def test_number_of_messages_is_limited():
    problems = validate(["a"] * 1000, {"items": {"type": "integer"}})
    assert len(problems) == MAX_PROBLEMS + 1
    assert "980 more" in problems[-1]


@pytest.mark.parametrize(
    "schema",
    [
        None,
        [],
        {},
        {"type": "array"},
        {"type": ["object", "null"]},
        {"type": "object", "propertys": {}},
        {"type": "object", "properties": []},
        {"type": "object", "required": ["a"]},
        {"type": "object", "required": "a", "properties": {"a": {}}},
        {"type": "object", "additionalProperties": {"type": "string"}},
        {"type": "object", "properties": {"a": {"type": "int"}}},
        {"type": "object", "properties": {"a": {"type": []}}},
        {"type": "object", "properties": {"a": {"enum": []}}},
        {"type": "object", "properties": {"a": {"minimum": "1"}}},
        {"type": "object", "properties": {"a": {"maxLength": -1}}},
        {"type": "object", "properties": {"a": {"type": "array", "items": {"maxLenght": 1}}}},
        {"type": "object", "properties": {"a": {"type": "array"}}},
        {"type": "object", "properties": {"a": {"type": ["array", "null"]}}},
        {"type": "object", "properties": {"a": {"type": "array", "items": {"type": "array"}}}},
        {"type": "object", "properties": {"a": {"$ref": "https://example.com/schema"}}},
    ],
)
def test_check_schema_refuses(schema):
    with pytest.raises(ValueError):
        check_schema(schema)
    with pytest.raises(ValueError, match="Tool x"):
        Tool("x", "X", "x", schema)


def test_tool_definition():
    schema = {"type": "object", "additionalProperties": False}
    tool = Tool(
        name="list_models",
        title="List models",
        description="Lists models",
        input_schema=schema,
        read_only=True,
        destructive=False,
        idempotent=True,
    )
    assert tool.definition() == {
        "name": "list_models",
        "title": "List models",
        "description": "Lists models",
        "inputSchema": schema,
        "annotations": {
            "title": "List models",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    }


def test_a_tool_is_destructive_unless_it_says_otherwise():
    annotations = Tool("x", "X", "x", {"type": "object"}).definition()["annotations"]
    assert (annotations["readOnlyHint"], annotations["destructiveHint"]) == (False, True)
    annotations = Tool("x", "X", "x", {"type": "object"}, read_only=True).definition()["annotations"]
    assert (annotations["readOnlyHint"], annotations["destructiveHint"]) == (True, False)


@pytest.mark.parametrize("name", ["getUser", "DATA_EXPORT_v2", "admin.tools.list", "a-b", "x" * 128])
def test_tool_name(name):
    assert Tool(name, "X", "x", {"type": "object"}).name == name


@pytest.mark.parametrize("name", ["", "a b", "a,b", "ä", "a\n", "x" * 129, None])
def test_invalid_tool_name(name):
    with pytest.raises(ValueError):
        Tool(name, "X", "x", {"type": "object"})
