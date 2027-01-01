"""Calculated columns in the model builder, checked against real dbt builds."""
import json

import pytest

from .test_dbt import Studio
from .test_models import preview, spec

ITEMS = "seed.studio.items"
CSV = """id,product,colour,qty,price,discount,big,tiny
1, Desk ,red,2,100.50,0.10,2000000000,0.123456
2,Lamp,,3,20,0,2000000000,1.5
3,Chair,"  ",,50,0.25,1,2
4,Desk,blue,0,10,,0,0.000001
"""


def column(name, table="main"):
    return {"table": table, "column": name}


def number(value):
    return {"table": "number", "value": value}


def maths(key, left, op, right, name=None):
    return {"id": key, "name": name or key, "kind": "maths", "op": op, "parts": [left, right]}


def label(key, *rules, otherwise="", name=None):
    rules = [{**column(c, t), "op": op, "value": value, "result": result} for c, t, op, value, result in rules]
    return {"id": key, "name": name or key, "kind": "label", "rules": rules, "otherwise": otherwise}


def text(key, *parts, separator=" "):
    return {"id": key, "name": key, "kind": "text", "parts": list(parts), "separator": separator}


def model(*calculations, show=None, name="clean", **more):
    shown = [{"table": "calc", "source": c["id"], "name": c["name"]} for c in calculations if show is None or c["id"] in show]
    return {**spec({"source": "id"}, name=name, source=ITEMS), "calculations": list(calculations), **more,
            "columns": more.get("columns", [{"source": "id", "name": "id"}, *shown])}


REVENUE = [
    maths("c1", number("1"), "subtract", column("discount"), name="share_paid"),
    maths("c2", column("qty"), "multiply", column("price"), name="full_price"),
    maths("c3", column("c2", "calc"), "multiply", column("c1", "calc"), name="revenue"),
]


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    app = Studio(tmp_path_factory.mktemp("calculations"))
    app.write("seeds/items.csv", CSV)
    app.write("seeds/colours.csv", "colour,extra\nred,5\nblue,\n")
    assert app.build()["ok"]
    return app


def results(app, *calculations, **more):
    """Each calculated column's values, in the order of the rows."""
    answer = preview(app, model(*calculations, **more))
    assert answer.status_code == 200, answer.text
    return [list(values) for values in zip(*sorted(answer.json()["rows"]))][1:]


def problem(app, *calculations, **more):
    answer = preview(app, model(*calculations, **more))
    assert answer.status_code == 400, answer.text
    return answer.json()["detail"]


def test_calculations_build_on_each_other(shared):
    assert results(shared, *REVENUE) == [[0.9, 1, 0.75, None], [201, 60, None, 0], [180.9, 60, None, None]]
    assert results(shared, *REVENUE, show=["c3"]) == [[180.9, 60, None, None]], "steps can be left out"


def test_division(shared):
    assert results(shared, maths("a", column("price"), "divide", column("qty"))) == [[50.25, pytest.approx(20 / 3), None, None]]
    assert results(shared, maths("a", column("id"), "divide", number("4"))) == [[0.25, 0.5, 0.75, 1]], "decimals are kept"
    steps = maths("half", column("qty"), "divide", number("2")), maths("a", column("id"), "divide", column("half", "calc"))
    assert results(shared, *steps, show=["a"]) == [[1, pytest.approx(2 / 1.5), None, None]]


def test_order_and_negative_numbers(shared):
    steps = maths("less", column("id"), "subtract", number("-5")), maths("a", number("10"), "subtract", column("less", "calc"))
    assert results(shared, *steps) == [[6, 7, 8, 9], [4, 3, 2, 1]]


def test_big_numbers_do_not_stop_it(shared):
    assert results(shared, maths("a", column("big"), "multiply", column("big")))[0][0] == str(4 * 10**18)
    assert results(shared, maths("a", column("big"), "add", number("2000000000")))[0][0] == 4 * 10**9
    assert results(shared, maths("a", number("1000"), "multiply", column("big")))[0][0] == 2 * 10**12


def test_decimals_of_every_size(tmp_path):
    """DuckDB gives up when a product of decimals gets too long, so check a long chain of them."""
    app = Studio(tmp_path)
    app.write("models/typed.sql", "select 1 as id, cast(99999999.99 as decimal(10, 2)) as price, cast(0.0825 as decimal(5, 4)) as tax, "
                                  "cast(1.123456 as decimal(10, 6)) as rate, cast(1.5 as decimal(38, 10)) as wide")
    assert app.build()["ok"]
    chain = [maths("c0", column("price"), "multiply", column("tax"))]
    for n, name in enumerate(["rate", "rate", "price", "wide", "wide", "wide", "tax"], start=1):
        chain.append(maths(f"c{n}", column(f"c{n - 1}", "calc"), "multiply", column(name)))
    answer = preview(app, model(*chain, source="model.studio.typed"))
    assert answer.status_code == 200, answer.text
    expected, row = 99999999.99 * 0.0825, answer.json()["rows"][0][1:]
    for factor, shown in zip([1, 1.123456, 1.123456, 99999999.99, 1.5, 1.5, 1.5, 0.0825], row):
        expected *= factor
        assert float(shown) == pytest.approx(expected, rel=1e-12)
    assert "cast" not in preview(app, model(maths("x", column("price"), "multiply", column("id")), source="model.studio.typed")).json()["sql"], "only where it's needed"


def test_labels_and_blanks(shared):
    size = label("size", ("price", "main", "more", "60", "Large"), ("price", "main", "more", "15", "It's {medium}"), otherwise="Small")
    assert results(shared, size) == [["Large", "It's {medium}", "It's {medium}", "Small"]], "the first match wins"
    assert results(shared, label("a", ("qty", "main", "more", "2", "Many"), otherwise="Few")) == [["Few", "Many", None, "Few"]]
    assert results(shared, label("a", ("qty", "main", "is_not", "2", "Other"), otherwise="Two")) == [["Two", "Other", None, "Other"]]
    known = ("qty", "main", "more", "2", "Many"), ("qty", "main", "blank", "", "Unknown")
    assert results(shared, label("a", *known, otherwise="Few")) == [["Few", "Many", "Unknown", "Few"]]
    assert results(shared, label("a", ("qty", "main", "not_blank", "", "Known"), otherwise="None")) == [["Known", "Known", "None", "Known"]]
    assert results(shared, label("a", ("qty", "main", "more", "2", "Many"))) == [[None, "Many", None, None]]
    assert results(shared, label("a", ("qty", "main", "more", "2", ""), otherwise="Few")) == [["Few", None, None, "Few"]]


@pytest.mark.parametrize("op, value, expected", [
    ("is", "RED", ["yes", None, None, "no"]),
    ("is_not", "red", ["no", None, None, "yes"]),
    ("any_of", "red\nblue", ["yes", None, None, "yes"]),
    ("none_of", "red\ngreen", ["no", None, None, "yes"]),
    ("contains", "e", ["yes", None, None, "yes"]),
])
def test_labels_from_text(shared, op, value, expected):
    if op in {"is_not", "none_of"}:
        expected = ["no", None, None, "yes"]
    assert results(shared, label("a", ("colour", "main", op, value, "yes"), otherwise="no")) == [expected]


def test_a_blank_in_one_column_does_not_hide_a_match_in_another(shared):
    rules = ("qty", "main", "more", "2", "Many"), ("price", "main", "more", "40", "Dear")
    assert results(shared, label("a", *rules, otherwise="Neither")) == [["Dear", "Many", "Dear", "Neither"]]


def test_joined_text(shared):
    assert results(shared, text("a", column("product"), column("colour"), separator=" - ")) == [["Desk - red", "Lamp", "Chair", "Desk - blue"]]
    assert results(shared, text("a", column("qty"), column("colour"), separator="'")) == [["2'red", "3", None, "0'blue"]]
    half = maths("half", column("id"), "divide", number("2"))
    assert results(shared, half, text("a", column("half", "calc"), column("id"), separator="/"), show=["a"]) == [["0.5/1", "1/2", "1.5/3", "2/4"]]


def test_filters_and_summaries_can_use_them(shared):
    few = {"table": "calc", "column": "c2", "op": "more", "value": "0"}
    assert results(shared, *REVENUE, filters=[few], show=["c3"]) == [[180.9, 60]]
    size = label("size", ("price", "main", "more", "60", "Large"), otherwise="Small")
    answer = preview(shared, model(*REVENUE, size, summary=True, count_name="rows", columns=[
        {"table": "calc", "source": "size", "name": "size"},
        {"table": "calc", "source": "c3", "name": "total_revenue", "total": "sum"}])).json()
    assert answer["columns"] == ["size", "total_revenue", "rows"] and answer["rows"] == [["Large", 180.9, 1], ["Small", 60, 3]]
    assert "can't be added up" in problem(shared, size, summary=True, columns=[{"table": "calc", "source": "size", "name": "x", "total": "sum"}])
    assert "“size”" in problem(shared, size, filters=[{"table": "calc", "column": "size", "op": "is", "value": ""}])


def test_a_second_table_and_its_counts(shared):
    join = {"source": "seed.studio.colours", "left": "colour", "right": "colour"}
    both = maths("both", column("qty"), "add", column("extra", "join"))
    own = maths("own", column("id"), "multiply", number("10"))
    assert results(shared, both, join=join) == [[7, None, None, None]]
    over = lambda c, n: {"table": "calc", "column": c, "op": "more", "value": n}  # noqa: E731
    counts = preview(shared, model(both, own, join=join, filters=[over("own", "20")])).json()["joins"][0]
    assert (counts["rows"], counts["result"], counts["matched"]) == (2, 2, 1), "a filter on this table's own columns narrows its rows"
    counts = preview(shared, model(both, own, join=join, filters=[over("both", "1")])).json()["joins"][0]
    assert (counts["rows"], counts["result"]) == (4, 1)
    assert "Choose every column" in problem(shared, both)


GOOD = maths("a", column("qty"), "multiply", column("price"))


@pytest.mark.parametrize("calculations, words", [
    ([{**GOOD, "name": "a b"}], "Name each"),
    ([{**GOOD, "name": ""}], "Name each"),
    ([GOOD, {**GOOD, "id": "b", "name": "A"}], "Two calculated"),
    ([GOOD, {**GOOD, "name": "b"}], "add it again"),
    ([{**GOOD, "id": "x) --"}], "add it again"),
    ([maths("a", column("a", "calc"), "add", number("1"))], "Choose every column"),
    ([maths("a", column("b", "calc"), "add", number("1")), {**GOOD, "id": "b", "name": "b"}], "Choose every column"),
    ([maths("a", column("gone"), "add", number("1"))], "Choose every column"),
    ([maths("a", column("product"), "add", number("1"))], "doesn't hold numbers"),
    ([maths("a", number("1"), "add", number("1"))], "can't be a typed number"),
    ([maths("a", column("qty"), "add", number("1,000"))], "Leave out commas"),
    ([maths("a", column("qty"), "add", number("1; drop table x"))], "isn't a number"),
    ([maths("a", column("qty"), "add", number(""))], "Fill in the number"),
    ([maths("a", column("qty"), "add", number("."))], "isn't a number"),
    ([maths("a", column("qty"), "add", number("$5"))], "isn't a number"),
    ([maths("a", column("qty"), "divide", number(".0"))], "divide by zero"),
    ([maths("a", column("qty"), "divide", number("0.0"))], "divide by zero"),
    ([{**GOOD, "parts": GOOD["parts"][:1]}], "two parts"),
    ([text("a", column("product"))], "at least two"),
    ([text("a", column("product"), number("1"))], "at least two"),
    ([text("a", column("product"), column("colour"), separator="{{")], "treat as code"),
    ([label("a", otherwise="x")], "at least one rule"),
    ([label("a", ("qty", "main", "more", "2", " "))], "Fill in a label"),
    ([label("a", ("qty", "main", "contains", "2", "x"))], "doesn't suit"),
    ([label("a", ("qty", "main", "more", "", "x"))], "Fill in the value"),
    ([label("a", ("qty", "main", "more", "two", "x"))], "isn't a number"),
    ([label("a", ("qty", "main", "more", "2", "{{ x }}"))], "treat as code"),
])
def test_mistakes_are_explained(shared, calculations, words):
    assert words in problem(shared, *calculations)


@pytest.mark.parametrize("typed, full", [(".5", "0.5"), ("-.5", "-0.5"), ("5.", "5"), (" .25 ", "0.25")])
def test_numbers_can_be_typed_the_short_way(shared, typed, full):
    def answer(value):
        made = [maths(op, column("qty"), op, number(value)) for op in ("add", "subtract", "multiply", "divide")]
        shown = preview(shared, model(*made, label("size", ("discount", "main", "more", value, "big"), otherwise="small")))
        assert shown.status_code == 200, shown.text
        return shown.json()

    assert answer(typed) == answer(full)  # the SQL as well as the rows


def test_short_numbers_build(shared):
    saved = shared.http.post("/api/models", json=model(maths("half", column("price"), "multiply", number(".5")), name="halves"))
    assert saved.status_code == 201, saved.text
    assert "price * 0.5" in (shared.root / "models" / "halves.sql").read_text(encoding="utf-8")
    assert shared.build()["ok"]
    assert results(shared, maths("half", column("price"), "multiply", number(".5"))) == [[50.25, 10, 25, 5]]


def test_calculations_cannot_grow_without_limit(shared):
    steps = [GOOD] + [maths(f"s{n}", column(f"s{n - 1}" if n else "a", "calc"), "add", column(f"s{n - 1}" if n else "a", "calc")) for n in range(30)]
    assert "too many other calculations" in problem(shared, *steps)
    assert preview(shared, model(*[{**GOOD, "id": f"i{n}", "name": f"n{n}"} for n in range(51)])).status_code == 422


def test_build_edit_and_undo(tmp_path):
    app = Studio(tmp_path)
    app.write("seeds/items.csv", CSV)
    app.build()
    size = label("c4", ("price", "main", "more", "60", "Large"), otherwise="Small", name="size")
    wanted = model(*REVENUE, size, text("c5", column("product"), column("colour")), show=["c3", "c4", "c5"])
    wanted["columns"][1]["not_null"] = True
    shown = preview(app, wanted).json()
    assert app.http.post("/api/models", json=wanted).status_code == 201
    assert (app.root / "models/clean.sql").read_text("utf-8") == shown["sql"]
    assert [c["failures"] for c in shown["checks"]] == [2]
    app.build()
    assert app.http.get("/api/preview/model.studio.clean").json()["rows"] == shown["rows"]

    described = {"id": "model.clean", "description": "", "tags": [], "columns": {"revenue": "After discounts"}}
    assert app.http.put("/api/descriptions", json=described).status_code == 200, app.http.get("/api/descriptions").text
    choices = app.http.get("/api/models/clean").json()
    assert [c["name"] for c in choices["calculations"]] == ["share_paid", "full_price", "revenue", "size", "c5"]
    before = (app.root / "models/clean.sql").read_text("utf-8")
    choices["calculations"][2]["name"] = "income"
    next(c for c in choices["columns"] if c["source"] == "c3")["name"] = "income"
    assert app.http.put("/api/models/clean", json=choices).status_code == 200
    recipe = json.loads((app.root / "dbt_studio/clean.json").read_text("utf-8"))
    assert recipe["about"]["columns"] == {"income": "After discounts"}, "the description follows a new name"
    app.http.post("/api/models/clean/swap")
    assert (app.root / "models/clean.sql").read_text("utf-8") == before


def test_models_saved_before_calculations_existed(tmp_path):
    app = Studio(tmp_path)
    app.write("seeds/items.csv", CSV)
    app.build()
    app.http.post("/api/models", json=spec({"source": "id"}, source=ITEMS))
    file = app.root / "dbt_studio/clean.json"
    recipe = json.loads(file.read_text("utf-8"))
    del recipe["model"]["calculations"]
    file.write_text(json.dumps(recipe), "utf-8")
    listed = app.http.get("/api/models").json()["models"][0]
    assert listed["name"] == "clean" and not listed["problem"]
    assert app.http.get("/api/models/clean").json()["calculations"] == []
