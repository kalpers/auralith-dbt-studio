"""What people do most, clicked through in a real browser."""
import re

import pytest
from playwright.sync_api import expect

from .conftest import BUILD, TABLES


def go(page, section):
    page.get_by_role("navigation", name="Sections").get_by_role("link", name=re.compile(f"^{section}")).click()


def tab(page, name):
    page.get_by_role("navigation", name="Parts of the model").get_by_role("button", name=re.compile(f"^{name}")).click()


def upload(page, name, text):
    page.get_by_label("CSV or Excel file").set_input_files(
        {"name": name, "mimeType": "text/csv", "buffer": text.encode("utf-8")})


def build(page, outcome="Build succeeded"):
    """The page moves to the results by itself when the build ends."""
    page.get_by_role("button", name="Run dbt build").click()
    expect(page.get_by_role("heading", name="Results")).to_be_visible(timeout=BUILD)
    expect(page.get_by_role("banner").get_by_role("link", name=outcome)).to_be_visible()


def new_model(page, source, name):
    go(page, "Models")
    page.get_by_role("button", name="New model").click()
    page.get_by_label("Start from").select_option(f"seed.studio.{source}")
    page.get_by_label("Model name").fill(name)


def preview(page):
    page.get_by_role("button", name="Preview", exact=True).click()
    return page.get_by_role("region", name="Preview")


def expect_table(place, columns, rows):
    """The rows can come in any order, but each has to be there once."""
    expect(place.locator("thead th")).to_have_text(columns)
    expect(place.locator("tbody tr")).to_have_count(len(rows))
    shown = [row.locator("td").all_inner_texts() for row in place.locator("tbody tr").all()]
    assert sorted(shown) == sorted(rows)


def save(page, name, button="Save model"):
    page.get_by_role("button", name=button).click()
    expect(page.get_by_text(re.compile(rf"Saved .*{name}\.sql"))).to_be_visible()
    expect(page.get_by_role("group", name=name, exact=True)).to_be_visible()


def test_from_a_csv_to_a_chart(page, empty):
    upload(page, "orders.csv", TABLES["orders"])
    expect(page.get_by_text("Added orders.csv with 4 rows.")).to_be_visible()
    build(page)

    new_model(page, "orders", "order_amounts")
    tab(page, "Columns")
    page.get_by_role("checkbox", name="customer_id").uncheck()
    rows = [["1", "20", "paid"], ["2", "7", "returned"], ["3", "30", "paid"], ["4", "5", "paid"]]
    expect_table(preview(page), ["id", "amount", "status"], rows)
    save(page, "order_amounts")
    build(page)

    go(page, "Models")
    page.get_by_role("group", name="order_amounts").get_by_role("button", name="View").click()
    table = page.get_by_role("region", name="Rows of order_amounts")
    expect_table(table, ["id", "amount", "status"], rows)
    table.get_by_role("button", name="Chart").click()
    table.get_by_label("Show it by").select_option("status")
    table.get_by_label("Number to show").select_option("amount")
    bars = table.get_by_role("list", name="Total of amount by status").get_by_role("listitem")
    expect(bars).to_have_count(2)
    expect(bars.nth(0)).to_have_accessible_name("paid: 55, from 3 rows")
    expect(bars.nth(1)).to_have_accessible_name("returned: 7, from 1 row")


def test_three_tables_in_one_model(page, shop):
    new_model(page, "orders", "orders_by_region")
    for table in ("customers", "regions"):
        page.get_by_label("Add a table").select_option(f"seed.studio.{table}")
        expect(page.get_by_role("group", name=table, exact=True)).to_be_visible()

    def expect_matches():
        # Regions are found through customers, which is the first table added.
        for table, left in (("customers", '["main","customer_id"]'), ("regions", '["join","region_id"]')):
            expect(page.get_by_label(f"Match {table} with")).to_have_value(left)
            expect(page.get_by_label(f"Column of {table}")).to_have_value("id")

    expect_matches()
    tab(page, "Columns")
    for column in ("customer_id", "status", "customers region_id"):
        page.get_by_label(f"{column}: Name").locator("xpath=ancestor::tr").get_by_role("checkbox").uncheck()
    shown = preview(page)
    expect(shown.get_by_text("Every row matches exactly once in each table.")).to_be_visible()
    expect_table(shown, ["id", "amount", "name", "region"],
                 [["1", "20", "Ana", "East"], ["2", "7", "Ana", "East"], ["3", "30", "Ben", "West"], ["4", "5", "Cy", "East"]])
    save(page, "orders_by_region")

    page.get_by_role("group", name="orders_by_region").get_by_role("button", name="Edit").click()
    tab(page, "Tables")
    expect_matches()


def test_calculation_filter_and_totals(page, shop):
    new_model(page, "orders", "half_price")
    tab(page, "Columns")
    page.get_by_label("Totals for each group").check()
    page.get_by_role("checkbox", name="customer_id").check()

    tab(page, "Calculations")
    page.get_by_role("button", name="Add maths", exact=True).click()
    page.get_by_label("Name", exact=True).fill("half")
    page.get_by_label("First part", exact=True).select_option(label="amount")
    page.get_by_label("Second part", exact=True).select_option(label="A number")
    page.get_by_label("Second part: number").press_sequentially(".5")

    tab(page, "Filters")
    page.get_by_role("button", name="Add a filter").click()
    page.get_by_label("Column", exact=True).select_option(label="status")
    page.get_by_label("Test", exact=True).select_option(label="is not")
    page.get_by_label("Value", exact=True).fill("returned")

    shown = preview(page)
    expect(shown.get_by_text("The filters keep 3 of 4 rows.")).to_be_visible()
    expect(shown.get_by_text("3 rows are summarized into 3.")).to_be_visible()
    expect_table(shown, ["customer_id", "total_half", "row_count"], [["10", "10.0", "1"], ["11", "15.0", "1"], ["12", "2.5", "1"]])
    save(page, "half_price")


def test_problems_are_explained(page, shop):
    upload(page, "late.csv", "id,amount\n1,20\n2\n")
    expect(page.get_by_text("The row ending on line 3 has 1 values, but the header has 2 columns.")).to_be_visible()
    assert not (shop / "seeds" / "late.csv").exists()

    (shop / "models" / "broken.sql").write_text("select missing_column from {{ ref('orders') }}\n", "utf-8")
    build(page, "Build failed")
    expect(page.get_by_text(re.compile("^The build failed"))).to_be_visible()
    expect(page.get_by_text("How to fix it:").first).to_be_visible()
    expect(page.locator(".problem").first).to_contain_text("missing_column")


@pytest.mark.parametrize("width, height", [(1366, 768), (480, 900)], ids=["wide", "narrow"])
def test_every_page_opens(page, shop, width, height):
    page.set_viewport_size({"width": width, "height": height})
    for section, heading in {
        "Data": "Data", "Models": "Models", "Descriptions": "Descriptions", "Results": "Results",
        "Connections": "How tables connect", "Publish": "Publish",
    }.items():
        go(page, section)
        expect(page.get_by_role("heading", name=heading, exact=True).first).to_be_visible()
        expect(page.get_by_role("alert")).to_have_count(0)
        wider = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert wider <= 0, f"{section} is {wider} pixels wider than the window"
