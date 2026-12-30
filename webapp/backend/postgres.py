"""Read tables from a Postgres database. Nothing here can write to it.

The address is kept in .studio/, which Git ignores. The password goes to the
computer's own password store (Credential Manager on Windows), never to a file.
"""
import json
import re
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import keyring
import psycopg
from keyring.errors import KeyringError
from psycopg import sql
from pydantic import BaseModel, Field

from . import sources
from .project import Project, ProjectError
from .seeds import write_file

SERVICE = "dbt Studio"
LOCAL = {"localhost", "127.0.0.1", "::1"}
ROWS = 100_000
_session: dict[str, str] = {}  # used when the computer has no password store
_copying = threading.Lock()


class Address(BaseModel):
    host: str
    port: int = Field(5432, ge=1, le=65535)
    database: str
    user: str
    encrypt: bool = True


class Login(Address):
    password: str = ""


# --- the connection ---

def connection(project: Project) -> dict | None:
    """What the page may know: everything but the password."""
    address = _address(project)
    return address.model_dump() if address else None


def connect(project: Project, login: Login) -> dict:
    """Try the login, and remember it only if it works."""
    address = Address(**{**login.model_dump(exclude={"password"}),
                         **{key: getattr(login, key).strip() for key in ("host", "database", "user")}})
    if not address.host or not address.database or not address.user:
        raise ProjectError("Fill in the server, database and user name.")
    if re.search(r"[/,\s]", address.host):
        raise ProjectError("The server should be a name or number, such as db.example.com or 127.0.0.1.")
    password = login.password or _password(address)
    with _open(address, password) as db:
        can_write = db.execute("""
            select (select rolsuper from pg_roles where rolname = current_user) or exists (
                select from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where c.relkind in ('r', 'p') and n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
                  and has_table_privilege(c.oid, 'insert, update, delete, truncate'))""").fetchone()[0]
    stored = _keep_password(address, password)
    write_file(_file(project), json.dumps(address.model_dump()).encode("utf-8"))
    return {**address.model_dump(), "can_write": can_write, "remembered": stored}


def forget(project: Project):
    address = _address(project)
    if address:
        _session.pop(_key(address), None)
        try:
            keyring.delete_password(SERVICE, _key(address))
        except KeyringError:
            pass  # it was never stored
    _file(project).unlink(missing_ok=True)


def _file(project: Project) -> Path:
    return project.private / "postgres.json"


def _address(project: Project) -> Address | None:
    try:
        return Address.model_validate_json(_file(project).read_text("utf-8"))
    except (OSError, ValueError):
        return None


def _key(address: Address) -> str:
    # The whole address, so a password is never sent to another server than the one it was typed for.
    return f"{address.user}@{address.host}:{address.port}/{address.database}"


def _keep_password(address: Address, password: str) -> bool:
    _session[_key(address)] = password
    try:
        keyring.set_password(SERVICE, _key(address), password)
        return keyring.get_password(SERVICE, _key(address)) == password
    except KeyringError:
        return False


def _password(address: Address) -> str:
    if _key(address) in _session:
        return _session[_key(address)]
    try:
        return keyring.get_password(SERVICE, _key(address)) or ""
    except KeyringError:
        return ""


@contextmanager
def _open(address: Address, password: str):
    try:
        with psycopg.connect(
            host=address.host, port=address.port, dbname=address.database, user=address.user, password=password,
            sslmode="prefer" if address.host.lower() in LOCAL or not address.encrypt else "require",
            connect_timeout=10, application_name="dbt Studio", client_encoding="UTF8",
            options="-c default_transaction_read_only=on -c statement_timeout=600000 -c timezone=UTC -c datestyle=ISO",
        ) as db:
            yield db
    except psycopg.Error as exc:
        raise ProjectError(explain(str(exc), address)) from None


@contextmanager
def _database(project: Project):
    address = _address(project)
    if not address:
        raise ProjectError("Connect to a Postgres database first.")
    with _open(address, _password(address)) as db:
        yield db


# --- its tables ---

def available(project: Project) -> list[dict]:
    """The tables and views this login can read."""
    with _database(project) as db:
        rows = db.execute("""
            select n.nspname, c.relname, c.relkind in ('v', 'm'), case when c.relkind = 'r' and c.reltuples >= 0 then c.reltuples::bigint end
            from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where c.relkind in ('r', 'p', 'v', 'm', 'f') and not c.relispartition
              and n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
              and has_schema_privilege(n.oid, 'usage') and has_table_privilege(c.oid, 'select')
            order by 1, 2""").fetchall()
    here = sources.tables(project)
    return [{"schema": schema, "name": name, "view": view, "rows": rows, "added": f"{schema}.{name}".lower() in here}
            for schema, name, view, rows in rows]


def copy(project: Project, exclusive, schema: str, table: str, rows: int | None) -> dict:
    """Copy a table here. `exclusive` is only held for the last step, so a slow network doesn't block the page."""
    if rows is not None and rows < 1:
        raise ProjectError("Copy at least one row.")
    sources.check_place(project, schema, table)
    if not _copying.acquire(blocking=False):
        raise ProjectError("Another table is being copied. Wait for that to finish.")
    try:
        project.private.mkdir(exist_ok=True)
        # The downloaded rows are deleted as soon as they are in DuckDB.
        with tempfile.TemporaryDirectory(dir=project.private, prefix="copy-") as folder:
            file = Path(folder) / "rows.csv"
            with _database(project) as db:
                columns = _columns(db, schema, table)
                fetched = _download(db, schema, table, columns, file, rows)
            with exclusive:
                stored = sources.load(project, schema, table, columns, file, fetched, rows)
                sources.describe(project, schema, table, columns)
                sources.remember(project, f"{schema}.{table}", stored)
    finally:
        _copying.release()
    return {"name": f"{schema}.{table}", **stored}


def refresh(project: Project, exclusive, name: str, rows: int | None) -> dict:
    found = sources.tables(project).get(name.lower())
    if not found:
        raise ProjectError("That table isn't in the project.")
    return copy(project, exclusive, found["schema"], found["table"], rows)


def _columns(db, schema: str, table: str) -> dict[str, str]:
    found = db.execute("""
        select a.attname, case when t.typtype = 'd' then format_type(t.typbasetype, t.typtypmod) else format_type(a.atttypid, a.atttypmod) end
        from pg_attribute a join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace join pg_type t on t.oid = a.atttypid
        where n.nspname = %s and c.relname = %s and a.attnum > 0 and not a.attisdropped order by a.attnum""", [schema, table]).fetchall()
    if not found:
        raise ProjectError(f"“{schema}.{table}” isn't in the database, or this login can't see it.")
    names = [name.lower() for name, _ in found]
    twice = next((n for n in names if names.count(n) > 1), None)
    if twice:
        raise ProjectError(f"“{schema}.{table}” has two columns called “{twice}” that differ only in capitals, so it can't be copied.")
    return dict(found)


def _download(db, schema: str, table: str, columns: dict[str, str], file: Path, rows: int | None) -> int:
    shown = sql.SQL(", ").join(
        sql.SQL("{}" if sources.duckdb_type(kind) else "cast({} as text)").format(sql.Identifier(name)) for name, kind in columns.items())
    # One row more than asked for shows whether there are more.
    limit = sql.SQL(" limit {}").format(sql.Literal(rows + 1)) if rows else sql.SQL("")
    query = sql.SQL("copy (select {}, 1 from {}{}) to stdout with (format csv, null '\\N')").format(shown, sql.Identifier(schema, table), limit)
    cursor = db.cursor()
    with file.open("wb") as out, cursor.copy(query) as stream:
        for part in stream:
            out.write(part)
    return cursor.rowcount


def explain(message: str, address: Address) -> str:
    place = f"{address.host}, port {address.port}"
    for pattern, text in (
        (r"password authentication failed|no password supplied|role \".*\" does not exist", "The user name or password isn't right."),
        (r"database \".*\" does not exist", f"There is no database called “{address.database}” on that server."),
        (r"could not translate host|getaddrinfo|failed to resolve host", f"No server called “{address.host}” was found. Check the spelling, and your internet or VPN connection."),
        (r"server does not support SSL", "That server doesn't offer an encrypted connection. Only untick “Require encryption” if you trust the network between you and it."),
        (r"no pg_hba\.conf entry|not permitted to log in|permission denied for database", "The server refused this computer or user. Ask whoever runs the database for access."),
        (r"permission denied", "This login isn't allowed to read that table. Ask whoever runs the database for access."),
        (r"statement timeout", "The database took more than 10 minutes. Copy fewer rows."),
        (r"refused|timeout|timed out|unreachable|server closed the connection|connection.*(lost|reset)", f"The database at {place} didn't answer. Check that it's running and that the address is right."),
    ):
        if re.search(pattern, message, re.I):
            return text
    return f"Postgres reported a problem: {message.strip()[:400]}"
