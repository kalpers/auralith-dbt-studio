"""Descriptions and tags, checked against what real dbt runs make of them."""
import json
import shutil

import pytest
import yaml

from .test_dbt import Studio
from .test_models import built, spec

SOURCE = """sources:
- name: shop
  schema: shop
  tables:
  - name: orders
    loaded_at_field: placed
    columns:
    - name: id
      data_type: integer
    - name: placed
      data_type: date
      data_tests:
      - not_null
"""
AWKWARD = 'It\'s 100% "tidy": {{ ref("x") }}, {% if %} {# note #} {{{ }}\n\n- second # line: é 😀'


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("template") / "project"
    root.mkdir()
    studio = built(root)
    model = spec({"source": "id", "not_null": True}, {"source": "a"}, {"source": "order"})
    assert studio.http.post("/api/models", json=model).status_code == 201
    studio.build()
    return root


@pytest.fixture
def app(template, tmp_path):
    root = tmp_path / "project"
    shutil.copytree(template, root)
    return Studio.reopen(root)


def tables(app):
    return {t["id"]: t for t in app.http.get("/api/descriptions").json()}


def save(app, table, description="", tags=(), **columns):
    return app.http.put("/api/descriptions", json={"id": table, "description": description, "tags": tags, "columns": columns})


def said(app, table):
    found = tables(app)[table]
    return found["description"], found["tags"], {c["name"]: c["description"] for c in found["columns"] if c["description"]}


def manifest(app, table):
    found = json.loads((app.root / "target/manifest.json").read_text("utf-8"))
    kind, name = table.split(".", 1)
    node = {**found["nodes"], **found["sources"]}[f"{kind}.studio.{name}"]
    return node["description"], node["tags"], {c: v["description"] for c, v in node["columns"].items() if v.get("description")}


def text(app, path):
    return (app.root / path).read_text("utf-8")


def test_every_kind_of_table_is_listed_with_its_columns(app):
    app.write("models/_source_shop.orders.yml", SOURCE)
    found = {key: (t["type"], [c["name"] for c in t["columns"]], t["locked"]) for key, t in tables(app).items()}
    assert found == {
        "seed.customers": ("seed", ["id", "name", "state"], None),
        "seed.people": ("seed", ["id", "Full Name", "order", "a", "b"], None),
        "model.stg_customers": ("model", ["id", "name", "state"], None),
        "model.clean": ("model", ["id", "a", "order"], None),
        "source.shop.orders": ("database table", ["id", "placed"], None),
    }


@pytest.mark.parametrize("table, column", [("seed.people", "Full Name"), ("model.stg_customers", "state"), ("model.clean", "order")])
def test_dbt_reads_back_exactly_what_was_typed(app, table, column):
    answer = save(app, table, f"  {AWKWARD}\n", ["sales", "monthly-report", "sales"], **{column: AWKWARD})
    assert answer.status_code == 200, answer.json()
    expected = (AWKWARD, ["sales", "monthly-report"], {column: AWKWARD})
    assert said(app, table) == expected
    run = app.build()
    assert run["ok"] and not run["problems"], run["log"]
    shown, tags, columns = manifest(app, table)
    assert (shown, sorted(tags), columns) == (AWKWARD, ["monthly-report", "sales"], {column: AWKWARD})


def test_database_table_keeps_the_rest_of_its_file(app):
    app.write("models/_source_shop.orders.yml", SOURCE)
    save(app, "source.shop.orders", "Orders", ["sales"], placed="When")
    [table] = yaml.safe_load(text(app, "models/_source_shop.orders.yml"))["sources"][0]["tables"]
    assert table == {"name": "orders", "description": "Orders", "config": {"tags": ["sales"]}, "loaded_at_field": "placed", "columns": [
        {"name": "id", "data_type": "integer"},
        {"name": "placed", "description": "When", "data_type": "date", "data_tests": ["not_null"]}]}
    save(app, "source.shop.orders")
    assert yaml.safe_load(text(app, "models/_source_shop.orders.yml")) == yaml.safe_load(SOURCE)


def test_clearing_everything_leaves_nothing_behind(app):
    before = {p: p.read_bytes() for p in app.root.rglob("*.yml") if "target" not in p.parts}
    for table in ("seed.people", "model.stg_customers", "model.clean"):
        save(app, table, "x", ["y"], id="z")
        save(app, table)
        assert said(app, table) == ("", [], {})
    assert {p: p.read_bytes() for p in app.root.rglob("*.yml") if "target" not in p.parts} == before


def test_editing_a_model_keeps_what_was_written(app):
    save(app, "model.clean", "Tidy people", ["people"], id="Number", a="Amount", order="Place")
    edited = {**spec({"source": "id", "name": "key", "not_null": True}, {"source": "a"})}
    assert app.http.put("/api/models/clean", json=edited).status_code == 200
    assert said(app, "model.clean") == ("Tidy people", ["people"], {"key": "Number", "a": "Amount"})
    assert app.build()["ok"] and manifest(app, "model.clean")[2] == {"key": "Number", "a": "Amount"}
    app.http.post("/api/models/clean/swap")
    assert said(app, "model.clean")[2] == {"id": "Number", "a": "Amount", "order": "Place"}


def test_undo_covers_descriptions(app):
    original = text(app, "models/_clean.yml")
    save(app, "model.clean", "New")
    assert app.http.get("/api/models").json()["models"][0]["problem"] is None
    assert app.http.post("/api/models/clean/swap").json()["action"] == "undo"
    assert said(app, "model.clean")[0] == "" and text(app, "models/_clean.yml") == original
    app.http.post("/api/models/clean/swap")
    assert said(app, "model.clean")[0] == "New"


def test_summary_row_count(app):
    summary = {**spec({"source": "order"}, name="counted"), "summary": True, "count_name": "people"}
    assert app.http.post("/api/models", json=summary).status_code == 201
    save(app, "model.counted", people="How many")
    app.http.put("/api/models/counted", json={**summary, "count_name": "number"})
    assert said(app, "model.counted")[2] == {"number": "How many"}


def test_seed_keeps_descriptions_and_text_columns(app):
    save(app, "seed.customers", "Customers", ["crm"], id="Code", state="State")
    kept = app.http.post("/api/seeds/customers/text", json={"columns": ["id"]})
    assert kept.status_code == 200
    assert said(app, "seed.customers") == ("Customers", ["crm"], {"id": "Code", "state": "State"})
    save(app, "seed.customers", "Changed", ["crm"], id="Code", state="State")
    [entry] = yaml.safe_load(text(app, "seeds/_customers_columns.yml"))["seeds"]
    assert entry["config"] == {"column_types": {"id": "varchar"}, "tags": ["crm"]}
    # A replaced file may lose a column and then be put back.
    app.upload("id,name\n1,Ana\n")
    assert said(app, "seed.customers")[2] == {"id": "Code"}
    save(app, "seed.customers", "Changed", [], id="Code")
    app.http.post("/api/seeds/customers/swap")
    assert said(app, "seed.customers") == ("Changed", [], {"id": "Code", "state": "State"})


def test_deleted_seed_comes_back_with_its_description(app):
    save(app, "seed.people", "Everyone")
    app.http.post("/api/seeds/people/delete", json={})
    app.http.post("/api/models/clean/delete", json={})
    app.http.post("/api/seeds/people/delete", json={})
    assert "seed.people" not in tables(app) and not (app.root / "seeds/_people_columns.yml").exists()
    app.http.post("/api/seeds/people/restore")
    assert said(app, "seed.people")[0] == "Everyone"


def test_files_written_before_descriptions_still_work(app):
    app.write("seeds/_people_columns.yml", "# Written by dbt Studio: columns to load as text, so codes keep their leading zeros.\n"
              "seeds:\n- name: people\n  config:\n    column_types:\n      a: varchar\n")
    assert save(app, "seed.people", "Everyone").status_code == 200
    [entry] = yaml.safe_load(text(app, "seeds/_people_columns.yml"))["seeds"]
    assert entry == {"name": "people", "description": "Everyone", "config": {"column_types": {"a": "varchar"}}}


@pytest.mark.parametrize("path, content, table, reason", [
    ("models/schema.yml", "models:\n- name: stg_customers\n  description: Mine\n  config: {tags: ours}\n",
     "model.stg_customers", "is described in models/schema.yml"),
    ("models/_stg_customers.yml", "models:\n- name: stg_customers\n  description: Mine\n  tags: [ours]\n",
     "model.stg_customers", "is described in models/_stg_customers.yml"),
    ("models/schema.yml", "models:\n- name: clean\n  description: Mine\n  config: {tags: [ours]}\n",
     "model.clean", "is described in models/schema.yml"),
    ("models/_clean.yml", "models:\n- name: clean\n  description: Mine\n  config: {tags: [ours]}\n",
     "model.clean", "models/_clean.yml was changed by hand"),
    ("models/seeds.yml", "seeds:\n- name: people\n  description: Mine\n  config: {tags: [ours]}\n",
     "seed.people", "is described in models/seeds.yml"),
    ("models/_source_shop.orders.yml", SOURCE.replace("- name: orders", "- name: orders # keep\n    description: Mine\n    config: {tags: [ours]}"),
     "source.shop.orders", "has comments"),
])
def test_what_someone_wrote_by_hand_is_shown_but_not_changed(app, path, content, table, reason):
    app.write(path, content)
    found = tables(app)[table]
    assert found["description"] == "Mine" and found["tags"] == ["ours"] and reason in found["locked"]
    refused = save(app, table, "Theirs")
    assert refused.status_code == 400 and reason in refused.json()["detail"]
    assert text(app, path) == content


def test_comments_in_the_apps_own_file_are_kept(app):
    save(app, "model.stg_customers", "A # in the text is fine", ["x"], id="# one")
    assert not tables(app)["model.stg_customers"]["locked"]
    path = app.root / "models/_stg_customers.yml"
    path.write_text(path.read_text("utf-8") + "# ask Ana\n", "utf-8")
    assert save(app, "model.stg_customers", "Lost").status_code == 400
    assert "# ask Ana" in path.read_text("utf-8")
    save(app, "seed.people", "x")
    path = app.root / "seeds/_people_columns.yml"
    path.write_text(path.read_text("utf-8") + "# ask Ben\n", "utf-8")
    assert app.http.post("/api/seeds/people/text", json={"columns": ["a"]}).status_code == 400
    assert "# ask Ben" in path.read_text("utf-8")


def test_a_file_in_the_way_is_left_alone(app):
    app.write("models/_stg_customers.yml", "exposures: []\n")
    assert "already exists" in save(app, "model.stg_customers", "x").json()["detail"]
    assert text(app, "models/_stg_customers.yml") == "exposures: []\n"


@pytest.mark.parametrize("tag", ["two words", "2026", "true", "a,b", "{{ x }}", "-x", "a" * 51])
def test_tags_dbt_could_misread_are_refused(app, tag):
    answer = save(app, "seed.people", "x", [tag])
    assert answer.status_code == 400 and "can't be a tag" in answer.json()["detail"]
    assert said(app, "seed.people") == ("", [], {})


def test_unknown_tables_and_columns(app):
    assert "no longer in the project" in save(app, "model.nope").json()["detail"]
    assert "no longer has a column called “nope”" in save(app, "seed.people", nope="x").json()["detail"]
    assert not list((app.root / "seeds").glob("*.yml"))


def test_a_model_that_was_never_built_can_still_be_described(app):
    app.write("models/fresh.sql", "select 1 as x")
    assert tables(app)["model.fresh"]["columns"] == []
    assert save(app, "model.fresh", "New").status_code == 200
    assert app.build()["ok"] and [c["name"] for c in tables(app)["model.fresh"]["columns"]] == ["x"]
    save(app, "model.fresh", "New", x="One")
    shutil.rmtree(app.root / "target")  # now only the file says what the columns are
    save(app, "model.fresh", "Newer", x="Kept")
    assert said(app, "model.fresh") == ("Newer", [], {"x": "Kept"})


def test_not_during_a_build(app):
    app.http.post("/api/build", json={})
    assert [app.http.get("/api/descriptions").status_code, save(app, "seed.people").status_code] == [409, 409]
    app.wait()
