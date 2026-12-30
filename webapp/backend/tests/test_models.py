"""The model builder, checked against real dbt builds."""
import pytest

from .test_dbt import Studio, by_name

SEED = "seed.studio.people"


def spec(*columns, name="clean", source=SEED):
    return {"source": source, "name": name, "columns": [{"name": c["source"], **c} for c in columns]}


def built(root):
    studio = Studio(root)
    studio.write("seeds/people.csv",
                 "id,Full Name,order,a,b\n1, Ana ,tx,1,x\n2,Ben,O'Neil,2,y\n2,\"  \",zz,3,\n")
    assert studio.build()["ok"]
    return studio


@pytest.fixture
def people(tmp_path):
    return built(tmp_path)


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """One built project for tests that must not write anything."""
    return built(tmp_path_factory.mktemp("shared"))


def preview(app, model):
    return app.http.post("/api/models/preview", json=model)


def test_sources_and_suggested_names(people):
    assert SEED in [s["id"] for s in people.http.get("/api/sources").json()]
    found = {c["source"].lower(): c for c in people.http.get(f"/api/sources/{SEED}").json()}
    assert found["full name"]["name"] == "full_name" and found["full name"]["text"]
    assert not found["id"]["text"]


def test_preview_matches_what_dbt_builds(people):
    source = {c["source"].lower(): c["source"] for c in people.http.get(f"/api/sources/{SEED}").json()}
    model = spec(
        {"source": "id", "unique": True, "not_null": True},
        {"source": source["full name"], "name": "full_name", "trim": True, "case": "upper", "not_null": True},
        {"source": "order", "accepted": ["tx", " O'Neil ", ""]},
        {"source": "a", "name": "b"},
        {"source": "b", "name": "a", "not_null": True},
    )
    shown = preview(people, model).json()
    assert shown["rows"] == [[1, "ANA", "tx", 1, "x"], [2, "BEN", "O'Neil", 2, "y"], [2, None, "zz", 3, None]]
    counts = {(c["column"], c["check"]): c["failures"] for c in shown["checks"]}
    assert counts == {("id", "not_null"): 0, ("id", "unique"): 1, ("full_name", "not_null"): 1,
                      ("order", "accepted"): 1, ("a", "not_null"): 1}
    assert not (people.root / "models" / "clean.sql").exists()

    saved = people.http.post("/api/models", json=model)
    assert saved.status_code == 201 and saved.json()["files"] == ["models/clean.sql", "models/_clean.yml"]
    assert (people.root / "models" / "clean.sql").read_text("utf-8") == shown["sql"]
    run = people.build()
    assert not run["problems"]
    tests = [r for r in run["results"] if r["type"] == "test"]
    assert sorted(r["status"] for r in tests) == ["error"] * 4 + ["pass"]
    assert all("dbt reported" not in r["problem"]["title"] for r in tests if r["problem"])
    assert by_name(run)["clean"]["status"] == "success"
    assert people.http.get("/api/preview/model.studio.clean").json()["rows"] == shown["rows"]


def test_nothing_is_ever_replaced(people):
    before = (people.root / "models" / "stg_customers.sql").read_bytes()
    for name in ("stg_customers", "STG_Customers", "people"):
        answer = people.http.post("/api/models", json=spec({"source": "id"}, name=name))
        assert answer.status_code == 400 and "already called" in answer.json()["detail"]
    assert (people.root / "models" / "stg_customers.sql").read_bytes() == before
    # A leftover settings file also stops the save, and the new .sql is taken back out.
    people.write("models/_clean.yml", "version: 2\n")
    answer = people.http.post("/api/models", json=spec({"source": "id", "unique": True}))
    assert answer.status_code == 400 and "_clean.yml already exists" in answer.json()["detail"]
    assert not (people.root / "models" / "clean.sql").exists()
    assert (people.root / "models" / "_clean.yml").read_text() == "version: 2\n"


@pytest.mark.parametrize("change, words", [
    ({"name": "a b"}, "Name the model"),
    ({"name": "../x"}, "Name the model"),
    ({"columns": []}, "at least one"),
    ({"source": "seed.studio.nope"}, "isn't available"),
    ({"columns": [{"source": "id", "name": "x"}, {"source": "a", "name": "X"}]}, "Two columns"),
    ({"columns": [{"source": "id", "name": "x; drop"}]}, "can't be a column name"),
    ({"columns": [{"source": "gone", "name": "x"}]}, "no longer has"),
    ({"columns": [{"source": "id", "name": "x", "accepted": [" "]}]}, "List the values"),
    ({"columns": [{"source": "b", "name": "x", "accepted": ["{{ 1 }}"]}]}, "treat as code"),
    ({"columns": [{"source": "id", "name": "x", "accepted": ["abc"]}]}, "whole number"),
])
def test_bad_models_are_explained_and_not_saved(shared, change, words):
    answer = shared.http.post("/api/models", json={**spec({"source": "id"}), **change})
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.json()
    assert [p.name for p in (shared.root / "models").iterdir()] == ["stg_customers.sql"]


def test_builder_waits_for_builds_and_leaves_file_closed(people):
    people.http.post("/api/build", json={})
    assert preview(people, spec({"source": "id"})).status_code == 409
    people.wait()
    assert preview(people, spec({"source": "id"})).status_code == 200
    (people.root / "warehouse.duckdb").rename(people.root / "moved.duckdb")
    assert "Run a build" in preview(people, spec({"source": "id"})).json()["detail"]
