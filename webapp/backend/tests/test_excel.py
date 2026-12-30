import io
import re
import zipfile
from datetime import date, datetime, time, timedelta

import pytest
from openpyxl import Workbook

from webapp.backend.excel import ChooseSheet, table_name, to_csv
from webapp.backend.project import Project, ProjectError
from webapp.backend.seeds import save_seed


def book(*sheets, edit=None):
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    if edit:
        edit(wb)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def convert(rows, edit=None):
    return to_csv(book(("Sheet1", rows), edit=edit), "sales", None)[1].decode()


def test_values():
    text = convert([
        ["n", "f", "ok", "day", "when", "clock", "text", "long"],
        [1, 0.1 + 0.2, True, date(2026, 1, 2), datetime(2026, 1, 2), time(9, 5), 'a, "b"', timedelta(hours=30)],
        [2, 3.0, False, date(2026, 1, 3), datetime(2026, 1, 3, 4, 5, 6), None, "é", None],
    ])
    assert text.splitlines() == [
        "n,f,ok,day,when,clock,text,long",
        '1,0.3,true,2026-01-02,2026-01-02 00:00:00,09:05:00,"a, ""b""",30:00:00',
        "2,3,false,2026-01-03,2026-01-03 04:05:06,,é,",
    ]


def test_space_around_the_table_is_ignored():
    assert convert([[], [None, "a ", None, "b\nc"], [None, 1, None, 2], [None, " "], [None, None, None, 4]]) == "a,b c\n1,2\n,4\n"


def test_leading_zeros_shown_by_formatting_are_kept():
    def edit(wb):
        wb.active["A2"].number_format = "00000"
    assert convert([["zip"], [501]], edit) == "zip\n00501\n"


def test_title_above_the_table_is_explained():
    with pytest.raises(ProjectError, match="Column B has data but no name in row 1.*remove any title"):
        convert([["Sales report"], ["id", "name"], [1, "Ana"]])


def test_error_cells_are_located():
    with pytest.raises(ProjectError, match=r"Cell B3 shows #N/A, and 1 more cell has an error"):
        convert([["a", "b"], [1, 2], [1, "#N/A"], ["#REF!", 1]])


def test_formulas_use_saved_results_or_say_they_are_missing():
    data = book(("S", [["a"], ["=1+1"]]))
    _, text, note = to_csv(book(("S", [["a", "b"], [1, "=1+1"]])), "x", None)
    assert text == b"a,b\n1,\n" and "no saved results" in note
    # Add the result that Excel would have saved.
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for part in old.namelist():
            body = old.read(part)
            if part.endswith("sheet1.xml"):
                body, changed = re.subn(rb"<v\s*/>|<v></v>", b"<v>2</v>", body)
                assert changed == 1
            new.writestr(part, body)
    assert to_csv(out.getvalue(), "x", None)[1:] == (b"a\n2\n", None)


def test_several_sheets():
    def hide(wb):
        wb["Secret"].sheet_state = "hidden"
    data = book(("Q1 Sales", [["a"], [1]]), ("Empty", []), ("Q2", [["b"], [2]]), ("Secret", [["c"], [3]]), edit=hide)
    with pytest.raises(ChooseSheet) as asked:
        to_csv(data, "Book", None)
    assert asked.value.sheets == ["Q1 Sales", "Q2"]
    assert to_csv(data, "Book", "Q1 Sales")[:2] == ("Book_Q1_Sales.csv", b"a\n1\n")
    with pytest.raises(ProjectError, match="no sheet called"):
        to_csv(data, "Book", "Secret")


@pytest.mark.parametrize("data, words", [(b"not a workbook", "can't be opened"), (book(("S", [])), "no visible sheets")])
def test_unusable_workbooks(data, words):
    with pytest.raises(ProjectError, match=words):
        to_csv(data, "x", None)


@pytest.mark.parametrize("text, name", [("Café sales 2026", "Cafe_sales_2026"), ("2026 (final)", "t_2026_final"), ("日本", "")])
def test_table_name(text, name):
    assert table_name(text) == name


def test_saved_as_csv_seed(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: t\nprofile: t\n")
    project = Project(tmp_path)
    saved = save_seed(project, "Sales 2026.XLSX", book(("S", [["a"], [1]])), False)
    assert saved["name"] == "Sales_2026" and saved["rows"] == 1
    assert (tmp_path / "seeds" / "Sales_2026.csv").read_bytes() == b"a\n1\n"
    with pytest.raises(ProjectError, match="older Excel format"):
        save_seed(project, "old.xls", b"x", False)
