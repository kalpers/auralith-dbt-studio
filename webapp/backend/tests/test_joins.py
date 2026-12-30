"""Models that combine two tables, against real dbt builds."""
import shutil

import pytest

from .test_dbt import Studio, by_name

ORDERS, PEOPLE = "seed.studio.orders", "seed.studio.Order"


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("joins") / "project"
    root.mkdir()
    app = Studio(root)
    app.write("seeds/orders.csv", "id,person,code\n1,10,a1\n2,10,7\n3,11,8\n4,99,x\n5,,x\n")
    # A reserved word as a table name, and a repeated key.
    app.write("seeds/Order.csv", "id,name,num\n10,Ana,7\n11,Ben,8\n11,Bob,9\n12,Cy,1\n")
    assert app.build()["ok"]
    return root


@pytest.fixture
def app(template, tmp_path):
    shutil.copytree(template, tmp_path / "project")
    return Studio.reopen(tmp_path / "project")


def joined(keep="all", left="person", right="id", **more):
    return {
        "source": ORDERS, "name": "both",
        "join": {"source": PEOPLE, "left": left, "right": right, "keep": keep},
        "columns": [{"source": "id", "name": "id", "not_null": True},
                    {"table": "join", "source": "id", "name": "person_id"},
                    {"table": "join", "source": "name", "name": "name", "trim": True, "case": "upper"}],
        **more,
    }


@pytest.mark.parametrize("keep, rows, result", [
    ("all", [[1, 10, "ANA"], [2, 10, "ANA"], [3, 11, "BEN"], [3, 11, "BOB"], [4, None, None], [5, None, None]], 6),
    ("matching", [[1, 10, "ANA"], [2, 10, "ANA"], [3, 11, "BEN"], [3, 11, "BOB"]], 4),
])
def test_preview_counts_and_build_agree(app, keep, rows, result):
    shown = app.http.post("/api/models/preview", json=joined(keep)).json()
    order = lambda found: sorted(found, key=str)
    assert order(shown["rows"]) == order(rows)
    assert shown["join"] == {"main": "orders", "other": "Order", "keep": keep, "rows": 5, "matched": 3, "unmatched": 2,
                             "repeated": 1, "extra": 1, "result": result}
    assert app.http.post("/api/models", json=joined(keep)).status_code == 201
    run = app.build()
    assert run["ok"] and by_name(run)["both"]["status"] == "success"
    assert order(app.http.get("/api/preview/model.studio.both").json()["rows"]) == order(rows)


def test_text_matched_with_numbers_builds(app):
    model = joined(left="code", right="num")
    shown = app.http.post("/api/models/preview", json=model).json()
    assert shown["join"]["unmatched"] == 3 and "cast(orders.code as varchar)" in shown["sql"]
    assert app.http.post("/api/models", json=model).status_code == 201
    assert (app.root / "models" / "both.sql").read_text("utf-8") == shown["sql"]
    assert app.build()["ok"]


@pytest.mark.parametrize("change, words", [
    ({"join": {"source": PEOPLE, "left": "", "right": "id"}}, "Choose the column to match"),
    ({"join": {"source": PEOPLE, "left": "person", "right": "nope"}}, "Choose the column to match"),
    ({"join": {"source": ORDERS, "left": "id", "right": "id"}}, "two different tables"),
    ({"join": {"source": "seed.studio.nope", "left": "id", "right": "id"}}, "isn't available"),
    ({"join": None}, "no longer has a column"),
    ({"columns": [{"source": "id", "name": "id"}, {"table": "join", "source": "id", "name": "ID"}]}, "Two columns"),
])
def test_bad_joins_are_explained(app, change, words):
    answer = app.http.post("/api/models", json=joined(**change))
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.json()
    assert not (app.root / "models" / "both.sql").exists()


def test_edit_undo_and_both_tables_are_protected(app):
    base = {"source": PEOPLE, "name": "people_clean", "columns": [{"source": "id", "name": "id"}]}
    assert app.http.post("/api/models", json=base).status_code == 201
    app.build()
    model = joined(join={"source": "model.studio.people_clean", "left": "person", "right": "id"},
                   columns=[{"source": "id", "name": "id"}])
    assert app.http.post("/api/models", json=model).status_code == 201
    listed = {m["name"]: m for m in app.http.get("/api/models").json()["models"]}
    assert listed["both"]["source"] == "orders and people_clean" and listed["people_clean"]["used_by"] == ["both"]
    assert app.http.post("/api/models/people_clean/delete", json={}).status_code == 400
    app.build()
    looped = {**base, "source": ORDERS, "join": {"source": "model.studio.both", "left": "id", "right": "id"}}
    answer = app.http.put("/api/models/people_clean", json=looped)
    assert answer.status_code == 400 and "depend on itself" in answer.json()["detail"]

    choices = app.http.get("/api/models/both").json()
    assert choices["join"] == {**model["join"], "keep": "all"}
    before = (app.root / "models" / "both.sql").read_bytes()
    assert app.http.put("/api/models/both", json={**choices, "join": None}).status_code == 200
    assert b"join" not in (app.root / "models" / "both.sql").read_bytes()
    assert app.http.post("/api/models/both/swap").status_code == 200
    assert (app.root / "models" / "both.sql").read_bytes() == before


def test_models_saved_before_joins_still_open(app):
    import json
    assert app.http.post("/api/models", json={"source": ORDERS, "name": "old", "columns": [{"source": "id", "name": "id"}]}).status_code == 201
    path = app.root / "dbt_studio" / "old.json"
    recipe = json.loads(path.read_text("utf-8"))
    del recipe["model"]["join"], recipe["model"]["columns"][0]["table"]
    path.write_text(json.dumps(recipe), "utf-8")
    choices = app.http.get("/api/models/old").json()
    assert choices["join"] is None and choices["columns"][0]["table"] == "main"
