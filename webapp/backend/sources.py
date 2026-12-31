"""Tables from a shared Postgres database that models can start from.

Each one is a dbt source: a small file, models/_source_<schema>.<table>.yml, that names
the table and its columns. On this computer dbt finds a copy of the table in DuckDB,
under the same schema and name. In production the same SQL reads the real table.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import yaml

from .project import Project, ProjectError
from .seeds import write_file

PREFIX = "_source_"
NAME = re.compile(r"[\w\- ]+")  # used in a file name and in SQL, and a dot separates schema from table
END = "studio end of row"  # an extra column in the downloaded rows, because DuckDB skips a line with nothing else on it
# Postgres types that DuckDB treats the same way. Models read any other type as text.
SAME = {
    "smallint": "smallint", "integer": "integer", "bigint": "bigint", "real": "real", "double precision": "double",
    "boolean": "boolean", "date": "date", "text": "varchar", "character varying": "varchar",
    "timestamp without time zone": "timestamp", "timestamp with time zone": "timestamptz", "time without time zone": "time",
}


def duckdb_type(postgres: str) -> str | None:
    """None when there is no equal, so the values are kept as text."""
    number = re.fullmatch(r"numeric(?:\((\d+),(-?\d+)\))?", postgres)
    if number:
        fits = number[1] and 0 <= int(number[2]) <= int(number[1]) <= 38
        return f"decimal({number[1]},{number[2]})" if fits else "double"
    return SAME.get(re.sub(r"\(\d+\)", "", postgres))


def expression(postgres: str) -> str:
    """How a model reads a column so that it gets the same value here and in production."""
    kind = duckdb_type(postgres)
    if kind is None:
        return "cast({} as text)"
    # Which day a moment falls on depends on the time zone, so always use the same one.
    return "({} at time zone 'UTC')" if kind == "timestamptz" else "{}"


def quoted(*names: str) -> str:
    return ".".join('"' + n.replace('"', '""') + '"' for n in names)


def label(unique_id: str) -> str:
    """The name people see: "sales.orders" for a database table, and the last part of dbt's ID for the rest."""
    return unique_id.removeprefix("source.") if unique_id.startswith("source.") else unique_id.split(".")[-1]


# --- the files ---

def _folder(project: Project) -> Path:
    return project.root / (project.config.get("model-paths") or ["models"])[0]


def path(project: Project, schema: str, table: str) -> Path:
    if not NAME.fullmatch(schema) or not NAME.fullmatch(table):
        raise ProjectError(f"“{schema}.{table}” can't be used, because its name has special characters.")
    return _folder(project) / f"{PREFIX}{schema}.{table}.yml"


def _read(file: Path) -> dict | None:
    try:
        text = yaml.safe_load(file.read_text("utf-8"))
        [source] = text["sources"]
        [table] = source["tables"]
        schema, name = source.get("schema", source["name"]), table["name"]
        columns = {str(c["name"]): str(c["data_type"]) for c in table["columns"]}
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError, ValueError, AttributeError):
        return None
    if source["name"] != schema or file.stem != f"{PREFIX}{schema}.{name}":
        return None
    return {"schema": schema, "table": name, "columns": columns, "text": text, "file": file}


def tables(project: Project) -> dict[str, dict]:
    """By lower-case "schema.table"."""
    found = (_read(file) for file in sorted(_folder(project).glob(f"{PREFIX}*.yml")))
    return {f"{t['schema']}.{t['table']}".lower(): t for t in found if t}


def nodes(project: Project) -> dict[str, dict]:
    """Shaped like the entries of dbt's manifest, so they're usable before the next build."""
    return {f"source.{t['schema']}.{t['table']}": {
        "unique_id": f"source.{t['schema']}.{t['table']}", "resource_type": "source",
        "name": f"{t['schema']}.{t['table']}", "table": t["table"],
        "relation_name": quoted(t["schema"], t["table"]),
        "ref": "{{ source('" + t["schema"] + "', '" + t["table"] + "') }}",
        "expressions": {name: expression(kind) for name, kind in t["columns"].items()},
    } for t in tables(project).values()}


def describe(project: Project, schema: str, table: str, columns: dict[str, str]):
    """Write the file, unless it already says the same. Anything added to it by hand is kept."""
    file = path(project, schema, table)
    before = _read(file)
    if file.exists() and not before:
        raise ProjectError(f"{file.name} was changed by hand and can't be read, so nothing was copied.")
    if before and before["columns"] == columns:
        return
    text = before["text"] if before else {"sources": [{"name": schema, "schema": schema, "tables": [{"name": table}]}]}
    entry = text["sources"][0]["tables"][0]
    known = {str(c["name"]): c for c in entry.get("columns") or []}
    entry["columns"] = [{**known.get(name, {}), "name": name, "data_type": kind} for name, kind in columns.items()]
    write_file(file, yaml.safe_dump(text, sort_keys=False, allow_unicode=True).encode("utf-8"))


# --- the copies on this computer ---

def copies(project: Project) -> dict[str, dict]:
    """What was copied and when, by lower-case name. Kept apart, so the page can show it during a build."""
    try:
        found = json.loads((project.private / "copies.json").read_text("utf-8"))
        return found if isinstance(found, dict) and project.warehouse().is_file() else {}
    except (OSError, ValueError):
        return {}


def remember(project: Project, name: str, copy: dict | None):
    record = {key: value for key, value in copies(project).items() if key != name.lower()}
    if copy:
        record[name.lower()] = copy
    write_file(project.private / "copies.json", json.dumps(record).encode("utf-8"))


def listing(project: Project, users: dict[str, list[str]]) -> list[dict]:
    copied = copies(project)
    return [{"name": f"{t['schema']}.{t['table']}", "columns": len(t["columns"]), "used_by": users.get(key, []), "copy": copied.get(key)}
            for key, t in sorted(tables(project).items())]


def check_place(project: Project, schema: str, table: str):
    """Copies live in a schema of their own, so they can never replace something dbt built."""
    path(project, schema, table)
    built = {(n.get("schema") or "").lower() for n in (project.read_artifact("manifest.json").get("nodes") or {}).values()}
    if schema.lower() in built | {"main", "temp", "information_schema", "pg_catalog"}:
        raise ProjectError(f"Tables in the schema “{schema}” can't be copied, because dbt uses that name on this computer.")
    for t in tables(project).values():
        if (t["schema"], t["table"]) != (schema, table) and (t["schema"].lower(), t["table"].lower()) == (schema.lower(), table.lower()):
            raise ProjectError(f"“{t['schema']}.{t['table']}” is already here. Two names that differ only in capitals can't both be used.")


def load(project: Project, schema: str, table: str, columns: dict[str, str], file: Path, fetched: int, rows: int | None) -> dict:
    """Put the downloaded rows in DuckDB. The caller holds the runner's lock, so dbt isn't running."""
    types = ", ".join(f"{_text(name)}: {_text(duckdb_type(kind) or 'varchar')}" for name, kind in [*columns.items(), (END, "integer")])
    limit = f" limit {int(rows)}" if rows else ""
    target = quoted(schema, table)
    reader = (f"read_csv({_text(file.as_posix())}, header = false, auto_detect = false, delim = ',', quote = '\"', escape = '\"', "
              f"nullstr = '\\N', allow_quoted_nulls = false, parallel = false, max_line_size = 16777216, columns = {{{types}}})")
    warehouse = project.warehouse()
    # dbt can't open a new file in the format this version of DuckDB would choose. An existing file keeps its own.
    config = {} if warehouse.is_file() else {"storage_compatibility_version": "v1.0.0"}
    try:
        with duckdb.connect(str(warehouse), config=config) as connection:
            connection.begin()
            connection.execute(f"create schema if not exists {quoted(schema)}")
            connection.execute(f"create or replace table {target} as select * exclude ({quoted(END)}) from {reader}{limit}")
            count = connection.execute(f"select count(*) from {target}").fetchone()[0]
            if count != min(fetched, rows or fetched):
                raise ProjectError(f"Only {count} of the {fetched} rows of “{schema}.{table}” could be read, so nothing was changed.")
            connection.commit()
    except duckdb.Error as exc:
        raise ProjectError(f"“{schema}.{table}” couldn't be stored on this computer: {str(exc).splitlines()[0]}")
    return {"rows": count, "partial": fetched > count, "limit": rows, "copied_at": datetime.now(timezone.utc).isoformat()}


def remove(project: Project, name: str, used_by: list[str]) -> dict:
    """Forget the table and delete its copy. The caller holds the runner's lock."""
    found = tables(project).get(name.lower())
    if not found:
        raise ProjectError("That table isn't in the project.")
    if used_by:
        raise ProjectError(f"“{name}” can't be removed because it's used by {', '.join(used_by)}.")
    if project.warehouse().is_file():
        try:
            with duckdb.connect(str(project.warehouse())) as connection:
                connection.execute(f"drop table if exists {quoted(found['schema'], found['table'])}")
        except duckdb.Error as exc:
            raise ProjectError(f"The copy couldn't be removed. Close anything else using the database and try again. ({exc})")
    path(project, found["schema"], found["table"]).unlink(missing_ok=True)
    remember(project, name, None)
    return {"name": f"{found['schema']}.{found['table']}"}


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
