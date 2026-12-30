"""Publishing to a stand-in for GitHub: a bare repository in a temporary folder."""
import subprocess

import pytest
from fastapi.testclient import TestClient

from webapp.backend import publish
from webapp.backend.main import create_app

MODEL = "select * from {{ ref('customers') }}\n"


def git(folder, *command):
    done = subprocess.run(["git", "-c", "core.autocrlf=true", *command], cwd=folder, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return done.stdout


class Shop:
    def __init__(self, folder):
        self.root, self.remote, self.other = folder / "my shop", folder / "hub.git", folder / "colleague"
        git(folder, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.root.mkdir()
        self.write("dbt_project.yml", "name: studio\nprofile: studio\n")
        self.write("profiles.yml", "studio: {}\n")
        self.write("seeds/customers.csv", "id\r\n1\r\n")
        self.write("models/stg.sql", MODEL)
        self.write(".gitignore", ".studio/\n*.duckdb\n")
        git(self.root, "init", "-q", "-b", "main")
        self.name(self.root)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "start")
        git(self.root, "remote", "add", "origin", str(self.remote))
        git(self.root, "push", "-q", "origin", "main")
        self.http = TestClient(create_app(self.root), base_url="http://127.0.0.1")

    @staticmethod
    def name(folder):
        for key, value in {"user.name": "T", "user.email": "t@example.com", "core.autocrlf": "true"}.items():
            git(folder, "config", key, value)

    def write(self, path, text):
        (self.root / path).parent.mkdir(exist_ok=True)
        (self.root / path).write_bytes(text.encode())

    def status(self):
        answer = self.http.get("/api/publish")
        assert answer.status_code == 200, answer.json()
        return answer.json()

    def states(self):
        return {i["id"]: (i["action"], i["state"]) for i in self.status()["items"]}

    def publish(self, *items, title="Add things", **more):
        return self.http.post("/api/publish", json={"title": title, "items": items, "version": self.status()["version"], **more})

    def files(self, branch, against="main"):
        return git(self.remote, "diff", "--name-status", against, branch).split("\n")[:-1]

    def merge(self, branch):
        self.colleague("merge", "-q", "--no-ff", "-m", "merge", f"origin/{branch}")

    def colleague(self, *command, **files):
        if not self.other.exists():
            git(self.remote.parent, "clone", "-q", str(self.remote), str(self.other))
            self.name(self.other)
        git(self.other, "pull", "-q")
        if command:
            git(self.other, *command)
        for path, text in files.items():
            (self.other / "models" / f"{path}.sql").write_text(text)
            git(self.other, "add", "-A")
            git(self.other, "commit", "-qm", path)
        git(self.other, "push", "-q", "origin", "main")


@pytest.fixture
def shop(tmp_path):
    return Shop(tmp_path)


def test_only_chosen_work_is_sent_and_nothing_here_changes(shop):
    shop.write("seeds/orders.csv", "id\n1\n")
    shop.write("seeds/_orders_columns.yml", "seeds: []\n")
    shop.write("models/clean.sql", "select * from {{ ref('orders') }}\n")
    shop.write("dbt_studio/clean.json", "{}")
    shop.write("models/stg.sql", MODEL + "where true\n")
    shop.write("profiles.yml", "studio: {password: secret}\n")
    shop.write("notes.txt", "mine")
    git(shop.root, "add", "notes.txt")  # staged by hand
    before = git(shop.root, "status", "--porcelain"), git(shop.root, "rev-parse", "HEAD"), git(shop.root, "for-each-ref", "refs/heads")
    assert shop.states() == {"seed:orders": ("added", "ready"), "model:clean": ("added", "ready"), "model:stg": ("changed", "ready")}
    answer = shop.publish("seed:orders", "model:clean", title="Orders, cleaned!")
    assert answer.status_code == 201, answer.json()
    branch = answer.json()["branch"]
    assert branch.startswith("studio/") and "-orders-cleaned-" in branch and answer.json()["url"] is None
    assert shop.files(branch) == ["A\tdbt_studio/clean.json", "A\tmodels/clean.sql", "A\tseeds/_orders_columns.yml", "A\tseeds/orders.csv"]
    assert git(shop.remote, "log", "-1", "--format=%s|%an", branch).strip() == "Orders, cleaned!|T"
    assert git(shop.remote, "rev-parse", "main") == git(shop.root, "rev-parse", "HEAD")
    assert before == (git(shop.root, "status", "--porcelain"), git(shop.root, "rev-parse", "HEAD"), git(shop.root, "for-each-ref", "refs/heads"))


def test_publish_merge_and_publish_again_without_pulling(shop):
    shop.write("models/clean.sql", "select 1 as a\n")
    first = shop.publish("model:clean").json()["branch"]
    assert shop.states() == {"model:clean": ("added", "waiting")}
    shop.merge(first)
    assert shop.states() == {}
    shop.write("models/clean.sql", "select 2 as a\n")
    assert shop.states() == {"model:clean": ("changed", "ready")}
    second = shop.publish("model:clean").json()["branch"]
    assert shop.files(second) == ["M\tmodels/clean.sql"]
    shop.merge(second)
    (shop.root / "models/clean.sql").unlink()
    assert shop.states() == {"model:clean": ("deleted", "ready")}
    assert shop.files(shop.publish("model:clean").json()["branch"]) == ["D\tmodels/clean.sql"]


def test_other_peoples_work_is_never_undone(shop):
    shop.write("models/mine.sql", "select 1 as a\n")
    shop.colleague(stg="select 5 as x\n", theirs="select 6 as x\n")
    status = shop.status()
    assert [i["id"] for i in status["items"]] == ["model:mine"] and status["outdated"] == 2
    assert shop.files(shop.publish("model:mine").json()["branch"]) == ["A\tmodels/mine.sql"]
    shop.write("models/stg.sql", "select 7 as x\n")
    assert shop.states()["model:stg"] == ("changed", "conflict")
    assert shop.publish("model:stg").status_code == 400


def test_refusals(shop):
    shop.write("seeds/orders.csv", "id\n1\n")
    shop.write("models/clean.sql", "select * from {{ ref('orders') }}\n")
    assert "needs “orders”" in shop.publish("model:clean").json()["detail"]
    assert "3 to 100" in shop.publish("seed:orders", title=" x ").json()["detail"]
    assert shop.publish().status_code == 400 and shop.publish("seed:orders", "seed:nope").status_code == 400
    old = shop.status()["version"]
    shop.write("seeds/orders.csv", "id\n1\n2\n")
    assert "Review the changes again" in shop.http.post(
        "/api/publish", json={"title": "Orders", "items": ["seed:orders"], "version": old}).json()["detail"]
    assert git(shop.remote, "branch", "--list").split() == ["*", "main"]


def test_name_is_asked_for_once(shop, monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git(shop.root, "config", "--unset", "user.name")
    shop.write("models/clean.sql", "select 1 as a\n")
    assert shop.status()["needs_name"]
    assert "name and email" in shop.publish("model:clean", name="Ana", email="ana").json()["detail"]
    branch = shop.publish("model:clean", name="Ana  B", email="ana@example.com").json()["branch"]
    assert git(shop.remote, "log", "-1", "--format=%an <%ae>", branch).strip() == "Ana B <ana@example.com>"
    assert not shop.status()["needs_name"]


def test_folders_that_cannot_publish(shop, tmp_path):
    git(shop.root, "remote", "set-url", "origin", str(tmp_path / "gone"))
    assert "Git reported a problem" in shop.http.get("/api/publish").json()["detail"]
    git(shop.root, "remote", "remove", "origin")
    assert "isn't connected to a GitHub repository" in shop.http.get("/api/publish").json()["detail"]
    empty = tmp_path / "empty.git"
    git(tmp_path, "init", "-q", "--bare", str(empty))
    git(shop.root, "remote", "add", "origin", str(empty))
    assert "is empty" in shop.http.get("/api/publish").json()["detail"]
    plain = tmp_path / "zip"
    plain.mkdir()
    (plain / "dbt_project.yml").write_text("name: x\n")
    assert "ZIP" in TestClient(create_app(plain), base_url="http://127.0.0.1").get("/api/publish").json()["detail"]


@pytest.mark.parametrize("address, url", [
    ("https://github.com/a/b.c.git", "https://github.com/a/b.c"), ("https://tok@github.com/a/b", "https://github.com/a/b"),
    ("git@github.com:a/b.git", "https://github.com/a/b"), ("ssh://git@github.com/a/b.git", "https://github.com/a/b"),
    ("https://github.com.evil.example/a/b", None), ("C:/x/github.com/a", None)])
def test_addresses(address, url):
    assert publish.github_url(address) == url


@pytest.mark.parametrize("message, words", [
    ("fatal: unable to access 'https://github.com/a/b/': Could not resolve host: github.com", "internet connection"),
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "sign in"),
    ("remote: Permission to a/b.git denied to c.\nfatal: ... The requested URL returned error: 403", "can't add to this repository"),
    ("remote: error: GH013: Repository rule violations found\nremote: - Push cannot contain secrets", "password or key"),
    ("fatal: odd https://me:pw@github.com/x", "odd https://github.com/x")])
def test_problems_are_explained(message, words):
    assert words in publish.explain(message) and "pw@" not in publish.explain(message)
