"""Build the project in a shared Postgres database, from this computer.

dbt-oss can't write to Postgres yet, so this uses dbt Core. It lives in a folder of its
own, because both are called "dbt". Its login is a separate one, that should only be able
to change its own schema. Everything else works like the build in DuckDB.
"""
import os
import subprocess
import sys
import threading
from pathlib import Path

from pydantic import BaseModel

from . import sources
from .failures import PREVIEWED, queries
from .postgres import Address, _keep_password, _open, _password, connection
from .project import Project, ProjectError
from .runner import Runner
from .seeds import write_file
from .warehouse import cells

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / ".venv-postgres"
REQUIREMENTS = ROOT / "deploy" / "requirements.txt"
_installing = threading.Lock()


class Target(Address):
    db_schema: str


class Setup(BaseModel):
    user: str
    password: str = ""
    db_schema: str = "analytics"


# --- where it builds ---

def status(project: Project) -> dict:
    target = _target(project)
    return {"target": target.model_dump() if target else None, "installed": installed()}


def set_up(project: Project, wanted: Setup) -> dict:
    """The same server and database as the tables, because one Postgres database can't read another."""
    reading = connection(project)
    if not reading:
        raise ProjectError("Connect to a Postgres database first.")
    target = Target(**{**reading, "user": wanted.user.strip(), "db_schema": wanted.db_schema.strip()})
    if not target.user or not target.db_schema:
        raise ProjectError("Fill in the user name and schema.")
    password = wanted.password or _password(target)
    _check(project, target, password)
    _keep_password(target, password)
    write_file(_file(project), target.model_dump_json().encode("utf-8"))
    return status(project)


def _file(project: Project) -> Path:
    return project.private / "postgres_build.json"


def _target(project: Project) -> Target | None:
    try:
        return Target.model_validate_json(_file(project).read_text("utf-8"))
    except (OSError, ValueError):
        return None


def _check(project: Project, target: Target, password: str):
    """Refuse anything that could change tables dbt didn't make. Runs before every build."""
    schema, tables = target.db_schema, sources.tables(project).values()
    if schema.lower() in {t["schema"].lower() for t in tables}:
        raise ProjectError(f"“{schema}” holds tables you start from. Build in a schema of its own, such as analytics.")
    with _open(target, password) as db:  # a read-only session
        if db.execute("select rolsuper from pg_roles where rolname = current_user").fetchone()[0]:
            raise ProjectError(f"“{target.user}” is an administrator, so a mistake could change any table. Use a login that can only change its own schema.")
        found = db.execute("select has_schema_privilege(oid, 'create, usage') from pg_namespace where nspname = %s", [schema]).fetchone()
        if not found or not found[0]:
            raise ProjectError(f"There is no schema “{schema}” that “{target.user}” can build in. Ask whoever runs the database to create it.")
        others = db.execute("""select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where n.nspname = %s and c.relkind in ('r', 'p', 'v', 'm', 'f') and pg_get_userbyid(c.relowner) <> current_user order by 1""", [schema]).fetchall()
        if others:
            raise ProjectError(f"“{schema}” also holds tables made by someone else, such as “{others[0][0]}”. Use a schema that holds nothing else.")
        for t in tables:
            name = f"{t['schema']}.{t['table']}"
            readable = db.execute("""select has_schema_privilege(n.oid, 'usage') and has_table_privilege(c.oid, 'select')
                from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = %s and c.relname = %s""", [t["schema"], t["table"]]).fetchone()
            if not readable:
                raise ProjectError(f"“{name}” isn't in the database “{target.database}”.")
            if not readable[0]:
                raise ProjectError(f"“{target.user}” isn't allowed to read “{name}”. Ask whoever runs the database for access.")


# --- dbt Core ---

def executable() -> Path:
    return CORE / ("Scripts/dbt.exe" if os.name == "nt" else "bin/dbt")


def installed() -> bool:
    try:
        return executable().is_file() and (CORE / "studio-requirements.txt").read_text("utf-8") == REQUIREMENTS.read_text("utf-8")
    except OSError:
        return False


def install():
    if not _installing.acquire(blocking=False):
        raise ProjectError("dbt Core is already being installed. Wait for that to finish.")
    try:
        if installed():
            return
        python = CORE / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        _run([getattr(sys, "_base_executable", None) or sys.executable, "-m", "venv", "--clear", CORE])
        _run([python, "-m", "pip", "install", "--disable-pip-version-check", "--quiet", "-r", REQUIREMENTS])
        # Written last, so a half-finished install is done again.
        (CORE / "studio-requirements.txt").write_text(REQUIREMENTS.read_text("utf-8"), "utf-8")
    finally:
        _installing.release()


def _run(command: list):
    try:
        done = subprocess.run([str(c) for c in command], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=1800, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProjectError(f"dbt Core couldn't be installed: {exc}")
    if done.returncode:
        raise ProjectError(f"dbt Core couldn't be installed. Check your internet connection, then try again. ({(done.stderr or done.stdout).strip()[-400:]})")


# --- building ---

class PostgresRunner(Runner):
    saved_as = "last_postgres_build.json"

    def __init__(self, project: Project, other: Runner):
        # dbt's own files go to another folder, so they don't replace those of the build in DuckDB.
        separate = Project(project.root)
        separate.target = project.private / "postgres" / "target"
        super().__init__(separate, executable(), other)

    def start(self, full_refresh: bool) -> dict:
        target = _target(self.project)
        if not target:
            raise ProjectError("Choose where to build first.")
        if not installed():
            raise ProjectError("Install dbt Core first.")
        _check(self.project, target, _password(target))
        return super().start(full_refresh)

    def _command(self) -> tuple[list[str], dict[str, str]]:
        target = _target(self.project)
        local = target.host.lower() in {"localhost", "127.0.0.1", "::1"}
        return [
            str(self.dbt), "--no-use-colors", "build", "--project-dir", str(self.project.root), "--profiles-dir", str(ROOT / "deploy"),
            "--profile", "postgres", "--target-path", str(self.project.target), "--log-path", str(self.project.target.with_name("logs")),
        ], {
            "DBT_POSTGRES_HOST": target.host, "DBT_POSTGRES_PORT": str(target.port), "DBT_POSTGRES_DATABASE": target.database,
            "DBT_POSTGRES_USER": target.user, "DBT_POSTGRES_SCHEMA": target.db_schema,
            "DBT_POSTGRES_SSLMODE": "prefer" if local or not target.encrypt else "require",
            "DBT_ENV_SECRET_POSTGRES_PASSWORD": _password(target),
            "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "PYTHONUTF8": "1",
        }

    def _finish(self, summary: dict, manifest: dict):
        for row in summary["results"]:
            row["can_preview"] = False  # "View rows" reads the tables in DuckDB

    def failing_rows(self, test_id: str) -> dict:
        target = _target(self.project)
        if not target:
            raise ProjectError("Choose where to build first.")
        name, column, attempts = queries(self.project, test_id)
        for query, order, whole in attempts:
            try:
                with _open(target, _password(target)) as db:
                    total = db.execute(f"select count(*) from ({query}\n) as found".encode()).fetchone()[0]
                    ordered = f" order by {order}" if order else ""
                    cursor = db.execute(f"select * from ({query}\n) as found{ordered} limit {PREVIEWED + 1}".encode())
                    return {"name": name, "column": column if whole else None, "total": total,
                            **cells([c.name for c in cursor.description], cursor.fetchall())}
            except ProjectError as exc:
                problem = exc
        raise ProjectError(f"The rows couldn't be read. Build again, then try once more. ({problem})")
