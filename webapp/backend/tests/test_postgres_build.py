"""Building in Postgres with dbt Core. Skipped without a throwaway server (see test_postgres.py) and dbt Core."""
import json
from urllib.parse import urlsplit

import duckdb
import psycopg
import pytest

from webapp.backend import postgres_build
from webapp.backend.errors import explain

from .test_calculations import column, label, maths, number, text
from .test_dbt import Studio, by_name
from .test_postgres import SECRET, SERVER, add, detail, passwords, server  # noqa: F401  (fixtures)

needs_core = pytest.mark.skipif(not SERVER or not postgres_build.installed(), reason="Needs a test server and dbt Core")
WRITER = "w'riter pass"
API = "/api/postgres-build"


@pytest.fixture(scope="module")
def writer(server):  # noqa: F811
    """A login that can only change the schema "analytics"."""
    name = server["database"] + "_writer"
    with psycopg.connect(SERVER, dbname=server["database"], autocommit=True) as db:
        db.execute(f"""create role {name} login password '{WRITER.replace("'", "''")}';
            create schema analytics authorization {name}; create schema crowded; grant all on schema crowded to {name}; create table crowded.theirs (id int);
            grant usage on schema shop to {name}; grant select on shop.orders, shop.one to {name};
            grant usage on schema analytics to {server["user"]};
            alter default privileges for role {name} in schema analytics grant select on tables to {server["user"]}""")
        yield {"user": name, "password": WRITER, "db_schema": "analytics"}
        db.execute(f"drop owned by {name} cascade; drop role {name}")


@pytest.fixture
def app(tmp_path, server, writer):  # noqa: F811
    app = Studio(tmp_path)
    app.http.post("/api/postgres", json=server)
    return app


def build(app, full_refresh=False):
    response = app.http.post(API, json={"full_refresh": full_refresh})
    assert response.status_code == 202, response.text
    import time
    for _ in range(1200):
        run = app.http.get(API).json()
        if run["state"] == "done":
            return run
        time.sleep(0.05)
    raise AssertionError("dbt didn't finish")


def rows(server, sql):  # noqa: F811
    """As the login that reports use."""
    with psycopg.connect(host=server["host"], port=server["port"], dbname=server["database"], user=server["user"], password=SECRET) as db:
        return db.execute(sql).fetchall()


@needs_core
def test_build_reads_the_real_table(app, server, writer):  # noqa: F811
    assert "first" in detail(app.http.post(API, json={}))
    assert app.http.post(f"{API}/setup", json=writer).json()["target"]["db_schema"] == "analytics"
    add(app, rows=1)  # only a part is copied here
    app.http.post("/api/models", json={"source": "source.shop.orders", "name": "report", "columns": [{"source": "id", "name": "id"}, {"source": "state", "name": "state"}]})
    local = app.build()
    done = build(app)
    assert done["ok"], done["log"]
    assert rows(server, "select * from analytics.report order by id") == [(1, "new"), (2, "sent"), (3, None), (4, "sent")]
    assert not any(r["can_preview"] for r in done["results"])
    assert app.http.get("/api/build").json() == local, "the result of the build in DuckDB was replaced"
    assert app.http.get("/api/preview/model.studio.report").json()["rows"] == [[1, "new"]]
    assert WRITER not in json.dumps(done)
    for file in (p for p in app.root.rglob("*") if p.is_file()):
        assert WRITER.encode() not in file.read_bytes(), file
    assert not (postgres_build.ROOT / "deploy/.user.yml").exists() and app.http.post("/api/seeds/customers/swap").status_code == 400
    again = Studio.reopen(app.root)
    assert again.http.get(API).json() == done, "it's remembered after a restart"


@needs_core
def test_calculations_give_the_same_answers(app, server, writer):  # noqa: F811
    app.http.post(f"{API}/setup", json=writer)
    add(app)
    calculations = [
        maths("half", column("id"), "divide", number("2")),
        maths("over", column("amount"), "divide", column("rate")),
        maths("less", column("id"), "subtract", number("1")),
        maths("zero", column("amount"), "divide", column("less", "calc")),
        maths("owed", column("amount"), "multiply", column("rate")),
        maths("exact", column("amount"), "multiply", number("1.123456")),
        maths("long", column("exact", "calc"), "multiply", number("1.12345678")),
        maths("huge", column("id"), "multiply", number("2000000000")),
        maths("minus", column("id"), "subtract", number("-3")),
        maths("part", column("amount"), "multiply", number("-.5")),
        label("size", ("amount", "main", "more", "100", "Large"), otherwise="Small"),
        label("status", ("state", "main", "is_not", "new", "It's moving"), ("amount", "main", "blank", "", "No amount"), otherwise="New"),
        label("early", ("day", "main", "less", "2026-02-01", "Early"), ("paid", "main", "true", "", "Paid"), otherwise="Late"),
        text("words", column("customer"), column("state"), column("amount"), column("day"), column("paid"), column("half", "calc"), separator=" - "),
    ]
    saved = app.http.post("/api/models", json={"source": "source.shop.orders", "name": "worked_out", "calculations": calculations, "columns": [
        {"source": "id", "name": "id"}, {"source": "rate", "name": "whole", "decimals": 0}, {"source": "amount", "name": "tenths", "decimals": 1},
        *({"table": "calc", "source": c["id"], "name": c["id"]} for c in calculations),
        *({"table": "calc", "source": c, "name": f"{c}_2", "decimals": 2} for c in ("half", "over", "owed", "exact", "long"))]})
    assert saved.status_code == 201, saved.text
    summary = app.http.post("/api/models", json={"source": "source.shop.orders", "name": "by_size", "calculations": calculations, "summary": True,
        "filters": [{"table": "calc", "column": "huge", "op": "at_least", "value": "4000000000"}], "count_name": "n", "columns": [
            {"table": "calc", "source": "size", "name": "size"}, {"table": "calc", "source": "exact", "name": "total", "total": "sum"},
            {"source": "rate", "name": "rate", "total": "average", "decimals": 1}, {"source": "id", "name": "ids", "total": "sum"},
            {"table": "total", "source": "t1", "name": "each", "decimals": 2}, {"table": "total", "source": "t2", "name": "share"}],
        "totals": [maths("t1", column("exact", "calc"), "divide", column("id")), maths("t2", column("rate"), "divide", {"table": "count", "column": "rows"})]})
    assert summary.status_code == 201, summary.text
    assert app.build()["ok"]
    add(app, "one")
    several = app.http.post("/api/models", json={"source": "source.shop.orders", "name": "three_tables",
        "join": {"source": "model.studio.worked_out", "left": "id", "right": "id"},
        "more": [{"id": "join2", "source": "source.shop.one", "to": "join", "left": "size", "right": "only_column"}],
        "calculations": [maths("c1", column("amount"), "multiply", column("half", "join"))],
        "columns": [{"source": "id", "name": "id"}, {"table": "calc", "source": "c1", "name": "c1", "decimals": 2},
                    {"table": "join", "source": "words", "name": "words"}, {"table": "join2", "source": "only_column", "name": "other"}]})
    assert several.status_code == 201, several.text
    assert app.build()["ok"]
    done = build(app)
    assert done["ok"], done["log"]
    for name in ("worked_out", "by_size", "three_tables"):
        with duckdb.connect(str(app.root / "warehouse.duckdb"), read_only=True) as here:
            local = here.execute(f"select * from {name} order by 1").fetchall()
        real = rows(server, f"select * from analytics.{name} order by 1")
        assert len(local) == len(real) > 1
        for mine, theirs in zip(sorted(local, key=str), sorted(real, key=str)):
            for a, b in zip(mine, theirs, strict=True):
                same = a == b if a is None or b is None or isinstance(a, str) else float(a) == pytest.approx(float(b), rel=1e-12)
                assert same, (name, mine, theirs)


@needs_core
def test_problems_and_failing_rows(app, writer):
    app.http.post(f"{API}/setup", json=writer)
    app.write("seeds/people.csv", "id,Name\n1,a\n2,\n2,c\n")
    app.write("models/people.yml", "seeds:\n- name: people\n  columns:\n  - name: id\n    data_tests: [unique]\n  - name: Name\n    quote: true\n    data_tests: [not_null]\n")
    app.write("models/a_column.sql", "select nope from {{ ref('customers') }}")
    app.write("models/a_table.sql", "select * from shop.nowhere")
    app.write("models/a_secret.sql", "select * from hidden.secret")
    app.write("models/a_value.sql", "{{ config(materialized='table') }} select cast(name as int) as n from {{ ref('customers') }}")
    app.write("models/a_function.sql", "select strftime(current_date, '%Y') as y")
    found = by_name(build(app))
    titles = {name: r["problem"]["title"] for name, r in found.items() if r["problem"]}
    assert "no column called “nope”" in titles["a_column"] and "“shop.nowhere” doesn't exist" in titles["a_table"]
    assert "isn't allowed" in titles["a_secret"] and "a whole number" in titles["a_value"] and "doesn't work on Postgres" in titles["a_function"]
    unique, blank = (next(r for r in found.values() if r["type"] == "test" and r["name"].startswith(k)) for k in ("unique", "not_null"))
    assert unique["can_show"] and "duplicates" in unique["problem"]["title"]
    shown = app.http.get(f"{API}/failures/{unique['id']}").json()
    assert (shown["total"], shown["column"], shown["rows"]) == (2, "id", [[2, None], [2, "c"]])
    assert app.http.get(f"{API}/failures/{blank['id']}").json()["rows"] == [[2, None]]


@needs_core
def test_changed_columns_and_broken_settings(app, writer):
    app.http.post(f"{API}/setup", json=writer)
    app.write("seeds/changing.csv", "id\n1\n")
    assert build(app)["ok"]
    app.write("seeds/changing.csv", "id,more\n1,x\n")
    found = by_name(build(app))["changing"]["problem"]
    assert "columns in this CSV have changed" in found["title"] and found["action"] == "full_refresh"
    assert build(app, full_refresh=True)["ok"]
    app.write("models/broken.yml", "a: [b")
    run = build(app)
    assert not run["ok"] and len(run["problems"]) == 1 and "formatting mistake" in run["problems"][0]["title"]


@needs_core
def test_unsafe_places_are_refused(app, server, writer):  # noqa: F811
    def refused(**change):
        return detail(app.http.post(f"{API}/setup", json={**writer, **change}))
    admin = urlsplit(SERVER)
    assert "administrator" in refused(user=admin.username, password=admin.password)
    assert "isn't right" in refused(password="wrong")
    assert "that “" in refused(db_schema="nowhere") and "can build in" in refused(db_schema="hidden")
    assert "someone else, such as “theirs”" in refused(db_schema="crowded")
    add(app)
    assert "tables you start from" in refused(db_schema="shop")
    assert app.http.get("/api/project").json()["postgres_build"]["target"] is None
    assert app.http.post(f"{API}/setup", json=writer).status_code == 200
    assert app.http.post(f"{API}/setup", json={**writer, "password": ""}).status_code == 200, "a saved password is used"
    add(app, "Order Lines")
    assert "isn't allowed to read “shop.Order Lines”" in detail(app.http.post(API, json={})), "checked again before each build"
    assert app.http.get(API).json() == {"state": "none"}


@needs_core
def test_one_build_at_a_time(app, writer):
    app.http.post(f"{API}/setup", json=writer)
    app.http.post(API, json={})
    assert app.http.post("/api/build", json={}).status_code == 409 and app.http.post("/api/publish", json={"title": "abc", "items": [], "version": ""}).status_code == 409
    assert app.upload("id\n1\n").status_code == 409
    build_done = app.app.state.in_postgres
    while build_done.building:
        pass
    assert app.build()["ok"]


@pytest.mark.parametrize("message, title", [
    ('column "x" of relation "s" does not exist', "columns in this CSV"), ('column t.x does not exist', "“t.x”"),
    ('operator does not exist: text > integer', "doesn't work on Postgres"), ('permission denied for schema hidden', "“hidden”"),
])
def test_wording(message, title):
    assert title in explain(message)["title"]
