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


def sample(connection, sql: str, ordered: bool = False) -> dict:
    order = "order by all " if ordered else ""
    cursor = connection.execute(f"select * from ({sql}\n) {order}limit {PREVIEW_ROWS + 1}")
    columns = [c[0] for c in cursor.description]
    rows = cursor.fetchall()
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
        return float(f"{value:.15g}")  # like Excel, so a sum shows 47222.92 and not 47222.920000000006
    return str(value)
