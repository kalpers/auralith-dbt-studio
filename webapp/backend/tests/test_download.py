"""Whole tables as CSV and Excel files."""
import csv
import io
from datetime import datetime

import duckdb
import pytest
from openpyxl import load_workbook

from webapp.backend import download

from .test_dbt import Studio

ODD = """select 1 as id, '007' as code, '=1+1' as "a, b", 0.1::double + 0.2::double as f, 12.50::decimal(9,2) as d,
  12345678901234567890::hugeint as big, date '2026-01-02' as day, date '1850-01-02' as old, timestamp '2026-01-02 03:04:05' as at,
  timestamptz '2026-01-02 03:04:05+00' as zoned, true as yes, 'Zoë "Z"' || chr(10) || 'x' || chr(7) as name, [1, 2] as list, 'nan'::double as nan, null as nothing
union all by name select 2 as id, '#N/A' as code"""


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    app = Studio(tmp_path_factory.mktemp("download"))
    app.write("models/odd.sql", ODD)
    app.write("models/many.sql", "select range as n, 'row ' || range as t from range(12001)")
    app.write("models/none.sql", "select 1 as a where false")
    assert app.build()["ok"]
    return app


def get(app, name, kind):
    return app.http.get(f"/api/download/model.studio.{name}", params={"format": kind})


def sheet(answer):
    assert answer.status_code == 200, answer.text
    return load_workbook(io.BytesIO(answer.content)).active


def test_excel_keeps_values_and_types(app):
    answer = get(app, "odd", "xlsx")
    assert "odd.xlsx" in answer.headers["content-disposition"]
    header, first, second = sheet(answer).iter_rows()
    cell = {h.value: c for h, c in zip(header, first)}
    value = {k: c.value for k, c in cell.items()}
    assert cell["a, b"].data_type == "s" and value["a, b"] == "=1+1"  # text, not a formula
    assert (value["id"], value["code"], value["f"], value["d"], value["big"]) == (1, "007", 0.3, 12.5, "12345678901234567890")
    assert value["day"] == datetime(2026, 1, 2) and value["old"] == "1850-01-02" and value["at"] == datetime(2026, 1, 2, 3, 4, 5)
    assert value["zoned"].startswith("2026-01-0") and value["yes"] is True and value["name"] == 'Zoë "Z"\nx'
    assert value["list"] == "[1, 2]" and value["nan"] == "nan" and value["nothing"] is None
    assert second[1].value == "#N/A" and second[1].data_type == "s"


def test_times_with_a_zone_can_be_viewed(app):
    page = app.http.get("/api/preview/model.studio.odd").json()
    assert page["rows"][0][page["columns"].index("zoned")].startswith("2026-01-0")


def test_csv(app):
    answer = get(app, "odd", "csv")
    assert answer.content.startswith(b"\xef\xbb\xbfid,code,\"a, b\"")
    row = next(csv.DictReader(io.StringIO(answer.content.decode("utf-8-sig"), newline="")))
    assert (row["code"], row["f"], row["d"], row["big"], row["day"], row["at"], row["yes"], row["nothing"]) == (
        "007", "0.3", "12.50", "12345678901234567890", "2026-01-02", "2026-01-02 03:04:05", "true", "")


def test_every_row_and_no_rows(app):
    lines = get(app, "many", "csv").text.splitlines()
    assert len(lines) == 12002 and len(set(lines)) == 12002
    values = [r[0] for r in sheet(get(app, "many", "xlsx")).iter_rows(min_row=2, values_only=True)]
    assert sorted(values) == list(range(12001))
    assert get(app, "none", "csv").content.decode("utf-8-sig") == "a\r\n"
    assert [c.value for c in next(sheet(get(app, "none", "xlsx")).iter_rows())] == ["a"]


def test_downloaded_csv_can_be_uploaded(app):
    answer = app.http.post("/api/seeds", files={"file": ("back.csv", get(app, "many", "csv").content)})
    assert answer.json()["rows"] == 12001
    (app.root / "seeds/back.csv").unlink()


def test_too_big_for_excel(app, monkeypatch):
    monkeypatch.setattr(download, "MAX_ROWS", 12000)
    assert "Download it as CSV" in get(app, "many", "xlsx").json()["detail"] and get(app, "many", "csv").status_code == 200
    monkeypatch.setattr(download, "MAX_TEXT", 5)
    assert "longer than an Excel cell" in get(app, "odd", "xlsx").json()["detail"]


def test_refusals_and_file_is_released(app):
    assert get(app, "nope", "csv").status_code == 400 and get(app, "odd", "pdf").status_code == 400
    get(app, "odd", "xlsx")
    duckdb.connect(str(app.root / "warehouse.duckdb")).close()  # fails if anything still has it open
    app.http.post("/api/build", json={})
    assert get(app, "odd", "csv").status_code == 409
    app.wait()
