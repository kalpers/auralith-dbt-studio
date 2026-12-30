"""Editing and deleting models made in the app, against real dbt builds."""
import json
import shutil

import duckdb
import pytest

from .test_dbt import Studio, by_name
from .test_models import SEED, built, spec


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """Built once, then copied, so each test starts from a built project."""
    root = tmp_path_factory.mktemp("template") / "project"
    root.mkdir()
    studio = built(root)
    assert studio.http.post("/api/models", json=spec({"source": "id", "unique": True}, {"source": "a"})).status_code == 201
    studio.build()
    return root


@pytest.fixture
def app(template, tmp_path):
    root = tmp_path / "project"
    shutil.copytree(template, root)
    return Studio.reopen(root)


def files(app):
    return {p.relative_to(app.root).as_posix(): p.read_bytes()
            for folder in ("models", "dbt_studio") for p in (app.root / folder).glob("*")}


def put(app, *columns, name="clean", **more):
    return app.http.put(f"/api/models/{name}", json={**spec(*columns, name=name), **more})


def remove(app, name="clean", drop=True):
    return app.http.post(f"/api/models/{name}/delete", json={"drop_table": drop})


def swap(app, name="clean"):
    return app.http.post(f"/api/models/{name}/swap")


def listed(app):
    return {m["name"]: m for m in app.http.get("/api/models").json()["models"]}


def tables(app):
    with duckdb.connect(str(app.root / "warehouse.duckdb"), read_only=True) as connection:
        return {r[0] for r in connection.execute("select table_name from information_schema.tables").fetchall()}


def test_edit_undo_redo_and_build(app):
    original = files(app)
    choices = app.http.get("/api/models/clean").json()
    assert [c["source"] for c in choices["columns"]] == ["id", "a"] and choices["columns"][0]["unique"]
    draft = {**spec({"source": "id", "name": "key"}), "editing": True}
    assert app.http.post("/api/models/preview", json=draft).json()["columns"] == ["key"]
    assert put(app, {"source": "id", "name": "key"}).json()["files"] == ["models/clean.sql"]
    edited = files(app)
    assert "models/_clean.yml" not in edited  # its only check was removed
    assert swap(app).json()["action"] == "undo" and files(app) == original
    assert swap(app).json()["action"] == "redo" and files(app) == edited
    run = app.build()
    assert run["ok"] and app.http.get("/api/preview/model.studio.clean").json()["columns"] == ["key"]


def test_delete_removes_table_and_can_be_undone(app):
    original = files(app)
    assert "clean" in tables(app)
    assert remove(app).json() == {"name": "clean", "table_removed": True}
    assert "clean" not in tables(app) and {"people", "stg_customers"} <= tables(app)
    assert not any("clean" in name for name in files(app))
    assert app.http.get("/api/models").json() == {"models": [], "deleted": ["clean"]}
    # dbt can still use the file after the app has written to it.
    run = app.build()
    assert run["ok"] and "clean" not in by_name(run)
    assert swap(app).json()["action"] == "restore" and files(app) == original
    assert "clean" in by_name(app.build()) and "clean" in tables(app)


def test_table_is_kept_unless_asked(app):
    assert remove(app, drop=False).json()["table_removed"] is False
    assert "clean" in tables(app)


def test_nothing_is_deleted_if_the_table_is_busy(app):
    original = files(app)
    put(app, {"source": "id"})
    before = files(app)
    with duckdb.connect(str(app.root / "warehouse.duckdb"), read_only=True):
        answer = remove(app)
    assert answer.status_code == 400 and "nothing was deleted" in answer.json()["detail"]
    assert files(app) == before and "clean" in tables(app)
    assert swap(app).json()["action"] == "undo" and files(app) == original


def test_line_endings_from_git_are_not_a_hand_edit(app):
    for path in (app.root / "models").glob("*clean*"):
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert listed(app)["clean"]["problem"] is None
    assert put(app, {"source": "id"}).status_code == 200


@pytest.mark.parametrize("path, text, words", [
    ("models/clean.sql", "select 1 as mine", "clean.sql was changed by hand"),
    ("models/_clean.yml", "version: 2\n", "_clean.yml was changed by hand"),
    ("models/_clean.yml", None, "_clean.yml is missing"),
])
def test_hand_edits_are_left_alone(app, path, text, words):
    put(app, {"source": "id", "not_null": True})  # so there is something to undo as well
    if text is None:
        (app.root / path).unlink()
    else:
        app.write(path, text)
    before = files(app)
    assert words in listed(app)["clean"]["problem"]
    for answer in (put(app, {"source": "a"}), remove(app), swap(app)):
        assert answer.status_code == 400 and words in answer.json()["detail"]
    assert files(app) == before and "clean" in tables(app)


def test_hand_written_models_cannot_be_touched(app):
    before = files(app)
    for name in ("stg_customers", "..%5C..%5Cx", "nope"):
        assert app.http.put(f"/api/models/{name}", json=spec({"source": "id"}, name="stg_customers")).status_code == 400
        assert remove(app, name).status_code == 400 and swap(app, name).status_code == 400
    assert files(app) == before


def test_used_models_are_kept_even_before_the_user_is_built(app):
    app.write("models/report.sql", "select * from {{ ref( \"clean\" ) }}")
    answer = remove(app)
    assert answer.status_code == 400 and "“report” uses it" in answer.json()["detail"]
    (app.root / "models" / "report.sql").unlink()
    child = spec({"source": "id"}, name="child", source="model.studio.clean")
    assert app.http.post("/api/models", json=child).status_code == 201
    assert "“child” uses it" in remove(app).json()["detail"] and listed(app)["clean"]["used_by"] == ["child"]
    assert "clean" in tables(app)
    # Repointing the child frees it straight away, without a build.
    assert put(app, {"source": "id"}, name="child", source=SEED).status_code == 200
    assert remove(app).status_code == 200


def test_a_model_cannot_depend_on_itself(app):
    assert app.http.post("/api/models", json=spec({"source": "id"}, name="child", source="model.studio.clean")).status_code == 201
    app.build()
    for source in ("model.studio.clean", "model.studio.child"):
        answer = put(app, {"source": "id"}, source=source)
        assert answer.status_code == 400 and "depend on itself" in answer.json()["detail"]


def test_rename_is_refused(app):
    answer = app.http.put("/api/models/clean", json=spec({"source": "id"}, name="other"))
    assert answer.status_code == 400 and "can't be renamed" in answer.json()["detail"]


def test_deleted_model_does_not_replace_a_newer_one(app):
    remove(app)
    app.write("models/clean.sql", "select 1 as mine")
    assert app.http.get("/api/models").json()["deleted"] == []
    assert "Something else is now called" in swap(app).json()["detail"]
    assert (app.root / "models" / "clean.sql").read_text() == "select 1 as mine"


def test_unreadable_choices_are_ignored(app):
    app.write("dbt_studio/clean.json", "{")
    app.write("dbt_studio/other.json", json.dumps({"version": 1, "model": {"name": "../x"}, "files": {"sql": "x"}}))
    assert listed(app) == {} and remove(app).status_code == 400


def test_changes_wait_for_a_build(app):
    app.http.post("/api/build", json={})
    assert [r.status_code for r in (put(app, {"source": "id"}), remove(app), swap(app))] == [409, 409, 409]
    app.wait()


def test_models_can_be_edited_after_the_project_is_renamed(app):
    settings = app.root / "dbt_project.yml"
    settings.write_text(settings.read_text().replace("name: studio", "name: renamed"))
    assert by_name(app.build())["clean"]["status"] == "success"
    choices = app.http.get("/api/models/clean").json()
    assert choices["source"] == "seed.renamed.people"
    assert app.http.put("/api/models/clean", json={**choices, "columns": choices["columns"][:1]}).status_code == 200
    assert by_name(app.build())["clean"]["status"] == "success"
    assert remove(app).json()["table_removed"] is True
