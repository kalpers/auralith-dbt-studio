"""The figures behind a chart of a built table, worked out from every row.

DuckDB does the adding up, so the page never draws a chart from the first rows only.
"""
import math
import re
from datetime import date
from typing import Literal

import duckdb
from pydantic import BaseModel

from .project import Project, ProjectError
from .query import kind_of
from .warehouse import missing_table, opened, readable, relation, round_float

BARS = 20
POINTS = 1500  # more wouldn't fit on a screen, so the dates are grouped into longer periods
PERIODS = ["day", "month", "quarter", "year"]
HOW = {"sum": "sum({})", "average": "avg({})", "count": "count(*)"}
KEY = re.compile(r"(^|_)(id|sku|code|key|zip|phone|email)(_|$)", re.I)  # nobody wants these added up
RATIO = re.compile(r"(^|_)(average|avg|mean|rate|ratio|share|margin|percent|pct|price)(_|$)", re.I)  # nor these


class Choice(BaseModel):
    """What to show. Anything left out, or no longer in the table, is chosen here."""

    value: str | None = None
    how: Literal["sum", "average", "count"] | None = None
    by: str | None = None
    period: Literal["day", "month", "quarter", "year"] | None = None


def chart(project: Project, unique_id: str, wanted: Choice) -> dict:
    name, table = relation(project, unique_id)
    with opened(project) as connection:
        try:
            return {"name": name, **_figures(connection, readable(connection, f"select * from {table}"), wanted)}
        except duckdb.CatalogException:
            raise missing_table()
        except duckdb.Error as exc:
            raise ProjectError(f"The chart couldn't be worked out: {exc}")


def _figures(connection, sql: str, wanted: Choice) -> dict:
    kinds = {c[0]: kind_of(c[1]) for c in connection.execute(f"describe {sql}").fetchall()}
    numbers = [c for c, kind in kinds.items() if kind == "number"]
    groups = [c for c, kind in kinds.items() if kind != "other"]
    if not groups:
        raise ProjectError("There's nothing to draw here. A chart needs a column with names, dates or numbers.")
    by = wanted.by if wanted.by in groups else _first_group(connection, sql, kinds, groups)
    value = wanted.value if wanted.value in numbers else _first_number([n for n in numbers if n != by] or numbers)
    how = wanted.how or ("average" if value and RATIO.search(value) else "sum")
    if value is None:
        how = "count"
    measure = HOW[how].format(_quote(value)) if how != "count" else HOW[how]
    found = {"columns": [{"name": c, "kind": kinds[c]} for c in groups], "rows": _one(connection, f"select count(*) from ({sql}\n)")[0]}
    if kinds[by] == "date":
        period, drawn = _line(connection, sql, _quote(by), measure, how, wanted.period)
    else:
        period, drawn = None, _bars(connection, sql, _quote(by), measure)
    return {**found, **drawn, "choice": {"value": value, "how": how, "by": by, "period": period}}


def _bars(connection, sql: str, by: str, measure: str) -> dict:
    grouped = f"select cast({by} as varchar) as label, cast({measure} as double) as value, count(*) as n from ({sql}\n) group by 1"
    total, most = _one(connection, f"select count(*), max(n) from ({grouped})")
    # Infinity and "not a number" can't be drawn, so they come last like blanks.
    rows = connection.execute(f"select * from ({grouped}) order by case when isfinite(value) then value end desc nulls last, label nulls last limit {BARS}").fetchall()
    return {"type": "bars", "points": [_point(*row) for row in rows], "groups": total, "repeated": (most or 0) > 1, "undated": 0}


def _line(connection, sql: str, by: str, measure: str, how: str, period: str | None) -> tuple[str, dict]:
    dated = f"select * from ({sql}\n) where isfinite({by})"
    first, last, count, undated = _one(connection, f"""select cast(min({by}) filter (isfinite({by})) as date), cast(max({by}) filter (isfinite({by})) as date),
        count(distinct cast({by} as date)), count(*) - count(*) filter (isfinite({by})) from ({sql}\n)""")
    empty = {"type": "line", "points": [], "groups": 0, "repeated": False, "undated": undated}
    if first is None:
        return period or "month", empty
    period = period or _period(connection, dated, by, first, last, count)
    while _steps(first, last, period) > POINTS and period != "year":
        period = PERIODS[PERIODS.index(period) + 1]
    rows = connection.execute(f"""select cast(date_trunc('{period}', cast({by} as date)) as date) as label, cast({measure} as double), count(*)
        from ({dated}) group by 1 order by 1""").fetchall()
    known = {row[0]: row for row in rows}
    points, at, end = [], rows[0][0], rows[-1][0]
    while True:
        # A period without rows has no total, but it does have a count: none.
        points.append(_point(*known.get(at, (at, 0 if how == "count" else None, 0))))
        if at >= end:
            break
        at = _next(at, period)
    return period, {**empty, "points": points, "groups": len(rows), "repeated": any(r[2] > 1 for r in rows)}


def _period(connection, sql: str, by: str, first: date, last: date, count: int) -> str:
    """The one the dates are already in, such as the first of each month, or one that suits their range."""
    if count > 1:
        for period in ("year", "quarter", "month"):
            if _one(connection, f"select bool_and(cast({by} as date) = date_trunc('{period}', cast({by} as date))) from ({sql}\n)")[0]:
                return period
    days = (last - first).days
    return "day" if days <= 62 else "month" if days <= 366 * 5 else "year"


def _steps(first: date, last: date, period: str) -> int:
    days = (last - first).days
    return days // {"day": 1, "month": 30, "quarter": 91, "year": 365}[period] + 1


def _next(at: date, period: str) -> date:
    if period == "day":
        return date.fromordinal(at.toordinal() + 1)
    months = at.year * 12 + at.month - 1 + {"month": 1, "quarter": 3, "year": 12}[period]
    return date(months // 12, months % 12 + 1, 1)


def _first_group(connection, sql: str, kinds: dict, groups: list[str]) -> str:
    """A date, or the first column of names with more than one but not too many of them."""
    for column in groups:
        if kinds[column] == "date" and _one(connection, f"select count({_quote(column)}) from ({sql}\n)")[0]:
            return column
    names = [c for c in groups if kinds[c] == "text" and not KEY.search(c)]
    for column in names:
        if 1 < _one(connection, f"select count(distinct {_quote(column)}) from ({sql}\n)")[0] <= 50:
            return column
    rest = [c for c in groups if kinds[c] == "boolean"] + [c for c in groups if kinds[c] == "text"]
    return (names + rest + groups)[0]


def _first_number(numbers: list[str]) -> str | None:
    sums = [n for n in numbers if not KEY.search(n)]
    return next((n for n in sums if n != "row_count"), sums[0] if sums else None)


def _point(label, value, rows) -> dict:
    fine = value is not None and math.isfinite(value)
    return {"label": label.isoformat() if isinstance(label, date) else label, "value": round_float(value) if fine else None, "rows": rows}


def _one(connection, sql: str) -> tuple:
    return connection.execute(sql).fetchall()[0]


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
