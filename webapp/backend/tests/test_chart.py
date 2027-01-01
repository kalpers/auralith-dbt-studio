"""The figures behind charts, compared with plain sums over the same rows."""
import json

import pytest

from .test_dbt import Studio

MANY = """select i as order_id, 'P' || lpad((i % 25)::varchar, 2, '0') as product, case when i % 10 = 0 then null else 'K' || (i % 3) end as kind,
  date '2026-01-15' + (i % 90)::int as day, i * 1.1::decimal(9, 2) as amount, i % 2 = 0 as paid, (i % 7) / 10.0 as rate from range(1000) t(i)"""
GAPS = """select * from (values (date '2025-11-03', 5, 'a'), (date '2025-11-20', 7, 'b'), (date '2026-02-01', -2, 'a'), (null, 100, 'b')) t(day, n, "the ""name"" x")"""


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    app = Studio(tmp_path_factory.mktemp("chart"))
    app.write("models/many.sql", MANY)
    app.write("models/gaps.sql", GAPS)
    app.write("models/totals.sql", "select kind, sum(amount)::double as total_amount, count(*) as row_count from {{ ref('many') }} group by 1")
    app.write("models/months.sql", "select date_trunc('month', day)::date as day_month, avg(amount) as average_amount from {{ ref('many') }} group by 1")
    app.write("models/odd.sql", "select * from (values ('a', 'nan'::double), ('b', 'infinity'::double), ('c', 1.5), ('', null)) t(name, v)")
    app.write("models/nothing.sql", "select 'x' as name, 1 as n where false")
    app.write("models/lists.sql", "select [1, 2] as items")
    app.write("models/old.sql", "select range::int as n, date '1900-01-01' + (range * 40)::int as day from range(1000)")
    app.write("models/zoned.sql", "select timestamptz '2026-01-02 03:04:05+00' as at, 2 as n")
    assert app.build()["ok"]
    return app


def draw(app, name, **choice):
    answer = app.http.post(f"/api/chart/model.studio.{name}", json=choice)
    assert answer.status_code == 200, answer.text
    json.dumps(answer.json(), allow_nan=False)
    return answer.json()


def values(found):
    return {p["label"]: p["value"] for p in found["points"]}


def test_every_row_counts(app):
    found = draw(app, "many", by="kind", value="amount")
    want = {}
    for i in range(1000):
        key = None if i % 10 == 0 else f"K{i % 3}"
        want[key] = want.get(key, 0) + i * 110
    assert values(found) == pytest.approx({k: v / 100 for k, v in want.items()})
    assert [p["value"] for p in found["points"]] == sorted(values(found).values(), reverse=True)
    assert found["rows"] == 1000 == sum(p["rows"] for p in found["points"]) and found["repeated"] and found["type"] == "bars"
    assert values(draw(app, "many", by="paid", how="count")) == {"true": 500, "false": 500}
    assert values(draw(app, "many", by="paid", value="order_id", how="average")) == {"false": 500, "true": 499}


def test_only_the_largest_bars(app):
    found = draw(app, "many", by="product", value="order_id")
    assert len(found["points"]) == 20 and found["groups"] == 25
    assert found["points"][0]["label"] == "P24" and found["points"][-1]["label"] == "P05"


def test_first_choices_suit_the_table(app):
    def first(name):
        return draw(app, name)["choice"]
    assert first("totals") == {"value": "total_amount", "how": "sum", "by": "kind", "period": None}
    assert draw(app, "totals")["repeated"] is False
    assert first("many") == {"value": "amount", "how": "sum", "by": "day", "period": "month"}
    assert first("months") == {"value": "average_amount", "how": "average", "by": "day_month", "period": "month"}
    assert first("stg_customers") == {"value": None, "how": "count", "by": "name", "period": None}
    # A remembered choice that no longer fits is replaced.
    assert draw(app, "totals", value="gone", by="also gone", how="sum")["choice"] == first("totals")


def test_dates_make_a_line_with_gaps(app):
    found = draw(app, "gaps", by="day", value="n", how="sum", period="month")
    assert found["type"] == "line" and found["undated"] == 1
    assert values(found) == {"2025-11-01": 12, "2025-12-01": None, "2026-01-01": None, "2026-02-01": -2}
    assert values(draw(app, "gaps", by="day", how="count", period="quarter")) == {"2025-10-01": 2, "2026-01-01": 1}
    assert values(draw(app, "gaps", by="day", how="count", period="month"))["2025-12-01"] == 0
    assert values(draw(app, "gaps", by="day", how="count", period="year")) == {"2025-01-01": 2, "2026-01-01": 1}
    assert len(draw(app, "gaps", by="day", period="day")["points"]) == 91
    assert values(draw(app, "gaps", by='the "name" x', value="n")) == {"b": 107, "a": 3}


def test_long_ranges_are_grouped_more(app):
    found = draw(app, "old", by="day", value="n", period="day")
    assert found["choice"]["period"] == "month" and len(found["points"]) <= 1500
    assert draw(app, "old")["choice"]["period"] == "year"


def test_awkward_values(app):
    found = draw(app, "odd")
    assert found["points"][0] == {"label": "c", "value": 1.5, "rows": 1} and values(found) == {"c": 1.5, "a": None, "b": None, "": None}
    assert draw(app, "nothing")["points"] == [] and draw(app, "nothing")["rows"] == 0
    assert draw(app, "zoned")["points"][0]["value"] == 2
    answer = app.http.post("/api/chart/model.studio.lists", json={})
    assert answer.status_code == 400 and "nothing to draw" in answer.json()["detail"]


def test_tables_that_are_not_there(app):
    app.write("models/later.sql", "select 1 as a")
    for call in (lambda i: app.http.post(f"/api/chart/{i}", json={}), lambda i: app.http.get(f"/api/preview/{i}")):
        assert call("model.studio.later").status_code == 400
    assert app.http.post("/api/chart/model.studio.many", json={"period": "week'"}).status_code == 422
