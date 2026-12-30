"""Check an uploaded CSV and store it as a seed."""
import csv
import io
import os
import re
import tempfile
from pathlib import Path

from .columns import find_seed, number_codes, quoted, text_columns
from .excel import SUFFIXES as EXCEL, to_csv
from .project import Project, ProjectError

MAX_BYTES = 50 * 1024 * 1024
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)", re.I)


class SeedExists(Exception):
    def __init__(self, name: str):
        self.name = name


def check_csv(data: bytes) -> tuple[list[str], int]:
    """Return (header, number of data rows), or raise ProjectError."""
    if len(data) > MAX_BYTES:
        raise ProjectError("This file is over 50 MB. Seeds are meant for small lookup tables.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        line = data.count(b"\n", 0, exc.start) + 1
        raise ProjectError(
            f"Line {line} has characters that aren't UTF-8. In Excel, save it as "
            "“CSV UTF-8 (Comma delimited)” and upload it again."
        )
    if "\0" in text:
        raise ProjectError("This doesn't look like a CSV file. If it's a spreadsheet, export it as CSV first.")

    reader = csv.reader(io.StringIO(text, newline=""))
    header, rows = None, 0
    try:
        for row in reader:
            if not row:
                continue
            if header is None:
                header = _check_header(row)
            elif len(row) != len(header):
                raise ProjectError(
                    f"The row ending on line {reader.line_num} has {len(row)} values, but the header has "
                    f"{len(header)} columns. Look for a missing or extra comma; "
                    "a value that contains a comma needs double quotes around it."
                )
            else:
                rows += 1
    except csv.Error as exc:
        raise ProjectError(f"The CSV can't be read near line {reader.line_num}: {exc}.")
    if header is None:
        raise ProjectError("This file is empty.")
    if rows == 0:
        raise ProjectError("This file has column names but no rows of data.")
    return header, rows


def codes_note(columns: list[str]) -> str | None:
    if not columns:
        return None
    return (f"Values in {quoted(columns)} start with zeros. dbt will read them as numbers and drop the zeros, "
            "so 00501 becomes 501. If they are codes, keep them as text.")


def _check_header(row: list[str]) -> list[str]:
    if len(row) == 1 and re.search(r"[;\t|]", row[0]):
        raise ProjectError("The columns aren't separated by commas. Export the file again as comma-separated.")
    names = [cell.strip() for cell in row]
    if "" in names:
        raise ProjectError(f"Column {names.index('') + 1} has no name. Every column needs one in the first row.")
    seen = set()
    for name in names:
        if name.lower() in seen:
            raise ProjectError(f"Two columns are named “{name}”. Each column needs its own name.")
        seen.add(name.lower())
    return names


def read_header(path: Path) -> list[str]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return [cell.strip() for cell in next(csv.reader(handle), [])]
    except (OSError, UnicodeDecodeError, csv.Error):
        return []


def write_file(destination: Path, data: bytes):
    """Write beside the file and swap, so a failure never leaves half a file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=destination.parent, suffix=".uploading")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(temporary, destination)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _kept(project: Project, kind: str, name: str) -> Path:
    return project.private / kind / f"{name.lower()}.csv"


def other_version(project: Project, name: str) -> str | None:
    """"undo" if a replaced version is kept, "redo" if an undone one is."""
    return next((kind for kind in ("undo", "redo") if _kept(project, kind, name).is_file()), None)


def swap_version(project: Project, name: str) -> dict:
    """Undo the last replacement of a seed, or redo it."""
    current = find_seed(project, name)
    kind = other_version(project, name) if current else None
    if not kind:
        raise ProjectError("There is no other version of this file to go back to.")
    kept = _kept(project, kind, name)
    data = kept.read_bytes()
    header, rows = check_csv(data)
    columns_changed = read_header(current) != header
    # Keep the current version first, so there is a copy of both at every step.
    write_file(_kept(project, "redo" if kind == "undo" else "undo", name), current.read_bytes())
    write_file(current, data)
    kept.unlink()
    codes = number_codes(data, text_columns(project, name))
    return {"name": current.stem, "columns": header, "rows": rows, "action": kind,
            "columns_changed": columns_changed, "note": codes_note(codes), "number_codes": codes}


def save_seed(project: Project, filename: str, data: bytes, overwrite: bool, sheet: str | None = None) -> dict:
    if len(data) > MAX_BYTES:
        raise ProjectError("This file is over 50 MB. Seeds are meant for small lookup tables.")
    # Browsers may send a path; only the last part matters, whichever slash it uses.
    base = re.split(r"[\\/]", filename or "")[-1]
    stem, suffix = os.path.splitext(base)
    note = None
    if suffix.lower() in EXCEL:
        base, data, note = to_csv(data, stem, sheet)
        stem = os.path.splitext(base)[0]
    elif suffix.lower() == ".xls":
        raise ProjectError("This is an older Excel format. In Excel, save it as an Excel Workbook (.xlsx) and upload that.")
    elif suffix.lower() != ".csv":
        raise ProjectError("Please choose a CSV or Excel (.xlsx) file.")
    if not NAME.fullmatch(stem) or RESERVED.fullmatch(stem):
        raise ProjectError(
            f"“{stem}” can't be used as a table name. Rename the file using only letters, "
            "numbers and underscores, starting with a letter, such as sales_2026.csv."
        )
    if stem.lower() in project.model_names():
        raise ProjectError(f"A model is already called “{stem}”. Rename the file so the two don't clash.")

    header, rows = check_csv(data)
    codes = number_codes(data, text_columns(project, stem))
    note = " ".join(filter(None, [note, codes_note(codes)])) or None
    existing = find_seed(project, stem)
    if existing and not overwrite:
        raise SeedExists(existing.stem)

    destination = existing or project.seeds_dir / f"{stem}.csv"
    columns_changed = bool(existing) and read_header(existing) != header
    old = existing.read_bytes() if existing else None
    if old != data:
        if old is not None:
            write_file(_kept(project, "undo", stem), old)
        else:
            # Left over from a seed of this name that has since been deleted.
            _kept(project, "undo", stem).unlink(missing_ok=True)
        write_file(destination, data)
        _kept(project, "redo", stem).unlink(missing_ok=True)
    return {
        "name": destination.stem,
        "columns": header,
        "rows": rows,
        "replaced": bool(existing),
        "note": note,
        "number_codes": codes,
        "columns_changed": columns_changed,
    }
