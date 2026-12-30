"""Delete a seed, keeping a copy in .studio/ so it can be brought back."""
import json
from pathlib import Path

from . import library
from .columns import app_settings, find_seed
from .project import Project, ProjectError
from .seeds import write_file


def deleted(project: Project) -> list[str]:
    """Names that can be brought back: nothing else has taken them since."""
    taken = library.taken(project)
    return sorted(name for name in _kept(project) if name.lower() not in taken)


def delete(project: Project, name: str, drop_table: bool) -> dict:
    seed = find_seed(project, name)
    if not seed:
        raise ProjectError(f"There is no seed called “{name}”.")
    name = seed.stem
    users = library.used_by(project).get(name.lower())
    if users:
        raise ProjectError(f"“{name}” can't be deleted because {library.name_list(users)} {'uses' if len(users) == 1 else 'use'} it.")

    files = [seed, *filter(None, [app_settings(seed)])]
    before = {path: path.read_bytes() for path in files}
    # The copy comes first, so the data is never in fewer places than one.
    folder = _folder(project)
    write_file(folder / f"{name.lower()}.csv", before[seed])
    write_file(folder / f"{name.lower()}.json", json.dumps({
        "name": name,
        "path": seed.relative_to(project.root).as_posix(),
        "settings": before[files[1]].decode("utf-8") if len(files) > 1 else None,
    }).encode("utf-8"))
    try:
        for path in files:
            path.unlink()
        dropped = library.remove_table(project, "seed", name) if drop_table else False
    except BaseException as exc:
        for path, data in before.items():
            if not path.exists():
                write_file(path, data)
        if isinstance(exc, OSError):
            raise ProjectError(f"{seed.name} couldn't be deleted. If it's open in Excel or another program, close it and try again.")
        raise
    return {"name": name, "table_removed": dropped}


def restore(project: Project, name: str) -> dict:
    record = next((r for key, r in _kept(project).items() if key.lower() == name.lower()), None)
    if not record:
        raise ProjectError(f"There is no deleted seed called “{name}”.")
    if name.lower() in library.taken(project):
        raise ProjectError(f"Something else is now called “{record['name']}”, so the deleted seed can't come back.")
    seed = project.root / record["path"]
    settings = seed.with_name(f"_{seed.stem}_columns.yml")
    if record["settings"] and not settings.exists():
        write_file(settings, record["settings"].encode("utf-8"))
    folder = _folder(project)
    write_file(seed, (folder / f"{name.lower()}.csv").read_bytes())
    for suffix in ("json", "csv"):
        (folder / f"{name.lower()}.{suffix}").unlink()
    return {"name": record["name"]}


def _folder(project: Project) -> Path:
    return project.private / "deleted"


def _kept(project: Project) -> dict[str, dict]:
    found = {}
    for path in _folder(project).glob("*.json"):
        try:
            record = json.loads(path.read_text("utf-8"))
            if path.with_suffix(".csv").is_file() and record["path"] and record["name"].lower() == path.stem:
                found[record["name"]] = {"settings": None, **record}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return found
