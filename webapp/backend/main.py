"""The HTTP API, and the built frontend when there is one."""
import math
import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import duckdb
from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .columns import keep_as_text
from .excel import ChooseSheet
from .project import Project, ProjectError
from .runner import Busy, Runner
from .seeds import MAX_BYTES, SeedExists, other_version, save_seed, swap_version

WEBAPP = Path(__file__).resolve().parents[1]
LOCAL = ["127.0.0.1", "localhost"]
PREVIEW_ROWS = 100

# Some Windows PCs register .js as text/plain, and browsers then refuse to run it.
mimetypes.add_type("text/javascript", ".js")


class BuildOptions(BaseModel):
    full_refresh: bool = False


class TextColumns(BaseModel):
    columns: list[str]


def default_dbt() -> Path:
    return Path(sys.executable).with_name("dbt.exe" if os.name == "nt" else "dbt")


def create_app(root: Path | None = None, dbt: Path | None = None) -> FastAPI:
    project = Project(root or os.environ.get("DBT_STUDIO_PROJECT") or WEBAPP.parent)
    runner = Runner(project, dbt or default_dbt())
    app = FastAPI(title="dbt Studio")
    app.state.runner = runner
    # There is no login, so only this computer's own pages may use the API.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL)

    @app.middleware("http")
    async def same_computer_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method != "GET" and origin and urlsplit(origin).hostname not in LOCAL:
            return JSONResponse({"detail": "Requests from other websites aren't allowed."}, 403)
        return await call_next(request)

    @app.exception_handler(ProjectError)
    async def project_error(_, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(Busy)
    async def busy(_, exc):
        return JSONResponse({"detail": "A build is running. Try again when it finishes."}, 409)

    @app.exception_handler(SeedExists)
    async def seed_exists(_, exc):
        return JSONResponse({"detail": f"A seed called “{exc.name}” already exists.", "exists": exc.name}, 409)

    @app.exception_handler(ChooseSheet)
    async def choose_sheet(_, exc):
        return JSONResponse({"detail": "Choose which sheet to use.", "sheets": exc.sheets}, 409)

    @app.get("/api/project")
    def get_project():
        return {
            "name": project.config.get("name"),
            "seeds": [
                {"name": p.stem, "bytes": p.stat().st_size, "other_version": other_version(project, p.stem)}
                for p in project.seed_files()
            ],
        }

    @app.post("/api/seeds")
    def upload(file: UploadFile, overwrite: bool = Form(False), sheet: str | None = Form(None)):
        data = file.file.read(MAX_BYTES + 1)
        with runner.exclusive():
            return save_seed(project, file.filename or "", data, overwrite, sheet)

    @app.post("/api/seeds/{name}/swap")
    def swap(name: str):
        with runner.exclusive():
            return swap_version(project, name)

    @app.post("/api/seeds/{name}/text")
    def keep_text(name: str, body: TextColumns):
        with runner.exclusive():
            return keep_as_text(project, name, body.columns)

    @app.post("/api/build", status_code=202)
    def build(options: BuildOptions):
        return runner.start(options.full_refresh)

    @app.get("/api/build")
    def latest_build():
        return runner.current or {"state": "none"}

    @app.get("/api/preview/{unique_id}")
    def preview(unique_id: str):
        with runner.exclusive():
            node = (project.read_artifact("manifest.json").get("nodes") or {}).get(unique_id) or {}
            relation = node.get("relation_name")
            path = project.warehouse()
            if not relation or not path.is_file():
                raise ProjectError("There is no table to preview yet. Run a build first.")
            try:
                # Opened for this one query, and closed before the lock is released.
                with duckdb.connect(str(path), read_only=True) as connection:
                    cursor = connection.execute(f"select * from {relation} limit {PREVIEW_ROWS + 1}")
                    columns = [c[0] for c in cursor.description]
                    rows = cursor.fetchall()
            except duckdb.Error as exc:
                raise ProjectError(f"The table couldn't be read: {exc}")
        return {
            "name": node["name"],
            "columns": columns,
            "rows": [[_cell(v) for v in row] for row in rows[:PREVIEW_ROWS]],
            "truncated": len(rows) > PREVIEW_ROWS,
        }

    dist = WEBAPP / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app


def _cell(value):
    """Keep what JSON and JavaScript hold exactly; show the rest as text."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int) and abs(value) <= 2**53:
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return str(value)
