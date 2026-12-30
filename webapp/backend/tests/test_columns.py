import pytest
import yaml

from webapp.backend.columns import keep_as_text, number_codes, text_columns
from webapp.backend.project import Project, ProjectError
from webapp.backend.seeds import save_seed


@pytest.fixture
def project(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: t\nprofile: t\n")
    (tmp_path / "models").mkdir()
    project = Project(tmp_path)
    save_seed(project, "codes.csv", b"zip,sku,n\n00501,01,1\n", False)
    return project


def test_choices_add_up_and_stop_the_warning(project):
    assert keep_as_text(project, "CODES", ["ZIP"])["columns"] == ["zip"]
    keep_as_text(project, "codes", ["sku"])
    keep_as_text(project, "codes", ["sku"])
    assert text_columns(project, "codes") == ["zip", "sku"]
    again = save_seed(project, "codes.csv", b"zip,sku,n\n00502,02,1\n", True)
    assert again["number_codes"] == [] and again["note"] is None
    assert [p.name for p in project.seed_files()] == ["codes.csv"]


@pytest.mark.parametrize("name, columns", [("codes", ["nope"]), ("codes", []), ("missing", ["zip"]), ("../codes", ["zip"])])
def test_bad_requests_write_nothing(project, name, columns):
    with pytest.raises(ProjectError):
        keep_as_text(project, name, columns)
    assert not list(project.root.rglob("_*.yml"))


def test_someone_elses_settings_are_left_alone(project):
    theirs = project.root / "models" / "schema.yml"
    theirs.write_text("seeds:\n  - name: codes  # ours\n    description: x\n")
    before = theirs.read_bytes()
    with pytest.raises(ProjectError, match="already has settings in models/schema.yml"):
        keep_as_text(project, "codes", ["zip"])
    assert theirs.read_bytes() == before and not list(project.seeds_dir.glob("*.yml"))


def test_awkward_names_survive_yaml(project):
    # Not uploaded, because that would tidy the names.
    (project.seeds_dir / "odd.csv").write_text('a: b,"#x",yes\n01,02,03\n', "utf-8")
    keep_as_text(project, "odd", ["a: b", "#x", "yes"])
    content = yaml.safe_load((project.seeds_dir / "_odd_columns.yml").read_text("utf-8"))
    assert content["seeds"][0]["config"]["column_types"] == {"a: b": "varchar", "#x": "varchar", "yes": "varchar"}


def test_number_codes():
    assert number_codes(b"a,b,c\n01,0,0.5\n,10,07\n") == ["a"]
