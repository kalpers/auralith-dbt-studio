"""Build a simple model, and its tests, from choices made on the page.

This works out the SQL and tests; library.py saves them.
"""
import re
from typing import Literal

import duckdb
import yaml
from pydantic import BaseModel

from . import sources as database
from .errors import explain
from .excel import table_name
from .project import Project, ProjectError
from .query import Query, kind_of, literal, quote
from .seeds import NAME, RESERVED
from .warehouse import opened, sample

JINJA = re.compile(r"\{[{%#]|[}%#]\}")
JINJA_START = re.compile(r"\{[{%#]")


class Column(BaseModel):
    source: str
    name: str
    table: Literal["main", "join"] = "main"
    trim: bool = False
    case: Literal["", "upper", "lower"] = ""
    not_null: bool = False
    unique: bool = False
    accepted: list[str] | None = None
    # Only used in a summary. With no total, the column is one of those grouped by.
    total: Literal["", "sum", "average", "min", "max", "distinct"] = ""
    period: Literal["", "day", "month", "quarter", "year"] = ""


class Join(BaseModel):
    """A second table, matched on one column from each."""
    source: str
    left: str
    right: str
    keep: Literal["all", "matching"] = "all"  # what happens to main rows without a match


class Filter(BaseModel):
    table: Literal["main", "join"] = "main"
    column: str
    op: str
    value: str = ""


class Model(BaseModel):
    source: str
    name: str
    columns: list[Column]
    join: Join | None = None
    filters: list[Filter] = []  # rows must pass all of them, before any totals
    summary: bool = False  # one row for each combination of the grouped columns
    count_name: str | None = None  # in a summary, a column that counts the rows
    editing: bool = False  # the name belongs to a model being changed


class About(BaseModel):
    """What people wrote about a table. Kept apart from the choices, which the form sends without it."""
    description: str = ""
    tags: list[str] = []
    columns: dict[str, str] = {}  # by the column's name in the model


def escaped(text: str) -> str:
    """dbt treats a description as a template, so brackets that would start code have to be marked as text."""
    return JINJA_START.sub(lambda found: '{{ "' + found[0] + '" }}', text)


def sources(project: Project) -> list[dict]:
    manifest = project.read_artifact("manifest.json")
    nodes = (n for n in (manifest.get("nodes") or {}).values() if not _deleted(project, manifest, n))
    found = [{"id": n["unique_id"], "name": n["name"], "type": n["resource_type"]}
             for n in nodes if n.get("resource_type") in {"seed", "model", "snapshot"} and n.get("relation_name")]
    found += [{"id": n["unique_id"], "name": n["name"], "type": "database table"} for n in database.nodes(project).values()]
    return sorted(found, key=lambda s: s["name"].lower())


def _deleted(project: Project, manifest: dict, node: dict) -> bool:
    """Its file has gone since the last build. Files of installed packages live elsewhere, so they are skipped."""
    ours = node.get("package_name") == (manifest.get("metadata") or {}).get("project_name")
    return ours and not (project.root / (node.get("original_file_path") or "?")).is_file()


def columns(project: Project, source: str) -> list[dict]:
    """The columns of a built table, each with a suggested tidy name."""
    node = _node(project, source)
    with opened(project) as connection:
        described = _describe(connection, node)
    taken, result = set(), []
    for number, (name, kind) in enumerate(described.items(), start=1):
        base = table_name(name).lower() or f"column_{number}"
        tidy, extra = base, 2
        while tidy in taken:
            tidy, extra = f"{base}_{extra}", extra + 1
        taken.add(tidy)
        result.append({"source": name, "name": tidy, "text": kind == "VARCHAR", "kind": kind_of(kind)})
    return result


def preview(project: Project, model: Model) -> dict:
    nodes = _nodes(project, model)
    with opened(project) as connection:
        query = _query(connection, model, nodes)
        _check(project, model, query.available)
        try:
            return {
                "sql": query.dbt_sql(),
                **sample(connection, query.preview_sql(), order="all" if model.summary else ""),
                "checks": _run_checks(connection, query.preview_sql(), model),
                "filters": query.filter_effect(connection) if model.filters else None,
                "summary": query.summary_effect(connection) if model.summary else None,
                "join": query.join_effect(connection) if model.join else None,
            }
        except duckdb.Error as exc:
            found = explain(str(exc))
            raise ProjectError(f"{found['title']}. {found['explanation']}")


def sql(project: Project, model: Model) -> str:
    with opened(project) as connection:
        return _query(connection, model, _nodes(project, model)).dbt_sql()


def _query(connection, model: Model, nodes: dict[str, dict]) -> Query:
    return Query(model, nodes, {table: _describe(connection, node) for table, node in nodes.items()})


def current_id(project: Project, unique_id: str) -> str:
    """dbt's IDs include the project name, so a saved one is out of date once the project is renamed."""
    nodes = project.read_artifact("manifest.json").get("nodes") or {}
    if unique_id in nodes or unique_id.startswith("source."):
        return unique_id
    kind, name = unique_id.split(".")[0], unique_id.split(".")[-1]
    return next((i for i, n in nodes.items() if n.get("resource_type") == kind and n.get("name") == name), unique_id)


def _node(project: Project, unique_id: str) -> dict:
    if unique_id.startswith("source."):
        node = database.nodes(project).get(unique_id)
        if not node:
            raise ProjectError(f"“{database.label(unique_id)}” is no longer in the project. Add it again in Data, under “Database tables”.")
        return node
    manifest = project.read_artifact("manifest.json")
    node = (manifest.get("nodes") or {}).get(current_id(project, unique_id)) or {}
    if not node.get("relation_name") or not re.fullmatch(r"[\w.\- ]+", node.get("name", "")) or _deleted(project, manifest, node):
        raise ProjectError("That table isn't available. Run a build, then choose it again.")
    return node


def _nodes(project: Project, model: Model) -> dict[str, dict]:
    nodes = {"main": _node(project, model.source)}
    if model.join:
        nodes["join"] = _node(project, model.join.source)
        if nodes["join"]["unique_id"] == nodes["main"]["unique_id"]:
            raise ProjectError("Choose two different tables to combine.")
    return nodes


def _describe(connection, node: dict) -> dict[str, str]:
    try:
        return {c[0]: c[1] for c in connection.execute(f"describe {node['relation_name']}").fetchall()}
    except duckdb.Error:
        if "expressions" in node:
            raise ProjectError(f"There is no copy of “{node['name']}” on this computer yet. Click “Get copy” in Data, under “Database tables”.")
        raise ProjectError(f"“{node['name']}” hasn't been built yet. Run a build first.")


def _check(project: Project, model: Model, available: dict[str, dict[str, str]]):
    if not NAME.fullmatch(model.name) or RESERVED.fullmatch(model.name):
        raise ProjectError("Name the model using only letters, numbers and underscores, starting with a letter.")
    if not model.editing and model.name.lower() in project.model_names() | {p.stem.lower() for p in project.seed_files()}:
        raise ProjectError(f"Something is already called “{model.name}”. Choose another name.")
    if not model.columns and not (model.summary and model.count_name is not None):
        raise ProjectError("Keep at least one column.")
    if model.join:
        for table, key in (("main", model.join.left), ("join", model.join.right)):
            if key not in available[table]:
                raise ProjectError("Choose the column to match on in each table.")
            if JINJA.search(key):
                raise ProjectError(f"dbt can't use the column name “{key}”. Rename it in the source file.")
    for rule in model.filters:
        if rule.column not in available.get(rule.table, {}):
            raise ProjectError("Choose a column for each filter, or remove it.")
        if JINJA.search(rule.column) or JINJA.search(rule.value):
            raise ProjectError(f"The filter on “{rule.column}” has brackets that dbt would treat as code.")
    seen = set()
    if model.summary and model.count_name is not None:
        if not NAME.fullmatch(model.count_name):
            raise ProjectError("Name the row count using only letters, numbers and underscores, starting with a letter.")
        seen.add(model.count_name.lower())
    for column in model.columns:
        if column.source not in available.get(column.table, {}):
            raise ProjectError(f"The table no longer has a column called “{column.source}”. Choose the table again.")
        if JINJA.search(column.source):
            raise ProjectError(f"dbt can't use the column name “{column.source}”. Rename it in the source file.")
        kind = kind_of(available[column.table][column.source])
        if model.summary and column.total in {"sum", "average"} and kind != "number":
            raise ProjectError(f"“{column.source}” doesn't hold numbers, so it can't be added up or averaged.")
        if model.summary and column.period and (kind != "date" or column.total):
            raise ProjectError(f"“{column.source}” can't be grouped by {column.period}, because it doesn't hold dates.")
        if not NAME.fullmatch(column.name):
            raise ProjectError(f"“{column.name}” can't be a column name. Use only letters, numbers and underscores, starting with a letter.")
        if column.name.lower() in seen:
            raise ProjectError(f"Two columns are named “{column.name}”. Give one of them another name.")
        seen.add(column.name.lower())
        if column.accepted is not None:
            if not any(v.strip() for v in column.accepted):
                raise ProjectError(f"List the values allowed in “{column.name}”.")
            if any(JINJA.search(v) for v in column.accepted):
                raise ProjectError(f"An allowed value for “{column.name}” has brackets that dbt would treat as code.")


def _allowed(column: Column) -> list[str]:
    return list(dict.fromkeys(v.strip() for v in column.accepted or [] if v.strip()))


def yml(model: Model, about: About) -> str | None:
    """The file with the model's checks, descriptions and tags, or None if it has none."""
    columns = [_entry(column.name, about, _tests(column)) for column in model.columns]
    if model.summary and model.count_name is not None:
        columns.append(_entry(model.count_name, about, []))
    entry = {
        "description": escaped(about.description),
        "config": {"tags": about.tags} if about.tags else None,
        "columns": [c for c in columns if c],
    }
    entry = {key: value for key, value in entry.items() if value}
    if not entry:
        return None
    return yaml.safe_dump({"models": [{"name": model.name, **entry}]}, sort_keys=False, allow_unicode=True)


def _entry(name: str, about: About, tests: list) -> dict | None:
    text = escaped(about.columns.get(name, ""))
    if not text and not tests:
        return None
    quoted = {"quote": True} if quote(name) != name else {}  # dbt's checks need telling
    return {"name": name, **({"description": text} if text else {}), **quoted, **({"data_tests": tests} if tests else {})}


def _tests(column: Column) -> list:
    tests: list = [t for t in ("not_null", "unique") if getattr(column, t)]
    if column.accepted is not None:
        # dbt puts each value between single quotes without escaping it.
        values = [v.replace("'", "''") for v in _allowed(column)]
        tests.append({"accepted_values": {"arguments": {"values": values}}})
    return tests


def _run_checks(connection, query: str, model: Model) -> list[dict]:
    """The same counts that dbt's own tests will report."""
    results = []

    def run(column, check, sql, values=()):
        count = connection.execute(f"with m as ({query}\n) select count(*) from ({sql})", list(values)).fetchone()[0]
        results.append({"column": column.name, "check": check, "failures": count})

    for column in model.columns:
        name = quote(column.name)
        if column.not_null:
            run(column, "not_null", f"select 1 from m where {name} is null")
        if column.unique:
            run(column, "unique", f"select {name} from m where {name} is not null group by {name} having count(*) > 1")
        if column.accepted is not None:
            literals = ", ".join(map(literal, _allowed(column)))
            run(column, "accepted", f"select distinct {name} from m where {name} not in ({literals})")
    return results
