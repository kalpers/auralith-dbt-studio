"""Write a whole table to a CSV or Excel file."""
import csv
import io
import math
import re
import tempfile
from datetime import date
from decimal import Decimal
from itertools import chain
from typing import BinaryIO

import duckdb
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .project import Project, ProjectError
from .warehouse import opened, readable, relation, round_float

TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
CHUNK = 5000
# Excel's own limits
MAX_ROWS, MAX_COLUMNS, MAX_TEXT, MAX_DIGITS = 1_048_575, 16_384, 32_767, 15


def table_file(project: Project, unique_id: str, kind: str) -> tuple[str, BinaryIO]:
    """(table name, open file). The file removes itself when it's closed."""
    if kind not in TYPES:
        raise ProjectError("Tables can be downloaded as csv or xlsx.")
    name, table = relation(project, unique_id)
    file = tempfile.TemporaryFile()
    try:
        with opened(project) as connection:
            if kind == "xlsx":
                rows = connection.execute(f"select count(*) from {table}").fetchone()[0]
                if rows > MAX_ROWS:
                    raise ProjectError(f"This table has {rows:,} rows, and an Excel sheet holds {MAX_ROWS:,}. Download it as CSV instead.")
            cursor = connection.execute(readable(connection, f"select * from {table}"))
            columns = [c[0] for c in cursor.description]
            (_excel if kind == "xlsx" else _csv)(file, name, columns, _rows(cursor))
    except duckdb.Error as exc:
        file.close()
        raise ProjectError(f"The table couldn't be read: {exc}")
    except BaseException:
        file.close()
        raise
    file.seek(0)
    return name, file


def chunks(file: BinaryIO):
    with file:
        while data := file.read(256 * 1024):
            yield data


def _rows(cursor):
    while rows := cursor.fetchmany(CHUNK):
        yield from rows


def _csv(file, name, columns, rows):
    # Excel needs the mark that utf-8-sig adds, or it garbles accented letters.
    text = io.TextIOWrapper(file, encoding="utf-8-sig", newline="")
    writer = csv.writer(text)
    writer.writerow(columns)
    writer.writerows([_plain(v) for v in row] for row in rows)
    text.detach()


def _plain(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return round_float(value) if isinstance(value, float) else value


def _excel(file, name, columns, rows):
    if len(columns) > MAX_COLUMNS:
        raise ProjectError(f"This table has more columns than an Excel sheet holds ({MAX_COLUMNS:,}). Download it as CSV instead.")
    book = Workbook(write_only=True)
    sheet = book.create_sheet(re.sub(r"[\[\]:*?/\\]", "_", name)[:31])
    sheet.freeze_panes = "A2"
    first = [row for _, row in zip(range(100), rows)]
    for i, column in enumerate(columns):
        longest = max(len(str(v)) for v in [column, *(_excel_value(row[i]) for row in first)] if v is not None)
        sheet.column_dimensions[get_column_letter(i + 1)].width = min(longest + 3, 50)

    def cell(value, font=None):
        value = _excel_value(value)
        if not isinstance(value, str) and not font:
            return value
        if len(value) > MAX_TEXT:
            raise ProjectError(f"Some text is longer than an Excel cell holds ({MAX_TEXT:,} characters). Download it as CSV instead.")
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if not font and value[:1] not in {"=", "#"}:
            return value
        made = WriteOnlyCell(sheet, value)
        made.data_type = "s"  # otherwise text such as "=1+1" would become a formula
        if font:
            made.font = font
        return made

    bold = Font(bold=True)
    sheet.append([cell(c, bold) for c in columns])
    for row in chain(first, rows):
        sheet.append([cell(v) for v in row])
    book.save(file)


def _excel_value(value):
    """What Excel can hold exactly; the rest goes in as text."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, float):
        return round_float(value) if math.isfinite(value) else str(value)
    if isinstance(value, int):
        return value if abs(value) < 10**MAX_DIGITS else str(value)
    if isinstance(value, Decimal):
        return value if value.is_finite() and len(value.normalize().as_tuple().digits) <= MAX_DIGITS else str(value)
    if isinstance(value, date):  # includes datetime; Excel has no dates before 1900
        return value if value.year > 1900 else str(value)
    return str(value)
