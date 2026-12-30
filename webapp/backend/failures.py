"""The rows behind a failed check.

dbt's compiled SQL decides which values fail, so the rows agree with dbt's count.
For the usual checks the whole row is shown, not only the value.
"""
import duckdb

from .errors import plain_name
from .project import Project, ProjectError
from .query import quote
from .warehouse import PREVIEW_ROWS as PREVIEWED
from .warehouse import opened, sample

# The column in dbt's compiled SQL that holds the failing value.
VALUE = {"unique": "unique_field", "accepted_values": "value_field", "relationships": "from_field"}


def failing_rows(project: Project, test_id: str) -> dict:
    name, column, attempts = queries(project, test_id)
    with opened(project) as connection:
        for sql, order, whole in attempts:
            try:
                total = connection.execute(f"select count(*) from ({sql}\n)").fetchone()[0]
                return {"name": name, "column": column if whole else None, "total": total, **sample(connection, sql, order)}
            except duckdb.Error as exc:
                problem = exc  # an unusual column or setting: fall back to what dbt itself selects
    raise ProjectError(f"The rows couldn't be read. Run a build, then try again. ({problem})")


def queries(project: Project, test_id: str) -> tuple[str, str, list[tuple[str, str, bool]]]:
    """The table's name, the column, and what to try in turn: (SQL, order, whether it gives whole rows)."""
    nodes = project.read_artifact("manifest.json").get("nodes") or {}
    test = nodes.get(test_id) or {}
    compiled = (test.get("compiled_code") or "").strip().rstrip(";")
    if test.get("resource_type") != "test" or not compiled:
        raise ProjectError("The rows for this check aren't available. Run a build, then try again.")
    table = nodes.get(test.get("attached_node")) or {}
    column = plain_name(test.get("column_name") or "")
    whole_rows = _whole_rows(test, table, column, compiled)
    attempts = ([(whole_rows, quote(column), True)] if whole_rows else []) + [(compiled, "", False)]
    return table.get("name") or test["name"], column, attempts


def _whole_rows(test: dict, table: dict, column: str, compiled: str) -> str | None:
    meta = test.get("test_metadata") or {}
    kind = meta.get("name")
    if not column or not table.get("relation_name") or meta.get("namespace") or kind not in {"not_null", *VALUE}:
        return None
    where = (test.get("config") or {}).get("where")
    rows = f"select * from {table['relation_name']}" + (f" where {where}" if where else "")
    if kind == "not_null":
        return f"select * from ({rows}\n) as checked where {quote(column)} is null"
    return f"select * from ({rows}\n) as checked where {quote(column)} in (select {VALUE[kind]} from ({compiled}\n) as failed)"
