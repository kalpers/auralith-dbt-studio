"""Models made in the app: save, edit, delete and undo.

Each one has a small file in dbt_studio/ holding the choices behind it and a
fingerprint of the files written. That folder belongs in Git with the project.
A model is only changed or deleted while its files still match.
"""
import hashlib
import json
import re
from pathlib import Path

import duckdb
from pydantic import ValidationError

from . import models
from .models import About, Model
from .project import SHARED, Project, ProjectError
from .seeds import NAME, write_file
from .sources import label
from .sources import tables as database_tables

# One with more than two tables gets its own version. An older app would otherwise open it without them.
VERSION, MORE_TABLES = 1, 2
JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.S)
REF = re.compile(r"\bref\(\s*(?:['\"][^'\"]+['\"]\s*,\s*)?['\"]([^'\"]+)['\"]")
SOURCE = re.compile(r"\bsource\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]")
CODE_FOLDERS = {"model-paths": "models", "snapshot-paths": "snapshots", "test-paths": "tests", "analysis-paths": "analyses"}


# --- what the page asks for ---

def listing(project: Project) -> dict:
    found = []
    ours = recipes(project)
    parents = _parents(project, ours)
    for name, recipe in sorted(ours.items()):
        found.append({
            "id": models.current_id(project, f"model.{project.config.get('name')}.{recipe['model']['name']}"),
            "name": recipe["model"]["name"],
            "source": _listed([label(s) for s in _sources(recipe["model"])]),
            "problem": difference(project, recipe),
            "used_by": _users(parents, name),
            "other_version": _kept_kind(project, name),
        })
    names = taken(project)
    kept = (project.private / "models" / "undo").glob("*.json")
    return {"models": found, "deleted": sorted(p.stem for p in kept if p.stem not in names)}


def choices(project: Project, name: str) -> dict:
    # Going through Model fills in choices that didn't exist when an older model was saved.
    model = Model.model_validate(_editable(project, name)["model"]).model_dump(exclude={"editing"})
    join = model.get("join")
    more = [{**link, "source": models.current_id(project, link["source"])} for link in model["more"]]
    return {
        **model,
        "source": models.current_id(project, model["source"]),
        "join": {**join, "source": models.current_id(project, join["source"])} if join else None,
        "more": more,
    }


def preview(project: Project, model: Model) -> dict:
    if model.editing:
        _check_edit(project, _editable(project, model.name), model)
    return models.preview(project, model)


def create(project: Project, model: Model) -> dict:
    model.editing = False
    models.preview(project, model)  # never save something that can't run
    version = _version(model, models.sql(project, model), About())
    _refuse_existing(project, model.name)
    _put(project, version)
    for kind in ("undo", "redo"):
        _kept(project, kind, model.name).unlink(missing_ok=True)
    return _saved(project, version)


def update(project: Project, name: str, model: Model) -> dict:
    recipe = _editable(project, name)
    model.editing = True
    _check_edit(project, recipe, model)
    models.preview(project, model)
    return _replace(project, recipe, _version(model, models.sql(project, model), _carried(recipe, model)))


def annotate(project: Project, name: str, about: About) -> dict:
    """Change what's written about the model, and nothing else."""
    recipe = _editable(project, name)
    return _replace(project, recipe, _version(Model.model_validate(recipe["model"]), _current(project, recipe)["texts"]["sql"], about))


def _replace(project: Project, recipe: dict, version: dict) -> dict:
    name = recipe["model"]["name"]
    file = settings_file(project, name)
    if "yml" in version["texts"] and "yml" not in recipe["files"] and file.exists():
        raise ProjectError(f"{file.name} already exists in the {file.parent.name} folder.")
    current = _current(project, recipe)
    if version["texts"] != current["texts"]:
        _keep(project, "undo", current)
        _put(project, version)
        _kept(project, "redo", name).unlink(missing_ok=True)
    return _saved(project, version)


def delete(project: Project, name: str, drop_table: bool) -> dict:
    recipe = _editable(project, name)
    users = _users(_parents(project, recipes(project)), name.lower())
    if users:
        raise ProjectError(f"“{name}” can't be deleted because {name_list(users)} {'uses' if len(users) == 1 else 'use'} it.")
    current = _current(project, recipe)
    # The table goes first: if that fails, the model and its undo are still as they were.
    dropped = remove_table(project, "model", recipe["model"]["name"]) if drop_table else False
    _keep(project, "undo", current)
    _put(project, {"recipe": recipe, "texts": {}})
    _kept(project, "redo", name).unlink(missing_ok=True)
    return {"name": recipe["model"]["name"], "table_removed": dropped}


def swap(project: Project, name: str) -> dict:
    """Undo or redo the last edit, or bring back a deleted model."""
    kind = _kept_kind(project, name)
    version = _read_kept(project, kind, name) if kind else None
    if not version:
        raise ProjectError("There is no other version of this model to go back to.")
    recipe = recipes(project).get(name.lower())
    if recipe is None:
        if name.lower() in taken(project):
            raise ProjectError(f"Something else is now called “{name}”, so the deleted model can't come back.")
        _refuse_existing(project, version["recipe"]["model"]["name"])
        _put(project, version)
        action = "restore"
    else:
        _editable(project, name)
        _check_edit(project, recipe, Model.model_validate(version["recipe"]["model"]))
        _keep(project, "redo" if kind == "undo" else "undo", _current(project, recipe))
        _put(project, version)
        action = kind
    _kept(project, kind, name).unlink(missing_ok=True)
    return {"name": version["recipe"]["model"]["name"], "action": action}


def lineage(project: Project) -> list[dict]:
    """Each table in the project and the ones it reads from, as the files stand now."""
    config = project.config
    found = {p.stem.lower(): (p.stem, "seed") for p in project.seed_files()}
    for folder in config.get("model-paths") or ["models"]:
        for path in (project.root / folder).rglob("*"):
            if path.suffix in {".sql", ".py"} and path.is_file():
                found[path.stem.lower()] = (path.stem, "model")
    manifest = project.read_artifact("manifest.json")
    for node in (manifest.get("nodes") or {}).values():
        if node.get("resource_type") == "snapshot" and (project.root / (node.get("original_file_path") or "?")).is_file():
            found[node["name"].lower()] = (node["name"], "snapshot")
    for table in database_tables(project).values():
        name = f"{table['schema']}.{table['table']}"
        found[name.lower()] = (name, "database table")
    for source in (manifest.get("sources") or {}).values():
        name = _source_name(source)
        if name.lower() not in found and (project.root / (source.get("original_file_path") or "?")).is_file():
            found[name.lower()] = (name, "source")

    parents = _parents(project, recipes(project))
    tables = []
    for key, (name, kind) in found.items():
        # A seed can share its name with something in the manifest, but reads from nothing.
        uses = sorted(p for p in parents.get(key, ()) if p and p != key) if kind != "seed" else []
        for missing in (p for p in uses if p not in found):
            tables.append({"name": missing, "type": "missing", "uses": []})
        tables.append({"name": name, "type": kind, "uses": [found[p][0] if p in found else p for p in uses]})
    unique = {(t["name"], t["type"]): t for t in tables}
    return sorted(unique.values(), key=lambda t: t["name"].lower())


# --- the files behind a model ---

def _paths(project: Project, name: str) -> dict[str, Path]:
    folder = project.root / (project.config.get("model-paths") or ["models"])[0]
    return {"sql": folder / f"{name}.sql", "yml": folder / f"_{name}.yml"}


def settings_file(project: Project, name: str) -> Path:
    return _paths(project, name)["yml"]


def _sources(model: dict) -> list[str]:
    return [model["source"], *([model["join"]["source"]] if model.get("join") else []), *(link["source"] for link in model.get("more") or [])]


def _listed(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _recipe_file(project: Project, name: str) -> Path:
    return project.root / SHARED / f"{name.lower()}.json"


def _read(path: Path) -> str | None:
    """The text with plain line endings, because Git on Windows changes them."""
    try:
        return path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n")
    except FileNotFoundError:
        return None


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _version(model: Model, sql: str, about: About) -> dict:
    texts = {"sql": sql, "yml": models.yml(model, about)}
    texts = {kind: text for kind, text in texts.items() if text}
    return {"texts": texts, "recipe": {
        "version": MORE_TABLES if model.more else VERSION,
        "model": model.model_dump(exclude={"editing"} if model.more else {"editing", "more"}),
        **({"about": about.model_dump()} if about != About() else {}),
        "files": {kind: _fingerprint(text) for kind, text in texts.items()},
    }}


def about(recipe: dict) -> About:
    return About.model_validate(recipe.get("about") or {})


def column_names(recipe: dict) -> list[str]:
    model = Model.model_validate(recipe["model"])
    return [c.name for c in model.columns] + ([model.count_name] if model.summary and model.count_name is not None else [])


def _carried(recipe: dict, model: Model) -> About:
    """The descriptions, following columns that were given another name."""
    before, texts = Model.model_validate(recipe["model"]), about(recipe)
    names = {(c.table, c.source): c.name for c in before.columns}
    columns = {c.name: texts.columns.get(names.get((c.table, c.source)), "") for c in model.columns}
    if model.summary and model.count_name is not None:
        columns[model.count_name] = texts.columns.get(before.count_name, "") if before.summary else ""
    return texts.model_copy(update={"columns": {name: text for name, text in columns.items() if text}})


def _valid(recipe, name: str) -> bool:
    try:
        model = Model.model_validate(recipe["model"])
        about(recipe)
        return (recipe["version"] == (MORE_TABLES if model.more else VERSION) and isinstance(recipe["files"], dict) and "sql" in recipe["files"]
                and bool(NAME.fullmatch(model.name)) and model.name.lower() == name.lower())
    except (KeyError, TypeError, ValidationError):
        return False


def recipes(project: Project) -> dict[str, dict]:
    """By lower-case name. One whose files are all gone was deleted by hand, so it's skipped."""
    found = {}
    for path in (project.root / SHARED).glob("*.json"):
        try:
            recipe = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if _valid(recipe, path.stem) and any(p.is_file() for p in _paths(project, recipe["model"]["name"]).values()):
            found[path.stem.lower()] = recipe
    return found


def difference(project: Project, recipe: dict) -> str | None:
    for kind, path in _paths(project, recipe["model"]["name"]).items():
        text, expected = _read(path), recipe["files"].get(kind)
        shown = path.relative_to(project.root).as_posix()
        if text is None and expected:
            return f"{shown} is missing"
        if text is not None and not expected:
            return f"{shown} was added by hand"
        if text is not None and _fingerprint(text) != expected:
            return f"{shown} was changed by hand"
    return None


def _editable(project: Project, name: str) -> dict:
    recipe = recipes(project).get(name.lower())
    if not recipe:
        raise ProjectError(f"“{name}” wasn't made in dbt Studio, so it can't be changed here.")
    problem = difference(project, recipe)
    if problem:
        raise ProjectError(f"{problem}, so dbt Studio is leaving this model alone. Change it in that file instead.")
    return recipe


def _current(project: Project, recipe: dict) -> dict:
    texts = {kind: _read(path) for kind, path in _paths(project, recipe["model"]["name"]).items()}
    return {"recipe": recipe, "texts": {kind: text for kind, text in texts.items() if text is not None}}


def _put(project: Project, version: dict):
    """Make the project hold exactly this version (no texts: no model). All or nothing."""
    name = version["recipe"]["model"]["name"]
    wanted = {path: version["texts"].get(kind) for kind, path in _paths(project, name).items()}
    wanted[_recipe_file(project, name)] = json.dumps(version["recipe"], indent=2, ensure_ascii=False) + "\n" if version["texts"] else None
    before = {path: path.read_bytes() if path.is_file() else None for path in wanted}

    def write(path, data):
        if data is None:
            path.unlink(missing_ok=True)
        else:
            write_file(path, data)

    try:
        for path, text in wanted.items():
            write(path, None if text is None else text.encode("utf-8"))
    except BaseException:
        for path, data in before.items():
            write(path, data)
        raise


def _refuse_existing(project: Project, name: str):
    for path in _paths(project, name).values():
        if path.exists():
            raise ProjectError(f"{path.name} already exists in the {path.parent.name} folder. Choose another name.")


def taken(project: Project) -> set[str]:
    return project.model_names() | {p.stem.lower() for p in project.seed_files()}


def _saved(project: Project, version: dict) -> dict:
    name = version["recipe"]["model"]["name"]
    paths = _paths(project, name)
    return {"name": name, "files": [paths[kind].relative_to(project.root).as_posix() for kind in version["texts"]]}


# --- the version kept for undo ---

def _kept(project: Project, kind: str, name: str) -> Path:
    if not NAME.fullmatch(name):
        raise ProjectError("There is no model with that name.")
    return project.private / "models" / kind / f"{name.lower()}.json"


def _kept_kind(project: Project, name: str) -> str | None:
    return next((kind for kind in ("undo", "redo") if _kept(project, kind, name).is_file()), None)


def _keep(project: Project, kind: str, version: dict):
    write_file(_kept(project, kind, version["recipe"]["model"]["name"]), json.dumps(version).encode("utf-8"))


def _read_kept(project: Project, kind: str, name: str) -> dict | None:
    try:
        version = json.loads(_kept(project, kind, name).read_text("utf-8"))
        return version if _valid(version["recipe"], name) and version["texts"]["sql"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


# --- what depends on what ---

def _refs(path: Path) -> set[str]:
    # dbt still follows a ref() in a "--" comment, but not in a {# #} one.
    text = JINJA_COMMENT.sub("", _read(path) or "")
    return {name.lower() for name in REF.findall(text)} | {".".join(pair).lower() for pair in SOURCE.findall(text)}


def _source_name(source: dict) -> str:
    return f"{source.get('source_name')}.{source.get('name')}"


def _parents(project: Project, recipes: dict[str, dict]) -> dict[str, set[str]]:
    """For each thing in the project, the names it reads from, in lower case.

    The files are read as well as dbt's manifest, which is out of date until the next build.
    """
    parents: dict[str, set[str]] = {}
    config = project.config
    for setting, default in CODE_FOLDERS.items():
        for folder in config.get(setting) or [default]:
            for path in (project.root / folder).rglob("*"):
                if path.suffix in {".sql", ".py"} and path.is_file():
                    parents.setdefault(path.stem.lower(), set()).update(_refs(path))
    manifest = project.read_artifact("manifest.json")
    nodes = manifest.get("nodes") or {}
    sources = {key: {"name": _source_name(source)} for key, source in (manifest.get("sources") or {}).items()}
    for section in ("nodes", "exposures", "semantic_models", "unit_tests"):
        for node in (manifest.get(section) or {}).values():
            if not (project.root / (node.get("original_file_path") or "?")).is_file():
                continue  # deleted since the last build
            # A column check counts as part of the model it checks.
            name = ((nodes.get(node.get("attached_node")) or node).get("name") or "").lower()
            if name not in recipes:
                for parent in (node.get("depends_on") or {}).get("nodes") or []:
                    parents.setdefault(name, set()).add((nodes.get(parent) or sources.get(parent) or {}).get("name", "").lower())
    return parents


def reads_from(project: Project) -> dict[str, set[str]]:
    return _parents(project, recipes(project))


def used_by(project: Project) -> dict[str, list[str]]:
    """What reads from each thing in the project, by lower-case name."""
    users: dict[str, list[str]] = {}
    for user, sources in sorted(_parents(project, recipes(project)).items()):
        for source in sources - {user}:
            users.setdefault(source, []).append(user)
    return users


def _users(parents: dict[str, set[str]], name: str) -> list[str]:
    return sorted(user for user, sources in parents.items() if name in sources and user != name)


def _check_edit(project: Project, recipe: dict, model: Model):
    name = recipe["model"]["name"]
    if model.name != name:
        raise ProjectError("A saved model can't be renamed. Make a new one with the other name instead.")
    parents = _parents(project, recipes(project))
    below, queue = {name.lower()}, [name.lower()]
    while queue:
        for user in _users(parents, queue.pop()):
            if user not in below:
                below.add(user)
                queue.append(user)
    for source in (label(s) for s in _sources(model.model_dump())):
        if source.lower() in below:
            raise ProjectError(f"“{name}” can't use “{source}”, because that would make it depend on itself.")


def remove_table(project: Project, kind: str, name: str) -> bool:
    """Remove the table of a seed or model. The caller holds the runner's lock, so dbt isn't running."""
    nodes = (project.read_artifact("manifest.json").get("nodes") or {}).values()
    node = next((n for n in nodes if n.get("resource_type") == kind and n.get("name") == name), None)
    path = project.warehouse()
    if not node or not node.get("relation_name") or not path.is_file():
        return False
    try:
        with duckdb.connect(str(path)) as connection:
            found = connection.execute(
                "select table_type from information_schema.tables where table_schema = ? and table_name = ?",
                [node["schema"], node.get("alias") or name]).fetchone()
            if not found:
                return False
            connection.execute(f"drop {'view' if found[0] == 'VIEW' else 'table'} {node['relation_name']}")
            return True
    except duckdb.Error as exc:
        raise ProjectError(f"The table couldn't be removed, so nothing was deleted. Close anything else using the database and try again. ({exc})")


def name_list(names: list[str]) -> str:
    quoted = [f"“{n}”" for n in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"
