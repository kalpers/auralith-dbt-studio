"""Column names that every database reads the same way."""
import pytest

from webapp.backend.query import quote
from webapp.backend.seeds import replace_header, tidy_columns

from .test_dbt import Studio, by_name


@pytest.mark.parametrize("names, tidy", [
    (["Customer Name", "ZIP Code", "id"], ["customer_name", "zip_code", "id"]),
    (["Unit Price ($)", "%", "2026", "Größe", "名前"], ["unit_price", "column_2", "col_2026", "größe", "名前"]),
    (["a b", "a_b", "A-B", "a b 2"], ["a_b", "a_b_2", "a_b_3", "a_b_2_2"]),
])
def test_names(names, tidy):
    assert tidy_columns(names) == tidy
    assert tidy_columns(tidy) == tidy


def test_long_names_fit_postgres():
    names = tidy_columns(["é" * 80, "é" * 80 + "x"])
    assert len(set(names)) == 2 and all(len(n.encode()) <= 63 for n in names)


@pytest.mark.parametrize("data, result", [
    (b"\xef\xbb\xbfA B,C\r\n1,\"x\r\ny\"\r\n", b"a,b\r\n1,\"x\r\ny\"\r\n"),
    (b"\n\"A\nB\",C\n1, 2 \n", b"a,b\n1, 2 \n"),
    ("A,B\n1,\u2028é\n".encode(), "a,b\n1,\u2028é\n".encode()),
])
def test_only_the_header_changes(data, result):
    assert replace_header(data, ["a", "b"]) == result


def test_postgres_words_are_quoted():
    assert [quote(n) for n in ("user", "order", "name")] == ['"user"', '"order"', "name"]


def test_upload_tidies_and_replacing_keeps_names(tmp_path):
    app = Studio(tmp_path)
    saved = app.upload("Customer Name,ID\nAna,1\n").json()
    assert saved["columns"] == ["customer_name", "id"] and saved["renamed"] == [["Customer Name", "customer_name"], ["ID", "id"]]
    assert not app.upload("Customer Name,ID\nBen,2\n").json()["columns_changed"]
    # A seed from before names were tidied: models may use its names.
    app.write("seeds/customers.csv", "Customer Name,ID\nAna,1\n")
    again = app.upload("Customer Name,ID,New One\nBen,2,3\n").json()
    assert again["columns"] == ["Customer Name", "ID", "new_one"]


def test_checks_on_names_that_need_quoting(tmp_path):
    app = Studio(tmp_path)
    app.build()
    model = {"name": "m", "source": "seed.studio.customers", "columns": [
        {"source": "id", "name": "Total", "unique": True}, {"source": "name", "name": "user", "not_null": True}]}
    assert app.http.post("/api/models", json=model).status_code == 201
    run = app.build()
    assert run["ok"] and sum(r["status"] == "pass" for r in run["results"]) == 2 and by_name(run)["m"]["status"] == "success"
