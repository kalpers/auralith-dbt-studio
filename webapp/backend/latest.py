"""Bring merged work down from GitHub, without losing anything that was changed here.

Every check comes before the first file is written. If someone else changed the
same file, nothing happens at all.
"""
from . import publish
from .project import Project, ProjectError
from .seeds import write_file


def get_latest(project: Project) -> dict:
    with publish.one_at_a_time():
        git = publish.Git(project)
        remote = publish.find_remote(git)
        new = remote["commit"]
        old = _start(git, remote)
        if old == new:
            return {"updated": 0, "kept": 0, "restart": False}

        before, after = git.tree(old), git.tree(new)
        changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
        sent = publish.sent_before(project)
        take, keep = [], []
        with git.index(old):
            here = _here(project, git, before, changed)
            for path in changed:
                mine, theirs = here[path], after.get(path, (None, None))[1]
                if mine == theirs:
                    continue
                if mine == before.get(path, (None, None))[1]:
                    take.append(path)
                elif path in sent and theirs == sent[path]:
                    keep.append(path)  # changed again here since it was published
                else:
                    raise ProjectError(
                        f"“{path}” was changed both here and on GitHub, so nothing was updated. "
                        "Combine the two versions in VS Code, or ask someone who knows Git.")
            git.run("read-tree", new)
            _write(project, git, take, after)
        # Moves the branch and Git's list of files, but no files.
        git.run("reset", "--mixed", "--quiet", new)
        done = {p for p in changed if p not in keep or after.get(p, (None, None))[1] == sent.get(p)}
        publish.remember_sent(project, {p: sha for p, sha in sent.items() if p not in done})
    app = any(p.startswith("webapp/") or p.endswith(".cmd") for p in take)
    return {"updated": len(take), "kept": len(keep), "restart": app}


def _start(git: publish.Git, remote: dict) -> str:
    """The commit this folder is on, if it's safe to move it forward."""
    branch = git.run("symbolic-ref", "--quiet", "--short", "HEAD",
                     problem="This project isn't on a branch in Git, so it can't be updated from here.").strip()
    if branch != remote["branch"]:
        raise ProjectError(f"This project is on the branch “{branch}”. Switch to “{remote['branch']}” in VS Code, then try again.")
    old = git.run("rev-parse", "HEAD").strip()
    git.run("merge-base", "--is-ancestor", old, remote["commit"],
            problem="There are commits here that aren't on GitHub yet. Use Sync in VS Code to combine them.")
    git.run("diff", "--cached", "--quiet", "HEAD",
            problem="Some changes are staged in Git. Commit or unstage them in VS Code, then try again.")
    return old


def _here(project: Project, git: publish.Git, before: dict, paths: list[str]) -> dict[str, str | None]:
    """What each file holds now, as Git would store it."""
    known = [p for p in paths if p in before or (project.root / p).exists()]
    if known:
        git.run("-c", "core.safecrlf=false", "add", "-A", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", text="\0".join(known))
    staged = git.staged()
    # Something is there that Git can't match by name, such as a folder or different capitals: treat it as a change.
    return {p: staged[p][1] if p in staged else "unknown" if (project.root / p).exists() else None for p in paths}


def _write(project: Project, git: publish.Git, paths: list[str], after: dict):
    originals = {p: (project.root / p).read_bytes() if (project.root / p).is_file() else None for p in paths}
    try:
        for path in paths:
            if path not in after:
                (project.root / path).unlink(missing_ok=True)
        wanted = [p for p in paths if p in after]
        if wanted:
            git.run("checkout-index", "-f", "-z", "--stdin", text="\0".join(wanted) + "\0")
    except (OSError, ProjectError) as exc:
        for path, data in originals.items():
            file = project.root / path
            if data is None:
                file.unlink(missing_ok=True)
            elif not file.is_file() or file.read_bytes() != data:
                write_file(file, data)
        raise ProjectError("Some files couldn't be updated, so nothing was changed. Close them in Excel or any other program, "
                           "then try again.") from exc
