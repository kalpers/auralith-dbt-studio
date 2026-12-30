"""The SQL behind a model made on the page.

The same query is written with ref() for dbt and with real table names for the
preview, so what people see is what dbt will build.
"""
import re
from datetime import date
from functools import lru_cache

import duckdb

from .project import ProjectError

TOTALS = {"sum": "sum({})", "average": "avg({})", "min": "min({})", "max": "max({})", "distinct": "count(distinct {})"}
COMPARE = {"is": "=", "is_not": "is distinct from", "more": ">", "at_least": ">=", "less": "<", "at_most": "<="}
FILTERS = {
    "text": {"is", "is_not", "any_of", "none_of", "contains", "blank", "not_blank"},
    "number": {*COMPARE, "blank", "not_blank"},
    "date": {*COMPARE, "blank", "not_blank"},
    "boolean": {"true", "false", "blank", "not_blank"},
    "other": {"blank", "not_blank"},
}
ROW = "studio_row_number"
# Postgres reserves these and DuckDB doesn't. Unquoted, "user" would even mean something else there.
POSTGRES_WORDS = {
    "current_catalog", "current_date", "current_role", "current_schema", "current_time", "current_timestamp",
    "current_user", "grant", "localtime", "localtimestamp", "session_user", "system_user", "user",
}


@lru_cache
def _keywords() -> set[str]:
    with duckdb.connect() as memory:  # not the project's file
        return {r[0] for r in memory.execute(
            "select keyword_name from duckdb_keywords() where keyword_category <> 'unreserved'").fetchall()}


def quote(name: str) -> str:
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name) and name not in _keywords() | POSTGRES_WORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def kind_of(duckdb_type: str) -> str:
    if duckdb_type == "VARCHAR":
        return "text"
    if duckdb_type == "DATE" or duckdb_type.startswith("TIMESTAMP"):
        return "date"
    if duckdb_type == "BOOLEAN":
        return "boolean"
    if re.fullmatch(r"U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?|FLOAT|DOUBLE|DECIMAL.*", duckdb_type):
        return "number"
    return "other"


def condition(rule, column: str, duckdb_type: str) -> str:
    """One filter as SQL. Blank rows only pass "is not", "is none of" and "is blank"."""
    kind, value = kind_of(duckdb_type), rule.value.strip()
    if rule.op not in FILTERS[kind]:
        raise ProjectError(f"That filter doesn't suit “{rule.column}”. Choose another one.")
    if rule.op in {"blank", "not_blank"}:
        tested = f"nullif(trim({column}), '')" if kind == "text" else column
        return f"{tested} is {'not ' if rule.op == 'not_blank' else ''}null"
    if kind == "boolean":
        return f"{column} = {rule.op}"
    if not value:
        raise ProjectError(f"Fill in the filter on “{rule.column}”, or remove it.")
    if kind == "number":
        if not re.fullmatch(r"-?\d+(\.\d+)?", value):
            raise ProjectError(f"“{value}” isn't a number, so it can't be compared with “{rule.column}”. Leave out commas and symbols.")
        return f"{column} {COMPARE[rule.op]} {value}"
    if kind == "date":
        try:
            day = date.fromisoformat(value).isoformat()
        except ValueError:
            raise ProjectError(f"“{value}” isn't a date, so it can't be compared with “{rule.column}”.")
        whole_day = column if duckdb_type == "DATE" else f"cast({column} as date)"
        return f"{whole_day} {COMPARE[rule.op]} date '{day}'"
    # Like Excel, text matches whatever its capitals or the spaces around it.
    text = f"lower(trim({column}))"
    if rule.op == "contains":
        return f"strpos({text}, {literal(value.lower())}) > 0"
    if rule.op in {"any_of", "none_of"}:
        values = dict.fromkeys(line.strip().lower() for line in value.splitlines() if line.strip())
        listed = f"{text} in ({', '.join(map(literal, values))})"
        return listed if rule.op == "any_of" else f"({listed}) is not true"
    return f"{text} {COMPARE[rule.op]} {literal(value.lower())}"


class Query:
    def __init__(self, model, nodes: dict[str, dict], available: dict[str, dict[str, str]]):
        self.model, self.nodes, self.available = model, nodes, available
        names = {table: node.get("table", node["name"]) for table, node in nodes.items()}
        if len({name.lower() for name in names.values()}) < len(names):  # such as sales.orders and a model called orders
            names["join"] += "_2"
        self.names = {table: quote(name) for table, name in names.items()}
        self.refs = {table: node.get("ref") or "{{ ref('" + node["name"] + "') }}" for table, node in nodes.items()}
        self.relations = {table: node["relation_name"] for table, node in nodes.items()}

    def dbt_sql(self) -> str:
        return self._select(self.refs) + "\n"

    def preview_sql(self) -> str:
        return self._select(self.relations)

    def _select(self, tables: dict[str, str]) -> str:
        shown = [self._shown(c) for c in self.model.columns]
        if self.model.summary and self.model.count_name is not None:
            shown.append(f"count(*) as {quote(self.model.count_name)}")
        grouped = [str(i) for i, c in enumerate(self.model.columns, start=1) if self.model.summary and not c.total]
        return (
            "select\n    " + ",\n    ".join(shown) + self._from(tables) + self._where()
            + (f"\ngroup by {', '.join(grouped)}" if grouped else "")
        )

    def _plain(self, table: str, name: str) -> str:
        return f"{self.names[table]}.{quote(name)}" if self.model.join else quote(name)

    def _column(self, table: str, name: str) -> str:
        # Some columns of a database table need converting to be the same on DuckDB and Postgres.
        return self.nodes[table].get("expressions", {}).get(name, "{}").replace("{}", self._plain(table, name))

    def _shown(self, column) -> str:
        plain, text = self._plain(column.table, column.source), self._column(column.table, column.source)
        if column.trim:
            text = f"nullif(trim({text}), '')"  # only spaces means blank
        if column.case:
            text = f"{column.case}({text})"
        if self.model.summary and column.total:
            text = TOTALS[column.total].format(text)
        elif self.model.summary and column.period:
            text = f"cast({text} as date)" if column.period == "day" else f"cast(date_trunc('{column.period}', {text}) as date)"
        return text if text == plain and column.source == column.name else f"{text} as {quote(column.name)}"

    def _from(self, tables: dict[str, str], keep: str | None = None) -> str:
        join = self.model.join
        if not join:
            return f"\nfrom {tables['main']}"
        keys = self._column("main", join.left), self._column("join", join.right)
        text = [self.available[t].get(k) == "VARCHAR" for t, k in (("main", join.left), ("join", join.right))]
        if text[0] != text[1]:  # compare as text, so "abc" in one table can't stop the build
            keys = tuple(f"cast({key} as varchar)" for key in keys)
        return (
            f"\nfrom {tables['main']} as {self.names['main']}"
            f"\n{'left' if (keep or join.keep) == 'all' else 'inner'} join {tables['join']} as {self.names['join']}"
            f"\n    on {keys[0]} = {keys[1]}"
        )

    def _where(self, only: str | None = None) -> str:
        tests = [condition(f, self._column(f.table, f.column), self.available[f.table][f.column])
                 for f in self.model.filters if only in (None, f.table)]
        return "\nwhere " + "\n    and ".join(tests) if tests else ""

    # --- what the preview reports ---

    def filter_effect(self, connection) -> dict:
        before, after = (connection.execute("select count(*)" + self._from(self.relations) + where).fetchone()[0]
                         for where in ("", self._where()))
        return {"before": before, "after": after}

    def summary_effect(self, connection) -> dict:
        after = connection.execute(f"select count(*) from ({self.preview_sql()}\n)").fetchone()[0]
        return {"before": self.filter_effect(connection)["after"], "after": after}

    def join_effect(self, connection) -> dict:
        """How many main rows the join leaves out, leaves blank or repeats, among those that pass the filters."""
        numbered = {**self.relations, "main": f"(select *, row_number() over () as {ROW} from {self.relations['main']})"}
        row, key = f"{self.names['main']}.{ROW}", self._column("join", self.model.join.right)
        result, repeated, extra, blank = connection.execute(f"""
            with found as (select {row} as main_row, {key} is null as no_match {self._from(numbered)} {self._where()}),
                per_row as (select count(*) as n, bool_or(no_match) as no_match from found group by main_row)
            select coalesce(sum(n), 0), count(*) filter (n > 1), coalesce(sum(n - 1), 0), count(*) filter (no_match)
            from per_row""").fetchone()
        main = f"\nfrom {self.relations['main']} as {self.names['main']}"
        rows = connection.execute("select count(*)" + main + self._where("main")).fetchone()[0]
        matched = connection.execute(
            f"select count(distinct {row})" + self._from(numbered, "matching") + self._where("main")).fetchone()[0]
        return {
            "main": self.nodes["main"]["name"], "other": self.nodes["join"]["name"], "keep": self.model.join.keep,
            "rows": rows, "matched": matched, "unmatched": blank if self.model.join.keep == "all" else rows - matched,
            "repeated": repeated, "extra": int(extra), "result": int(result),
        }
