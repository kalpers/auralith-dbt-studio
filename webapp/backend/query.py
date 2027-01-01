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
MATHS = {"add": "+", "subtract": "-", "multiply": "*"}
SMALL_WHOLE = re.compile(r"U?(TINY|SMALL)INT|U?INTEGER")
# DuckDB stops when a product of decimals needs more than 18 digits, unless one of them is wider.
# With more decimals than the first number, that could happen to ordinary amounts. With more than the second, use a float.
NARROW_DECIMALS, EXACT_DECIMALS = 5, 12
LONGEST = 20_000  # calculations that use each other twice double in length every time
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


def plain_number(text: str) -> str | None:
    """A typed number as SQL, or None if it isn't one. ".5" becomes "0.5" and "5." becomes "5"."""
    found = re.fullmatch(r"(-?)([0-9]*)(?:\.([0-9]*))?", text.strip())
    if not found or not (found[2] or found[3]):
        return None
    return f"{found[1]}{found[2] or '0'}{'.' + found[3] if found[3] else ''}"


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


def condition(rule, column: str, duckdb_type: str, title: str | None = None, blanks: bool = True) -> str:
    """One filter as SQL. Blank rows only pass "is not", "is none of" and "is blank".

    Without `blanks`, they only pass "is blank".
    """
    kind, value, title = kind_of(duckdb_type), rule.value.strip(), title or rule.column
    if rule.op not in FILTERS[kind]:
        raise ProjectError(f"That filter doesn't suit “{title}”. Choose another one.")
    if rule.op in {"blank", "not_blank"}:
        tested = f"nullif(trim({column}), '')" if kind == "text" else column
        return f"{tested} is {'not ' if rule.op == 'not_blank' else ''}null"
    if kind == "boolean":
        return f"{column} = {rule.op}"
    if not value:
        raise ProjectError(f"Fill in the filter on “{title}”, or remove it." if blanks
                           else f"Fill in the value to compare “{title}” with.")
    compare = "<>" if rule.op == "is_not" and not blanks else COMPARE.get(rule.op)
    if kind == "number":
        number = plain_number(value)
        if number is None:
            raise ProjectError(f"“{value}” isn't a number, so it can't be compared with “{title}”. Leave out commas and symbols.")
        return f"{column} {compare} {number}"
    if kind == "date":
        try:
            day = date.fromisoformat(value).isoformat()
        except ValueError:
            raise ProjectError(f"“{value}” isn't a date, so it can't be compared with “{title}”.")
        whole_day = column if duckdb_type == "DATE" else f"cast({column} as date)"
        return f"{whole_day} {compare} date '{day}'"
    # Like Excel, text matches whatever its capitals or the spaces around it.
    text = f"lower(trim({column}))" if blanks else f"lower(nullif(trim({column}), ''))"
    if rule.op == "contains":
        return f"strpos({text}, {literal(value.lower())}) > 0"
    if rule.op in {"any_of", "none_of"}:
        values = dict.fromkeys(line.strip().lower() for line in value.splitlines() if line.strip())
        listed = f"{text} in ({', '.join(map(literal, values))})"
        if rule.op == "any_of":
            return listed
        return f"({listed}) is not true" if blanks else listed.replace(" in (", " not in (", 1)
    return f"{text} {compare} {literal(value.lower())}"


def _key(column) -> str:
    return f"{column.table} {column.source}"


class Query:
    def __init__(self, model, nodes: dict[str, dict], available: dict[str, dict[str, str]]):
        self.model, self.nodes = model, nodes
        self.calculations = {c.id: c for c in model.calculations}
        self.made: dict[str, str] = {}
        self.available = {**available, "calc": {}}
        for calc in model.calculations:
            self.available["calc"][calc.id] = self._type(calc)
        # Calculations on totals read the finished totals, so their parts point at those.
        self.totalled = {_key(c): c for c in reversed(model.columns) if model.summary and c.total}
        self.available["shown"] = {key: self.type_shown(c) for key, c in self.totalled.items()}
        if model.summary and model.count_name is not None:
            self.available["shown"]["count"] = "BIGINT"
        self.available["total"] = {}
        self.totals = [calc.model_copy(update={"parts": [self._of_total(p) for p in calc.parts]}) for calc in model.totals]
        for calc in self.totals:
            self.calculations.setdefault(calc.id, calc)
            self.available["total"][calc.id] = self._type(calc)
        names = {table: node.get("table", node["name"]) for table, node in nodes.items()}
        if len({name.lower() for name in names.values()}) < len(names):  # such as sales.orders and a model called orders
            taken = set()
            for table, name in names.items():
                number = 2
                while names[table].lower() in taken:
                    names[table], number = f"{name}_{number}", number + 1
                taken.add(names[table].lower())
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
        grouped = [str(i) for i, c in enumerate(self.model.columns, start=1) if self.model.summary and not c.total and c.table != "total"]
        return (
            "select\n    " + ",\n    ".join(shown) + self._from(tables) + self._where()
            + (f"\ngroup by {', '.join(grouped)}" if grouped else "")
        )

    def _plain(self, table: str, name: str) -> str:
        return f"{self.names[table]}.{quote(name)}" if self.model.links else quote(name)

    def _column(self, table: str, name: str) -> str:
        if table == "shown":
            return "count(*)" if name == "count" else self._value(self.totalled[name])
        if table in {"calc", "total"}:
            text = self._calculated(name)
            return f"({text})" if self.calculations[name].kind == "maths" else text
        # Some columns of a database table need converting to be the same on DuckDB and Postgres.
        return self.nodes[table].get("expressions", {}).get(name, "{}").replace("{}", self._plain(table, name))

    @staticmethod
    def _of_total(part):
        if part.table in {"number", "total"}:
            return part
        return part.model_copy(update={"table": "shown", "column": "count" if part.table == "count" else f"{part.table} {part.column}"})

    def type_shown(self, column) -> str:
        """DuckDB's type for a column of the result, before rounding."""
        kind = self.available.get(column.table, {}).get(column.source, "")
        if not self.model.summary or not column.total or column.total in {"min", "max"}:
            return kind
        if column.total == "distinct":
            return "BIGINT"
        decimals = re.fullmatch(r"DECIMAL\(\d+,\s*(\d+)\)", kind)
        if column.total == "sum" and decimals:
            return f"DECIMAL(38,{decimals[1]})"
        return "HUGEINT" if column.total == "sum" and "INT" in kind else "DOUBLE"

    def _type(self, calc) -> str:
        """DuckDB's type for the result, as far as it matters here."""
        if calc.kind != "maths":
            return "VARCHAR"
        sizes = [self._size(part) for part in calc.parts]
        if calc.op == "divide" or None in sizes:
            return "DOUBLE"
        if all(self._whole(part) for part in calc.parts):
            return "BIGINT"
        decimals = [size[1] for size in sizes]
        scale = sum(decimals) if calc.op == "multiply" else max(decimals)
        if calc.op == "multiply" and scale > EXACT_DECIMALS:
            return "DOUBLE"
        wide = any(size[0] > 18 for size in sizes) or (calc.op == "multiply" and scale > NARROW_DECIMALS)
        return f"DECIMAL({38 if wide else 18},{scale})"

    def _size(self, part) -> tuple[int, int] | None:
        """(digits, decimals), or None for a number that isn't exact."""
        if part.table == "number":
            digits, _, decimals = self._number(part).lstrip("-").partition(".")
            return len(digits + decimals), len(decimals)
        kind = self._type_of(part)
        found = re.fullmatch(r"DECIMAL\((\d+),\s*(\d+)\)", kind)
        if found:
            return int(found[1]), int(found[2])
        return (10 if SMALL_WHOLE.fullmatch(kind) else 19, 0) if "INT" in kind else None

    def _type_of(self, item) -> str:
        return self.available.get(item.table, {}).get(item.column, "")

    def _number(self, part) -> str:
        return plain_number(part.value) or part.value.strip()  # models.py explains one that isn't a number

    def _whole(self, part) -> bool:
        return "." not in self._number(part) if part.table == "number" else "INT" in self._type_of(part)

    def _calculated(self, calc_id: str) -> str:
        if calc_id not in self.made:
            calc = self.calculations[calc_id]
            text = {"maths": self._maths, "label": self._label, "text": self._joined}[calc.kind](calc)
            if len(text) > LONGEST:
                raise ProjectError(f"“{calc.name}” is built from too many other calculations. Save some of them as a model first, then start from that.")
            self.made[calc_id] = text
        return self.made[calc_id]

    def _maths(self, calc) -> str:
        parts = []
        for part in calc.parts:
            number = self._number(part)
            parts.append(self._column(part.table, part.column) if part.table != "number" else f"({number})" if number.startswith("-") else number)
        if calc.op == "divide":
            # Postgres drops the decimals of whole numbers and stops at a zero. DuckDB makes that infinity.
            below = parts[1] if calc.parts[1].table == "number" else f"nullif({parts[1]}, 0)"
            return f"cast({parts[0]} as double precision) / {below}"
        kind, sizes = self._type(calc), [self._size(part) for part in calc.parts]
        first = next(i for i, part in enumerate(calc.parts) if part.table != "number")
        if kind == "BIGINT" and SMALL_WHOLE.fullmatch(self._type_of(calc.parts[first])):
            parts[first] = f"cast({parts[first]} as bigint)"  # the result may be too big for a normal whole number
        elif calc.op == "multiply" and kind == "DOUBLE" and None not in sizes:
            parts[first] = f"cast({parts[first]} as double precision)"
        elif calc.op == "multiply" and kind.startswith("DECIMAL(38") and max(size[0] for size in sizes) <= 18:
            parts[first] = f"cast({parts[first]} as decimal(38, {sizes[first][1]}))"
        return f"{parts[0]} {MATHS[calc.op]} {parts[1]}"

    def _label(self, calc) -> str:
        def result(text):
            return literal(text.strip()) if text.strip() else "null"

        def test(rule):
            return condition(rule, self._column(rule.table, rule.column), self._type_of(rule), self._title(rule), blanks=False)

        lines = [f"when {test(rule)} then {result(rule.result)}" for rule in calc.rules]
        if calc.otherwise.strip():
            # A blank can't be compared, so it gets no label, unless a rule says what to do with blanks.
            handled = {(r.table, r.column) for r in calc.rules if r.op in {"blank", "not_blank"}}
            unknown = dict.fromkeys(
                condition(rule.model_copy(update={"op": "blank"}), self._column(rule.table, rule.column), self._type_of(rule))
                for rule in calc.rules if (rule.table, rule.column) not in handled)
            if unknown:
                lines.append(f"when {' or '.join(unknown)} then null")
            lines.append(f"else {result(calc.otherwise)}")
        return "case\n        " + "\n        ".join(lines) + "\n    end"

    def _joined(self, calc) -> str:
        parts = []
        for part in calc.parts:
            text, kind = self._column(part.table, part.column), self._type_of(part)
            if kind != "VARCHAR":
                text = f"cast({text} as varchar)"
            if kind in {"DOUBLE", "FLOAT"}:  # DuckDB writes 2.0 where Postgres writes 2
                text = f"regexp_replace({text}, '[.]0$', '')"
            parts.append(f"nullif(trim({text}), '')" if kind == "VARCHAR" else text)
        return f"nullif(concat_ws({', '.join([literal(calc.separator), *parts])}), '')"

    def _title(self, item) -> str:
        return self.calculations[item.column].name if item.table == "calc" else item.column

    def _tables_of(self, item) -> set[str]:
        """The tables it reads, through any calculations."""
        if item.table != "calc":
            return {item.table} & self.nodes.keys()
        calc = self.calculations[item.column]
        return set().union(*(self._tables_of(used) for used in (calc.rules if calc.kind == "label" else calc.parts)))

    def _shown(self, column) -> str:
        plain = None if column.table in {"calc", "total"} else self._plain(column.table, column.source)
        text = self._rounded(self._value(column), column)
        return text if text == plain and column.source == column.name else f"{text} as {quote(column.name)}"

    def _rounded(self, text: str, column) -> str:
        kind = self.type_shown(column)
        exact = re.fullmatch(r"DECIMAL\(\d+,\s*(\d+)\)", kind)
        if column.decimals is None or "INT" in kind or (exact and int(exact[1]) <= column.decimals):
            return text
        # Postgres can't round a floating-point number, and DuckDB makes 2.675 into 2.67.
        return f"round({text if exact else f'cast({text} as decimal(38, 10))'}, {column.decimals})"

    def _value(self, column) -> str:
        if column.table in {"calc", "total"}:
            text = self._calculated(column.source)
        else:
            text = self._column(column.table, column.source)
        if column.trim:
            text = f"nullif(trim({text}), '')"  # only spaces means blank
        if column.case:
            text = f"{column.case}({text})"
        if self.model.summary and column.total:
            text = TOTALS[column.total].format(text)
        elif self.model.summary and column.period:
            text = f"cast({text} as date)" if column.period == "day" else f"cast(date_trunc('{column.period}', {text}) as date)"
        return text

    def _from(self, tables: dict[str, str], links: list | None = None) -> str:
        links = self.model.links if links is None else links
        if not self.model.links:
            return f"\nfrom {tables['main']}"
        text = f"\nfrom {tables['main']} as {self.names['main']}"
        for link in links:
            keys = self._column(link.to, link.left), self._column(link.id, link.right)
            texts = [self.available[t].get(k) == "VARCHAR" for t, k in ((link.to, link.left), (link.id, link.right))]
            if texts[0] != texts[1]:  # compare as text, so "abc" in one table can't stop the build
                keys = tuple(f"cast({key} as varchar)" for key in keys)
            text += (
                f"\n{'left' if link.keep == 'all' else 'inner'} join {tables[link.id]} as {self.names[link.id]}"
                f"\n    on {keys[0]} = {keys[1]}"
            )
        return text

    def _where(self, among: set[str] | None = None) -> str:
        """With `among`, just the filters that need no other tables than those."""
        tests = [condition(f, self._column(f.table, f.column), self.available[f.table][f.column], self._title(f))
                 for f in self.model.filters if among is None or self._tables_of(f) <= among]
        return "\nwhere " + "\n    and ".join(tests) if tests else ""

    # --- what the preview reports ---

    def filter_effect(self, connection) -> dict:
        before, after = (connection.execute("select count(*)" + self._from(self.relations) + where).fetchone()[0]
                         for where in ("", self._where()))
        return {"before": before, "after": after}

    def summary_effect(self, connection) -> dict:
        after = connection.execute(f"select count(*) from ({self.preview_sql()}\n)").fetchone()[0]
        return {"before": self.filter_effect(connection)["after"], "after": after}

    def join_effects(self, connection) -> list[dict]:
        """For each added table, how many of the rows so far it leaves out, leaves blank or repeats.

        Each step has the filters that only need the tables up to there.
        """
        numbered = {table: f"(select *, row_number() over () as {ROW} from {relation})" for table, relation in self.relations.items()}
        links, effects = self.model.links, []
        for at, link in enumerate(links):
            before, after = links[:at], links[:at + 1]
            known = {"main", *(x.id for x in before)}
            # A row so far is one combination of rows from the tables before this one.
            so_far = ", ".join(f"{self.names[t]}.{ROW}" for t in ["main", *(x.id for x in before)])
            result, repeated, extra, blank = connection.execute(f"""
                with found as (select row({so_far}) as so_far, {self.names[link.id]}.{ROW} is null as no_match
                        {self._from(numbered, after)} {self._where(known | {link.id})}),
                    per_row as (select count(*) as n, bool_or(no_match) as no_match from found group by so_far)
                select coalesce(sum(n), 0), count(*) filter (n > 1), coalesce(sum(n - 1), 0), count(*) filter (no_match)
                from per_row""").fetchall()[0]
            rows = connection.execute("select count(*)" + self._from(self.relations, before) + self._where(known)).fetchall()[0][0]
            matching = [*before, link.model_copy(update={"keep": "matching"})]
            matched = connection.execute(
                f"select count(*) from (select distinct {so_far}" + self._from(numbered, matching) + self._where(known) + "\n)").fetchall()[0][0]
            effects.append({
                "main": self.nodes["main"]["name"], "other": self.nodes[link.id]["name"], "keep": link.keep,
                "rows": rows, "matched": matched, "unmatched": blank if link.keep == "all" else rows - matched,
                "repeated": repeated, "extra": int(extra), "result": int(result),
            })
        return effects
