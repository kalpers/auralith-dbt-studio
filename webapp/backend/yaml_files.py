"""The YAML files that hold settings and descriptions for seeds and models.

The app only rewrites files that it wrote itself, because rewriting YAML loses its comments.
"""
from pathlib import Path

import yaml

from .project import Project

HEADER = "# Written by dbt Studio. Change it there, because it can't keep comments added here.\n"
HEADERS = (HEADER, "# Written by dbt Studio: columns to load as text, so codes keep their leading zeros.\n")


def entries(project: Project) -> dict[tuple[str, str], list[tuple[Path, dict]]]:
    """Each place that describes a seed or model, by ("seeds" or "models", lower-case name)."""
    config, found = project.config, {}
    folders = (config.get("seed-paths") or ["seeds"]) + (config.get("model-paths") or ["models"])
    paths = {path for folder in folders for pattern in ("*.yml", "*.yaml") for path in (project.root / folder).rglob(pattern)}
    for path in sorted(paths):
        try:
            content = yaml.safe_load(path.read_text("utf-8"))
        except (OSError, ValueError, yaml.YAMLError):
            continue  # dbt reports files it can't read
        for section in ("seeds", "models"):
            listed = content.get(section) if isinstance(content, dict) else None
            for entry in listed if isinstance(listed, list) else []:
                if isinstance(entry, dict):
                    found.setdefault((section, str(entry.get("name", "")).lower()), []).append((path, entry))
    return found


def ours(path: Path, section: str, name: str) -> bool:
    """The app wrote this file, and it's still only about this seed or model."""
    try:
        text = path.read_text("utf-8")
        content = yaml.safe_load(text)
        names = [str(entry["name"]).lower() for entry in content[section]]
    except (OSError, ValueError, yaml.YAMLError, KeyError, TypeError):
        return False
    return text.startswith(HEADERS) and names == [name.lower()] and set(content) <= {section, "version"}


def rewritable(path: Path, section: str, name: str) -> bool:
    return ours(path, section, name) and not has_comments(path.read_text("utf-8").split("\n", 1)[1])


def has_comments(text: str) -> bool:
    end = 0
    for token in yaml.scan(text):
        if "#" in text[end:token.start_mark.index]:
            return True
        end = max(end, token.end_mark.index)
    return "#" in text[end:]


def written(section: str, entry: dict) -> bytes:
    return (HEADER + yaml.safe_dump({section: [entry]}, sort_keys=False, allow_unicode=True)).encode("utf-8")
