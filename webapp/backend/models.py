"""Build a simple model, and its tests, from choices made on the page.

This works out the SQL and tests; library.py saves them.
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


class Model(BaseModel):
    source: str
    name: str
    columns: list[Column]
    join: Join | None = None
    summary: bool = False  # one row for each combination of the grouped columns
    count_name: str | None = None  # in a summary, a column that counts the rows
    editing: bool = False  # the name belongs to a model being changed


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
        result.append({"source": name, "name": tidy, "text": kind == "VARCHAR", "kind": _kind(kind)})
    return result


def preview(project: Project, model: Model) -> dict:
    nodes = _nodes(project, model)
    with opened(project) as connection:
        available = {table: _describe(connection, node) for table, node in nodes.items()}
        _check(project, model, available)
        cast = _needs_cast(model, available)
        relations = {table: node["relation_name"] for table, node in nodes.items()}
        query = _select(model, nodes, relations, cast)
        try:
            return {
                "sql": _sql(model, nodes, cast),
                **sample(connection, query, ordered=model.summary),
                "checks": _run_checks(connection, query, model),
                "summary": _summary_effect(connection, model, nodes, relations, cast, query) if model.summary else None,
                "join": _join_effect(connection, model, nodes, relations, cast) if model.join else None,
            }
        except duckdb.Error as exc:
            found = explain(str(exc))
            raise ProjectError(f"{found['title']}. {found['explanation']}")


def files(project: Project, model: Model) -> dict[str, str]:
    """The text of each file that makes up the model."""
    nodes = _nodes(project, model)
    cast = False
    if model.join:
        with opened(project) as connection:
            cast = _needs_cast(model, {table: _describe(connection, node) for table, node in nodes.items()})
    texts = {"sql": _sql(model, nodes, cast)}
    tests = _tests(model)
    return {**texts, "yml": tests} if tests else texts


def current_id(project: Project, unique_id: str) -> str:
    """dbt's IDs include the project name, so a saved one is out of date once the project is renamed."""
    nodes = project.read_artifact("manifest.json").get("nodes") or {}
    if unique_id in nodes:
        return unique_id
    kind, name = unique_id.split(".")[0], unique_id.split(".")[-1]
    return next((i for i, n in nodes.items() if n.get("resource_type") == kind and n.get("name") == name), unique_id)


def _node(project: Project, unique_id: str) -> dict:
    nodes = project.read_artifact("manifest.json").get("nodes") or {}
    node = nodes.get(current_id(project, unique_id)) or {}
    if not node.get("relation_name") or not re.fullmatch(r"[\w.\- ]+", node.get("name", "")):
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
        kind = _kind(available[column.table][column.source])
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


@lru_cache
def _keywords() -> set[str]:
    with duckdb.connect() as memory:  # not the project's file
        return {r[0] for r in memory.execute(
            "select keyword_name from duckdb_keywords() where keyword_category <> 'unreserved'").fetchall()}


def _quote(name: str) -> str:
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name) and name not in _keywords():
        return name
    return '"' + name.replace('"', '""') + '"'


def _kind(duckdb_type: str) -> str:
    if duckdb_type == "VARCHAR":
        return "text"
    if duckdb_type == "DATE" or duckdb_type.startswith("TIMESTAMP"):
        return "date"
    if re.fullmatch(r"U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?|FLOAT|DOUBLE|DECIMAL.*", duckdb_type):
        return "number"
    return "other"


TOTALS = {"sum": "sum({})", "average": "avg({})", "min": "min({})", "max": "max({})", "distinct": "count(distinct {})"}


def _expression(column: Column, prefix: str, summary: bool) -> str:
    plain = prefix + _quote(column.source)
    text = plain
    if column.trim:
        text = f"nullif(trim({text}), '')"  # only spaces means blank
    if column.case:
        text = f"{column.case}({text})"
    if summary and column.total:
        text = TOTALS[column.total].format(text)
    elif summary and column.period:
        text = f"cast({text} as date)" if column.period == "day" else f"cast(date_trunc('{column.period}', {text}) as date)"
    return text if text == plain and column.source == column.name else f"{text} as {_quote(column.name)}"


def _needs_cast(model: Model, available: dict[str, dict[str, str]]) -> bool:
    """Text is compared with text, so "abc" in one table can't stop the build."""
    if not model.join:
        return False
    kinds = available["main"].get(model.join.left), available["join"].get(model.join.right)
    return (kinds[0] == "VARCHAR") != (kinds[1] == "VARCHAR")


def _keys(model: Model, nodes: dict, cast: bool) -> tuple[str, str]:
    keys = (f"{_quote(nodes['main']['name'])}.{_quote(model.join.left)}",
            f"{_quote(nodes['join']['name'])}.{_quote(model.join.right)}")
    return tuple(f"cast({key} as varchar)" for key in keys) if cast else keys


def _select(model: Model, nodes: dict, relations: dict[str, str], cast: bool) -> str:
    names = {table: _quote(node["name"]) for table, node in nodes.items()}
    shown = [_expression(c, names[c.table] + "." if model.join else "", model.summary) for c in model.columns]
    if model.summary and model.count_name is not None:
        shown.append(f"count(*) as {_quote(model.count_name)}")
    grouped = [str(i) for i, c in enumerate(model.columns, start=1) if model.summary and not c.total]
    return (
        "select\n    " + ",\n    ".join(shown) + _from(model, nodes, relations, cast)
        + (f"\ngroup by {', '.join(grouped)}" if grouped else "")
    )


def _from(model: Model, nodes: dict, relations: dict[str, str], cast: bool) -> str:
    if not model.join:
        return f"\nfrom {relations['main']}"
    names = {table: _quote(node["name"]) for table, node in nodes.items()}
    left, right = _keys(model, nodes, cast)
    return (
        f"\nfrom {relations['main']} as {names['main']}"
        + f"\n{'left' if model.join.keep == 'all' else 'inner'} join {relations['join']} as {names['join']}"
        + f"\n    on {left} = {right}"
    )


def _sql(model: Model, nodes: dict, cast: bool) -> str:
    return _select(model, nodes, {t: "{{ ref('" + n["name"] + "') }}" for t, n in nodes.items()}, cast) + "\n"


def _summary_effect(connection, model: Model, nodes: dict, relations: dict[str, str], cast: bool, query: str) -> dict:
    before = connection.execute("select count(*)" + _from(model, nodes, relations, cast)).fetchone()[0]
    after = connection.execute(f"select count(*) from ({query}\n)").fetchone()[0]
    return {"before": before, "after": after}


def _join_effect(connection, model: Model, nodes: dict, relations: dict[str, str], cast: bool) -> dict:
    """How many main rows the join drops, leaves blank or repeats."""
    left, right = _keys(model, nodes, cast)
    main, other = (f"{relations[t]} as {_quote(nodes[t]['name'])}" for t in ("main", "join"))
    rows, unmatched, repeated, extra = connection.execute(f"""
        with matches as (select {right} as match_key, count(*) as n from {other} group by 1)
        select count(*), count(*) filter (n is null), count(*) filter (n > 1), coalesce(sum(n - 1) filter (n > 1), 0)
        from {main} left join matches on {left} = matches.match_key""").fetchone()
    return {
        "main": nodes["main"]["name"], "other": nodes["join"]["name"], "keep": model.join.keep, "rows": rows,
        "unmatched": unmatched, "repeated": repeated, "extra": int(extra),
        "result": rows + int(extra) - (unmatched if model.join.keep == "matching" else 0),
    }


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
