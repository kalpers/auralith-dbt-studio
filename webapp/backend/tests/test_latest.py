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
    assert latest(shop).json() == {"updated": 0, "kept": 0, "restart": False}
    assert in_step(shop) and git(shop.root, "status", "--porcelain") == "?? models/draft.sql\n"
    assert latest(shop).json()["updated"] == 0
    shop.write("models/clean.sql", "select 2 as a\n")
    assert shop.states() == {"model:clean": ("changed", "ready"), "model:draft": ("added", "ready")}


def test_changes_since_publishing_are_kept(shop):
    shop.write("models/clean.sql", "select 1 as a\n")
    shop.merge(shop.publish("model:clean").json()["branch"])
    shop.write("models/clean.sql", "select 2 as a\n")
    assert latest(shop).json() == {"updated": 0, "kept": 1, "restart": False}
    assert (shop.root / "models/clean.sql").read_text() == "select 2 as a\n" and in_step(shop)
    assert shop.states() == {"model:clean": ("changed", "ready")}


def test_other_peoples_work_arrives(shop):
    shop.write("models/mine.sql", "select 1 as a\n")
    shop.colleague(stg="select 5 as x\n", theirs="select 6 as x\n")
    shop.colleague("rm", "-q", "seeds/customers.csv")
    git(shop.other, "commit", "-qm", "gone")
    git(shop.other, "push", "-q", "origin", "main")
    assert latest(shop).json() == {"updated": 3, "kept": 0, "restart": False}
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
    assert latest(shop).json() == {"updated": 1, "kept": 0, "restart": True}
