"""How tables connect, as shown on the page."""
from .test_dbt import by_name, studio  # noqa: F401  (studio is a fixture)


def lineage(app):
    return {t["name"]: (t["type"], t["uses"]) for t in app.http.get("/api/lineage").json()}


def test_works_before_any_build_and_follows_the_files(studio):  # noqa: F811
    studio.write("models/Report.sql", "select * from {{ ref('STG_customers') }} {# ref('old') #}")
    studio.write("models/broken.sql", "select * from {{ ref('gone') }}")
    studio.write("models/alone.sql", "select 1 as x")
    expected = {
        "customers": ("seed", []), "stg_customers": ("model", ["customers"]), "Report": ("model", ["stg_customers"]),
        "broken": ("model", ["gone"]), "gone": ("missing", []), "alone": ("model", []),
    }
    assert lineage(studio) == expected
    (studio.root / "models" / "broken.sql").unlink()
    (studio.root / "models" / "Report.sql").write_text("select * from {{ ref('stg_customers') }}")
    studio.build()
    (studio.root / "models" / "alone.sql").unlink()  # dbt's manifest still lists it
    assert lineage(studio) == {k: expected[k] for k in ("customers", "stg_customers", "Report")}


def test_checks_sources_and_loops(studio):  # noqa: F811
    studio.write("models/s.yml", """
sources:
  - name: main
    tables: [{name: outside}]
models:
  - name: stg_customers
    columns: [{name: state, data_tests: [unique]}]
""")
    (studio.root / "tests").mkdir()
    studio.write("tests/none_from_texas.sql", "select * from {{ ref('stg_customers') }} where state = 'TX'")
    studio.write("models/uses_source.sql", "select * from {{ source('main', 'outside') }}")
    results = by_name(studio.build())
    assert results["none_from_texas"]["checks"] == ["stg_customers"] and results["none_from_texas"]["status"] == "error"
    assert results["unique_stg_customers_state"]["checks"] == ["stg_customers"]
    found = lineage(studio)
    assert found["main.outside"] == ("source", []) and found["uses_source"] == ("model", ["main.outside"])
    assert found["stg_customers"] == ("model", ["customers"]) and "none_from_texas" not in found
    studio.write("models/a.sql", "select * from {{ ref('b') }}")
    studio.write("models/b.sql", "select * from {{ ref('a') }}")
    assert lineage(studio)["a"] == ("model", ["b"]) and lineage(studio)["b"] == ("model", ["a"])
