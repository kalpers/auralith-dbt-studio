"""Deleting seeds and bringing them back, with real dbt builds."""
import duckdb
import pytest

from .test_dbt import Studio, by_name


@pytest.fixture
def app(tmp_path):
    app = Studio(tmp_path)
    (tmp_path / "seeds/more").mkdir()
    (tmp_path / "seeds/more/Codes.csv").write_bytes(b"code\r\n007\r\n")
    assert app.http.post("/api/seeds/Codes/text", json={"columns": ["code"]}).status_code == 200
    assert app.build()["ok"]
    return app


def remove(app, name="Codes", drop=True):
    return app.http.post(f"/api/seeds/{name}/delete", json={"drop_table": drop})


def restore(app, name="Codes"):
    return app.http.post(f"/api/seeds/{name}/restore")


def project(app):
    return app.http.get("/api/project").json()


def files(app):
    return {p.relative_to(app.root).as_posix(): p.read_bytes() for p in (app.root / "seeds").rglob("*") if p.is_file()}


def tables(app):
    with duckdb.connect(str(app.root / "warehouse.duckdb"), read_only=True) as c:
        return {r[0] for r in c.execute("select table_name from information_schema.tables").fetchall()}


def test_delete_and_bring_back(app):
    original = files(app)
    assert remove(app, "codes").json() == {"name": "Codes", "table_removed": True}
    assert set(files(app)) == {"seeds/customers.csv"} and "Codes" not in tables(app) and "customers" in tables(app)
    assert project(app)["deleted_seeds"] == ["Codes"] and [s["name"] for s in project(app)["seeds"]] == ["customers"]
    assert "Codes" not in [s["name"] for s in app.http.get("/api/sources").json()]
    draft = {"name": "m", "source": "seed.studio.Codes", "columns": [{"source": "code", "name": "code"}]}
    assert "isn't available" in app.http.post("/api/models/preview", json=draft).json()["detail"]
    run = app.build()
    assert run["ok"] and not run["problems"] and "Codes" not in by_name(run)
    assert restore(app).json() == {"name": "Codes"}
    assert files(app) == original and project(app)["deleted_seeds"] == []
    assert by_name(app.build())["Codes"]["status"] == "success"
    assert app.http.get("/api/preview/seed.studio.Codes").json()["rows"] == [["007"]]


def test_table_is_kept_unless_asked(app):
    assert remove(app, drop=False).json()["table_removed"] is False and "Codes" in tables(app)


def test_used_seed_is_refused(app):
    assert [s["used_by"] for s in project(app)["seeds"] if s["name"] == "customers"] == [["stg_customers"]]
    before = files(app)
    assert "“stg_customers” uses it" in remove(app, "customers").json()["detail"]
    app.write("models/new.sql", "select * from {{ ref('Codes') }}")  # not built yet
    assert "“new” uses it" in remove(app).json()["detail"]
    assert files(app) == before and {"Codes", "customers"} <= tables(app)


def test_nothing_is_deleted_if_the_table_is_busy(app):
    before = files(app)
    with duckdb.connect(str(app.root / "warehouse.duckdb"), read_only=True):
        answer = remove(app)
    assert answer.status_code == 400 and "nothing was deleted" in answer.json()["detail"]
    assert files(app) == before and "Codes" in tables(app) and project(app)["deleted_seeds"] == []


def test_nothing_is_deleted_if_the_file_is_open(app):
    before = files(app)
    with (app.root / "seeds/more/Codes.csv").open("rb"):  # as Excel does
        answer = remove(app)
    assert answer.status_code == 400 and "close it and try again" in answer.json()["detail"]
    assert files(app) == before and "Codes" in tables(app)


def test_settings_written_by_hand_are_kept(app):
    path = app.root / "seeds/more/_Codes_columns.yml"
    path.write_text(path.read_text("utf-8") + "- name: customers\n  description: mine\n", "utf-8")
    text = path.read_text("utf-8")
    remove(app)
    assert path.read_text("utf-8") == text
    restore(app)
    assert path.read_text("utf-8") == text


def test_newer_file_is_not_replaced(app):
    remove(app)
    app.write("seeds/codes.csv", "code\n1\n")
    assert project(app)["deleted_seeds"] == [] and "Something else is now called" in restore(app).json()["detail"]
    assert (app.root / "seeds/codes.csv").read_text() == "code\n1\n"


def test_unknown_names_and_busy_builds(app):
    assert remove(app, "nope").status_code == 400 and restore(app, "nope").status_code == 400
    assert restore(app, "..%5Cx").status_code == 400
    app.http.post("/api/build", json={})
    assert [remove(app).status_code, restore(app).status_code] == [409, 409]
    app.wait()
