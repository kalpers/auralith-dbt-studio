"""Build a simple model, and its tests, from choices made on the page.

This works out the SQL and tests; library.py saves them.
"""
import re
from typing import Literal

import duckdb
import yaml
from pydantic import BaseModel, Field

from . import sources as database
from .errors import explain
from .excel import table_name
from .project import Project, ProjectError
from .query import FILTERS, Query, kind_of, literal, plain_number, quote
from .seeds import NAME, RESERVED
from .warehouse import opened, sample

JINJA = re.compile(r"\{[{%#]|[}%#]\}")
JINJA_START = re.compile(r"\{[{%#]")
MOST_TABLES = 6
# The main table, and those added to it. The first to be added is called "join", as it was when there could only be one.
Added = Literal["join", "join2", "join3", "join4", "join5", "join6"]


class Column(BaseModel):
    source: str  # for a calculated column, the ID of its calculation
    name: str
    table: Literal["main", "calc", "total"] | Added = "main"
    trim: bool = False
    case: Literal["", "upper", "lower"] = ""
    not_null: bool = False
    unique: bool = False
    accepted: list[str] | None = None
    # Only used in a summary. With no total, the column is one of those grouped by.
    total: Literal["", "sum", "average", "min", "max", "distinct"] = ""
    period: Literal["", "day", "month", "quarter", "year"] = ""
    decimals: int | None = Field(default=None, ge=0, le=6)  # rounded last, so calculations use the exact value


class Join(BaseModel):
    """A second table, matched on one column from each."""
    source: str
    left: str
    right: str
    keep: Literal["all", "matching"] = "all"  # what happens to main rows without a match


class Link(Join):
    """A further table, matched with the main one or one added before it."""
    id: Added
    to: Literal["main"] | Added = "main"  # the table that `left` is in


class Filter(BaseModel):
    table: Literal["main", "calc"] | Added = "main"
    column: str
    op: str
    value: str = ""


class Rule(Filter):
    """One line of an if/then label. An empty result leaves the row blank."""
    result: str = ""


class Part(BaseModel):
    """A column, or a number typed in. In a calculation on totals, it's the total of that column."""
    table: Literal["main", "calc", "number", "count", "total"] | Added = "main"
    column: str = ""
    value: str = ""


class Calculation(BaseModel):
    """A new column worked out from others, including calculations above it."""
    id: str  # stays the same when it's renamed
    name: str
    kind: Literal["maths", "label", "text"]
    op: Literal["add", "subtract", "multiply", "divide"] = "multiply"  # maths
    parts: list[Part] = []  # two for maths, two or more for text
    rules: list[Rule] = []  # label: the first that matches wins
    otherwise: str = ""
    separator: str = ""  # text


class Model(BaseModel):
    source: str
    name: str
    columns: list[Column]
    join: Join | None = None
    more: list[Link] = []  # tables after that one
    calculations: list[Calculation] = Field(default=[], max_length=50)
    filters: list[Filter] = []  # rows must pass all of them, before any totals
    summary: bool = False  # one row for each combination of the grouped columns
    count_name: str | None = None  # in a summary, a column that counts the rows
    totals: list[Calculation] = Field(default=[], max_length=50)  # in a summary, maths on its totals
    editing: bool = False  # the name belongs to a model being changed

    @property
    def links(self) -> list[Link]:
        """Every added table, in order."""
        return ([Link(id="join", **self.join.model_dump())] if self.join else []) + self.more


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
        _check(project, model, query)
        try:
            return {
                "sql": query.dbt_sql(),
                **sample(connection, query.preview_sql(), order="all" if model.summary else ""),
                "checks": _run_checks(connection, query.preview_sql(), model),
                "filters": query.filter_effect(connection) if model.filters else None,
                "summary": query.summary_effect(connection) if model.summary else None,
                "joins": query.join_effects(connection),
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
    if len(model.links) >= MOST_TABLES:
        raise ProjectError(f"A model can combine up to {MOST_TABLES} tables. Save some of them as a model first, then start from that.")
    for link in model.links:
        if link.id in nodes or link.to not in nodes:
            raise ProjectError("The tables couldn't be read. Remove the last one and add it again.")
        node = _node(project, link.source)
        if node["unique_id"] in {n["unique_id"] for n in nodes.values()}:
            raise ProjectError(f"“{node['name']}” is already in this model. Choose two different tables to combine.")
        nodes[link.id] = node
    return nodes


def _describe(connection, node: dict) -> dict[str, str]:
    try:
        return {c[0]: c[1] for c in connection.execute(f"describe {node['relation_name']}").fetchall()}
    except duckdb.Error:
        if "expressions" in node:
            raise ProjectError(f"There is no copy of “{node['name']}” on this computer yet. Click “Get copy” in Data, under “Database tables”.")
        raise ProjectError(f"“{node['name']}” hasn't been built yet. Run a build first.")


def _check(project: Project, model: Model, query: Query):
    available = query.available
    if not NAME.fullmatch(model.name) or RESERVED.fullmatch(model.name):
        raise ProjectError("Name the model using only letters, numbers and underscores, starting with a letter.")
    if not model.editing and model.name.lower() in project.model_names() | {p.stem.lower() for p in project.seed_files()}:
        raise ProjectError(f"Something is already called “{model.name}”. Choose another name.")
    if not model.columns and not (model.summary and model.count_name is not None):
        raise ProjectError("Keep at least one column.")
    for link in model.links:
        for table, key in ((link.to, link.left), (link.id, link.right)):
            if key not in available[table]:
                raise ProjectError("Choose the column to match on in each table.")
            if JINJA.search(key):
                raise ProjectError(f"dbt can't use the column name “{key}”. Rename it in the source file.")
    if model.totals and not model.summary:
        raise ProjectError("Calculations on totals need “Summarize with totals”.")
    if any(calc.kind != "maths" for calc in model.totals):
        raise ProjectError("Only maths can be done on totals.")
    _check_calculations(query, "calc", model.calculations)
    _check_calculations(query, "total", query.totals)
    titles = {c.id: c.name for c in model.calculations + model.totals}
    for rule in model.filters:
        if rule.column not in available.get(rule.table, {}):
            raise ProjectError("Choose a column for each filter, or remove it.")
        if JINJA.search(rule.column) or JINJA.search(rule.value):
            raise ProjectError(f"The filter on “{titles.get(rule.column, rule.column)}” has brackets that dbt would treat as code.")
    seen = set()
    if model.summary and model.count_name is not None:
        if not NAME.fullmatch(model.count_name):
            raise ProjectError("Name the row count using only letters, numbers and underscores, starting with a letter.")
        seen.add(model.count_name.lower())
    for column in model.columns:
        title = titles.get(column.source, column.source) if column.table in {"calc", "total"} else column.source
        if column.source not in available.get(column.table, {}):
            raise ProjectError(f"The table no longer has a column called “{column.source}”. Choose the table again.")
        if JINJA.search(column.source):
            raise ProjectError(f"dbt can't use the column name “{column.source}”. Rename it in the source file.")
        kind = kind_of(available[column.table][column.source])
        if model.summary and column.total in {"sum", "average"} and kind != "number":
            raise ProjectError(f"“{title}” doesn't hold numbers, so it can't be added up or averaged.")
        if model.summary and column.period and (kind != "date" or column.total):
            raise ProjectError(f"“{title}” can't be grouped by {column.period}, because it doesn't hold dates.")
        if column.decimals is not None and kind_of(query.type_shown(column)) != "number":
            raise ProjectError(f"“{title}” doesn't hold numbers, so it can't be rounded.")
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


def _check_calculations(query: Query, own: str, calculations: list[Calculation]):
    # Each one can only use those above it, so none can depend on itself.
    tables = tuple(query.nodes) if own == "calc" else ("shown",)
    ready = {**{table: query.available.get(table, {}) for table in tables}, own: {}}
    names, ids = set(), {c.id for c in query.model.calculations} if own == "total" else set()
    for calc in calculations:
        if not NAME.fullmatch(calc.name):
            raise ProjectError("Name each calculated column using only letters, numbers and underscores, starting with a letter.")
        if calc.name.lower() in names:
            raise ProjectError(f"Two calculated columns are named “{calc.name}”. Give one of them another name.")
        names.add(calc.name.lower())
        if not re.fullmatch(r"\w{1,40}", calc.id) or calc.id in ids:
            raise ProjectError(f"“{calc.name}” couldn't be read. Remove it and add it again.")
        ids.add(calc.id)
        used = calc.rules if calc.kind == "label" else [p for p in calc.parts if p.table != "number"]
        for item in used:
            if item.column not in ready.get(item.table, {}):
                raise ProjectError(f"Choose every {'column' if own == 'calc' else 'total'} that “{calc.name}” uses.")
            if JINJA.search(item.column):
                raise ProjectError(f"dbt can't use the column name “{item.column}”. Rename it in the source file.")
        kinds = [kind_of(ready[item.table][item.column]) for item in used]
        if calc.kind == "maths":
            _check_maths(calc, kinds)
        elif calc.kind == "text":
            if len(calc.parts) < 2 or len(used) < len(calc.parts):
                raise ProjectError(f"Choose at least two columns to join in “{calc.name}”.")
            if "other" in kinds:
                raise ProjectError(f"“{calc.name}” uses a column that can't be joined as text. Choose another one.")
            _no_code(calc, [calc.separator])
        else:
            if not calc.rules:
                raise ProjectError(f"Add at least one rule to “{calc.name}”.")
            if not any(text.strip() for text in [calc.otherwise, *(r.result for r in calc.rules)]):
                raise ProjectError(f"Fill in a label for “{calc.name}”.")
            if any(rule.op not in FILTERS[kind] for rule, kind in zip(calc.rules, kinds)):
                raise ProjectError(f"A rule in “{calc.name}” doesn't suit its column. Choose another one.")
            _no_code(calc, [calc.otherwise, *(text for r in calc.rules for text in (r.value, r.result))])
        ready[own][calc.id] = query.available[own][calc.id]


def _check_maths(calc: Calculation, kinds: list[str]):
    if len(calc.parts) != 2 or not kinds:
        raise ProjectError(f"“{calc.name}” needs two parts, and at least one of them can't be a typed number.")
    if set(kinds) != {"number"}:
        raise ProjectError(f"“{calc.name}” uses a column that doesn't hold numbers, so it can't do maths with it.")
    for part in calc.parts:
        if part.table == "number" and not re.fullmatch(r"-?\d{1,15}(\.\d{1,10})?", plain_number(part.value) or ""):
            raise ProjectError(f"“{part.value.strip()}” isn't a number that “{calc.name}” can use. Leave out commas and symbols."
                               if part.value.strip() else f"Fill in the number in “{calc.name}”.")
    if calc.op == "divide" and calc.parts[1].table == "number" and not float(calc.parts[1].value):
        raise ProjectError(f"“{calc.name}” can't divide by zero.")


def _no_code(calc: Calculation, texts: list[str]):
    if any(JINJA.search(text) for text in texts):
        raise ProjectError(f"“{calc.name}” has brackets that dbt would treat as code.")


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
