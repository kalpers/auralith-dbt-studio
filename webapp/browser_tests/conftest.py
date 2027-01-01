"""Opens dbt Studio in Microsoft Edge, on throwaway projects with made-up data."""
import shutil
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import expect

from webapp.backend.main import WEBAPP, create_app

BUILD = 120_000  # the first dbt run in a new folder can take a minute
TABLES = {
    "orders": "id,customer_id,amount,status\n1,10,20,paid\n2,10,7,returned\n3,11,30,paid\n4,12,5,paid\n",
    "customers": "id,name,region_id\n10,Ana,1\n11,Ben,2\n12,Cy,1\n",
    "regions": "id,region\n1,East\n2,West\n",
}

expect.set_options(timeout=15_000)


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {"channel": "msedge", **browser_type_launch_args}  # it's part of Windows, so nothing is downloaded


def new_project(root):
    (root / "models").mkdir(parents=True)
    (root / "seeds").mkdir()
    (root / "dbt_project.yml").write_text('name: studio\nversion: "1.0"\nprofile: studio\n', "utf-8")
    (root / "profiles.yml").write_text(
        "studio:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: ./warehouse.duckdb\n", "utf-8")
    return root


class Running:
    """dbt Studio on a free port."""

    def __init__(self, root):
        self.server = uvicorn.Server(uvicorn.Config(
            create_app(root), host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=2))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 30
        while not self.server.started:
            assert self.thread.is_alive() and time.monotonic() < deadline, "dbt Studio didn't start"
            time.sleep(0.05)
        self.url = f"http://127.0.0.1:{self.server.servers[0].sockets[0].getsockname()[1]}"

    def stop(self):
        self.server.should_exit = True
        self.thread.join(10)


@pytest.fixture
def serve():
    """Starts dbt Studio for a project folder, and gives its address."""
    if not (WEBAPP / "frontend" / "dist" / "index.html").is_file():
        pytest.fail("The page hasn't been built. Run: npm --prefix webapp/frontend run build")
    running = []

    def start(root):
        running.append(Running(root))
        return running[-1].url

    yield start
    for studio in running:
        studio.stop()


@pytest.fixture
def page(serve, page):  # after `serve`, so that the page closes before dbt Studio stops
    """Fails the test if the page's own code goes wrong, even when nothing shows it."""
    errors = []
    page.on("pageerror", lambda error: errors.append(f"Error in the page: {error}"))
    # Edge also logs refused requests here. Those can be expected, such as for a bad upload.
    page.on("console", lambda m: errors.append(f"Logged: {m.text}")
            if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
    page.on("response", lambda r: errors.append(f"{r.status} from {r.url}") if r.status >= 500 else None)
    yield page
    assert not errors, "\n".join(errors)


@pytest.fixture
def empty(tmp_path, serve, page):
    """A new project, open in the browser."""
    root = new_project(tmp_path / "project")
    page.goto(serve(root))
    return root


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    """A project whose tables exist already, made once and copied for each test."""
    from fastapi.testclient import TestClient

    root = new_project(tmp_path_factory.mktemp("built") / "project")
    for name, rows in TABLES.items():
        (root / "seeds" / f"{name}.csv").write_text(rows, "utf-8")
    http = TestClient(create_app(root), base_url="http://127.0.0.1")
    assert http.post("/api/build", json={}).status_code == 202
    deadline = time.monotonic() + BUILD / 1000
    while (run := http.get("/api/build").json())["state"] == "running":
        assert time.monotonic() < deadline, "dbt didn't finish"
        time.sleep(0.1)
    assert run["ok"], run
    return root


@pytest.fixture
def shop(built, tmp_path, serve, page):
    """Orders, customers and regions, already built and open in the browser."""
    root = tmp_path / "project"
    shutil.copytree(built, root)
    page.goto(serve(root))
    return root
