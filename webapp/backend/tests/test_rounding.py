"""Rounding, and calculations on a summary's totals, checked against real dbt builds."""
import json

import pytest

from .test_calculations import column, label, maths, number
from .test_dbt import Studio
from .test_models import preview, spec

SALES = "model.studio.sales"
ROWS = [("a", 1, 2.675, "10.00", "4.00", "2.675"), ("a", 3, -2.5, "30.00", "9.00", "-2.5"), ("b", 2, 0.125, "5.55", "5.00", "0.125"), ("c", None, None, "0.00", "1.00", None)]


def build(root):
    app = Studio(root)
    rows = "\nunion all\n".join(
        f"select '{g}' as grp, {'null' if q is None else q}::int as qty, {'null' if f is None else f}::double as rough, "
        f"{r}::decimal(10,2) as revenue, {c}::decimal(10,2) as cost, {'null' if e is None else e}::decimal(10,3) as exact, date '2026-01-02' as day"
        for g, q, f, r, c, e in ROWS)
    app.write("models/sales.sql", rows)
    assert app.build()["ok"]
    return app


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    return build(tmp_path_factory.mktemp("rounding"))


GROUP = {"source": "grp", "name": "grp"}


def total(source, how="sum", table="main", **more):
    return {"table": table, "source": source, "name": f"{how}_{source}", "total": how, **more}


def summary(columns, totals=(), calculations=(), count="n", **more):
    shown = [{"table": "total", "source": t["id"], "name": t["name"]} for t in totals]
    return {"source": SALES, "name": "clean", "summary": True, "count_name": count, "calculations": list(calculations), "totals": list(totals),
            "columns": [GROUP, *columns, *shown], **more}


def show(app, model):
    answer = preview(app, model)
    assert answer.status_code == 200, answer.text
    shown = answer.json()
    return {row[0]: dict(zip(shown["columns"][1:], row[1:])) for row in shown["rows"]}, shown["sql"]


def numbers(values):
    return [None if v is None else float(v) for v in values]


def test_rounding_columns(shared):
    model = spec({"source": "rough", "name": "a", "decimals": 2}, {"source": "exact", "name": "b", "decimals": 2}, {"source": "rough", "name": "c", "decimals": 0},
                 {"source": "exact", "name": "exact"}, {"source": "exact", "name": "d", "decimals": 6}, {"source": "qty", "name": "e", "decimals": 0}, source=SALES)
    shown = preview(shared, model).json()
    columns = [numbers(c) for c in zip(*shown["rows"])]
    assert columns[0] == columns[1] == [2.68, -2.5, 0.13, None], "halves go away from zero, as in Excel"
    assert columns[2] == [3, -3, 0, None]
    assert columns[3] == columns[4] == [2.675, -2.5, 0.125, None] and columns[5] == [1, 3, 2, None]
    assert shown["sql"].count("round(") == 3, "nothing is added where there's nothing to round"


def test_rounding_comes_last(shared):
    half = maths("c1", column("revenue"), "divide", number("8"), name="part")
    twice = maths("c2", column("c1", "calc"), "multiply", number("2"), name="twice")
    cells = [{"table": "calc", "source": "c1", "name": "part", "decimals": 0}, {"table": "calc", "source": "c2", "name": "twice"}]
    rows = preview(shared, {**spec(source=SALES), "calculations": [half, twice], "columns": cells}).json()["rows"]
    assert numbers(rows[0]) == [1, 2.5], "the second one uses 1.25, not 1"
    over = [{"table": "calc", "column": "c1", "op": "more", "value": "1"}]
    assert len(preview(shared, {**spec(source=SALES), "calculations": [half], "columns": cells[:1], "filters": over}).json()["rows"]) == 2
    found, _ = show(shared, summary([total("c1", table="calc", decimals=0), total("qty", "average", decimals=1), total("rough", "max", decimals=1)], calculations=[half]))
    assert numbers(found["a"].values()) == [5, 2, 2.7, 2], "the total is rounded, not each row"


MARGIN = [
    maths("t1", column("revenue"), "subtract", column("cost"), name="profit"),
    maths("t2", column("t1", "total"), "divide", column("revenue"), name="margin"),
    maths("t3", column("t2", "total"), "multiply", number("100"), name="percent"),
    maths("t4", column("revenue"), "divide", {"table": "count", "column": "rows"}, name="per_row"),
]


def test_calculations_on_totals(shared):
    model = summary([total("revenue"), total("cost")], MARGIN)
    model["columns"][-2]["decimals"] = 1
    found, sql = show(shared, model)
    assert numbers(found["a"].values()) == [40, 13, 27, 0.675, 67.5, 20, 2]
    assert numbers(found["b"].values())[4] == 9.9
    assert found["c"]["margin"] is None and found["c"]["percent"] is None, "divided by zero"
    assert sql.rstrip().endswith("group by 1")
    model["columns"] = [c for c in model["columns"] if c["name"] not in {"margin", "profit"}]
    assert list(show(shared, model)[0]["a"]) == ["sum_revenue", "sum_cost", "percent", "per_row", "n"], "steps can be left out"


def test_totals_of_calculations_and_other_kinds(shared):
    profit = maths("c1", column("revenue"), "subtract", column("cost"), name="profit")
    steps = [maths("t1", column("c1", "calc"), "divide", column("qty"), name="each"), maths("t2", column("day"), "multiply", number("3"), name="days")]
    found, _ = show(shared, summary([total("c1", table="calc"), total("qty"), total("day", "distinct")], steps, [profit]))
    assert numbers([found["a"]["each"], found["a"]["days"], found["c"]["each"]])[:2] == [6.75, 3] and found["c"]["each"] is None
    found, _ = show(shared, summary([total("qty", "average"), total("revenue", "min")], [maths("t1", column("qty"), "multiply", column("revenue"))]))
    assert numbers([found["a"]["t1"], found["c"]["t1"]]) == [20, None]


@pytest.mark.parametrize("model, words", [
    (summary([total("revenue")], [maths("t1", column("cost"), "add", number("1"))]), "Choose every total"),
    (summary([total("revenue")], [maths("t1", column("grp"), "add", number("1"))]), "Choose every total"),
    (summary([total("revenue")], [maths("t1", {"table": "count", "column": "rows"}, "add", number("1"))], count=None), "Choose every total"),
    (summary([total("revenue")], [maths("t1", column("t1", "total"), "add", number("1"))]), "Choose every total"),
    (summary([total("day", "max")], [maths("t1", column("day"), "add", number("1"))]), "doesn't hold numbers"),
    (summary([total("revenue")], [maths("t1", column("revenue"), "divide", number("0"))]), "divide by zero"),
    (summary([total("revenue")], [maths("c1", column("revenue"), "add", number("1"))], [maths("c1", column("qty"), "add", number("1"))]), "add it again"),
    (summary([total("revenue")], [label("t1", ("revenue", "main", "more", "1", "x"))]), "Only maths"),
    ({**summary([total("revenue")], [maths("t1", column("revenue"), "add", number("1"))]), "summary": False}, "need “Summarize"),
    (summary([total("day", "max", decimals=1)]), "can't be rounded"),
    (spec({"source": "grp", "decimals": 1}, source=SALES), "can't be rounded"),
])
def test_mistakes_are_explained(shared, model, words):
    answer = preview(shared, model)
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.text


def test_decimals_have_limits(shared):
    for decimals in (-1, 7):
        assert preview(shared, spec({"source": "rough", "decimals": decimals}, source=SALES)).status_code == 422


def test_build_edit_and_older_models(tmp_path):
    app = build(tmp_path)
    model = summary([total("revenue", decimals=1), total("cost")], MARGIN)
    model["columns"][-2].update(decimals=1, not_null=True)
    shown = preview(app, model).json()
    assert app.http.post("/api/models", json=model).status_code == 201
    app.build()
    assert sorted(app.http.get("/api/preview/model.studio.clean").json()["rows"]) == sorted(shown["rows"])
    texts = {"id": "model.clean", "description": "", "tags": [], "columns": {"percent": "Profit as a share of revenue"}}
    assert app.http.put("/api/descriptions", json=texts).status_code == 200
    choices = app.http.get("/api/models/clean").json()
    choices["columns"][-2]["name"] = "margin_percent"
    assert app.http.put("/api/models/clean", json=choices).status_code == 200
    file = app.root / "dbt_studio/clean.json"
    recipe = json.loads(file.read_text("utf-8"))
    assert recipe["about"]["columns"] == {"margin_percent": "Profit as a share of revenue"}
    # One saved before any of this existed.
    assert app.http.post("/api/models", json={**spec({"source": "qty"}, source=SALES), "name": "older"}).status_code == 201
    file = app.root / "dbt_studio/older.json"
    recipe = json.loads(file.read_text("utf-8"))
    del recipe["model"]["totals"], recipe["model"]["columns"][0]["decimals"]
    file.write_text(json.dumps(recipe), "utf-8")
    older = app.http.get("/api/models/older").json()
    assert older["totals"] == [] and older["columns"][0]["decimals"] is None
