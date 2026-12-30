"""Run `dbt build` as a separate process and collect what happened."""
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .columns import check_built_seeds
from .errors import ANSI, explain, explain_test, problem, split_stderr
from .project import Project

FAILED = {"error", "fail", "runtime error"}
FAILED_LINE = re.compile(r"^\s*Failed (seed|model|snapshot|test)\s+(\S+)", re.M)


# Raise this when the shape of a finished run changes, so old saved ones are ignored.
VERSION = 1


class Busy(Exception):
    pass


class Runner:
    saved_as = "last_build.json"

    def __init__(self, project: Project, dbt: Path, other: "Runner | None" = None):
        self.project = project
        self.dbt = Path(dbt)
        # Held for a whole build, and for each upload or preview. It guarantees that
        # this app never has the DuckDB file open while dbt runs: on Windows even a
        # read-only connection makes dbt fail.
        # Builds in Postgres share it, so files don't change under them either.
        self.lock = other.lock if other else threading.Lock()
        self.group = other.group if other else []
        self.group.append(self)
        self.saved = project.private / self.saved_as
        self.current: dict | None = self._load()

    def _load(self) -> dict | None:
        try:
            run = json.loads(self.saved.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        complete = isinstance(run, dict) and run.get("version") == VERSION and run.get("state") == "done"
        return run if complete else None

    def _save(self, run: dict):
        try:
            self.saved.parent.mkdir(exist_ok=True)
            temporary = self.saved.with_suffix(".tmp")
            temporary.write_text(json.dumps(run), "utf-8")
            os.replace(temporary, self.saved)
        except OSError:
            pass  # Only remembering it failed; the result is still shown.

    def exclusive(self) -> "_Exclusive":
        return _Exclusive(self)

    def start(self, full_refresh: bool) -> dict:
        # Waits briefly for a preview to finish.
        self._acquire()
        previous = self.current
        self.current = {
            "state": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "full_refresh": full_refresh,
        }
        try:
            threading.Thread(target=self._work, args=(self.current,), daemon=True).start()
        except BaseException:
            self.current = previous
            self.lock.release()
            raise
        return self.current

    @property
    def building(self) -> bool:
        return any((r.current or {}).get("state") == "running" for r in self.group)

    def _acquire(self):
        if self.building or not self.lock.acquire(timeout=10):
            raise Busy()

    def _work(self, run: dict):
        started = time.monotonic()
        try:
            finished = self._build(run["full_refresh"])
        except Exception as exc:
            finished = {"ok": False, "results": [], "log": "", "problems": [problem(
                "dbt couldn't be run", str(exc),
                "Check that dbt is installed in the project's .venv folder.", repr(exc))]}
        done = {**run, **finished, "version": VERSION, "state": "done",
                "seconds": round(time.monotonic() - started, 2)}
        self._save(done)
        # One assignment, so a poll never sees a half-finished run.
        self.current = done
        self.lock.release()

    def _build(self, full_refresh: bool) -> dict:
        root = str(self.project.root)
        command, settings = self._command()
        if full_refresh:
            command.append("--full-refresh")
        before = _invocation(self.project.read_artifact("run_results.json"))
        done = subprocess.run(
            command, cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "NO_COLOR": "1", **settings},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        artifact = self.project.read_artifact("run_results.json")
        # Some failures stop dbt before it writes results, leaving the last run's file.
        if _invocation(artifact) == before:
            artifact = {}
        manifest = self.project.read_artifact("manifest.json")
        summary = summarise(done.returncode, done.stdout, done.stderr, artifact, manifest)
        self._finish(summary, manifest)
        summary["results"].sort(key=_order)
        return summary

    def _command(self) -> tuple[list[str], dict[str, str]]:
        """What to run, and extra environment variables for it."""
        root = str(self.project.root)
        return [str(self.dbt), "build", "--project-dir", root, "--profiles-dir", root, "--target-path", str(self.project.target)], {}

    def _finish(self, summary: dict, manifest: dict):
        # dbt has finished and the lock is still held, so opening DuckDB is safe here.
        check_built_seeds(self.project, summary["results"], manifest)


class _Exclusive:
    def __init__(self, runner: Runner):
        self.runner = runner

    def __enter__(self):
        self.runner._acquire()

    def __exit__(self, *exc):
        self.runner.lock.release()


def _order(row: dict) -> int:
    return {"error": 0, "warn": 1, "skipped": 2}.get(row["status"], 3)


def _invocation(artifact: dict):
    return (artifact.get("metadata") or {}).get("invocation_id")


def summarise(code: int, stdout: str, stderr: str, artifact: dict, manifest: dict) -> dict:
    nodes = manifest.get("nodes") or {}
    blocks = split_stderr(stderr)
    results = []
    for item in artifact.get("results") or []:
        uid = item["unique_id"]
        node = nodes.get(uid) or {}
        row = {
            "id": uid,
            "name": node.get("name") or uid.split(".")[2],
            "type": uid.split(".")[0],
            "status": "error" if item["status"] in FAILED else item["status"],
            "seconds": round(item.get("execution_time") or 0, 2),
            "file": node.get("original_file_path"),
            "can_preview": bool(node.get("relation_name")) and item["status"] == "success",
            "problem": None,
        }
        if row["type"] == "test":
            row["can_show"] = item["status"] in {"fail", "warn"}
            attached = [node["attached_node"]] if node.get("attached_node") else (node.get("depends_on") or {}).get("nodes") or []
            row["checks"] = [(nodes.get(a) or {}).get("name") or a.split(".")[-1] for a in attached]
        message = item.get("message") or ""
        if row["type"] == "test" and item["status"] in {"fail", "warn"}:
            row["problem"] = explain_test(node or {"name": row["name"]}, item.get("failures"))
        elif row["status"] in {"error", "warn"}:
            row["problem"] = explain(_claim(blocks, message, row["name"]) or message)
        results.append(row)

    # Some failures are only on stderr. If exactly one is left over and dbt printed
    # exactly one failed node without a result, they belong together.
    known = {(r["type"], r["name"]) for r in results if r["status"] == "error"}
    orphans = []
    for kind, relation in FAILED_LINE.findall(ANSI.sub("", stdout)):
        name = relation.split(".")[-1]
        if kind != "test" and (kind, name) not in known:
            orphans.append((kind, name))
    loose = [b for b in blocks if b["level"] == "error" and not b["file"]]
    if len(orphans) == 1 and len(loose) == 1:
        kind, name = orphans[0]
        blocks.remove(loose[0])
        results.append({
            "id": f"{kind}.{name}", "name": name, "type": kind, "status": "error", "seconds": 0,
            "file": None, "can_preview": False, "problem": explain(loose[0]["text"]),
        })

    failed = {r["id"]: r["name"] for r in results if r["status"] == "error"}
    failed_names = set(failed.values())
    checked = {name for r in results if r["status"] == "error" for name in r.get("checks", ())}
    for row in results:
        if row["status"] == "skipped":
            row["blocked_by"] = _blockers(row["id"], nodes, failed_names)
            # dbt also stops when a check fails on something the model reads from.
            row["blocked_by_checks"] = [] if row["blocked_by"] else _blockers(row["id"], nodes, checked)

    problems = []
    for block in blocks:
        entry = explain(block["text"])
        entry.update(level=block["level"], file=block["file"], line=block["line"])
        problems.append(entry)
    stopped = re.search(r"Encountered an error:\s*(.+)", ANSI.sub("", stdout), re.S)  # how dbt Core says it
    if code != 0 and not problems and not failed and stopped:
        problems.append({**explain(stopped[1]), "level": "error", "file": None, "line": None})
    elif code != 0 and not problems and not failed:
        problems.append({**problem(
            "dbt stopped without saying why", f"It ended with exit code {code}.",
            "The full output is below.", (stderr or stdout)[-4000:]),
            "level": "error", "file": None, "line": None})

    results.sort(key=_order)
    return {
        "ok": code == 0,
        "results": results,
        "problems": problems,
        "log": ANSI.sub("", f"{stdout.strip()}\n{stderr.strip()}").strip(),
    }


def _claim(blocks: list[dict], message: str, name: str) -> str | None:
    """Take the stderr entry about this node, so it isn't also listed separately."""
    first = message.strip().splitlines()[0] if message.strip() else ""
    for block in blocks:
        same_text = first and block["text"].startswith(first)
        same_file = block["file"] and Path(block["file"]).stem == name
        if same_text or same_file:
            blocks.remove(block)
            return block["text"]
    return None


def _blockers(uid: str, nodes: dict, failed_names: set[str]) -> list[str]:
    found, seen, queue = set(), set(), [uid]
    while queue:
        for parent in ((nodes.get(queue.pop()) or {}).get("depends_on") or {}).get("nodes") or []:
            if parent in seen:
                continue
            seen.add(parent)
            name = parent.split(".")[2] if parent.count(".") >= 2 else parent
            if name in failed_names:
                found.add(name)
            else:
                queue.append(parent)
    return sorted(found)
