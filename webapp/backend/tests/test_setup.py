"""First-time setup, with the slow downloads replaced by stand-ins."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webapp.backend import postgres_build
from webapp.backend.main import create_app

SETUP = Path(__file__).resolve().parents[2] / "setup.py"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("studio_setup", SETUP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    web = tmp_path / "webapp"
    (web / "frontend" / "src").mkdir(parents=True)
    (web / "frontend" / "src" / "a.js").write_text("1")
    (web / "requirements.txt").write_text("dbt-oss>=2,<3\nfastapi\n")
    scripts = tmp_path / ".venv" / "Scripts"
    for name, value in {"ROOT": tmp_path, "PROJECT": tmp_path, "VENV": tmp_path / ".venv", "PYTHON": scripts / "python.exe",
                        "REQUIREMENTS": web / "requirements.txt", "INSTALLED": tmp_path / ".venv" / "studio-requirements.txt",
                        "FRONTEND": web / "frontend", "LOG": tmp_path / ".studio" / "setup.log"}.items():
        monkeypatch.setattr(module, name, value)
    module.steps = []

    def step(title, command, folder=None):
        module.steps.append(title)
        if "venv" in title:
            scripts.mkdir(parents=True, exist_ok=True)
            module.PYTHON.write_text("")
        if title == "Preparing the page":
            built(module)
    monkeypatch.setattr(module, "step", step)
    monkeypatch.setattr(module, "find_npm", lambda: ("npm", ""))
    monkeypatch.setattr(module, "works", lambda python: True)
    return module


def built(module):
    page = module.FRONTEND / "dist" / "index.html"
    page.parent.mkdir(exist_ok=True)
    page.write_text("x")


def reply(monkeypatch, *answers):
    waiting = list(answers)
    def read(_):
        if not waiting:
            raise EOFError
        return waiting.pop(0)
    monkeypatch.setattr("builtins.input", read)


ALL = ["Creating the .venv folder", "Downloading Python packages", "Downloading what the page needs", "Preparing the page"]


def test_first_start_then_nothing_to_do(setup, monkeypatch, capsys):
    reply(monkeypatch, "maybe", "Y", "", "日本", "Café Shop 2026")
    setup.main()
    assert setup.steps == ALL
    assert (setup.PROJECT / "dbt_project.yml").read_text() == 'name: cafe_shop_2026\nversion: "1.0"\nprofile: cafe_shop_2026\n'
    assert TestClient(create_app(setup.PROJECT), base_url="http://127.0.0.1").get("/api/project").json() == {"title": "Café Shop 2026", "seeds": [], "deleted_seeds": [], "postgres": None, "database_tables": [], "postgres_build": {"target": None, "installed": postgres_build.installed()}}
    capsys.readouterr()
    setup.steps.clear()
    reply(monkeypatch)
    setup.main()
    assert setup.steps == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize("answers", [("n",), ()])
def test_nothing_changes_without_a_yes(setup, monkeypatch, answers):
    before = sorted(setup.ROOT.rglob("*"))
    reply(monkeypatch, *answers)
    with pytest.raises(SystemExit):
        setup.main()
    assert setup.steps == [] and sorted(setup.ROOT.rglob("*")) == before


def test_only_what_changed_is_updated(setup, monkeypatch):
    reply(monkeypatch, "y", "Shop")
    setup.main()
    setup.steps.clear()
    setup.REQUIREMENTS.write_text("dbt-oss>=2,<3\nfastapi\nnew-one\n")
    reply(monkeypatch, "y")
    setup.main()
    assert setup.steps == [ALL[1]]
    setup.steps.clear()
    later = (setup.FRONTEND / "dist" / "index.html").stat().st_mtime + 10
    os.utime(setup.FRONTEND / "src" / "a.js", (later, later))
    monkeypatch.setattr(setup, "find_npm", lambda: (None, "Node.js isn't installed."))
    reply(monkeypatch)
    setup.main()  # an older page still works, so this isn't a reason to stop
    assert setup.steps == []


def test_copied_folder_replaces_the_venv(setup, monkeypatch, capsys):
    reply(monkeypatch, "y", "Shop")
    setup.main()
    setup.steps.clear()
    monkeypatch.setattr(setup, "works", lambda python: False)
    reply(monkeypatch, "y")
    setup.main()
    assert setup.steps == ALL[:2] and "replace the .venv folder" in capsys.readouterr().out


def test_missing_node_is_explained_before_any_download(setup, monkeypatch):
    monkeypatch.setattr(setup, "find_npm", lambda: (None, "Node.js is too old (v18.0.0)."))
    with pytest.raises(SystemExit, match=r"too old[\s\S]*https://nodejs.org"):
        setup.main()
    assert setup.steps == [] and not setup.VENV.exists()


def test_existing_files_are_kept(setup, monkeypatch):
    (setup.PROJECT / "profiles.yml").write_text("# mine\nwork:\n  target: dev\n")
    (setup.PROJECT / ".gitignore").write_text("mine\n")
    reply(monkeypatch, "Shop")
    setup.new_project()
    assert (setup.PROJECT / "profiles.yml").read_text() == "# mine\nwork:\n  target: dev\n"
    assert (setup.PROJECT / ".gitignore").read_text() == "mine\n"
    assert "profile: work\n" in (setup.PROJECT / "dbt_project.yml").read_text()


@pytest.mark.parametrize("log, words", [
    ("ERROR: Could not find a version that satisfies the requirement fastapi (from versions: none)", "internet connection"),
    ("npm error code ENOTFOUND", "internet connection"),
    ("NewConnectionError('<pip...>: [Errno 11001] getaddrinfo failed')", "internet connection"),
    ("OSError: [Errno 28] No space left on device", "disk is full"),
    ("SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED]", "IT team"),
    ("[WinError 5] Access is denied: 'dbt.exe'", "in use"),
    ("something new", "Something went wrong"),
])
def test_failures_are_explained(setup, log, words):
    assert words in setup.explain(log)


@pytest.mark.parametrize("title, name", [("Shop", "shop"), ("2026 sales!", "project_2026_sales"), ("--", ""), ("2026", "")])
def test_project_names(setup, title, name):
    assert setup.slug(title) == name


def test_empty_project_build_is_explained(tmp_path):
    from .test_dbt import Studio
    studio = Studio(tmp_path)
    for path in ("models/stg_customers.sql", "seeds/customers.csv"):
        (tmp_path / path).unlink()
    run = studio.build()
    assert run["ok"] and [p["title"] for p in run["problems"]] == ["There is nothing to build yet"]


def test_runs_with_only_the_standard_library():
    done = subprocess.run([sys.executable, "-S", "-c", f"import runpy; runpy.run_path({str(SETUP)!r}, run_name='check')"], capture_output=True)
    assert done.returncode == 0, done.stderr
