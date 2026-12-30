"""Real dbt runs through the API, each on a throwaway project."""
import mimetypes
import threading
import time

import duckdb
import pytest
from fastapi.testclient import TestClient

from webapp.backend.main import create_app

GOOD = "id,name,state\n1, Ana ,tx\n2,Ben,il\n"
STG = "select id, trim(name) as name, upper(state) as state\nfrom {{ ref('customers') }}\n"


class Studio:
    def __init__(self, root):
        self.root = root
        (root / "dbt_project.yml").write_text('name: studio\nversion: "1.0"\nprofile: studio\n')
        (root / "profiles.yml").write_text(
            "studio:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: ./warehouse.duckdb\n")
        self.write("models/stg_customers.sql", STG)
        self.write("seeds/customers.csv", GOOD)
        self.open()

    def open(self):
        self.app = create_app(self.root)
        self.http = TestClient(self.app, base_url="http://127.0.0.1")

    @classmethod
    def reopen(cls, root):
        """An existing project folder, left as it is."""
        studio = cls.__new__(cls)
        studio.root = root
        studio.open()
        return studio

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(exist_ok=True)
        target.write_text(text, "utf-8")

    def upload(self, text, overwrite=True):
        return self.http.post("/api/seeds", files={"file": ("customers.csv", text)}, data={"overwrite": overwrite})

    def build(self, full_refresh=False):
        assert self.http.post("/api/build", json={"full_refresh": full_refresh}).status_code == 202
        return self.wait()

    def wait(self):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            run = self.http.get("/api/build").json()
            if run["state"] == "done":
                return run
            time.sleep(0.05)
        raise AssertionError("dbt didn't finish")


@pytest.fixture
def studio(tmp_path):
    return Studio(tmp_path)


def by_name(run):
    return {r["name"]: r for r in run["results"]}


def test_build_then_preview_leaves_file_closed(studio):
    run = studio.build()
    assert run["ok"] and not run["problems"]
    page = studio.http.get("/api/preview/model.studio.stg_customers").json()
    assert page["columns"] == ["id", "name", "state"]
    assert page["rows"] == [[1, "Ana", "TX"], [2, "Ben", "IL"]]
    # Only possible if nothing still has the file open.
    (studio.root / "warehouse.duckdb").rename(studio.root / "moved.duckdb")


def test_changed_columns_offer_rebuild_which_works(studio):
    studio.build()
    assert studio.upload("id,name,state,age\n1,Ana,tx,5\n").json()["columns_changed"] is True
    run = studio.build()
    seed = by_name(run)["customers"]
    assert not run["ok"] and "columns in this CSV have changed" in seed["problem"]["title"]
    assert "3 columns" in seed["problem"]["explanation"] and "now has 4" in seed["problem"]["explanation"]
    assert seed["problem"]["action"] == "full_refresh"
    assert by_name(run)["stg_customers"]["blocked_by"] == ["customers"]
    assert not run["problems"]
    assert studio.build(full_refresh=True)["ok"]


def test_changed_type(studio):
    studio.build()
    studio.upload("id,name,state\nabc,Ana,tx\n")
    found = by_name(studio.build())["customers"]["problem"]
    assert "“id”" in found["title"] and "whole numbers" in found["explanation"] and "line 2" in found["explanation"]
    assert found["action"] == "full_refresh"


def test_failure_missing_from_run_results(studio):
    studio.write("seeds/customers.csv", "id,name,state\n1,Ana,tx\n2,Ben,il,x,y\n")
    run = studio.build()
    assert "Line 3" in by_name(run)["customers"]["problem"]["title"]
    assert by_name(run)["stg_customers"]["blocked_by"] == ["customers"]
    assert not run["problems"]


@pytest.mark.parametrize("sql, title", [
    ("select nme from {{ ref('customers') }}", "no column called “nme”"),
    ("selec 1 as x", "near “selec”"),
    ("select * from {{ ref('nope') }}", "called “nope”"),
    ("{{ config(materialized='table') }} select cast(name as integer) x from {{ ref('customers') }}",
     "“Ana” can't be turned into a whole number"),
])
def test_bad_model(studio, sql, title):
    studio.write("models/bad.sql", sql)
    run = studio.build()
    assert title in by_name(run)["bad"]["problem"]["title"]
    assert not run["ok"] and not run["problems"]


@pytest.mark.parametrize("path, text, title", [
    ("models/s.yml", "models:\n  - name: [oops\n", "settings file"),
    ("models/bad.sql", "select {{ foo( }}", "its dbt code"),
    ("seeds/stg_customers.csv", "id\n1\n", "same name"),
])
def test_project_problem_does_not_show_old_results(studio, path, text, title):
    assert studio.build()["results"]
    studio.write(path, text)
    run = studio.build()
    assert not run["ok"] and not any(r["status"] == "success" for r in run["results"])
    assert any(title in p["title"] for p in run["problems"])


def test_data_tests_are_explained(studio):
    studio.write("models/s.yml", """
models:
  - name: stg_customers
    columns:
      - name: id
        data_tests: [unique, not_null]
      - name: state
        data_tests:
          - accepted_values: {arguments: {values: [TX, IL]}}
""")
    studio.write("seeds/customers.csv", "id,name,state\n1,Ana,tx\n1,Ben,zz\n")
    titles = [r["problem"]["title"] for r in studio.build()["results"] if r["problem"]]
    assert sorted(titles) == ["“id” in stg_customers has duplicates", "“state” in stg_customers has unexpected values"]


def test_database_open_elsewhere(studio):
    studio.build()
    with duckdb.connect(str(studio.root / "warehouse.duckdb")):
        run = studio.build()
    assert any("in use" in p["title"] for p in run["problems"] + [r["problem"] for r in run["results"] if r["problem"]])


def test_everything_else_waits_for_a_build(studio):
    studio.build()
    studio.http.post("/api/build", json={})
    assert studio.http.post("/api/build", json={}).status_code == 409
    assert studio.http.get("/api/preview/seed.studio.customers").status_code == 409
    assert studio.upload(GOOD).status_code == 409
    assert studio.wait()["ok"]


def test_build_waits_for_a_preview(studio):
    lock = studio.app.state.runner.lock
    lock.acquire()
    threading.Timer(0.3, lock.release).start()
    assert studio.build()["ok"]


def test_missing_dbt_is_reported_and_unlocks(studio, tmp_path):
    studio.app.state.runner.dbt = tmp_path / "nope.exe"
    assert studio.build()["problems"][0]["title"] == "dbt couldn't be run"
    assert studio.upload(GOOD).status_code == 200


def test_other_websites_are_refused(studio):
    evil = {"origin": "https://evil.example"}
    assert studio.http.post("/api/build", json={}, headers=evil).status_code == 403
    assert studio.http.get("/api/project", headers={"host": "evil.example"}).status_code == 400


def test_scripts_are_served_as_javascript():
    assert mimetypes.guess_type("index.js")[0] == "text/javascript"


def test_last_result_survives_a_restart(studio):
    run = studio.build()
    again = TestClient(create_app(studio.root), base_url="http://127.0.0.1")
    assert again.get("/api/build").json() == run


@pytest.mark.parametrize("saved", ["{", "[]", '{"version": 0, "state": "done"}'])
def test_unusable_saved_result_is_ignored(tmp_path, saved):
    (tmp_path / ".studio").mkdir()
    (tmp_path / ".studio" / "last_build.json").write_text(saved)
    again = TestClient(create_app(tmp_path), base_url="http://127.0.0.1")
    assert again.get("/api/build").json() == {"state": "none"}


def test_undo_is_blocked_during_a_build(studio):
    studio.upload("id,name,state\n9,Zed,ca\n")
    studio.http.post("/api/build", json={})
    assert studio.http.post("/api/seeds/customers/swap").status_code == 409
    studio.wait()
    assert studio.http.post("/api/seeds/customers/swap").json()["action"] == "undo"
    assert studio.http.get("/api/project").json()["seeds"][0]["other_version"] == "redo"


def test_sql_advice_comes_second(studio):
    studio.write("models/bad.sql", "select nme from {{ ref('customers') }}")
    found = by_name(studio.build())["bad"]["problem"]
    assert "CSV" in found["fix"] and "model" in found["sql"]


def test_excel_upload_builds(studio):
    from .test_excel import book

    data = book(("People", [["id", "name", "state"], [1, " Ana ", "tx"]]), ("Zips", [["zip", "day"], ["00501", "2026-01-02"]]))
    def send(**form):
        return studio.http.post("/api/seeds", files={"file": ("My book.xlsx", data)}, data=form)
    asked = send()
    assert asked.status_code == 409 and asked.json()["sheets"] == ["People", "Zips"]
    saved = send(sheet="Zips").json()
    assert saved["name"] == "My_book_Zips" and saved["number_codes"] == ["zip"]
    assert send(sheet="Zips").json()["exists"] == "My_book_Zips"
    assert studio.build()["ok"]
    page = studio.http.get("/api/preview/seed.studio.My_book_Zips").json()
    assert page["columns"] == ["zip", "day"]
    # dbt drops the zeros unless the column is kept as text.
    assert page["rows"] == [[501, "2026-01-02"]]


def codes(studio):
    return studio.http.get("/api/preview/seed.studio.codes").json()["rows"]


def keep(studio, *columns):
    return studio.http.post("/api/seeds/codes/text", json={"columns": columns})


def test_keep_as_text_before_the_first_build(studio):
    studio.write("seeds/codes.csv", "Zip Code,n\n00501,1\n")
    assert keep(studio, "zip code").json()["needs_rebuild"] is False
    run = studio.build()
    assert run["ok"] and by_name(run)["codes"]["status"] == "success" and codes(studio) == [["00501", 1]]


def test_lost_zeros_are_flagged_until_rebuilt(studio):
    studio.write("seeds/codes.csv", "zip,n\n00501,1\n")
    first = by_name(studio.build())["codes"]
    assert first["status"] == "warn" and first["can_preview"]
    assert first["problem"]["action"] == "keep_text" and first["problem"]["columns"] == ["zip"]
    assert keep(studio, "zip").json()["needs_rebuild"] is True
    # dbt calls this build a success, but the old number column is still there.
    second = by_name(studio.build())["codes"]
    assert second["status"] == "warn" and second["problem"]["action"] == "full_refresh"
    assert codes(studio) == [[501, 1]]
    assert by_name(studio.build(full_refresh=True))["codes"]["status"] == "success"
    assert codes(studio) == [["00501", 1]]


def test_text_column_missing_from_new_file(studio):
    studio.write("seeds/codes.csv", "zip,n\n00501,1\n")
    keep(studio, "zip")
    studio.write("seeds/codes.csv", "postcode,n\n5,1\n")
    run = studio.build()
    assert run["ok"] and any("no longer in the CSV" in p["title"] for p in run["problems"])


def test_page_title(studio):
    title = lambda: studio.http.get("/api/project").json()["title"]
    assert title() == "studio"
    studio.write("dbt_studio/title.txt", "\ufeff My  Café \n")
    assert title() == "My Café"
    studio.write("dbt_studio/title.txt", " \n")
    assert title() == "studio"


def test_bad_project_name_is_explained(studio):
    name = "My dbt Project"
    studio.write("dbt_project.yml", f'name: {name}\nversion: "1.0"\nprofile: studio\n')
    run = studio.build()
    assert not run["ok"]
    assert [p["title"] for p in run["problems"]] == [f"dbt can't use the project name “{name}”"], run["problems"]
    assert "name: my_dbt_project." in run["problems"][0]["fix"]
