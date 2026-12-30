import pytest
from mcpcore import query

A, B, C = ["a", "=", 1], ["b", "=", 2], ["c", "=", 3]


@pytest.mark.parametrize(
    ("domain", "expected"),
    [
        ([], []),
        ([A], [A]),
        (["&", A, B], ["&", A, B]),
        (["|", "!", A, B], ["|", "!", A, B]),
        ([A, B], ["&", A, B]),
        ([A, B, C], ["&", "&", A, B, C]),
        (["|", A, B, C], ["&", "|", A, B, C]),
        ([A, "|", B, C], ["&", A, "|", B, C]),
        (["!", A, B], ["&", "!", A, B]),
        ((tuple(A), tuple(B)), ["&", A, B]),
    ],
)
def test_domain_structure(domain, expected):
    assert query.check_domain(domain) == expected
    # Checking a checked domain changes nothing.
    assert query.check_domain(expected) == expected


@pytest.mark.parametrize(
    "domain",
    [
        None,
        "[]",
        {"a": 1},
        ["&"],
        ["&", A],
        ["|", A, "&", B],
        [A, "|"],
        ["!"],
        ["and", A, B],
        [1],
        [["a", "="]],
        [["a", "=", 1, 2]],
        [[A]],
        A,
    ],
)
def test_malformed_domain(domain, refused):
    assert refused(query.check_domain, domain).startswith("domain")


@pytest.mark.parametrize("operator", query.SCALAR_OPERATORS)
def test_scalar_operators(operator, refused):
    assert query.check_domain([["name", operator, "x"]]) == [["name", operator, "x"]]
    assert "single value" in refused(query.check_domain, [["name", operator, ["x"]]])


@pytest.mark.parametrize("operator", ["like", "not like", "ilike", "not ilike", "=like", "=ilike"])
def test_text_operators_need_a_string(operator, refused):
    for value in (4711, 1.5, True, False, None):
        assert "needs a string" in refused(query.check_domain, [["name", operator, value]])


@pytest.mark.parametrize("operator", ["in", "not in"])
def test_list_operators(operator, refused):
    assert query.check_domain([["id", operator, (1, 2)]]) == [["id", operator, [1, 2]]]
    assert "list" in refused(query.check_domain, [["id", operator, 1]])


@pytest.mark.parametrize("operator", ["=", "!=", "child_of", "parent_of"])
def test_operators_with_scalar_or_list(operator):
    for value in (1, [1, 2]):
        assert query.check_domain([["id", operator, value]])


@pytest.mark.parametrize("operator", ["any", "not any", "any!", "==", "<>", "IN", "", None, ["="], "x" * 1000])
def test_refused_operators(operator, refused):
    message = refused(query.check_domain, [["a", operator, [["b", "=", 1]]]])
    assert "not a supported operator" in message
    assert len(message) < 500


@pytest.mark.parametrize("path", ["a", "id", "x_studio_1", "a.b.c", "partner_id.user_ids.login"])
def test_field_paths(path):
    assert query.check_domain([[path, "=", 1]])


@pytest.mark.parametrize(
    "path", ["", ".", "a.", ".a", "a..b", "A", "a-b", "a b", "a\n", "1a", 'a"', "ä", 1, None, ["a"], ".".join("a" * 200)]
)
def test_refused_field_paths(path, refused):
    assert "not a field name" in refused(query.check_domain, [[path, "=", 1]])


def test_values(refused):
    for value in ("x", 1, 1.5, True, False, None, [], [1, "a", None]):
        assert query.check_domain([["a", "=", value]]) == [["a", "=", value]]
    for value in ({}, [[1]], [{}], float("nan"), [float("inf")]):
        assert "domain[0]" in refused(query.check_domain, [["a", "=", value]])


def test_domain_limits(refused):
    assert query.check_domain([A] * 200)
    assert "200" in refused(query.check_domain, [A] * 201)
    assert query.check_domain([["id", "in", [1] * 1000]])
    assert "1000" in refused(query.check_domain, [["id", "in", [1] * 1001]])
    # A long chain of one operator is flat ...
    assert query.check_domain(["|"] * 99 + [A] * 100)
    right_nested = [item for _index in range(99) for item in ("|", A)] + [A]
    assert query.check_domain(right_nested) == right_nested
    # ... alternating operators and negations are nested.
    alternating = [item for _index in range(10) for item in ("|", A, "&", A)] + [A]
    assert "deep" in refused(query.check_domain, alternating)
    assert "deep" in refused(query.check_domain, ["!"] * 17 + [A])
    assert query.check_domain(["!"] * 16 + [A])


def test_domain_fields():
    domain = query.check_domain(["|", ["a.b", "=", 1], ["c", "=", 1], ["a.b", "=", 2]])
    assert query.domain_fields(domain) == ["a.b", "c"]
    assert query.domain_fields([]) == []


def test_order(refused):
    assert query.check_order("name asc, id desc") == [("name", "asc"), ("id", "desc")]
    assert query.check_order("name,id DESC") == [("name", "asc"), ("id", "desc")]
    assert query.check_order("") == []
    for order in (None, ["name"], "name,", "name up", "name asc nulls", "partner_id.name", "name; drop", "a:month"):
        assert refused(query.check_order, order).startswith("order")
    assert "20" in refused(query.check_order, ",".join(["a"] * 21))


def test_groupby(refused):
    assert query.check_groupby(["partner_id", "date_order:month"]) == [("partner_id", None), ("date_order", "month")]
    assert query.check_groupby([]) == []
    for spec in ("a:", "a:hour", "a:month:day", "a.b", "a.b:month", ":month", "", 1):
        assert refused(query.check_groupby, [spec]).startswith("groupby")
    assert "list" in refused(query.check_groupby, "partner_id")
    assert refused(query.check_groupby, ["a"] * 21)


def test_aggregates(refused):
    specs = ["amount_total:sum", "__count", "partner_id:count_distinct"]
    assert query.check_aggregates(specs) == [
        ("amount_total", "sum"),
        ("__count", None),
        ("partner_id", "count_distinct"),
    ]
    for spec in ("a", "a:", "a:median", "a:array_agg", "__count:sum", "a.b:sum", ":sum", None):
        assert refused(query.check_aggregates, [spec]).startswith("aggregates")


def test_field_names(refused):
    assert query.check_field_names(["name", "id", "name"]) == ["name", "id"]
    assert "domain only" in refused(query.check_field_names, ["partner_id.name"])
    for names in ("name", None, [1], ["Name"], [""], ["*"]):
        assert refused(query.check_field_names, names).startswith("fields")
