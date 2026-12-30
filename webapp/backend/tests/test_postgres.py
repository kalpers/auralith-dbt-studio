"""Tables from Postgres, with a real server.

Set DBT_STUDIO_TEST_POSTGRES to the address of a throwaway one, such as
postgresql://postgres:temporary@127.0.0.1:55432/postgres. Without it, most of these are skipped.
"""
import os
import subprocess
import sys
import uuid
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import duckdb
import keyring
import psycopg
import pytest
import yaml
from keyring.errors import NoKeyringError

from webapp.backend import postgres, publish, sources
from webapp.backend.project import Project

from .test_dbt import Studio, by_name

SERVER = os.environ.get("DBT_STUDIO_TEST_POSTGRES")
needs_server = pytest.mark.skipif(not SERVER, reason="DBT_STUDIO_TEST_POSTGRES isn't set")
SECRET = "p@ss 'word/:%"
SCRIPT = Path(__file__).resolve().parents[3] / "deploy" / "empty_sources.py"


@pytest.fixture(autouse=True)
def passwords(monkeypatch):
    """Never the computer's real password store."""
    kept = {}
    monkeypatch.setattr(postgres, "_session", {})
    monkeypatch.setattr(keyring, "set_password", lambda service, user, password: kept.update({user: password}))
    monkeypatch.setattr(keyring, "get_password", lambda service, user: kept.get(user))
    monkeypatch.setattr(keyring, "delete_password", lambda service, user: kept.pop(user, None))
    return kept


@pytest.fixture(scope="module")
def server():
    """A database of its own, with a login that can only read."""
    name = f"studio_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(SERVER, autocommit=True) as admin:
        admin.execute(f"create database {name}")
        admin.execute(f"create role {name} login password '{SECRET.replace(chr(39), chr(39) * 2)}'")
        with psycopg.connect(SERVER, dbname=name, autocommit=True) as db:
            db.execute(f"""
                create schema shop; create schema hidden; create table hidden.secret (id int);
                create type shop.state as enum ('new', 'sent');
                create domain shop.money2 as numeric(8,2);
                create table shop.orders (id int primary key, customer text, state shop.state, amount numeric(12,2), rate numeric,
                    price shop.money2, made timestamptz, day date, paid boolean, code char(5), key uuid, extra jsonb, "Mixed Name" varchar(20), tags text[]);
                insert into shop.orders values
                    (1, ' Ana ', 'new', 10.50, 1.25, 3.10, '2026-01-31 23:30-05', '2026-01-31', true, 'ab', '00000000-0000-0000-0000-000000000001', '{{"a": 1}}', 'x', '{{a,b}}'),
                    (2, '', 'sent', 99999999.99, 0.1, null, '2026-02-01 00:10+00', '2026-02-01', false, 'abcde', null, null, null, null),
                    (3, null, null, null, null, null, null, null, null, null, null, null, E'line\\none, "two"', null),
                    (4, '\\N', 'sent', -1, 3, 1, '2026-02-28 12:00+00', '2026-02-28', true, 'z', null, '[]', '', '{{}}');
                create table shop."Order Lines" (order_id int, sku text); insert into shop."Order Lines" values (1, 'A'), (1, 'B'), (2, 'A');
                create table shop.one (only_column text); insert into shop.one values (null), (''), ('a');
                create view shop.paid as select id from shop.orders where paid;
                create table shop.twice (a int, "A" int);
                grant usage on schema shop to {name}; grant select on all tables in schema shop to {name};
                analyze""")
        yield {"host": urlsplit(SERVER).hostname, "port": urlsplit(SERVER).port, "database": name, "user": name, "password": SECRET}
        admin.execute(f"drop database {name} with (force)")
        admin.execute(f"drop role {name}")


@pytest.fixture
def app(tmp_path, server):
    app = Studio(tmp_path)
    assert app.http.post("/api/postgres", json=server).status_code == 200
    return app


def add(app, table="orders", rows=100, schema="shop"):
    return app.http.post("/api/tables", json={"in_schema": schema, "name": table, "rows": rows})


def tables(app):
    return {t["name"]: t for t in app.http.get("/api/project").json()["database_tables"]}


def stored(app, sql):
    with duckdb.connect(str(app.root / "warehouse.duckdb"), read_only=True) as db:
        return db.execute(sql).fetchall()


def detail(response, status=400):
    assert response.status_code == status, response.text
    return response.json()["detail"]


@needs_server
def test_password_is_only_in_the_password_store(app, server, passwords):
    shown = app.http.get("/api/project")
    assert shown.json()["postgres"] == {**{k: v for k, v in server.items() if k != "password"}, "encrypt": True}
    assert list(passwords.values()) == [SECRET] and "word/" not in shown.text
    for file in (p for p in app.root.rglob("*") if p.is_file()):
        assert b"word/" not in file.read_bytes(), file
    postgres._session.clear()  # as after a restart
    assert add(app).status_code == 201
    # Not typed again, and only for the same address.
    assert app.http.post("/api/postgres", json={**server, "password": ""}).status_code == 200
    assert "isn't right" in detail(app.http.post("/api/postgres", json={**server, "user": "postgres", "password": ""}))
    app.http.post("/api/postgres/forget")
    assert passwords == {} and app.http.get("/api/project").json()["postgres"] is None
    assert "Connect to a Postgres" in detail(app.http.get("/api/postgres/tables"))


@needs_server
def test_without_a_password_store_it_works_until_restart(app, server, monkeypatch):
    def none(*_):
        raise NoKeyringError
    for name in ("set_password", "get_password", "delete_password"):
        monkeypatch.setattr(keyring, name, none)
    assert app.http.post("/api/postgres", json=server).json()["remembered"] is False
    assert add(app).status_code == 201


@needs_server
@pytest.mark.parametrize("change, expected", [
    ({"password": "wrong"}, "user name or password"), ({"database": "nowhere"}, "no database called"),
    ({"port": 1}, "didn't answer"), ({"host": "no-such-server.invalid"}, "No server called"), ({"host": " "}, "Fill in"),
    ({"host": "a/b"}, "should be a name"),
])
def test_connection_problems(app, server, change, expected):
    message = detail(app.http.post("/api/postgres", json={**server, **change}))
    assert expected in message and "word/" not in message
    assert app.http.get("/api/project").json()["postgres"]["host"] == server["host"], "the working connection was lost"


@needs_server
def test_login_that_can_write_gets_a_warning_but_never_writes(app, server):
    admin = urlsplit(SERVER)
    login = {**server, "user": admin.username, "password": admin.password}
    assert app.http.post("/api/postgres", json=server).json()["can_write"] is False
    assert app.http.post("/api/postgres", json=login).json()["can_write"] is True
    with postgres._database(Project(app.root)) as db, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        db.execute("create table shop.oops (id int)")


@needs_server
def test_lists_only_what_the_login_can_read(app):
    found = {f"{t['schema']}.{t['name']}": t for t in app.http.get("/api/postgres/tables").json()}
    assert set(found) == {"shop.orders", "shop.Order Lines", "shop.one", "shop.paid", "shop.twice"}
    assert found["shop.orders"]["rows"] == 4 and found["shop.paid"]["view"] and not found["shop.orders"]["added"]
    add(app)
    assert {t["name"] for t in app.http.get("/api/postgres/tables").json() if t["added"]} == {"orders"}


@needs_server
def test_copy_keeps_every_value(app):
    # The first thing in a new project, so there is no DuckDB file yet. dbt must be able to open the one made here.
    assert add(app).json()["rows"] == 4
    assert stored(app, 'select id, customer, state, amount, rate, price, day, paid, code, key, extra, "Mixed Name", tags from shop.orders order by id')[2:] == [
        (3, None, None, None, None, None, None, None, None, None, None, 'line\none, "two"', None),
        (4, "\\N", "sent", -1, 3.0, 1, date(2026, 2, 28), True, "z", None, "[]", "", "{}")]
    assert stored(app, "select customer, rate, code, key from shop.orders order by id")[:2] == [
        (" Ana ", 1.25, "ab", "00000000-0000-0000-0000-000000000001"), ("", 0.1, "abcde", None)]
    add(app, "one")
    assert stored(app, "select only_column from shop.one") == [(None,), ("",), ("a",)]
    assert app.build()["ok"]
    assert not list((app.root / ".studio").glob("copy-*")), "downloaded rows were left behind"


@needs_server
def test_row_limit_and_refresh(app, server):
    part = add(app, rows=3).json()
    assert (part["rows"], part["partial"]) == (3, True)
    file = app.root / "models/_source_shop.orders.yml"
    before = file.read_bytes()
    assert app.http.post("/api/tables/shop.orders/refresh", json={"rows": 4}).json()["partial"] is False
    assert app.http.post("/api/tables/shop.orders/refresh", json={"rows": None}).json()["rows"] == 4
    assert file.read_bytes() == before and tables(app)["shop.orders"]["copy"]["limit"] is None
    assert "at least one" in detail(add(app, rows=0))
    # A description added by hand stays when the columns change.
    text = yaml.safe_load(file.read_text("utf-8"))
    text["sources"][0]["tables"][0]["columns"][0]["description"] = "The number on the invoice"
    text["sources"][0]["tables"][0]["columns"].pop()
    file.write_text(yaml.safe_dump(text), "utf-8")
    app.http.post("/api/tables/shop.orders/refresh", json={})
    columns = yaml.safe_load(file.read_text("utf-8"))["sources"][0]["tables"][0]["columns"]
    assert columns[0]["description"] == "The number on the invoice" and columns[-1] == {"name": "tags", "data_type": "text[]"}


@needs_server
def test_refused_tables_leave_nothing_behind(app):
    app.build()
    assert "differ only in capitals" in detail(add(app, "twice"))
    assert "isn't in the database" in detail(add(app, "nothing"))
    assert "special characters" in detail(add(app, "../../x"))
    assert "special characters" in detail(add(app, "a.b"))
    assert "dbt uses that name" in detail(add(app, "customers", schema="main"))
    assert tables(app) == {} and not list((app.root / "models").glob("_source_*"))
    assert detail(app.http.post("/api/tables/shop.orders/refresh", json={})) == "That table isn't in the project."


@needs_server
def test_nothing_is_copied_during_a_build(app):
    app.http.post("/api/build", json={})
    assert "build is running" in detail(add(app), 409)
    assert app.wait()["ok"] and tables(app) == {}


MODEL = {
    "source": "source.shop.orders", "name": "order_report",
    "columns": [{"source": c, "name": n, **more} for c, n, more in [
        ("id", "id", {"not_null": True}), ("customer", "customer", {"trim": True, "case": "upper"}),
        ("state", "state", {"accepted": ["new", "sent"]}), ("amount", "amount", {}), ("rate", "rate", {}), ("price", "price", {}),
        ("made", "made", {}), ("day", "day", {}), ("paid", "paid", {}), ("code", "code", {"trim": True}), ("key", "key", {}),
        ("extra", "extra", {}), ("Mixed Name", "mixed_name", {}), ("tags", "tags", {})]]
    + [{"source": "sku", "name": "sku", "table": "join"}],
    "join": {"source": "source.shop.Order Lines", "left": "id", "right": "order_id", "keep": "all"},
    "filters": [{"column": "state", "op": "is_not", "value": "Lost"}, {"column": "made", "op": "is_not", "value": "2020-01-01"}],
}
MONTHS = {
    "source": "source.shop.orders", "name": "by_month", "summary": True, "count_name": "orders",
    "columns": [{"source": "made", "name": "month", "period": "month"}, {"source": "amount", "name": "total", "total": "sum"},
                {"source": "state", "name": "states", "total": "distinct"}],
}


@needs_server
def test_models_give_the_same_answer_here_and_on_postgres(app, server, tmp_path):
    """The SQL the app writes runs on both. The values are compared as text."""
    add(app), add(app, "Order Lines")
    for model in (MODEL, MONTHS):
        shown = app.http.post("/api/models/preview", json=model)
        assert shown.status_code == 200, shown.text
        assert app.http.post("/api/models", json=model).status_code == 201
    run = app.build()
    assert run["ok"], [(r["name"], r["problem"]) for r in run["results"] if r["problem"]]
    order = {"order_report": "id, sku nulls last", "by_month": "month nulls last"}
    with psycopg.connect(host=server["host"], port=server["port"], dbname=server["database"], user=server["user"], password=SECRET,
                         options="-c timezone=Asia/Tokyo") as db:  # a server in another time zone
        for name, by in order.items():
            text = (app.root / f"models/{name}.sql").read_text("utf-8")
            for table in ("orders", "Order Lines"):
                text = text.replace("{{ source('shop', '" + table + "') }}", f'shop."{table}"')
            assert "{{" not in text
            theirs = db.execute(f"select * from ({text}) as x order by {by}").fetchall()
            ours = stored(app, f"select * from {name} order by {by}")
            same = lambda v: float(v) if type(v).__name__ in {"Decimal", "float", "int"} else v
            assert [[same(v) for v in row] for row in ours] == [[same(v) for v in row] for row in theirs]
    january = [r for r in stored(app, "select * from by_month order by month") if r[0] and r[0].month == 1]
    assert january == [], "31 January 23:30 in New York is already February in UTC"


@needs_server
def test_shown_as_used_and_protected(app):
    add(app), add(app, "Order Lines")
    app.http.post("/api/models", json=MODEL)
    for built in (False, True):
        assert tables(app)["shop.orders"]["used_by"] == ["order_report"]
        picture = {t["name"]: t for t in app.http.get("/api/lineage").json()}
        assert picture["shop.orders"]["type"] == "database table"
        assert picture["order_report"]["uses"] == ["shop.Order Lines", "shop.orders"]
        assert not [t for t in picture.values() if t["type"] in {"missing", "source"}]
        if not built:
            assert app.build()["ok"]
    assert app.http.get("/api/models").json()["models"][0]["source"] == "shop.orders and shop.Order Lines"
    assert app.http.get("/api/models/order_report").json()["source"] == "source.shop.orders"
    assert "used by order_report" in detail(app.http.post("/api/tables/shop.orders/delete"))
    app.http.post("/api/models/order_report/delete", json={"drop_table": True})
    assert app.http.post("/api/tables/shop.orders/delete").json() == {"name": "shop.orders"}
    assert set(tables(app)) == {"shop.Order Lines"} and stored(app, "select count(*) from duckdb_tables() where table_name = 'orders'") == [(0,)]
    assert "shop.orders" not in {t["name"] for t in app.http.get("/api/lineage").json()}
    assert "no longer in the project" in detail(app.http.get("/api/sources/source.shop.orders"))
    assert app.build()["ok"]


@needs_server
def test_table_and_model_with_the_same_name(app):
    add(app)
    first = {"source": "source.shop.orders", "name": "orders", "columns": [{"source": "id", "name": "id"}]}
    assert app.http.post("/api/models", json=first).status_code == 201
    assert app.build()["ok"]
    both = {"source": "source.shop.orders", "name": "pair", "columns": [{"source": "customer", "name": "customer"}],
            "join": {"source": "model.studio.orders", "left": "id", "right": "id"}}
    assert app.http.post("/api/models", json=both).status_code == 201
    assert app.build()["ok"] and stored(app, "select count(*) from pair") == [(4,)]


@needs_server
def test_someone_elses_table_without_a_copy(app):
    """After Get latest, the file is here but the rows aren't."""
    add(app)
    app.http.post("/api/models", json={**MONTHS})
    (app.root / "warehouse.duckdb").unlink()
    assert tables(app)["shop.orders"]["copy"] is None
    run = app.build()
    assert "Get copy" in by_name(run)["by_month"]["problem"]["fix"]
    assert "Get copy" in detail(app.http.get("/api/sources/source.shop.orders"))
    assert app.http.post("/api/tables/shop.orders/refresh", json={}).status_code == 200
    assert app.build()["ok"]


@needs_server
def test_empty_tables_for_github(app, tmp_path):
    """The check on GitHub: same project, no copies, on DuckDB."""
    add(app), add(app, "Order Lines")
    for model in (MODEL, MONTHS):
        app.http.post("/api/models", json=model)
    copied = stored(app, "select table_name, column_name, data_type from information_schema.columns where table_schema = 'shop' order by 1, ordinal_position")
    run = [sys.executable, "-c", f"import runpy, pathlib; runpy.run_path({str(SCRIPT)!r})['main']('duckdb', pathlib.Path({str(app.root)!r}))"]
    refused = subprocess.run(run, capture_output=True, text=True)
    assert refused.returncode and "already exists" in refused.stderr, "it must never touch a database that's in use"
    (app.root / "warehouse.duckdb").unlink()
    done = subprocess.run(run, capture_output=True, text=True)
    assert "Created 2 empty tables" in done.stdout, done.stderr
    assert stored(app, "select table_name, column_name, data_type from information_schema.columns where table_schema = 'shop' order by 1, ordinal_position") == copied
    assert app.build()["ok"]


def test_publishing_names_the_table():
    class Config:
        config = {}
    assert publish._item(Config, "models/_source_shop.Order Lines.yml", set()) == ("database table", "shop.Order Lines")
    assert publish._item(Config, "models/_source_shop.yml", {"source_shop"}) == ("model", "source_shop")


@pytest.mark.parametrize("postgres_type, kept", [
    ("numeric(12,2)", "decimal(12,2)"), ("numeric", "double"), ("numeric(50,2)", "double"), ("numeric(5,-2)", "double"), ("numeric[]", None),
    ("character varying(20)", "varchar"), ("timestamp(3) with time zone", "timestamptz"), ("integer[]", None), ("character(5)", None),
    ("text[]", None), ("shop.state", None), ("interval", None), ("numeric(12,2)[]", None), ("money", None),
])
def test_types(postgres_type, kept):
    assert sources.duckdb_type(postgres_type) == kept


def test_a_file_changed_by_hand_is_left_alone(tmp_path):
    studio = Studio(tmp_path)
    file = tmp_path / "models/_source_shop.orders.yml"
    file.write_text("sources: [oops", "utf-8")
    project = Project(tmp_path)
    assert sources.tables(project) == {}
    with pytest.raises(Exception, match="changed by hand"):
        sources.describe(project, "shop", "orders", {"id": "integer"})
    assert file.read_text("utf-8") == "sources: [oops"
