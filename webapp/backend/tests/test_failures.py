"""The rows behind failed checks, against real dbt builds."""
import pytest

from .test_dbt import Studio, by_name

YML = """
models:
  - name: m
    columns:
      - name: id
        data_tests: [unique, {relationships: {arguments: {to: ref('q'), field: id}}}]
      - name: name
        data_tests: [{not_null: {config: {where: "id > 0"}}}]
      - name: Zip Code
        quote: true
        data_tests: [not_null]
      - name: st
        data_tests: [{accepted_values: {arguments: {values: [TX, "O''Neil"]}}}]
      - name: "upper(st)"
        data_tests: [{unique: {config: {severity: warn}}}]
"""


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    app = Studio(tmp_path_factory.mktemp("failures"))
    app.write("seeds/p.csv", "id,name,Zip Code,st\n2,Bo,5,ZZ\n1,Ana,,TX\n3,,6,O'Neil\n2,Cy,7,\n-1,,8,TX\n")
    app.write("seeds/q.csv", "id\n1\n2\n-1\n")
    app.write("models/m.sql", "select * from {{ ref('p') }}")
    app.write("models/after.sql", "select * from {{ ref('m') }}")
    app.write("models/s.yml", YML)
    app.write("tests/custom.sql", "select id, name from {{ ref('m') }} where id = 3\n")
    app.write("tests/broken.sql", "select id from {{ ref('m') }} where;\n")
    app.run = app.build()
    return app


def shown(app, start):
    row = next(r for r in app.run["results"] if r["type"] == "test" and r["name"].lower().startswith(start))
    assert row["can_show"] and row["status"] in {"error", "warn"}, row
    answer = app.http.get(f"/api/failures/{row['id']}")
    assert answer.status_code == 200, answer.json()
    return answer.json()


@pytest.mark.parametrize("start, column, rows", [
    ("unique_m_id", "id", [[2, "Bo", 5, "ZZ"], [2, "Cy", 7, None]]),
    ("relationships_m_id", "id", [[3, None, 6, "O'Neil"]]),
    ("not_null_m_name", "name", [[3, None, 6, "O'Neil"]]),  # -1 is outside the check's "where"
    ("not_null_m__zip", "Zip Code", [[1, "Ana", None, "TX"]]),
    ("accepted_values_m_st", "st", [[2, "Bo", 5, "ZZ"]]),
    ("custom", None, [[3, None]]),
])
def test_rows(app, start, column, rows):
    table = shown(app, start)
    assert sorted(table["rows"], key=str) == sorted(rows, key=str)
    assert table["column"] == column and table["total"] == len(rows)


def test_quoted_column_is_named_plainly(app):
    titles = [r["problem"]["title"] for r in app.run["results"] if r["problem"]]
    assert "“Zip Code” in m has blanks" in titles


def test_unusual_column_falls_back_to_what_dbt_selects(app):
    table = shown(app, "unique_m_upper")
    assert table["rows"] == [["TX", 2]] and table["column"] is None


def test_blocked_model_names_the_check(app):
    after = by_name(app.run)["after"]
    assert after["status"] == "skipped" and after["blocked_by"] == [] and after["blocked_by_checks"] == ["m"]


def test_check_that_could_not_run_offers_no_rows(app):
    broken = by_name(app.run)["broken"]
    assert broken["status"] == "error" and not broken["can_show"]
    assert app.http.get(f"/api/failures/{broken['id']}").status_code == 400


def test_unknown_check_or_model_is_refused(app):
    for name in ("test.studio.nope", "model.studio.m"):
        assert "aren't available" in app.http.get(f"/api/failures/{name}").json()["detail"]


def test_long_lists_are_cut(tmp_path):
    app = Studio(tmp_path)
    app.write("seeds/big.csv", "id,x\n" + "".join(f"{i},\n" for i in range(250)))
    app.write("models/b.sql", "select id, cast(x as varchar) as x from {{ ref('big') }}")
    app.write("models/b.yml", "models: [{name: b, columns: [{name: x, data_tests: [not_null]}]}]")
    app.run = app.build()
    table = shown(app, "not_null_b_x")
    assert table["total"] == 250 and len(table["rows"]) == 100 and table["truncated"]
