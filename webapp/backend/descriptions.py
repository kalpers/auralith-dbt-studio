"""Descriptions and tags of tables and their columns, which dbt shows on its docs site.

Where they're kept depends on the table:
- a model made in the app: with its choices in dbt_studio/, and in the file beside it
- a database table: in the file that names its columns
- a seed, or a model written by hand: in a small file of the app's own beside it
Something described by hand in another file is shown, but only that file can change it.
"""
import re
from pathlib import Path

import duckdb
import yaml
from pydantic import BaseModel

from . import library, sources, yaml_files
from .columns import settings_file
from .models import About, escaped
from .project import Project, ProjectError
from .seeds import read_header, write_file
from .warehouse import opened

# dbt may read other words, such as 2026 or true, as something that isn't text.
TAG = re.compile(r"[^\W\d_][\w-]{0,49}")
NOT_TEXT = {"true", "false", "none", "null", "yes", "no", "on", "off", "nan", "inf"}
ESCAPED = re.compile(r'\{\{ "(\{[{%#])" \}\}')


class Description(BaseModel):
    id: str
    description: str = ""
    tags: list[str] = []
    columns: dict[str, str] = {}


def listing(project: Project) -> list[dict]:
    """The caller holds the runner's lock, because the columns of some models are only known from their tables."""
    shown = ("id", "name", "type", "description", "tags", "columns", "locked")
    return [{key: table[key] for key in shown} for table in _tables(project)]


def save(project: Project, wanted: Description) -> dict:
    table = next((t for t in _tables(project) if t["id"] == wanted.id), None)
    if not table:
        raise ProjectError("That table is no longer in the project.")
    if table["locked"]:
        raise ProjectError(table["locked"])
    names = [c["name"] for c in table["columns"]]
    unknown = [c for c in wanted.columns if c not in names]
    if unknown:
        raise ProjectError(f"“{table['name']}” no longer has a column called “{unknown[0]}”. Refresh the page and try again.")
    about = About(
        description=_tidy(wanted.description),
        tags=_tags(wanted.tags, table["tags"]),
        columns={name: _tidy(text) for name, text in wanted.columns.items() if _tidy(text)},
    )
    table["save"](about)
    return next(t for t in listing(project) if t["id"] == wanted.id)


def _tidy(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def _tags(wanted: list[str], current: list[str]) -> list[str]:
    tags = list(dict.fromkeys(t.strip() for t in wanted if t.strip()))
    for tag in tags:
        if tag not in current and (not TAG.fullmatch(tag) or tag.lower() in NOT_TEXT):
            raise ProjectError(f"“{tag}” can't be a tag. Use letters, numbers, - and _, starting with a letter, such as monthly-report.")
    return tags


# --- finding each table, what's written about it, and how to change that ---

def _tables(project: Project) -> list[dict]:
    entries = yaml_files.entries(project)
    recipes = library.recipes(project)
    found = [_plain(project, entries, "seed", path, read_header(path)) for path in project.seed_files()]
    by_hand = []
    for folder in project.config.get("model-paths") or ["models"]:
        for path in (project.root / folder).rglob("*"):
            if path.suffix in {".sql", ".py"} and path.is_file() and path.stem.lower() not in recipes:
                by_hand.append(path)
    built = _built_columns(project, [p.stem for p in by_hand])
    found += [_plain(project, entries, "model", path, built.get(path.stem, [])) for path in by_hand]
    found += [_made_here(project, entries, recipe) for recipe in recipes.values()]
    found += [_database_table(project, table) for table in sources.tables(project).values()]
    return sorted(found, key=lambda t: t["name"].lower())


def _plain(project: Project, entries: dict, kind: str, path: Path, columns: list[str]) -> dict:
    section, name = f"{kind}s", path.stem
    file = settings_file(path) if kind == "seed" else path.with_name(f"_{name}.yml")
    places = entries.get((section, name.lower()), [])
    entry = places[0][1] if places else {"name": name}
    columns = columns or _described_columns(entry)  # until a model written by hand is built, only these are known
    locked = None
    if places and not ([p for p, _ in places] == [file] and yaml_files.rewritable(file, section, name)):
        locked = _change_there(project, name, {p for p, _ in places})
    elif not places and file.exists():
        locked = f"{_shown_path(project, file)} already exists and dbt Studio didn't write it, so describe “{name}” there instead."

    def save(about: About):
        changed = _changed(entry, about, columns)
        if changed.keys() == {"name"}:
            file.unlink(missing_ok=True)  # nothing left to say
        else:
            write_file(file, yaml_files.written(section, changed))

    return _table(kind, name, entry, columns, locked, save)


def _made_here(project: Project, entries: dict, recipe: dict) -> dict:
    name = recipe["model"]["name"]
    places = entries.get(("models", name.lower()), [])
    own = library.settings_file(project, name)
    elsewhere = [(path, entry) for path, entry in places if path != own]
    difference = library.difference(project, recipe)
    if elsewhere:
        locked = _change_there(project, name, {path for path, _ in elsewhere})
        entry = elsewhere[0][1]
    elif difference:
        locked = f"{difference}, so dbt Studio is leaving this model alone. Describe it in {_shown_path(project, own)} instead."
        entry = places[0][1] if places else {}
    else:
        locked, entry = None, {}
    table = _table("model", name, entry, library.column_names(recipe), locked,
                   lambda about: library.annotate(project, name, about))
    if not locked:
        about = library.about(recipe)
        table |= {"description": about.description, "tags": about.tags,
                  "columns": [{**c, "description": about.columns.get(c["name"], "")} for c in table["columns"]]}
    return table


def _database_table(project: Project, table: dict) -> dict:
    name = f"{table['schema']}.{table['table']}"
    file, text, entry, columns = table["file"], table["text"], table["text"]["sources"][0]["tables"][0], list(table["columns"])
    commented = yaml_files.has_comments(file.read_text("utf-8"))

    def save(about: About):
        text["sources"][0]["tables"][0] = _changed(entry, about, columns)
        write_file(file, yaml.safe_dump(text, sort_keys=False, allow_unicode=True).encode("utf-8"))

    return _table("database table", name, entry, columns,
                  f"{_shown_path(project, file)} has comments that dbt Studio can't keep, so change it there." if commented else None, save)


def _table(kind: str, name: str, entry: dict, columns: list[str], locked: str | None, save) -> dict:
    written = {str(c.get("name")).lower(): c for c in _columns(entry)}
    return {
        "id": f"{'source' if kind == 'database table' else kind}.{name}", "name": name, "type": kind,
        "description": _read(entry), "tags": _current_tags(entry), "locked": locked, "save": save,
        "columns": [{"name": c, "description": _read(written.get(c.lower(), {}))} for c in columns],
    }


def _change_there(project: Project, name: str, files: set[Path]) -> str:
    return f"“{name}” is described in {' and '.join(sorted(_shown_path(project, f) for f in files))}, so change it there."


def _shown_path(project: Project, path: Path) -> str:
    return path.relative_to(project.root).as_posix()


def _built_columns(project: Project, names: list[str]) -> dict[str, list[str]]:
    nodes = (project.read_artifact("manifest.json").get("nodes") or {}).values()
    wanted = {n["name"]: n["relation_name"] for n in nodes
              if n.get("resource_type") == "model" and n.get("name") in names and n.get("relation_name")}
    found = {}
    if not wanted:
        return found
    try:
        with opened(project) as connection:
            for name, relation in wanted.items():
                try:
                    found[name] = [c[0] for c in connection.execute(f"describe {relation}").fetchall()]
                except duckdb.Error:
                    continue  # not built yet
    except ProjectError:
        pass
    return found


# --- one entry in a YAML file ---

def _columns(entry: dict) -> list[dict]:
    columns = entry.get("columns")
    return [c for c in columns if isinstance(c, dict)] if isinstance(columns, list) else []


def _described_columns(entry: dict) -> list[str]:
    return [str(c.get("name")) for c in _columns(entry)]


def _read(entry: dict) -> str:
    return ESCAPED.sub(r"\1", str(entry.get("description") or "")).strip()


def _current_tags(entry: dict) -> list[str]:
    config = entry.get("config")
    found = []
    for tags in (entry.get("tags"), config.get("tags") if isinstance(config, dict) else None):
        found += [tags] if isinstance(tags, str) else tags if isinstance(tags, list) else []
    return list(dict.fromkeys(str(t) for t in found))


def _changed(entry: dict, about: About, names: list[str]) -> dict:
    """The entry with these descriptions and tags. Everything else in it is kept."""
    config = {**(entry.get("config") or {}), "tags": about.tags}
    if not about.tags:
        del config["tags"]
    known = {str(c.get("name")).lower(): c for c in _columns(entry)}
    columns = [_described(known.pop(name.lower(), {"name": name}), about.columns.get(name, "")) for name in names]
    columns += known.values()  # described, but not in the table now: a replaced file may be put back
    columns = [c for c in columns if c.keys() != {"name"}]
    result = _described(entry, about.description)
    rest = {k: v for k, v in result.items() if k not in {"name", "description", "tags", "config", "columns"}}
    head = {k: result[k] for k in ("name", "description") if k in result}
    return {**head, **({"config": config} if config else {}), **rest, **({"columns": columns} if columns else {})}


def _described(entry: dict, text: str) -> dict:
    if text == _read(entry):
        return entry  # it may hold dbt code that someone wrote on purpose
    rest = {k: v for k, v in entry.items() if k not in {"name", "description"}}
    return {"name": entry["name"], **({"description": escaped(text)} if text else {}), **rest}
