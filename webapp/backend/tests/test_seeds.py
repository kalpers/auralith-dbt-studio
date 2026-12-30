import pytest

from webapp.backend.project import Project, ProjectError
from webapp.backend.seeds import SeedExists, check_csv, other_version, save_seed, swap_version


@pytest.fixture
def project(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: t\nprofile: t\n")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "stg.sql").write_text("select 1")
    return Project(tmp_path)


@pytest.mark.parametrize("data, words", [
    (b"", "empty"),
    (b"a,b\n", "no rows"),
    (b"a,b\n1,2\n1,2,3\n", "line 3 has 3 values"),
    (b"a,A\n1,2\n", "Two columns"),
    (b"a,\n1,2\n", "Column 2 has no name"),
    (b"a;b\n1;2\n", "separated by commas"),
    (b"a,b\n1,Jos\xe9\n", "Line 2 has characters"),
    (b"PK\x03\x04\x00\x00", "doesn't look like a CSV"),
])
def test_bad_csv(data, words):
    with pytest.raises(ProjectError, match=words):
        check_csv(data)


def test_good_csv_with_bom_quotes_and_blank_line():
    assert check_csv(b'\xef\xbb\xbfid,note\r\n1,"a, b\nc"\r\n\r\n2,x\r\n') == (["id", "note"], 2)


@pytest.mark.parametrize("name", ["a b.csv", "1a.csv", "..csv", "con.csv", "x.txt", "a;drop.csv", "stg.csv", ""])
def test_bad_names(project, name):
    with pytest.raises(ProjectError):
        save_seed(project, name, b"a\n1\n", False)
    assert project.seed_files() == []


def test_path_in_filename_stays_in_seeds(project):
    save_seed(project, "..\\..\\evil.csv", b"a\n1\n", False)
    save_seed(project, "../../evil2.csv", b"a\n1\n", False)
    assert [p.name for p in project.seeds_dir.iterdir()] == ["evil.csv", "evil2.csv"]


def test_replace_needs_consent_and_reports_changed_columns(project):
    save_seed(project, "s.csv", b"a\n1\n", False)
    with pytest.raises(SeedExists):
        save_seed(project, "S.csv", b"b\n2\n", False)
    assert (project.seeds_dir / "s.csv").read_bytes() == b"a\n1\n"
    assert save_seed(project, "S.csv", b"b\n2\n", True)["columns_changed"] is True
    assert [p.name for p in project.seeds_dir.iterdir()] == ["s.csv"]


def test_undo_then_redo(project):
    old, new = b"a\n1\n", b"b\n2\n"
    save_seed(project, "s.csv", old, False)
    assert other_version(project, "s") is None
    save_seed(project, "S.csv", new, True)
    seed = project.seeds_dir / "s.csv"
    undone = swap_version(project, "s")
    assert undone["action"] == "undo" and undone["columns_changed"]
    assert seed.read_bytes() == old and other_version(project, "s") == "redo"
    assert swap_version(project, "s")["action"] == "redo"
    assert seed.read_bytes() == new and other_version(project, "s") == "undo"


def test_uploading_the_same_file_twice_keeps_undo(project):
    for data in (b"a\n1\n", b"a\n2\n", b"a\n2\n"):
        save_seed(project, "s.csv", data, True)
    swap_version(project, "s")
    assert (project.seeds_dir / "s.csv").read_bytes() == b"a\n1\n"


def test_new_upload_clears_redo(project):
    for data in (b"a\n1\n", b"a\n2\n"):
        save_seed(project, "s.csv", data, True)
    swap_version(project, "s")
    save_seed(project, "s.csv", b"a\n3\n", True)
    assert other_version(project, "s") == "undo"
    swap_version(project, "s")
    assert (project.seeds_dir / "s.csv").read_bytes() == b"a\n1\n"


@pytest.mark.parametrize("name", ["s", "missing", "../s"])
def test_nothing_to_undo(project, name):
    save_seed(project, "s.csv", b"a\n1\n", False)
    with pytest.raises(ProjectError, match="no other version"):
        swap_version(project, name)


@pytest.mark.parametrize("data, warned", [
    (b"zip,n\n00501,1\n10001,2\n", True),
    (b"zip\n00501\nK1A\n", False),
    (b"n\n0\n10\n0.5\n", False),
    (b"n\n\"\"\n", False),
])
def test_leading_zeros_warning(project, data, warned):
    note = save_seed(project, "s.csv", data, False)["note"]
    assert (note is not None and "“zip”" in note) if warned else note is None
