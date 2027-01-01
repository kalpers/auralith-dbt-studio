"""Models with groups and totals, against real dbt builds."""
import shutil

import pytest

from .test_dbt import Studio, by_name

ORDERS = "seed.studio.orders"


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("summaries") / "project"
    root.mkdir()
    app = Studio(root)
    app.write("seeds/orders.csv",
              "id,person,day,amount,status\n1,10,2026-01-05,0.1, New \n2,10,2026-01-20,0.2,new\n"
              "3,11,2026-02-01,5.5,done\n4,11,2026-04-30,,done\n5,,2027-01-01,2,new\n")
    app.write("seeds/people.csv", "id,name\n10,Ana\n11,Ben\n11,Bob\n")
    assert app.build()["ok"]
    return root


@pytest.fixture
def app(template, tmp_path):
    shutil.copytree(template, tmp_path / "project")
    return Studio.reopen(tmp_path / "project")


def summary(*columns, **more):
    return {"source": ORDERS, "name": "totals", "summary": True, "columns": list(columns), **more}


def column(source, name=None, **more):
    return {"source": source, "name": name or source, **more}


def save_and_build(app, model):
    """The preview, after checking that dbt builds the same rows."""
    shown = app.http.post("/api/models/preview", json=model)
    assert shown.status_code == 200, shown.json()
    assert app.http.post("/api/models", json=model).status_code == 201
    run = app.build()
    assert run["ok"] and by_name(run)["totals"]["status"] == "success"
    built = app.http.get("/api/preview/model.studio.totals").json()
    assert built["columns"] == shown.json()["columns"]
    assert sorted(built["rows"], key=str) == sorted(shown.json()["rows"], key=str)
    return shown.json()


def test_totals_by_group(app):
    shown = save_and_build(app, summary(
        column("person", unique=True), column("amount", "total", total="sum"), column("amount", "mean", total="average"),
        column("day", "first", total="min"), column("day", "last", total="max"),
        column("status", "statuses", total="distinct", trim=True, case="lower"), count_name="order"))
    assert shown["columns"] == ["person", "total", "mean", "first", "last", "statuses", "order"]
    assert shown["rows"] == [
        [10, 0.3, 0.15, "2026-01-05", "2026-01-20", 1, 2],
        [11, 5.5, 5.5, "2026-02-01", "2026-04-30", 1, 2],
        [None, 2, 2, "2027-01-01", "2027-01-01", 1, 1],
    ]
    assert shown["summary"] == {"before": 5, "after": 3} and shown["checks"][0]["failures"] == 0


@pytest.mark.parametrize("period, days", [
    ("month", ["2026-01-01", "2026-02-01", "2026-04-01", "2027-01-01"]),
    ("quarter", ["2026-01-01", "2026-04-01", "2027-01-01"]),
    ("year", ["2026-01-01", "2027-01-01"]),
    ("day", ["2026-01-05", "2026-01-20", "2026-02-01", "2026-04-30", "2027-01-01"]),
])
def test_periods(app, period, days):
    shown = app.http.post("/api/models/preview", json=summary(column("day", period=period), count_name="n")).json()
    assert [r[0] for r in shown["rows"]] == days and sum(r[1] for r in shown["rows"]) == 5


def test_grand_total_has_one_row(app):
    shown = save_and_build(app, summary(column("amount", total="sum"), count_name="n"))
    assert shown["rows"] == [[7.8, 5]] and "group by" not in shown["sql"]


def test_joined_summary_shows_the_repeat(app):
    join = {"source": "seed.studio.people", "left": "person", "right": "id", "keep": "matching"}
    shown = save_and_build(app, summary(
        column("name", table="join"), column("amount", total="sum"), column("day", "month", period="month"), join=join, count_name="n"))
    assert shown["joins"][0]["repeated"] == 2 and shown["joins"][0]["extra"] == 2
    assert shown["summary"] == {"before": shown["joins"][0]["result"], "after": 5}
    assert shown["sql"].rstrip().endswith("group by 1, 3")


def test_summary_can_be_edited(app):
    model = summary(column("day", period="year"), column("amount", total="max"), count_name="n")
    assert app.http.post("/api/models", json=model).status_code == 201
    choices = app.http.get("/api/models/totals").json()
    assert choices["summary"] and choices["count_name"] == "n"
    assert [(c["period"], c["total"]) for c in choices["columns"]] == [("year", ""), ("", "max")]
    assert app.http.put("/api/models/totals", json={**choices, "count_name": None}).status_code == 200
    assert "count(*)" not in (app.root / "models" / "totals.sql").read_text("utf-8")


@pytest.mark.parametrize("model, words", [
    (summary(column("status", total="sum")), "doesn't hold numbers"),
    (summary(column("amount", period="month")), "doesn't hold dates"),
    (summary(), "at least one column"),
    (summary(column("person", "n"), count_name="N"), "Two columns"),
    (summary(column("person"), count_name="a b"), "Name the row count"),
    (summary(count_name="n") | {"summary": False}, "at least one column"),
])
def test_bad_summaries_are_explained(app, model, words):
    answer = app.http.post("/api/models", json=model)
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.json()
    assert not (app.root / "models" / "totals.sql").exists()


def test_totals_are_ignored_outside_a_summary(app):
    plain = {**summary(column("amount", total="sum")), "summary": False}
    assert "sum(" not in app.http.post("/api/models/preview", json=plain).json()["sql"]
