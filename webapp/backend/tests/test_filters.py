"""Models that keep only some rows, against real dbt builds."""
import shutil

import pytest

from .test_dbt import Studio, by_name

ORDERS = "seed.studio.orders"


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("filters") / "project"
    root.mkdir()
    app = Studio(root)
    app.write("seeds/orders.csv",
              "id,person,day,seen,amount,status,paid\n"
              "1,10,2026-01-05,2026-01-05 09:30:00,0.1, Shipped ,true\n2,10,2026-01-20,2026-01-20 00:00:00,20,cancelled,false\n"
              "3,11,2026-02-01,2026-02-01 23:59:59,5.5,It's late,true\n4,11,,,,,\n5,99,2027-01-01,2027-01-01 12:00:00,-2,shipped,false\n")
    app.write("seeds/people.csv", "id,name\n10,Ana\n11,Ben\n11,Bob\n")
    assert app.build()["ok"]
    return root


@pytest.fixture(scope="module")
def shared(template):
    return Studio.reopen(template)  # for previews, which write nothing


@pytest.fixture
def app(template, tmp_path):
    shutil.copytree(template, tmp_path / "project")
    return Studio.reopen(tmp_path / "project")


def rule(column, op, value="", table="main"):
    return {"table": table, "column": column, "op": op, "value": value}


def model(*filters, **more):
    return {"source": ORDERS, "name": "some", "columns": [{"source": "id", "name": "id"}], "filters": list(filters), **more}


def preview(app, body):
    answer = app.http.post("/api/models/preview", json=body)
    assert answer.status_code == 200, answer.json()
    return answer.json()


@pytest.mark.parametrize("filters, ids", [
    ([rule("status", "is", "SHIPPED ")], [1, 5]),
    ([rule("status", "is", "it's late")], [3]),
    ([rule("status", "is_not", "Cancelled")], [1, 3, 4, 5]),
    ([rule("status", "any_of", "shipped\n\n cancelled")], [1, 2, 5]),
    ([rule("status", "none_of", "shipped\ncancelled")], [3, 4]),
    ([rule("status", "contains", "HIP")], [1, 5]),
    ([rule("status", "blank")], [4]),
    ([rule("status", "not_blank")], [1, 2, 3, 5]),
    ([rule("amount", "is", "0.1")], [1]),
    ([rule("amount", "is_not", "20")], [1, 3, 4, 5]),
    ([rule("amount", "more", "5.5")], [2]),
    ([rule("amount", "at_least", "5.5")], [2, 3]),
    ([rule("amount", "less", "0")], [5]),
    ([rule("amount", "less", ".5")], [1, 5]),
    ([rule("amount", "less", "-.5")], [5]),
    ([rule("amount", "at_least", "20.")], [2]),
    ([rule("amount", "at_most", "-2")], [5]),
    ([rule("day", "is", "2026-02-01")], [3]),
    ([rule("day", "at_least", "2026-01-20"), rule("day", "less", "2027-01-01")], [2, 3]),
    ([rule("seen", "is", "2026-02-01")], [3]),
    ([rule("seen", "at_most", "2026-02-01")], [1, 2, 3]),
    ([rule("seen", "blank")], [4]),
    ([rule("paid", "true")], [1, 3]),
    ([rule("paid", "false"), rule("amount", "more", "0")], [2]),
])
def test_filters(shared, filters, ids):
    shown = preview(shared, model(*filters))
    assert sorted(r[0] for r in shown["rows"]) == ids
    assert shown["filters"] == {"before": 5, "after": len(ids)}


@pytest.mark.parametrize("bad, words", [
    (rule("status", "is"), "Fill in the filter"),
    (rule("status", "any_of", " \n "), "Fill in the filter"),
    (rule("amount", "more", "1,000"), "isn't a number"),
    (rule("amount", "more", "1 or 1=1"), "isn't a number"),
    (rule("amount", "more", "."), "isn't a number"),
    (rule("amount", "more", "-"), "isn't a number"),
    (rule("amount", "more", "1.2.3"), "isn't a number"),
    (rule("day", "is", "31/12/2026"), "isn't a date"),
    (rule("day", "contains", "2026"), "doesn't suit"),
    (rule("nope", "blank"), "Choose a column"),
    (rule("id", "blank", table="join"), "Choose a column"),
    (rule("status", "is", "{{ x }}"), "treat as code"),
])
def test_bad_filters_are_explained(shared, bad, words):
    answer = shared.http.post("/api/models", json=model(bad))
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.json()
    assert not (shared.root / "models" / "some.sql").exists()


JOIN = {"source": "seed.studio.people", "left": "person", "right": "id", "keep": "all"}


@pytest.mark.parametrize("keep, filters, expected", [
    # Filtering out the repeated person also removes the warning about repeats.
    ("all", [rule("person", "is", "10")], {"rows": 2, "matched": 2, "unmatched": 0, "repeated": 0, "extra": 0, "result": 2}),
    ("all", [rule("name", "is_not", "Bob", "join")], {"rows": 5, "matched": 4, "unmatched": 1, "repeated": 0, "extra": 0, "result": 5}),
    ("all", [rule("name", "is", "Ana", "join")], {"rows": 5, "matched": 4, "unmatched": 0, "repeated": 0, "extra": 0, "result": 2}),
    ("matching", [rule("amount", "less", "10")], {"rows": 3, "matched": 2, "unmatched": 1, "repeated": 1, "extra": 1, "result": 3}),
    ("matching", [rule("person", "is", "0")], {"rows": 0, "matched": 0, "unmatched": 0, "repeated": 0, "extra": 0, "result": 0}),
])
def test_join_counts_follow_the_filters(shared, keep, filters, expected):
    shown = preview(shared, model(*filters, join={**JOIN, "keep": keep}))
    assert {k: shown["joins"][0][k] for k in expected} == expected
    assert shown["filters"]["after"] == expected["result"] == len(shown["rows"])


def test_filtered_joined_summary_builds_and_edits(app):
    body = model(rule("status", "is_not", "cancelled"), rule("name", "not_blank", table="join"), join=JOIN, summary=True, count_name="n",
                 columns=[{"table": "join", "source": "name", "name": "name"}, {"source": "amount", "name": "amount", "total": "sum"}])
    shown = preview(app, body)
    assert shown["rows"] == [["Ana", 0.1, 1], ["Ben", 5.5, 2], ["Bob", 5.5, 2]]
    assert shown["summary"] == {"before": 5, "after": 3}
    assert app.http.post("/api/models", json=body).status_code == 201
    run = app.build()
    assert run["ok"] and by_name(run)["some"]["status"] == "success"
    built = app.http.get("/api/preview/model.studio.some").json()["rows"]
    assert sorted(built) == shown["rows"]
    choices = app.http.get("/api/models/some").json()
    assert choices["filters"] == body["filters"]
    assert app.http.put("/api/models/some", json={**choices, "filters": []}).status_code == 200
    assert "where" not in (app.root / "models" / "some.sql").read_text("utf-8")


def test_filter_uses_the_original_value_not_the_cleaned_one(app):
    body = model(rule("status", "contains", "ship"), columns=[{"source": "status", "name": "status", "trim": True, "case": "upper"}])
    assert preview(app, body)["rows"] == [["SHIPPED"], ["SHIPPED"]]
    assert app.http.post("/api/models", json=body).status_code == 201
    assert app.build()["ok"] and app.http.get("/api/preview/model.studio.some").json()["rows"] == [["SHIPPED"], ["SHIPPED"]]
