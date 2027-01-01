"""The HTTP API, and the built frontend when there is one."""
import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit

import duckdb
from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import descriptions, latest, library, models, postgres, postgres_build, publish, seed_bin, sources
from .chart import Choice, chart
from .columns import keep_as_text
from .download import TYPES, chunks, table_file
from .excel import ChooseSheet
from .failures import failing_rows
from .project import Project, ProjectError
from .runner import Busy, Runner
from .seeds import MAX_BYTES, SeedExists, other_version, save_seed, swap_version
from .warehouse import missing_table, opened, relation, sample

WEBAPP = Path(__file__).resolve().parents[1]
LOCAL = ["127.0.0.1", "localhost"]

# Some Windows PCs register .js as text/plain, and browsers then refuse to run it.
mimetypes.add_type("text/javascript", ".js")


class BuildOptions(BaseModel):
    full_refresh: bool = False


class TextColumns(BaseModel):
    columns: list[str]


class Publication(BaseModel):
    title: str
    items: list[str]
    version: str
    name: str = ""
    email: str = ""


class Refresh(BaseModel):
    rows: int | None = postgres.ROWS  # None copies them all


class TableCopy(Refresh):
    in_schema: str
    name: str


class DeleteOptions(BaseModel):
    drop_table: bool = False


def default_dbt() -> Path:
    return Path(sys.executable).with_name("dbt.exe" if os.name == "nt" else "dbt")


def create_app(root: Path | None = None, dbt: Path | None = None) -> FastAPI:
    project = Project(root or os.environ.get("DBT_STUDIO_PROJECT") or WEBAPP.parent)
    runner = Runner(project, dbt or default_dbt())
    in_postgres = postgres_build.PostgresRunner(project, runner)
    app = FastAPI(title="dbt Studio")
    app.state.runner = runner
    app.state.in_postgres = in_postgres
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
        users = library.used_by(project)
        return {
            "title": project.title,
            "seeds": [
                {"name": p.stem, "bytes": p.stat().st_size, "other_version": other_version(project, p.stem),
                 "used_by": users.get(p.stem.lower(), [])}
                for p in project.seed_files()
            ],
            "deleted_seeds": seed_bin.deleted(project),
            "postgres": postgres.connection(project),
            "postgres_build": postgres_build.status(project),
            "database_tables": sources.listing(project, users),
        }

    @app.post("/api/postgres")
    def connect_postgres(login: postgres.Login):
        return postgres.connect(project, login)

    @app.post("/api/postgres/forget")
    def forget_postgres():
        postgres.forget(project)
        return {}

    @app.get("/api/postgres/tables")
    def postgres_tables():
        return postgres.available(project)

    @app.post("/api/postgres-build/setup")
    def set_up_postgres_build(wanted: postgres_build.Setup):
        return postgres_build.set_up(project, wanted)

    @app.post("/api/postgres-build/install")
    def install_core():
        postgres_build.install()
        return postgres_build.status(project)

    @app.post("/api/postgres-build", status_code=202)
    def build_in_postgres(options: BuildOptions):
        return in_postgres.start(options.full_refresh)

    @app.get("/api/postgres-build")
    def latest_postgres_build():
        return in_postgres.current or {"state": "none"}

    @app.get("/api/postgres-build/failures/{test_id}")
    def postgres_failures(test_id: str):
        return in_postgres.failing_rows(test_id)

    @app.post("/api/tables", status_code=201)
    def add_table(table: TableCopy):
        return postgres.copy(project, runner.exclusive(), table.in_schema, table.name, table.rows)

    @app.post("/api/tables/{name}/refresh")
    def refresh_table(name: str, options: Refresh):
        return postgres.refresh(project, runner.exclusive(), name, options.rows)

    @app.post("/api/tables/{name}/delete")
    def remove_table(name: str):
        with runner.exclusive():
            return sources.remove(project, name, library.used_by(project).get(name.lower(), []))

    @app.post("/api/seeds")
    def upload(file: UploadFile, overwrite: bool = Form(False), sheet: str | None = Form(None)):
        data = file.file.read(MAX_BYTES + 1)
        with runner.exclusive():
            return save_seed(project, file.filename or "", data, overwrite, sheet)

    @app.post("/api/seeds/{name}/swap")
    def swap(name: str):
        with runner.exclusive():
            return swap_version(project, name)

    @app.post("/api/seeds/{name}/delete")
    def delete_seed(name: str, options: DeleteOptions):
        with runner.exclusive():
            return seed_bin.delete(project, name, options.drop_table)

    @app.post("/api/seeds/{name}/restore")
    def restore_seed(name: str):
        with runner.exclusive():
            return seed_bin.restore(project, name)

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
            name, table = relation(project, unique_id)
            with opened(project) as connection:
                try:
                    return {"name": name, **sample(connection, f"select * from {table}")}
                except duckdb.CatalogException:
                    raise missing_table()
                except duckdb.Error as exc:
                    raise ProjectError(f"The table couldn't be read: {exc}")

    @app.post("/api/chart/{unique_id}")
    def draw_chart(unique_id: str, choice: Choice):
        with runner.exclusive():
            return chart(project, unique_id, choice)

    @app.get("/api/download/{unique_id}")
    def download(unique_id: str, format: str = "xlsx"):
        with runner.exclusive():
            name, file = table_file(project, unique_id, format)
        filename = quote(f"{name}.{format}")
        return StreamingResponse(chunks(file), media_type=TYPES[format],
                                 headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})

    @app.get("/api/failures/{test_id}")
    def failures(test_id: str):
        with runner.exclusive():
            return failing_rows(project, test_id)

    @app.get("/api/lineage")
    def lineage():
        return library.lineage(project)

    @app.get("/api/sources")
    def list_sources():
        return models.sources(project)

    @app.get("/api/sources/{unique_id}")
    def source_columns(unique_id: str):
        with runner.exclusive():
            return models.columns(project, unique_id)

    @app.post("/api/models/preview")
    def preview_model(model: models.Model):
        with runner.exclusive():
            return library.preview(project, model)

    @app.post("/api/models", status_code=201)
    def create_model(model: models.Model):
        with runner.exclusive():
            return library.create(project, model)

    @app.get("/api/models")
    def list_models():
        return library.listing(project)

    @app.get("/api/models/{name}")
    def model_choices(name: str):
        return library.choices(project, name)

    @app.put("/api/models/{name}")
    def update_model(name: str, model: models.Model):
        with runner.exclusive():
            return library.update(project, name, model)

    @app.post("/api/models/{name}/delete")
    def delete_model(name: str, options: DeleteOptions):
        with runner.exclusive():
            return library.delete(project, name, options.drop_table)

    @app.post("/api/models/{name}/swap")
    def swap_model(name: str):
        with runner.exclusive():
            return library.swap(project, name)

    @app.get("/api/descriptions")
    def list_descriptions():
        with runner.exclusive():
            return descriptions.listing(project)

    @app.put("/api/descriptions")
    def save_description(wanted: descriptions.Description):
        with runner.exclusive():
            return descriptions.save(project, wanted)

    @app.get("/api/publish")
    def publish_status():
        return publish.status(project)

    @app.post("/api/publish", status_code=201)
    def publish_changes(body: Publication):
        # Only a build is a problem here: it can't change these files, but it's still judging them.
        if runner.building:
            raise Busy
        return publish.publish(project, body.title, body.items, body.version, body.name, body.email)

    @app.get("/api/latest")
    def latest_state():
        return latest.state(project)

    @app.post("/api/latest")
    def get_latest(switch: bool = False):
        with runner.exclusive():
            return latest.get_latest(project, switch)

    dist = WEBAPP / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
