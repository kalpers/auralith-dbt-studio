"""Send work to GitHub as a new branch, ready for a pull request.

The commit is built in an index of its own, on top of GitHub's main branch. The
person's files, branch and staged changes are never touched, and main is never
pushed to. Git does the signing in, so the app never sees a password.
"""
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlencode

from . import library
from .excel import table_name
from .project import SHARED, Project, ProjectError
from .seeds import write_file
from .sources import PREFIX

NETWORK_SECONDS = 300  # long enough to sign in when Git asks
FOLDERS = {"seed-paths": "seeds", "model-paths": "models", "snapshot-paths": "snapshots", "test-paths": "tests",
           "macro-paths": "macros", "analysis-paths": "analyses"}
# profiles.yml is left out on purpose, because it can hold passwords.
FILES = ["dbt_project.yml", "packages.yml", "dependencies.yml"]
_lock = threading.Lock()


class NeedsName(ProjectError):
    """Git doesn't know who is making the change."""


@contextmanager
def one_at_a_time():
    if not _lock.acquire(blocking=False):
        raise ProjectError("GitHub is already being updated from here. Wait for that to finish.")
    try:
        yield
    finally:
        _lock.release()


# --- what the page asks for ---

def status(project: Project) -> dict:
    """What differs from GitHub's main branch, grouped the way the page shows seeds and models."""
    git = Git(project)
    remote = find_remote(git)
    with git.index(remote["commit"]):
        items = _items(project, _compare(project, git, remote["commit"]))
    return {
        "repository": remote["name"],
        "items": [{k: v for k, v in item.items() if k != "files"} for item in items if item["state"] != "outdated"],
        "outdated": sum(item["state"] == "outdated" for item in items),
        "version": _version(items),
        "needs_name": not _has_name(git),
    }


def publish(project: Project, title: str, chosen: list[str], version: str, name: str = "", email: str = "") -> dict:
    title = " ".join(title.split())
    if not 3 <= len(title) <= 100:
        raise ProjectError("Describe the change in 3 to 100 characters.")
    with one_at_a_time():
        git = Git(project)
        _remember_name(git, name, email)
        remote = find_remote(git)
        with git.index(remote["commit"]):
            items = _items(project, _compare(project, git, remote["commit"]))
            if _version(items) != version:
                raise ProjectError("Something changed since you reviewed it, here or on GitHub. Review the changes again.")
            picked = [i for i in items if i["id"] in chosen and i["state"] in {"ready", "waiting"}]
            if not picked or len(picked) != len(set(chosen)):
                raise ProjectError("Choose at least one change to publish.")
            _check_needs(project, items, picked)
            files = {path: file for item in picked for path, file in item["files"].items()}
            git.run("read-tree", remote["commit"])
            entries = "".join(f"{f['mode'] or '0'} {f['mine'] or '0' * 40}\t{path}\0" for path, f in files.items())
            git.run("update-index", "-z", "--index-info", text=entries)
            tree = git.run("write-tree").strip()
        commit = git.run("commit-tree", tree, "-p", remote["commit"], text=title + "\n").strip()
        words = table_name(title).lower().replace("_", "-")[:40].strip("-") or "change"
        branch = f"studio/{date.today():%Y-%m-%d}-{words}-{secrets.token_hex(2)}"
        git.run("push", "--quiet", "origin", f"{commit}:refs/heads/{branch}", seconds=NETWORK_SECONDS)
        remember_sent(project, {**sent_before(project), **{path: f["mine"] for path, f in files.items()}})
    url = None
    if remote["url"]:
        lines = [f"- {i['name']} ({i['kind']}, {i['action']})" for i in picked[:40]]  # a very long address would be refused
        query = urlencode({"expand": 1, "title": title, "body": "Published from dbt Studio:\n\n" + "\n".join(lines)}, quote_via=quote)
        url = f"{remote['url']}/compare/{quote(remote['branch'])}...{quote(branch)}?{query}"
    return {"branch": branch, "url": url}


def waiting(project: Project, git: "Git", commit: str) -> list[str]:
    """What was published from here and isn't merged yet."""
    with git.index(commit):
        return [item["name"] for item in _items(project, _compare(project, git, commit)) if item["state"] == "waiting"]


# --- comparing with GitHub ---

def _compare(project: Project, git: "Git", commit: str) -> dict[str, dict]:
    """{path: mine, theirs, state} for each file that isn't the same here and on GitHub."""
    theirs = git.tree(commit)
    folders = [f for setting, default in FOLDERS.items() for f in project.config.get(setting) or [default]]
    scope = [Path(f).as_posix().strip("/") for f in [*folders, SHARED, *FILES]]

    def ours(path):
        return any(path == s or path.startswith(s + "/") for s in scope)

    # "git add" to the separate index applies line endings and .gitignore exactly as a commit would.
    known = [s for s in scope if (project.root / s).exists() or any(p == s or p.startswith(s + "/") for p in theirs)]
    if known:
        git.run("-c", "core.safecrlf=false", "add", "-A", "--", *known)
    mine = git.staged()
    base = _base(git, commit)
    published = sent_before(project)
    found = {}
    for path in sorted(filter(ours, mine.keys() | theirs.keys())):
        here, there, before = (side.get(path, (None, None)) for side in (mine, theirs, base))
        if here[1] == there[1]:
            continue
        sent = published.get(path, before[1])
        if there[1] in (before[1], sent):
            state = "waiting" if path in published and here[1] == sent else "ready"
        else:  # someone else has changed it on GitHub
            state = "outdated" if here[1] in (before[1], sent) else "conflict"
        found[path] = {"mode": here[0], "mine": here[1], "theirs": there[1], "state": state}
    return found


def _base(git: "Git", commit: str) -> dict:
    """The version this folder started from."""
    try:
        return git.tree(git.run("merge-base", "HEAD", commit).strip())
    except ProjectError:
        return {}


def _items(project: Project, files: dict[str, dict]) -> list[dict]:
    models = project.model_names()
    groups: dict[tuple, dict] = {}
    for path, file in files.items():
        kind, name = _item(project, path, models)
        groups.setdefault((kind, name.lower()), {"name": name, "files": {}})["files"][path] = file
    items = []
    for (kind, key), group in groups.items():
        found = group["files"].values()
        states = {f["state"] for f in found}
        action = ("added" if all(f["theirs"] is None for f in found)
                  else "deleted" if all(f["mine"] is None for f in found) else "changed")
        main = next((Path(p).stem for p in group["files"] if p.endswith((".csv", ".sql", ".py"))), group["name"])
        items.append({
            "id": f"{kind}:{key}", "kind": kind, "name": main if kind != "file" else group["name"], "action": action,
            "state": states.pop() if len(states) == 1 else "ready" if states == {"ready", "waiting"} else "conflict",
            "files": group["files"],
        })
    return sorted(items, key=lambda i: ({"seed": 0, "database table": 1, "model": 2}.get(i["kind"], 3), i["name"].lower()))


def _item(project: Project, path: str, models: set[str]) -> tuple[str, str]:
    """A seed or model includes the small files the app keeps beside it."""
    stem, suffix = Path(path).stem, Path(path).suffix
    inside = {s: any(path.startswith(Path(f).as_posix().strip("/") + "/") for f in project.config.get(s) or [d])
              for s, d in FOLDERS.items()}
    if inside["seed-paths"]:
        settings = re.fullmatch(r"_(.+)_columns", stem)
        if suffix == ".csv" or (settings and suffix == ".yml"):
            return "seed", settings[1] if settings and suffix == ".yml" else stem
    if inside["model-paths"]:
        if suffix in {".sql", ".py"}:
            return "model", stem
        if suffix == ".yml" and stem.startswith(PREFIX) and "." in stem:
            return "database table", stem.removeprefix(PREFIX)
        if suffix == ".yml" and stem.startswith("_"):
            return "model", stem[1:]
    if path.startswith(SHARED + "/") and suffix == ".json":
        return "model", stem
    return "file", path


def _check_needs(project: Project, items: list[dict], picked: list[dict]):
    chosen = {i["id"] for i in picked}
    missing = {i["name"].lower(): i["name"] for i in items
               if i["id"] not in chosen and i["action"] == "added" and i["kind"] != "file"}
    parents = library.reads_from(project)
    for item in picked:
        names = [item["name"]] if item["kind"] != "file" else [Path(item["name"]).stem]
        for parent in sorted(p for n in names if item["action"] != "deleted" for p in parents.get(n.lower(), ())):
            if parent in missing:
                raise ProjectError(f"“{item['name']}” needs “{missing[parent]}”, which isn't in GitHub's main version yet. Tick that too.")


def _version(items: list[dict]) -> str:
    seen = [[path, f["mine"], f["theirs"]] for item in items for path, f in sorted(item["files"].items())]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:16]


# --- what was sent before ---

def sent_before(project: Project) -> dict:
    try:
        found = json.loads((project.private / "published.json").read_text("utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def remember_sent(project: Project, record: dict):
    write_file(project.private / "published.json", json.dumps(record).encode("utf-8"))


# --- Git ---

def find_remote(git: "Git", seconds: int = NETWORK_SECONDS) -> dict:
    """GitHub's main branch as it is now. No local branch or bookmark is moved."""
    address = git.run("remote", "get-url", "origin", problem="This project isn't connected to a GitHub repository yet.").strip()
    listed = git.run("ls-remote", "--symref", "origin", "HEAD", seconds=seconds)
    head = re.search(r"^ref: refs/heads/(\S+)\tHEAD$", listed, re.M)
    commit = re.search(r"^([0-9a-f]{40,64})\tHEAD$", listed, re.M)
    if not head or not commit:
        raise ProjectError("The repository on GitHub is empty. Push the project to it once, then you can publish from here.")
    git.run("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", "origin", f"refs/heads/{head[1]}", seconds=seconds)
    url = github_url(address)
    name = url.removeprefix("https://github.com/") if url else re.split(r"[\\/]", address.rstrip("/\\"))[-1]
    return {"url": url, "name": name, "branch": head[1], "commit": commit[1]}


def github_url(address: str) -> str | None:
    found = re.fullmatch(r"(?:https://(?:[^@/]+@)?|ssh://git@|git@)github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?", address, re.I)
    return f"https://github.com/{found[1]}" if found else None


def _has_name(git: "Git") -> bool:
    try:
        return all(git.run("config", "--get", key).strip() for key in ("user.name", "user.email"))
    except ProjectError:
        return False


def _remember_name(git: "Git", name: str, email: str):
    if _has_name(git):
        return
    name, email = " ".join(name.split()), email.strip()
    if not name or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+", email) or re.search(r"[<>]", name):
        raise NeedsName("Enter the name and email address to show on your changes.")
    git.run("config", "--local", "user.name", name)
    git.run("config", "--local", "user.email", email)


class Git:
    def __init__(self, project: Project, quiet: bool = False):
        """With `quiet`, Git fails where it would otherwise open a window to sign in."""
        self.root = project.root
        # Settings from a surrounding Git command would point at the wrong files.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
        self.env.update(GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1", LC_ALL="C")
        if quiet:
            self.env.update(GCM_INTERACTIVE="never", GIT_ASKPASS="", SSH_ASKPASS_REQUIRE="never")
        top = self.run("rev-parse", "--show-toplevel", problem="This folder isn't connected to GitHub. Projects that were "
                       "downloaded as a ZIP can't be published. Get the project with “git clone” instead.").strip()
        if Path(top).resolve() != self.root:
            raise ProjectError("Publishing needs the dbt project to be at the top of its Git repository.")

    @contextmanager
    def index(self, commit: str):
        """A separate list of files to commit, thrown away afterwards."""
        with tempfile.TemporaryDirectory() as folder:
            self.env["GIT_INDEX_FILE"] = str(Path(folder) / "index")
            try:
                self.run("read-tree", commit)
                yield
            finally:
                del self.env["GIT_INDEX_FILE"]

    def tree(self, commit: str) -> dict[str, tuple[str, str]]:
        return self._listed(self.run("ls-tree", "-r", "-z", commit), 2)

    def staged(self) -> dict[str, tuple[str, str]]:
        return self._listed(self.run("ls-files", "-s", "-z"), 1)

    @staticmethod
    def _listed(text: str, sha: int) -> dict[str, tuple[str, str]]:
        found = {}
        for line in filter(None, text.split("\0")):
            details, path = line.split("\t", 1)
            found[path] = (details.split()[0], details.split()[sha])
        return found

    def run(self, *command: str, text: str | None = None, seconds: int = 60, problem: str | None = None) -> str:
        given = {"input": text.encode("utf-8")} if text is not None else {"stdin": subprocess.DEVNULL}
        try:
            done = subprocess.run(["git", *command], cwd=self.root, env=self.env, capture_output=True, timeout=seconds, **given)
        except FileNotFoundError:
            raise ProjectError("Git isn't installed. Get it from https://git-scm.com, then restart dbt Studio.")
        except subprocess.TimeoutExpired:
            raise ProjectError("GitHub didn't answer in time. If a sign-in window is open, finish signing in, then try again.")
        if done.returncode:
            raise ProjectError(problem or explain(done.stderr.decode("utf-8", "replace")))
        return done.stdout.decode("utf-8", "replace")


def explain(message: str) -> str:
    message = re.sub(r"://[^/@\s]+@", "://", message).strip()  # an address can include a password
    if re.search(r"Could not resolve host|Failed to connect|Connection (timed out|refused|was reset)|unable to access.*(timed out|SSL)", message):
        return "GitHub couldn't be reached. Check your internet connection, then try again."
    if re.search(r"could not read Username|Authentication failed|terminal prompts disabled|Permission denied \(publickey|cancell?ed", message, re.I):
        return "Git couldn't sign in to GitHub. Try again, and finish signing in if a window opens."
    if re.search(r"Permission to .* denied|error: 403|write access|Repository not found", message, re.I):
        return "Your GitHub account can't add to this repository. Ask its owner for access, or make your own copy of the project."
    if re.search(r"GH013|secret|push protection", message, re.I):
        return "GitHub refused this because it looks like it contains a password or key. Remove it from your files, then try again."
    return f"Git reported a problem: {message[-600:]}"
