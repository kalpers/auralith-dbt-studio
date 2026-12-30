"""Where things live in the dbt project, and what is in it."""
import json
import re
from pathlib import Path

import yaml


# The app's files that belong in Git with the project.
SHARED = "dbt_studio"


class ProjectError(Exception):
    """A problem the user can act on; the text is shown as is."""


class Project:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.target = self.root / "target"
        # The app's own files: earlier versions of seeds, and the last result.
        self.private = self.root / ".studio"

    def _yaml(self, name: str) -> dict:
        path = self.root / name
        try:
            return yaml.safe_load(path.read_text("utf-8")) or {}
        except FileNotFoundError:
            raise ProjectError(f"{name} was not found in {self.root}.")
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            raise ProjectError(f"{name} could not be read: {exc}")

    @property
    def config(self) -> dict:
        return self._yaml("dbt_project.yml")

    @property
    def title(self) -> str:
        """What the page is called. dbt's own project name can't have spaces, so this is separate."""
        try:
            text = " ".join((self.root / SHARED / "title.txt").read_text("utf-8-sig").split())
        except (OSError, UnicodeDecodeError):
            text = ""
        return text[:100] or str(self.config.get("name") or "dbt Studio")

    @property
    def seeds_dir(self) -> Path:
        return self.root / (self.config.get("seed-paths") or ["seeds"])[0]

    def seed_files(self) -> list[Path]:
        folder = self.seeds_dir
        return sorted(folder.rglob("*.csv")) if folder.is_dir() else []

    def model_names(self) -> set[str]:
        names = set()
        for folder in self.config.get("model-paths") or ["models"]:
            for pattern in ("*.sql", "*.py"):
                names.update(p.stem.lower() for p in (self.root / folder).rglob(pattern))
        return names

    def warehouse(self) -> Path:
        """The DuckDB file that dbt's default target writes to."""
        name = self.config.get("profile")
        profile = self._yaml("profiles.yml").get(name) or {}
        target = profile.get("target", "default")
        output = (profile.get("outputs") or {}).get(target) or {}
        path = str(output.get("path", ""))
        if output.get("type") != "duckdb" or not path or re.search(r"\{\{|^:memory:|^md:", path):
            raise ProjectError("Previews need a DuckDB file path written out in profiles.yml.")
        return (self.root / path).resolve()

    def read_artifact(self, name: str) -> dict:
        try:
            return json.loads((self.target / name).read_text("utf-8"))
        except (OSError, ValueError):
            return {}
