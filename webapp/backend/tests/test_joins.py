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
    assert shown["joins"][0] == {"main": "orders", "other": "Order", "keep": keep, "rows": 5, "matched": 3, "unmatched": 2,
                             "repeated": 1, "extra": 1, "result": result}
    assert app.http.post("/api/models", json=joined(keep)).status_code == 201
    run = app.build()
    assert run["ok"] and by_name(run)["both"]["status"] == "success"
    assert order(app.http.get("/api/preview/model.studio.both").json()["rows"]) == order(rows)


def test_text_matched_with_numbers_builds(app):
    model = joined(left="code", right="num")
    shown = app.http.post("/api/models/preview", json=model).json()
    assert shown["joins"][0]["unmatched"] == 3 and "cast(orders.code as varchar)" in shown["sql"]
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


LINES = {
    "lines": "id,order_id,item,amount\n1,1,a,10\n2,1,b,20\n3,2,a,5\n4,3,c,7\n5,9,a,100\n",
    "buys": "id,buyer\n1,10\n2,11\n3,12\n",
    "buyers": "id,name,region\n10,Ana,1\n11,Ben,2\n12,Cy,\n",
    "regions": "id,region\n1,North\n2,South\n2,South again\n",
    "items": "item,cost\na,1\nb,2\n",
}


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    app = Studio(tmp_path_factory.mktemp("chain"))
    for name, text in LINES.items():
        app.write(f"seeds/{name}.csv", text)
    assert app.build()["ok"]
    return app


def link(table, name, left, right="id", to="main", keep="all"):
    return {"id": table, "source": f"seed.studio.{name}", "to": to, "left": left, "right": right, "keep": keep}


def several(name="chained", keep="all", **change):
    first = link("join", "buys", "order_id", keep=keep)
    return {
        "source": "seed.studio.lines", "name": name,
        "join": {k: v for k, v in first.items() if k not in {"id", "to"}},
        "more": [link("join2", "buyers", "buyer", to="join"), link("join3", "regions", "region", to="join2"),
                 link("join4", "items", "item", "item")],
        "columns": [{"source": "id", "name": "id"}, {"table": "join2", "source": "name", "name": "name"},
                    {"table": "join3", "source": "region", "name": "region"}, {"table": "calc", "source": "c1", "name": "profit"}],
        "calculations": [{"id": "c1", "name": "profit", "kind": "maths", "op": "subtract",
                          "parts": [{"column": "amount"}, {"table": "join4", "column": "cost"}]}],
        **change,
    }


def test_several_tables_match_through_each_other(chain):
    shown = chain.http.post("/api/models/preview", json=several()).json()
    want = [[1, "Ana", "North", 9], [2, "Ana", "North", 18], [3, "Ben", "South", 4], [3, "Ben", "South again", 4],
            [4, "Cy", None, None], [5, None, None, 99]]
    assert sorted(shown["rows"], key=str) == sorted(want, key=str)
    steps = [[j[k] for k in ("other", "rows", "matched", "unmatched", "repeated", "extra", "result")] for j in shown["joins"]]
    assert steps == [["buys", 5, 4, 1, 0, 0, 5], ["buyers", 5, 4, 1, 0, 0, 5], ["regions", 5, 3, 2, 1, 1, 6], ["items", 6, 5, 1, 0, 0, 6]]
    assert chain.http.post("/api/models", json=several()).status_code == 201
    run = chain.build()
    assert run["ok"] and sorted(chain.http.get("/api/preview/model.studio.chained").json()["rows"], key=str) == sorted(want, key=str)
    # Opening it and saving it again changes nothing.
    choices = chain.http.get("/api/models/chained").json()
    before = (chain.root / "models/chained.sql").read_bytes()
    assert chain.http.put("/api/models/chained", json=choices).status_code == 200
    assert (chain.root / "models/chained.sql").read_bytes() == before
    listed = {m["name"]: m for m in chain.http.get("/api/models").json()["models"]}
    assert listed["chained"]["source"] == "lines, buys, buyers, regions and items"
    used = chain.http.post("/api/models", json={"source": "seed.studio.buys", "name": "b2", "columns": [{"source": "id", "name": "id"}]})
    assert used.status_code == 201


def test_rows_left_out_and_filters_at_each_step(chain):
    body = several("steps", keep="matching", filters=[{"table": "join2", "column": "name", "op": "is_not", "value": "Cy"}, {"column": "item", "op": "is", "value": "a"}])
    shown = chain.http.post("/api/models/preview", json=body).json()
    assert sorted(r[0] for r in shown["rows"]) == [1, 3, 3]
    steps = [[j[k] for k in ("rows", "unmatched", "extra", "result")] for j in shown["joins"]]
    assert steps == [[3, 1, 0, 2], [2, 0, 0, 2], [2, 0, 1, 3], [3, 0, 0, 3]]
    assert shown["filters"] == {"before": 5, "after": 3}


def test_saved_format_changes_only_with_more_tables(chain):
    import json
    two = several("two", more=[], columns=[{"source": "id", "name": "id"}], calculations=[])
    assert chain.http.post("/api/models", json=two).status_code == 201
    assert chain.http.post("/api/models", json=several("many")).status_code == 201
    recipes = {n: json.loads((chain.root / f"dbt_studio/{n}.json").read_text("utf-8")) for n in ("two", "many")}
    assert recipes["two"]["version"] == 1 and "more" not in recipes["two"]["model"]
    assert recipes["many"]["version"] == 2 and len(recipes["many"]["model"]["more"]) == 3
    # The first added table can go while others stay.
    body = several("rest", join=None, more=[link("join2", "items", "item", "item")], columns=[{"table": "join2", "source": "cost", "name": "cost"}], calculations=[])
    assert chain.http.post("/api/models", json=body).status_code == 201
    assert chain.http.get("/api/models/rest").json()["join"] is None


@pytest.mark.parametrize("more, words", [
    ([link("join2", "buyers", "buyer", to="join3")], "couldn't be read"),
    ([link("join2", "buyers", "buyer", to="join"), link("join2", "items", "item", "item")], "couldn't be read"),
    ([link("join2", "buyers", "buyer")], "Choose the column to match"),
    ([link("join2", "buys", "order_id")], "already in this model"),
    ([link(f"join{n}", "items", "item", "item") for n in range(2, 7)], "up to 6 tables"),
])
def test_bad_links_are_explained(chain, more, words):
    answer = chain.http.post("/api/models", json=several("bad", more=more))
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.json()
