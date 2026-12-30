"""Turn one sheet of an Excel workbook into CSV."""
import csv
import io
import re
import unicodedata
import zipfile
from datetime import date, datetime, time, timedelta

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .project import ProjectError

SUFFIXES = (".xlsx", ".xlsm")
MAX_UNPACKED = 500 * 1024 * 1024


class ChooseSheet(Exception):
    def __init__(self, sheets: list[str]):
        self.sheets = sheets


def table_name(text: str) -> str:
    """"Café sales 2026" becomes "Cafe_sales_2026"."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9_]+", "_", plain).strip("_")
    if name[:1].isdigit():
        name = f"t_{name}"
    return name[:63]


def to_csv(data: bytes, stem: str, sheet: str | None) -> tuple[str, bytes, str | None]:
    """Return (seed file name, CSV bytes, note for the user)."""
    book = _open(data, values=True)
    try:
        filled = [ws for ws in book.worksheets if ws.sheet_state == "visible" and _has_data(ws)]
        if not filled:
            raise ProjectError("This workbook has no visible sheets with data in them.")
        if sheet is None and len(filled) > 1:
            raise ChooseSheet([ws.title for ws in filled])
        chosen = next((ws for ws in filled if sheet is None or ws.title == sheet), None)
        if chosen is None:
            raise ProjectError(f"There is no sheet called “{sheet}” with data in it.")
        text = _sheet_to_csv(chosen)
        note = _formula_note(data, chosen)
    finally:
        book.close()
    # One workbook can fill several seeds, so the sheet is part of the name when there is a choice.
    name = table_name(stem if len(filled) == 1 else f"{stem}_{chosen.title}")
    if not name:
        raise ProjectError("Rename the file using letters or numbers, such as sales.xlsx. Its name becomes the table name.")
    return f"{name}.csv", text.encode("utf-8"), note


def _open(data: bytes, values: bool):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            if sum(part.file_size for part in package.infolist()) > MAX_UNPACKED:
                raise ProjectError("This workbook is too large. Seeds are meant for small lookup tables.")
        return load_workbook(io.BytesIO(data), read_only=True, data_only=values)
    except ProjectError:
        raise
    except Exception:  # openpyxl raises many kinds of error for a damaged file
        raise ProjectError(
            "This workbook can't be opened. If it has a password, remove it. "
            "Otherwise open it in Excel, save it as an Excel Workbook (.xlsx) and upload it again."
        )


def _rows(ws):
    ws.reset_dimensions()  # some programs save the wrong sheet size
    return ws.iter_rows()


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _has_data(ws) -> bool:
    return any(not _blank(cell.value) for row in _rows(ws) for cell in row)


def _sheet_to_csv(ws) -> str:
    rows, used, errors, first_error = [], set(), 0, ""
    for number, row in enumerate(_rows(ws), start=1):
        values = [_plain(cell) for cell in row]
        filled = [i for i, value in enumerate(values) if not _blank(value)]
        if not filled:
            continue
        for i in filled:
            if row[i].data_type == "e":
                errors += 1
                first_error = first_error or f"Cell {get_column_letter(i + 1)}{number} shows {values[i]}"
        used.update(filled)
        rows.append((number, values))
    if errors:
        more = f", and {errors - 1} more {'cell has an error' if errors == 2 else 'cells have errors'}" if errors > 1 else ""
        raise ProjectError(f"{first_error}{more}. Fix or clear {'them' if errors > 1 else 'it'} in Excel, save, and upload again.")

    columns = sorted(used)
    table = [[values[i] if i < len(values) else None for i in columns] for _, values in rows]
    header_row = rows[0][0]
    for i, value in zip(columns, table[0]):
        if _blank(value):
            raise ProjectError(
                f"Column {get_column_letter(i + 1)} has data but no name in row {header_row}. The first row with anything "
                "in it must hold the column names, so remove any title or notes above the table."
            )
    header = [" ".join(_text(value, True).split()) for value in table[0]]
    body = table[1:]
    # A column of plain dates shouldn't gain a midnight time, but a mixed column must stay consistent.
    dates_only = [
        all(row[i].time() == time() for row in body if isinstance(row[i], datetime)) for i in range(len(columns))
    ]
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows([_text(value, dates_only[i]) for i, value in enumerate(row)] for row in body)
    return out.getvalue()


def _plain(cell):
    value = cell.value
    # Codes such as postcodes can be numbers that Excel only shows with leading zeros.
    if type(value) is int and value >= 0 and re.fullmatch(r"0{2,}", cell.number_format or ""):
        return str(value).zfill(len(cell.number_format))
    return value


def _text(value, dates_only: bool) -> str:
    if _blank(value):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        # Excel keeps 15 significant digits; this drops noise such as 0.30000000000000004.
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else f"{value:.15g}"
    if isinstance(value, datetime):
        return value.date().isoformat() if dates_only else value.isoformat(" ", "seconds")
    if isinstance(value, time):
        return value.isoformat("seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, timedelta):
        seconds = round(value.total_seconds())
        sign, seconds = ("-", -seconds) if seconds < 0 else ("", seconds)
        return f"{sign}{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"
    return str(value)


def _formula_note(data: bytes, values_sheet) -> str | None:
    """Excel saves each formula's result, but some other programs don't."""
    book = _open(data, values=False)
    try:
        formulas = 0
        for with_formulas, with_values in zip(_rows(book[values_sheet.title]), _rows(values_sheet)):
            for formula, result in zip(with_formulas, with_values):
                if formula.data_type == "f":
                    if result.value is not None:
                        return None
                    formulas += 1
    finally:
        book.close()
    if not formulas:
        return None
    return ("Its formulas have no saved results, so those cells are blank. "
            "If they shouldn't be, open the workbook in Excel, save it and upload it again.")
