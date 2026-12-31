"""Columns that must stay text, so that a code such as 00501 keeps its zeros.

dbt loads an all-digit column as numbers unless the seed's `column_types` says
otherwise. The app writes that setting to its own small file beside the seed.
"""
import csv
import io
import re
from pathlib import Path

import duckdb

from . import yaml_files
from .errors import REBUILD, problem
from .project import Project, ProjectError

KEEP_TEXT = "keep_text"  # the UI offers "Keep as text" for this action
TEXT = {"varchar", "text", "string"}


def find_seed(project: Project, name: str) -> Path | None:
    return next((p for p in project.seed_files() if p.stem.lower() == name.lower()), None)


def number_codes(data: bytes, text_columns=()) -> list[str]:
    """Columns whose leading zeros dbt would drop."""
    skip = {c.lower() for c in text_columns}
    rows = [row for row in csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")) if row]
    found = []
    for i, name in enumerate(rows[0] if rows else []):
        values = [row[i].strip() for row in rows[1:] if i < len(row) and row[i].strip()]
        if (name.strip().lower() not in skip and all(re.fullmatch(r"[0-9]+", v) for v in values)
                and any(len(v) > 1 and v[0] == "0" for v in values)):
            found.append(name.strip())
    return found


def quoted(columns: list[str]) -> str:
    return ", ".join(f"“{c}”" for c in columns)


def settings_file(seed: Path) -> Path:
    return seed.with_name(f"_{seed.stem}_columns.yml")


def app_settings(seed: Path) -> Path | None:
    """The app's own settings file for this seed, unless someone has added other seeds to it."""
    path = settings_file(seed)
    return path if yaml_files.ours(path, "seeds", seed.stem) else None


def _entries(project: Project, name: str) -> list[tuple[Path, dict]]:
    """(file, entry) for each place the project's YAML describes this seed."""
    return yaml_files.entries(project).get(("seeds", name.lower()), [])


def _types(entry: dict) -> dict:
    config = entry.get("config")
    types = config.get("column_types") if isinstance(config, dict) else None
    return types if isinstance(types, dict) else {}


def _text(types: dict) -> list[str]:
    return [str(c) for c, kind in types.items() if str(kind).lower() in TEXT]


def text_columns(project: Project, name: str) -> list[str]:
    return [c for _, entry in _entries(project, name) for c in _text(_types(entry))]


def keep_as_text(project: Project, name: str, columns: list[str]) -> dict:
    from .seeds import read_header, write_file

    seed = find_seed(project, name)
    if not seed:
        raise ProjectError(f"There is no seed called “{name}”.")
    header = {c.lower(): c for c in read_header(seed)}
    missing = [c for c in columns if c.lower() not in header]
    if missing or not columns:
        raise ProjectError(f"{seed.name} has no column called {quoted(missing)}." if missing else "Choose a column.")

    settings = settings_file(seed)
    described = _entries(project, seed.stem)
    # dbt allows one description per seed, and rewriting someone else's would lose its comments.
    theirs = [path for path, _ in described if path != settings]
    if not theirs and settings.exists() and not yaml_files.rewritable(settings, "seeds", seed.stem):
        theirs = [settings]
    if theirs:
        raise ProjectError(
            f"This seed already has settings in {theirs[0].relative_to(project.root).as_posix()}. "
            f"Ask whoever edits that file to add column_types: varchar for {quoted(columns)}."
        )
    entry = described[0][1] if described else {"name": seed.stem}
    types = dict(_types(entry))
    known = {c.lower() for c in types}
    types.update({header[c.lower()]: "varchar" for c in columns if c.lower() not in known})
    entry = {**entry, "config": {**(entry.get("config") or {}), "column_types": types}}
    write_file(settings, yaml_files.written("seeds", entry))

    nodes = (project.read_artifact("manifest.json").get("nodes") or {}).values()
    built = any(n.get("resource_type") == "seed" and n.get("name") == seed.stem for n in nodes)
    return {"name": seed.stem, "columns": [header[c.lower()] for c in columns], "needs_rebuild": built}


def check_built_seeds(project: Project, results: list[dict], manifest: dict):
    """Flag seeds that dbt built without complaint, but whose zeros were lost.

    Only call this while holding the runner's lock, after dbt has finished.
    """
    nodes = manifest.get("nodes") or {}
    for row in results:
        seed = find_seed(project, row["name"]) if row["type"] == "seed" and row["status"] == "success" else None
        if not seed:
            continue
        node = nodes.get(row["id"]) or {}
        wanted = _text((node.get("config") or {}).get("column_types") or {}) or text_columns(project, row["name"])
        stale = _not_text(project, node.get("relation_name"), wanted) if wanted else []
        try:
            codes = number_codes(seed.read_bytes(), wanted)
        except (OSError, UnicodeDecodeError, csv.Error):
            codes = []
        if stale:
            row["status"] = "warn"
            row["problem"] = problem(
                f"{quoted(stale)} should be text, but the table still holds numbers",
                "The table was first built with numbers, and a normal build keeps that. Leading zeros are missing.",
                "Use “Rebuild from scratch” to recreate the table.", action=REBUILD)
        elif codes:
            row["status"] = "warn"
            row["problem"] = {**problem(
                f"{quoted(codes)} lost its leading zeros" if len(codes) == 1 else f"{quoted(codes)} lost their leading zeros",
                "dbt read these values as numbers, so 00501 became 501. The CSV itself is unchanged.",
                "If these are codes, such as ZIP codes or product numbers, keep them as text.",
                action=KEEP_TEXT), "columns": codes}


def _not_text(project: Project, relation: str | None, wanted: list[str]) -> list[str]:
    if not relation:
        return []
    try:
        with duckdb.connect(str(project.warehouse()), read_only=True) as connection:
            actual = {c[0].lower(): c[1] for c in connection.execute(f"describe {relation}").fetchall()}
    except (duckdb.Error, ProjectError):
        return []
    return [c for c in wanted if actual.get(c.lower(), "VARCHAR") != "VARCHAR"]
