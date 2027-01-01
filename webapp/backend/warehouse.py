"""Short, read-only visits to the DuckDB file.

Only use this while holding the runner's lock: dbt fails if the file is open.
"""
import math
from contextlib import contextmanager

import duckdb

from .project import Project, ProjectError

PREVIEW_ROWS = 100


@contextmanager
def opened(project: Project):
    path = project.warehouse()
    if not path.is_file():
        raise ProjectError("There are no tables yet. Run a build first.")
    try:
        connection = duckdb.connect(str(path), read_only=True)
    except duckdb.Error as exc:
        raise ProjectError(f"The database couldn't be opened: {exc}")
    try:
        yield connection
    finally:
        connection.close()


def relation(project: Project, unique_id: str) -> tuple[str, str]:
    """(name, how to write it in SQL) of something dbt has built."""
    node = (project.read_artifact("manifest.json").get("nodes") or {}).get(unique_id) or {}
    if not node.get("relation_name"):
        raise ProjectError("There is no table here yet. Run a build first.")
    return node["name"], node["relation_name"]


def missing_table() -> ProjectError:
    return ProjectError("This table hasn't been built yet. Run a build first.")


def readable(connection, sql: str) -> str:
    """The same query, with times that have a time zone as text.

    DuckDB needs an extra time zone package to hand them to Python on Windows.
    """
    described = connection.execute(f"describe select * from ({sql}\n)").fetchall()
    zoned = ['"' + c[0].replace('"', '""') + '"' for c in described if c[1] == "TIMESTAMP WITH TIME ZONE"]
    if not zoned:
        return sql
    texts = ", ".join(f"cast({c} as varchar) as {c}" for c in zoned)
    return f"select * replace ({texts}) from ({sql}\n)"


def round_float(value: float) -> float:
    """Like Excel, so a sum shows 47222.92 and not 47222.920000000006."""
    return float(f"{value:.15g}")


def sample(connection, sql: str, order: str = "") -> dict:
    order = f"order by {order} " if order else ""
    cursor = connection.execute(f"select * from ({readable(connection, sql)}\n) {order}limit {PREVIEW_ROWS + 1}")
    return cells([c[0] for c in cursor.description], cursor.fetchall())


def cells(columns: list[str], rows: list) -> dict:
    return {
        "columns": columns,
        "rows": [[_cell(v) for v in row] for row in rows[:PREVIEW_ROWS]],
        "truncated": len(rows) > PREVIEW_ROWS,
    }


def _cell(value):
    """Keep what JSON and JavaScript hold exactly; show the rest as text."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int) and abs(value) <= 2**53:
        return value
    if isinstance(value, float) and math.isfinite(value):
        return round_float(value)
    return str(value)
