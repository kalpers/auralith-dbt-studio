"""Bringing merged work down from a stand-in for GitHub."""
import pytest

from .test_publish import git, shop  # noqa: F401 (shop is a fixture)


def latest(shop):
    return shop.http.post("/api/latest")


def picture(shop):
    files = {p.relative_to(shop.root).as_posix(): p.read_bytes() for p in shop.root.rglob("*")
             if p.is_file() and ".git" not in p.relative_to(shop.root).parts}
    return files, git(shop.root, "status", "--porcelain"), git(shop.root, "rev-parse", "HEAD")


def in_step(shop):
    return git(shop.root, "rev-parse", "HEAD") == git(shop.remote, "rev-parse", "main")


def refused(shop, words):
    before = picture(shop)
    answer = latest(shop)
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.json()
    assert picture(shop) == before


def test_own_published_work_does_not_get_in_the_way(shop):
    shop.write("models/clean.sql", "select 1 as a\n")
    shop.write("models/draft.sql", "select 9 as a\n")
    shop.merge(shop.publish("model:clean").json()["branch"])
    assert latest(shop).json() == {"updated": 0, "kept": 0, "restart": False, "branch": "main"}
    assert in_step(shop) and git(shop.root, "status", "--porcelain") == "?? models/draft.sql\n"
    assert latest(shop).json()["updated"] == 0
    shop.write("models/clean.sql", "select 2 as a\n")
    assert shop.states() == {"model:clean": ("changed", "ready"), "model:draft": ("added", "ready")}


def test_changes_since_publishing_are_kept(shop):
    shop.write("models/clean.sql", "select 1 as a\n")
    shop.merge(shop.publish("model:clean").json()["branch"])
    shop.write("models/clean.sql", "select 2 as a\n")
    assert latest(shop).json() == {"updated": 0, "kept": 1, "restart": False, "branch": "main"}
    assert (shop.root / "models/clean.sql").read_text() == "select 2 as a\n" and in_step(shop)
    assert shop.states() == {"model:clean": ("changed", "ready")}


def test_other_peoples_work_arrives(shop):
    shop.write("models/mine.sql", "select 1 as a\n")
    shop.colleague(stg="select 5 as x\n", theirs="select 6 as x\n")
    shop.colleague("rm", "-q", "seeds/customers.csv")
    git(shop.other, "commit", "-qm", "gone")
    git(shop.other, "push", "-q", "origin", "main")
    assert latest(shop).json() == {"updated": 3, "kept": 0, "restart": False, "branch": "main"}
    assert (shop.root / "models/stg.sql").read_text() == "select 5 as x\n" and (shop.root / "models/theirs.sql").exists()
    assert not (shop.root / "seeds/customers.csv").exists()
    assert in_step(shop) and git(shop.root, "status", "--porcelain") == "?? models/mine.sql\n"


@pytest.mark.parametrize("name", ["stg", "both"])  # an existing file, and one that's new on both sides
def test_same_file_changed_twice_stops_everything(shop, name):
    shop.write(f"models/{name}.sql", "select 7 as x\n")
    shop.colleague(**{name: "select 5 as x\n", "theirs": "select 6 as x\n"})
    refused(shop, f"“models/{name}.sql” was changed both here and on GitHub")


def test_ignored_and_differently_named_files_are_not_overwritten(shop):
    shop.write("models/Theirs.sql", "select 1 as mine\n")
    shop.colleague(theirs="select 6 as x\n")
    refused(shop, "changed both here and on GitHub")


def test_unusual_git_states_are_left_alone(shop):
    shop.colleague(theirs="select 6 as x\n")
    shop.write("models/a.sql", "select 1 as a\n")
    git(shop.root, "add", "models/a.sql")
    refused(shop, "staged")
    git(shop.root, "commit", "-qm", "local")
    refused(shop, "aren't on GitHub yet")
    git(shop.root, "switch", "-qc", "other")
    refused(shop, "on the branch “other”")
    git(shop.root, "switch", "-q", "--detach")
    refused(shop, "isn't on a branch")


def test_open_file_leaves_everything_as_it_was(shop):
    shop.colleague(aaa="select 1 as x\n", stg="select 5 as x\n")
    shop.colleague("rm", "-q", "seeds/customers.csv")
    git(shop.other, "commit", "-qm", "gone")
    git(shop.other, "push", "-q", "origin", "main")
    with (shop.root / "seeds/customers.csv").open("rb"):
        refused(shop, "Close them")
    assert latest(shop).json()["updated"] == 3


def test_app_update_asks_for_a_restart(shop):
    shop.colleague()
    (shop.other / "webapp").mkdir()
    (shop.other / "webapp/a.py").write_text("1\n")
    git(shop.other, "add", "-A")
    git(shop.other, "commit", "-qm", "app")
    git(shop.other, "push", "-q", "origin", "main")
    assert latest(shop).json() == {"updated": 1, "kept": 0, "restart": True, "branch": "main"}


def state(shop, *wanted):
    """Also checks that looking changes nothing."""
    before = picture(shop), git(shop.root, "for-each-ref")
    answer = shop.http.get("/api/latest")
    assert answer.status_code == 200, answer.json()
    assert (picture(shop), git(shop.root, "for-each-ref")) == before
    return tuple(answer.json()[key] for key in wanted) if wanted else answer.json()


def switch(shop):
    return shop.http.post("/api/latest?switch=true")


def stays(shop, words):
    """The page explains why it can't switch, and the server agrees."""
    can, problem = state(shop, "can", "problem")
    assert can is None and words in problem, problem
    before = picture(shop), git(shop.root, "for-each-ref"), git(shop.root, "rev-parse", "--symbolic-full-name", "HEAD")
    answer = switch(shop)
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.json()
    assert (picture(shop), git(shop.root, "for-each-ref"), git(shop.root, "rev-parse", "--symbolic-full-name", "HEAD")) == before


def work(shop, merge=True):
    """A branch with a commit that's on GitHub, as made in VS Code."""
    git(shop.root, "switch", "-qc", "feature")
    shop.write("models/new.sql", "select 1 as a\n")
    git(shop.root, "add", "-A")
    git(shop.root, "commit", "-qm", "new")
    git(shop.root, "push", "-q", "origin", "feature")
    if merge:
        shop.merge("feature")


def test_state_follows_published_work(shop):
    assert state(shop) == {"branch": "main", "main": "main", "can": "latest", "behind": False, "newer": 0, "waiting": [], "problem": None, "checked": True}
    shop.write("models/clean.sql", "select 1 as a\n")
    branch = shop.publish("model:clean").json()["branch"]
    assert state(shop, "waiting", "behind") == (["clean"], False)
    shop.merge(branch)
    assert state(shop, "waiting", "behind", "newer") == ([], True, 0)
    shop.colleague(theirs="select 6 as x\n")
    assert state(shop, "behind", "newer", "can") == (True, 1, "latest")
    assert latest(shop).json()["updated"] == 1
    assert state(shop, "behind", "newer") == (False, 0)
    shop.write("models/stg.sql", "select 7 as x\n")
    shop.colleague(stg="select 5 as x\n")
    can, problem = state(shop, "can", "problem")
    assert can is None and "changed both here and on GitHub" in problem


def test_switching_from_a_merged_branch(shop):
    work(shop)
    shop.colleague(theirs="select 6 as x\n")
    shop.write("models/stg.sql", "select 7 as x\n")  # not published yet
    assert state(shop, "branch", "can", "newer") == ("feature", "switch", 1)
    feature = git(shop.root, "rev-parse", "feature")
    refused(shop, "on the branch “feature”")
    assert switch(shop).json() == {"updated": 1, "kept": 0, "restart": False, "branch": "main"}
    assert git(shop.root, "symbolic-ref", "--short", "HEAD") == "main\n" and in_step(shop)
    assert git(shop.root, "status", "--porcelain") == " M models/stg.sql\n"
    assert (shop.root / "models/stg.sql").read_text() == "select 7 as x\n" and (shop.root / "models/new.sql").exists()
    assert git(shop.root, "rev-parse", "feature") == feature
    assert state(shop, "branch", "can", "behind") == ("main", "latest", False)
    shop.colleague(more="select 8 as x\n")
    git(shop.root, "pull", "-q")  # ordinary Git still works


def test_switching_without_a_main_branch_here(shop):
    work(shop)
    git(shop.root, "branch", "-qD", "main")
    assert switch(shop).status_code == 200
    assert in_step(shop) and git(shop.root, "status", "--porcelain") == ""
    shop.colleague(more="select 8 as x\n")
    git(shop.root, "pull", "-q")


def test_switching_waits_until_it_is_safe(shop):
    work(shop, merge=False)
    stays(shop, "isn't merged on GitHub yet")
    shop.write("models/b.sql", "select 1 as b\n")
    git(shop.root, "add", "-A")
    git(shop.root, "commit", "-qm", "b")
    stays(shop, "only on this computer")
    git(shop.root, "push", "-q", "origin", "feature")
    shop.merge("feature")
    shop.write("models/c.sql", "select 1 as c\n")
    git(shop.root, "add", "-A")
    stays(shop, "staged")
    git(shop.root, "reset", "-q")
    shop.write("models/stg.sql", "select 7 as x\n")
    shop.colleague(stg="select 5 as x\n")
    stays(shop, "changed both here and on GitHub")
    git(shop.root, "restore", "models/stg.sql")
    git(shop.root, "worktree", "add", "-q", str(shop.root.parent / "second"), "main")
    stays(shop, "open in another folder")
    (shop.root.parent / "second" / "x.txt").write_text("x")
    git(shop.root.parent / "second", "add", "-A")
    git(shop.root.parent / "second", "commit", "-qm", "only here")
    git(shop.root, "worktree", "remove", "--force", str(shop.root.parent / "second"))
    stays(shop, "“main” has commits here")
    git(shop.root, "switch", "-q", "--detach")
    stays(shop, "isn't on a branch")


def test_state_without_github(shop):
    git(shop.root, "remote", "set-url", "origin", str(shop.remote.parent / "gone.git"))
    found = state(shop)
    assert (found["branch"], found["checked"], found["can"]) == ("main", False, None) and found["problem"]
    git(shop.root, "remote", "remove", "origin")
    assert "isn't connected" in state(shop)["problem"]
