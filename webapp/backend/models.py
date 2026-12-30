"""Build a simple model, and its tests, from choices made on the page.

It only ever creates files. Existing models are never changed.
"""
import re
from functools import lru_cache
from typing import Literal

import duckdb
import yaml
from pydantic import BaseModel

from .errors import explain
from .excel import table_name
from .project import Project, ProjectError
from .seeds import NAME, RESERVED
from .warehouse import opened, sample

JINJA = re.compile(r"\{[{%#]|[}%#]\}")


class Column(BaseModel):
    source: str
    name: str
    trim: bool = False
    case: Literal["", "upper", "lower"] = ""
    not_null: bool = False
    unique: bool = False
    accepted: list[str] | None = None


class Model(BaseModel):
    source: str
    name: str
    columns: list[Column]


def sources(project: Project) -> list[dict]:
    nodes = (project.read_artifact("manifest.json").get("nodes") or {}).values()
    found = [{"id": n["unique_id"], "name": n["name"], "type": n["resource_type"]}
             for n in nodes if n.get("resource_type") in {"seed", "model", "snapshot"} and n.get("relation_name")]
    return sorted(found, key=lambda s: s["name"].lower())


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
        result.append({"source": name, "name": tidy, "text": kind == "VARCHAR"})
    return result


def preview(project: Project, model: Model) -> dict:
    node = _node(project, model.source)
    with opened(project) as connection:
        _check(project, model, _describe(connection, node))
        query = _select(model, node["relation_name"])
        try:
            return {"sql": _sql(model, node), **sample(connection, query), "checks": _run_checks(connection, query, model)}
        except duckdb.Error as exc:
            found = explain(str(exc))
            raise ProjectError(f"{found['title']}. {found['explanation']}")


def create(project: Project, model: Model) -> dict:
    preview(project, model)  # never save something that can't run
    node = _node(project, model.source)
    folder = project.root / (project.config.get("model-paths") or ["models"])[0]
    folder.mkdir(parents=True, exist_ok=True)
    files = {folder / f"{model.name}.sql": _sql(model, node)}
    tests = _tests(model)
    if tests:
        files[folder / f"_{model.name}.yml"] = tests
    written = []
    try:
        for path, text in files.items():
            with path.open("x", encoding="utf-8", newline="\n") as out:  # "x" refuses to replace a file
                written.append(path)
                out.write(text)
    except BaseException as exc:
        for created in written:
            created.unlink(missing_ok=True)
        if isinstance(exc, FileExistsError):
            raise ProjectError(f"{path.name} already exists in the {folder.name} folder. Choose another name.")
        raise
    return {"name": model.name, "files": [p.relative_to(project.root).as_posix() for p in written]}


def _node(project: Project, unique_id: str) -> dict:
    node = (project.read_artifact("manifest.json").get("nodes") or {}).get(unique_id) or {}
    if not node.get("relation_name") or not re.fullmatch(r"[\w.\- ]+", node.get("name", "")):
        raise ProjectError("That table isn't available. Run a build, then choose it again.")
    return node


def _describe(connection, node: dict) -> dict[str, str]:
    try:
        return {c[0]: c[1] for c in connection.execute(f"describe {node['relation_name']}").fetchall()}
    except duckdb.Error:
        raise ProjectError(f"“{node['name']}” hasn't been built yet. Run a build first.")


def _check(project: Project, model: Model, available: dict[str, str]):
    if not NAME.fullmatch(model.name) or RESERVED.fullmatch(model.name):
        raise ProjectError("Name the model using only letters, numbers and underscores, starting with a letter.")
    if model.name.lower() in project.model_names() | {p.stem.lower() for p in project.seed_files()}:
        raise ProjectError(f"Something is already called “{model.name}”. Choose another name.")
    if not model.columns:
        raise ProjectError("Keep at least one column.")
    seen = set()
    for column in model.columns:
        if column.source not in available:
            raise ProjectError(f"The table no longer has a column called “{column.source}”. Choose the table again.")
        if JINJA.search(column.source):
            raise ProjectError(f"dbt can't use the column name “{column.source}”. Rename it in the source file.")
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


@lru_cache
def _keywords() -> set[str]:
    with duckdb.connect() as memory:  # not the project's file
        return {r[0] for r in memory.execute(
            "select keyword_name from duckdb_keywords() where keyword_category <> 'unreserved'").fetchall()}


def _quote(name: str) -> str:
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name) and name not in _keywords():
        return name
    return '"' + name.replace('"', '""') + '"'


def _expression(column: Column) -> str:
    text = _quote(column.source)
    if column.trim:
        text = f"nullif(trim({text}), '')"  # only spaces means blank
    if column.case:
        text = f"{column.case}({text})"
    return text if text == _quote(column.name) else f"{text} as {_quote(column.name)}"


def _select(model: Model, relation: str) -> str:
    return "select\n    " + ",\n    ".join(map(_expression, model.columns)) + f"\nfrom {relation}"


def _sql(model: Model, node: dict) -> str:
    return _select(model, "{{ ref('" + node["name"] + "') }}") + "\n"


def _allowed(column: Column) -> list[str]:
    return list(dict.fromkeys(v.strip() for v in column.accepted or [] if v.strip()))


def _tests(model: Model) -> str | None:
    described = []
    for column in model.columns:
        tests: list = [t for t in ("not_null", "unique") if getattr(column, t)]
        if column.accepted is not None:
            # dbt puts each value between single quotes without escaping it.
            values = [v.replace("'", "''") for v in _allowed(column)]
            tests.append({"accepted_values": {"arguments": {"values": values}}})
        if tests:
            described.append({"name": column.name, "data_tests": tests})
    if not described:
        return None
    return yaml.safe_dump({"models": [{"name": model.name, "columns": described}]}, sort_keys=False, allow_unicode=True)


def _run_checks(connection, query: str, model: Model) -> list[dict]:
    """The same counts that dbt's own tests will report."""
    results = []

    def run(column, check, sql, values=()):
        count = connection.execute(f"with m as ({query}\n) select count(*) from ({sql})", list(values)).fetchone()[0]
        results.append({"column": column.name, "check": check, "failures": count})

    for column in model.columns:
        name = _quote(column.name)
        if column.not_null:
            run(column, "not_null", f"select 1 from m where {name} is null")
        if column.unique:
            run(column, "unique", f"select {name} from m where {name} is not null group by {name} having count(*) > 1")
        if column.accepted is not None:
            literals = ", ".join("'" + v.replace("'", "''") + "'" for v in _allowed(column))
            run(column, "accepted", f"select distinct {name} from m where {name} not in ({literals})")
    return results
