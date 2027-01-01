"""Bring merged work down from GitHub, without losing anything that was changed here.

Every check comes before the first file is written. If someone else changed the
same file, nothing happens at all.
"""
from . import publish
from .project import Project, ProjectError
from .seeds import write_file

CHECK_SECONDS = 20  # the page checks by itself, so it shouldn't wait as long as for a click


def state(project: Project) -> dict:
    """Where this folder stands beside GitHub's main branch. Only looks: nothing here changes, and nobody is asked to sign in.

    `can` is what would work now: "latest", "switch" or nothing, with the reason in `problem`.
    """
    git = publish.Git(project, quiet=True)
    found = {"branch": _branch(git), "main": None, "can": None, "behind": False, "newer": 0, "waiting": [], "problem": None, "checked": False}
    try:
        remote = publish.find_remote(git, seconds=CHECK_SECONDS)
    except ProjectError as exc:
        return {**found, "problem": str(exc)}
    found.update(main=remote["branch"], checked=True, waiting=publish.waiting(project, git, remote["commit"]))
    switch = found["branch"] != remote["branch"]
    try:
        old = _start(git, remote, switch)
        found["behind"] = old != remote["commit"]
        found["newer"] = len(_plan(project, git, old, remote["commit"])["take"]) if found["behind"] else 0
    except ProjectError as exc:
        return {**found, "problem": str(exc)}
    return {**found, "can": "switch" if switch else "latest"}


def get_latest(project: Project, switch: bool = False) -> dict:
    """With `switch`, moves from a branch that has been merged to the main one as well."""
    with publish.one_at_a_time():
        git = publish.Git(project)
        remote = publish.find_remote(git)
        new, main = remote["commit"], remote["branch"]
        branch = _branch(git)
        switch = switch and branch != main
        if branch and branch != main and not switch:
            raise ProjectError(f"This project is on the branch “{branch}”, and only “{main}” can be updated from here.")
        old = _start(git, remote, switch)
        if old == new and not switch:
            return {"updated": 0, "kept": 0, "restart": False, "branch": main}

        plan = _plan(project, git, old, new)
        take, keep, after, sent = plan["take"], plan["keep"], plan["after"], plan["sent"]
        with git.index(new):
            _write(project, git, take, after)
        # These move the branch and Git's list of files, but no files.
        if switch:
            git.run("update-ref", f"refs/heads/{main}", new)
            git.run("symbolic-ref", "HEAD", f"refs/heads/{main}")
            git.run("config", f"branch.{main}.remote", "origin")
            git.run("config", f"branch.{main}.merge", f"refs/heads/{main}")
        git.run("reset", "--mixed", "--quiet", new)
        done = {p for p in plan["changed"] if p not in keep or after.get(p, (None, None))[1] == sent.get(p)}
        publish.remember_sent(project, {p: sha for p, sha in sent.items() if p not in done})
    app = any(p.startswith("webapp/") or p.endswith(".cmd") for p in take)
    return {"updated": len(take), "kept": len(keep), "restart": app, "branch": main}


def _plan(project: Project, git: publish.Git, old: str, new: str) -> dict:
    """The files to take from GitHub, and those to keep because they changed here since they were published."""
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
    return {"take": take, "keep": keep, "changed": changed, "after": after, "sent": sent}


def _branch(git: publish.Git) -> str | None:
    try:
        return git.run("symbolic-ref", "--quiet", "--short", "HEAD").strip()
    except ProjectError:
        return None


def _holds(git: publish.Git, commit: str, branch: str) -> bool:
    """Whether everything in the branch is in the commit too."""
    try:
        git.run("merge-base", "--is-ancestor", branch, commit)
        return True
    except ProjectError:
        return False


def _start(git: publish.Git, remote: dict, switch: bool) -> str:
    """The commit this folder is on, if it's safe to move from it to GitHub's main one."""
    branch, main, new = _branch(git), remote["branch"], remote["commit"]
    if branch is None:
        raise ProjectError("This project isn't on a branch in Git, so it can't be updated from here.")
    old = git.run("rev-parse", "HEAD").strip()
    if switch:
        if git.run("rev-list", "-n1", "HEAD", "--not", "--remotes", new).strip():
            raise ProjectError(f"“{branch}” has commits that are only on this computer. Push them in VS Code first.")
        if not _holds(git, new, "HEAD"):
            raise ProjectError(f"The work on “{branch}” isn't merged on GitHub yet. Merge its pull request first.")
        if git.run("for-each-ref", f"refs/heads/{main}").strip() and not _holds(git, new, f"refs/heads/{main}"):
            raise ProjectError(f"“{main}” has commits here that aren't on GitHub yet. Switch to it in VS Code and use Sync to combine them.")
        if f"branch refs/heads/{main}\n" in git.run("worktree", "list", "--porcelain"):
            raise ProjectError(f"“{main}” is open in another folder on this computer, so this one can't switch to it.")
    elif not _holds(git, new, "HEAD"):
        raise ProjectError("There are commits here that aren't on GitHub yet. Use Sync in VS Code to combine them.")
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
