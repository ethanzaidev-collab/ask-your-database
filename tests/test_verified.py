"""Verified queries.

The first half recomputes every verified query from the raw sample rows in plain
Python, with no SQL involved: that independent recount is what "verified" rests
on in this demo. The second half covers parameters, loading, retrieval and the agent.
"""

import json
import sys
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb.agent import ask, build_prompt, turn_from  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly, sample_rows  # noqa: E402
from askdb.guard import check_sql  # noqa: E402
from askdb.semantic import DEFAULT_MODEL, SemanticModel, load_model  # noqa: E402
from askdb.verified import VerifiedError, VerifiedLibrary  # noqa: E402

TABLES = {"customers", "orders", "order_items", "products"}
MODEL = load_model()
LIBRARY = MODEL.verified


@pytest.fixture(scope="module")
def con():
    if not DEFAULT_DB.exists():
        build_sample_db()
    connection = connect_readonly(DEFAULT_DB)
    yield connection
    connection.close()


@pytest.fixture(scope="module")
def raw():
    """The sample rows as plain Python values, straight from the generator."""
    rows = sample_rows()
    lines = defaultdict(list)  # order_id -> [(line value, discount)]
    for order_id, _product, quantity, unit_price, discount in rows["order_items"]:
        discount = Decimal(str(discount))
        lines[order_id].append((quantity * Decimal(unit_price) * (1 - discount), discount))
    orders = [
        {"id": oid, "customer": cid, "date": date.fromisoformat(day), "status": status, "channel": channel}
        for oid, cid, day, status, channel in rows["orders"]
    ]
    return {"orders": orders, "lines": lines, "segment": {c[0]: c[3] for c in rows["customers"]}}


def run(con, name, **params):
    _, sql = LIBRARY.render({"name": name, "params": params})
    return con.execute(check_sql(sql, TABLES)).fetchall()


def close(a, b):
    return abs(float(a) - float(b)) < 1e-6


# --- each verified query against an independent recount ----------------------------------

@pytest.mark.parametrize("year", [2024, 2025])
def test_repeat_customer_rate_matches_a_recount(con, raw, year):
    completed = Counter(
        o["customer"] for o in raw["orders"] if o["status"] == "completed" and o["date"].year == year
    )
    repeat = sum(n >= 2 for n in completed.values())
    [(rate, repeat_customers, buying_customers)] = run(con, "repeat_customer_rate", year=year)
    assert (repeat_customers, buying_customers) == (repeat, len(completed))
    assert close(rate, 100 * repeat / len(completed)) and 0 < rate < 100


def test_repeat_customer_rate_in_a_year_without_orders_is_empty_not_an_error(con):
    assert run(con, "repeat_customer_rate", year=2019) == [(None, 0, 0)]


@pytest.mark.parametrize("year", [2024, 2025])
def test_new_customers_by_month_matches_a_recount(con, raw, year):
    first = {}
    for o in raw["orders"]:
        first[o["customer"]] = min(first.get(o["customer"], o["date"]), o["date"])
    expected = Counter(d.replace(day=1) for d in first.values() if d.year == year)
    rows = run(con, "new_customers_by_month", year=year)
    assert dict(rows) == dict(expected) and [r[0] for r in rows] == sorted(expected)
    assert sum(expected.values()) == {2024: 1841, 2025: 159}[year]


@pytest.mark.parametrize("percent", [1, 5, 10, 37, 100])
def test_revenue_concentration_matches_a_recount(con, raw, percent):
    revenue = defaultdict(Decimal)
    for o in raw["orders"]:
        if o["status"] == "completed":
            revenue[o["customer"]] += sum(value for value, _ in raw["lines"][o["id"]])
    ranked = sorted(revenue.items(), key=lambda item: (-item[1], item[0]))
    top = -(-len(ranked) * percent // 100)  # N percent of the customers, rounded up
    share = 100 * sum(value for _, value in ranked[:top]) / sum(revenue.values())
    [(share_pct, top_customers, buying_customers)] = run(con, "revenue_concentration", top_percent=percent)
    assert (top_customers, buying_customers) == (top, len(ranked))
    assert close(share_pct, share)
    if percent == 100:
        assert close(share_pct, 100)


@pytest.mark.parametrize("year", [2024, 2025])
def test_refunded_value_by_month_matches_a_recount(con, raw, year):
    value, count = defaultdict(Decimal), Counter()
    for o in raw["orders"]:
        if o["status"] == "refunded" and o["date"].year == year:
            month = o["date"].replace(day=1)
            value[month] += sum(v for v, _ in raw["lines"][o["id"]])
            count[month] += 1 if raw["lines"][o["id"]] else 0
    rows = run(con, "refunded_value_by_month", year=year)
    assert [r[0] for r in rows] == sorted(value) and len(rows) == 12
    for month, refunded_value, refunded_orders in rows:
        assert close(refunded_value, value[month]) and refunded_orders == count[month]


@pytest.mark.parametrize("year", [2024, 2025])
def test_revenue_by_discount_band_matches_a_recount(con, raw, year):
    bands = defaultdict(Decimal)
    for o in raw["orders"]:
        if o["status"] == "completed" and o["date"].year == year:
            for value, discount in raw["lines"][o["id"]]:
                band = "No discount" if discount == 0 else "Up to 10%" if discount <= Decimal("0.10") else "Over 10%"
                bands[band] += value
    rows = run(con, "revenue_by_discount_band", year=year)
    assert {r[0] for r in rows} == {"No discount", "Up to 10%", "Over 10%"}
    for band, revenue, share in rows:
        assert close(revenue, bands[band]) and close(share, 100 * bands[band] / sum(bands.values()))
    assert close(sum(r[2] for r in rows), 100)


@pytest.mark.parametrize("days, total", [(60, 411), (90, 182), (180, 27)])
def test_lapsed_customers_matches_a_recount(con, raw, days, total):
    last = {}
    for o in raw["orders"]:
        last[o["customer"]] = max(last.get(o["customer"], o["date"]), o["date"])
    latest = max(last.values())
    expected = Counter(raw["segment"][c] for c, d in last.items() if (latest - d).days > days)
    assert dict(run(con, "lapsed_customers", days=days)) == dict(expected)
    assert sum(expected.values()) == total


def test_every_verified_query_is_covered_by_a_recount_above():
    tested = {name.split("test_")[1].split("_matches")[0] for name in globals() if name.endswith("_matches_a_recount")}
    assert tested == set(LIBRARY.queries) and len(LIBRARY) == 6


# --- parameters ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "params",
    [
        {"year": "2025; DROP TABLE orders"},
        {"year": "2025 OR 1=1"},
        {"year": True},
        {"year": 2025.5},
        {"year": float("nan")},
        {"year": 1999},
        {"year": 10**12},
        {"year": None},
        {"year": [2025]},
        {"year": {"$gt": 0}},
        {},
        {"year": 2025, "segment": "Enterprise"},
        ["year", 2025],
        "year=2025",
    ],
)
def test_bad_parameter_values_are_rejected(params):
    with pytest.raises(VerifiedError):
        LIBRARY.render({"name": "repeat_customer_rate", "params": params})


def test_reasonable_spellings_of_a_whole_number_are_accepted():
    plain = LIBRARY.render({"name": "repeat_customer_rate", "params": {"year": 2025}})[1]
    assert "= 2025 " in plain and "{{" not in plain
    for value in ("2025", " 2025 ", 2025.0):
        assert LIBRARY.render({"name": "repeat_customer_rate", "params": {"year": value}})[1] == plain


@pytest.mark.parametrize("request_", [None, 7, [], {}, {"name": None}, {"name": "no_such_query"}, {"name": ["x"]}, "no_such_query"])
def test_unknown_or_malformed_requests_are_rejected(request_):
    with pytest.raises(VerifiedError):
        LIBRARY.render(request_)


def entry(**changes):
    base = {
        "question": "How many orders were placed in a channel since a date?",
        "sql": "SELECT COUNT(*) AS n FROM orders WHERE orders.order_date >= {{since}} AND orders.channel = {{channel}}",
        "parameters": {
            "since": {"type": "date", "example": "2025-01-01"},
            "channel": {"type": "choice", "values": ["Web", "Mobile App", "It's new"], "default": "Web"},
        },
        "verified_by": "A. Analyst",
        "verified_at": "2026-01-01",
    }
    base.update(changes)
    return {"orders_since": base}


def test_date_and_choice_parameters_become_safe_literals(con):
    library = VerifiedLibrary(entry())
    _, sql = library.render({"name": "orders_since", "params": {"since": "2025-07-01", "channel": "mobile app"}})
    assert "DATE '2025-07-01'" in sql and "'Mobile App'" in sql
    assert con.execute(check_sql(sql, TABLES)).fetchone()[0] > 0
    assert "'Web'" in library.render({"name": "orders_since", "params": {"since": "2025-07-01"}})[1]  # the default
    assert "'It''s new'" in library.render({"name": "orders_since", "params": {"since": "2025-07-01", "channel": "it's new"}})[1]
    for params in (
        {"since": "2025-07-01' OR '1'='1"},
        {"since": "yesterday"},
        {"since": 20250701},
        {"since": "2025-07-01", "channel": "Web' OR 1=1 --"},
        {"since": "2025-07-01", "channel": "Retail"},
        {"since": "2025-07-01", "channel": 5},
    ):
        with pytest.raises(VerifiedError):
            library.render({"name": "orders_since", "params": params})


@pytest.mark.parametrize(
    "changes",
    [
        {"verified_by": ""},
        {"verified_at": None},
        {"question": " "},
        {"sql": "SELECT COUNT(*) AS n FROM orders WHERE orders.order_date >= {{since}}"},  # channel declared, unused
        {"sql": "SELECT COUNT(*) AS n FROM orders WHERE orders.channel = {{channel}} AND 1 = {{other}} AND orders.order_date >= {{since}}"},
        {"sql": "DELETE FROM orders WHERE orders.order_date >= {{since}} AND orders.channel = {{channel}}"},
        {"sql": "SELECT FROM WHERE {{since}} {{channel}} (("},
        {"parameters": {"since": {"type": "date", "example": "2025-01-01"}, "channel": {"type": "choice"}}},
        {"parameters": {"since": {"type": "date"}, "channel": {"type": "choice", "values": ["Web"], "default": "Web"}}},
        {"parameters": {"since": {"type": "date", "example": "not a date"}, "channel": {"type": "choice", "values": ["Web"], "default": "Web"}}},
        {"parameters": {"since": {"type": "text", "example": "x"}, "channel": {"type": "choice", "values": ["Web"], "default": "Web"}}},
        {"parameters": ["since", "channel"]},
    ],
)
def test_a_badly_defined_query_fails_at_load_time(changes):
    with pytest.raises(VerifiedError):
        VerifiedLibrary(entry(**changes))
    with pytest.raises(VerifiedError):
        VerifiedLibrary(["not", "a", "mapping"])


def test_every_verified_query_passes_the_sql_check_in_both_dialects(con):
    for query in LIBRARY.queries.values():
        sql = query.render(query.example_params())
        assert "{{" not in sql
        native = check_sql(sql, TABLES, 50)
        columns = [d[0] for d in con.execute(native).description]
        assert columns == LIBRARY.columns(query.name)
        assert check_sql(sql, TABLES, 50, dialect="postgres", read="duckdb").rstrip().endswith("LIMIT 50")
        assert query.verified_by and len(query.verified_at) == 10


def test_verified_questions_are_not_copies_of_eval_questions():
    """A verified query that repeats an eval question word for word would leak the answer into the test."""
    asked = {" ".join(c["question"].lower().split()) for c in json.loads((ROOT / "eval" / "questions.json").read_text())}
    for query in LIBRARY.queries.values():
        for text in (query.question, *query.also_asked):
            assert " ".join(text.lower().split()) not in asked, query.name


# --- finding the closest queries -------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("How many of our buyers came back and ordered again this year?", "repeat_customer_rate"),
        ("first-time buyers per month in 2024", "new_customers_by_month"),
        ("How concentrated is revenue among our biggest customers?", "revenue_concentration"),
        ("How much money did we lose to refunds each month?", "refunded_value_by_month"),
        ("revenue from discounted sales versus full price", "revenue_by_discount_band"),
        ("Which customers have gone quiet?", "lapsed_customers"),
    ],
)
def test_closest_finds_the_query_behind_a_paraphrase(text, expected):
    found = LIBRARY.closest(text)
    assert found and found[0].name == expected and len(found) <= 2


@pytest.mark.parametrize(
    "text",
    ["", "?", "Which sales rep closed the most deals last year?", "How many products are in each category?", "What was total revenue in 2025?"],
)
def test_closest_returns_nothing_for_unrelated_questions(text):
    assert LIBRARY.closest(text) == []
    assert LIBRARY.reference_text(text) == ""


def test_reference_sql_is_translated_and_has_no_placeholders():
    text = LIBRARY.reference_text("repeat customer rate for Enterprise customers", "postgres")
    assert "repeat_customer_rate, with year = 2025:" in text and "{{" not in text
    assert "FILTER(WHERE" in text and len(text.splitlines()) in (3, 5)


def test_a_large_library_lists_only_the_closest_entries():
    data = {}
    for number in range(60):
        data[f"topic_{number}"] = {
            "question": f"How many widgets of colour{'x' * number}q did plant {number} make?",
            "sql": "SELECT COUNT(*) AS n FROM orders",
            "verified_by": "A. Analyst",
            "verified_at": "2026-01-01",
        }
    data["shipping_delay"] = {
        "question": "What is the average shipping delay?",
        "sql": "SELECT COUNT(*) AS n FROM orders",
        "verified_by": "A. Analyst",
        "verified_at": "2026-01-01",
    }
    library = VerifiedLibrary(data)
    listed = library.list_text("average shipping delay last week")
    assert len(listed.splitlines()) == 41 and listed.splitlines()[1].startswith("- shipping_delay()")
    assert [q.name for q in library.closest("average shipping delay last week", 1)] == ["shipping_delay"]


# --- the agent ---------------------------------------------------------------------------------

class Scripted:
    def __init__(self, *replies):
        self.replies, self.prompts = [json.dumps(r) for r in replies], []

    def complete(self, system, user):
        if system.startswith("[summary]"):
            return ""
        self.prompts.append(user)
        return self.replies.pop(0)


def test_agent_runs_a_verified_query_unchanged_and_says_who_reviewed_it(con):
    llm = Scripted({"verified": {"name": "lapsed_customers", "params": {"days": 90}}, "chart": {"type": "bar", "x": "segment", "y": "lapsed_customers"}})
    answer = ask("Which segments have the most lapsed customers?", con.cursor(), llm)
    assert answer.answered and answer.source == "verified" and answer.attempts == 1
    assert answer.provenance == "reviewed by Ethan Z. on 2026-12-24"
    assert answer.request == {"name": "lapsed_customers", "params": {"days": 90}}
    assert sum(r[1] for r in answer.rows) == 182 and answer.chart["type"] == "bar"
    assert answer.sql == check_sql(LIBRARY.render(answer.request)[1], TABLES)
    assert json.loads(turn_from(answer).detail) == {"verified": answer.request}


def test_agent_retries_a_rejected_verified_request(con):
    llm = Scripted(
        {"verified": {"name": "repeat_customer_rate", "params": {"year": "last year"}}},
        {"verified": {"name": "repeat_customer_rate", "params": {"year": 2024}}},
    )
    answer = ask("Repeat rate last year?", con.cursor(), llm)
    assert answer.answered and answer.attempts == 2 and answer.rows[0][2] > 0
    assert "verified-query request was rejected" in llm.prompts[1] and "must be a whole number" in llm.prompts[1]


def test_agent_gives_up_cleanly_on_an_unknown_verified_query(con):
    llm = Scripted({"verified": {"name": "profit_margin"}}, {"verified": "profit_margin"})
    answer = ask("Profit margin?", con.cursor(), llm)
    assert not answer.answered and "unknown verified query" in answer.error and answer.source is None


def test_prompt_lists_the_library_and_adds_sql_only_for_close_questions(con):
    close_prompt = build_prompt(con, MODEL, "What is the repeat customer rate for Enterprise customers?")
    far_prompt = build_prompt(con, MODEL, "How many products are in each category?")
    for prompt in (close_prompt, far_prompt):
        assert "Verified queries:\n- repeat_customer_rate(year: whole number from 2000 to 2100):" in prompt
        assert prompt.count("\n- ") >= 6 + len(MODEL.metrics) + len(MODEL.dimensions)
    assert "Verified SQL closest to this question" in close_prompt and "per_customer" in close_prompt
    assert "Verified SQL closest to this question" not in far_prompt and "per_customer" not in far_prompt
    assert close_prompt.index("Verified SQL closest") < close_prompt.index("Question:")


def test_follow_up_keeps_the_verified_sql_of_the_question_it_continues(con):
    first = ask(
        "What is the repeat customer rate for 2025?",
        con.cursor(),
        Scripted({"verified": {"name": "repeat_customer_rate", "params": {"year": 2025}}}),
    )
    llm = Scripted({"verified": {"name": "repeat_customer_rate", "params": {"year": 2024}}})
    second = ask("And in 2024?", con.cursor(), llm, history=[turn_from(first)])
    assert '"verified": {"name": "repeat_customer_rate", "params": {"year": 2025}}' in llm.prompts[0]
    assert "repeat_customer_rate, with year = 2025:" in llm.prompts[0]
    assert second.source == "verified" and second.rows[0][0] != first.rows[0][0]


def test_a_model_without_verified_queries_behaves_as_before(con):
    data = yaml.safe_load(DEFAULT_MODEL.read_text())
    del data["verified_queries"]
    bare = SemanticModel(data)
    assert len(bare.verified) == 0 and "Verified" not in build_prompt(con, bare, "repeat customer rate")
    answer = ask("x", con.cursor(), Scripted({"verified": {"name": "repeat_customer_rate"}}), model=bare, max_attempts=1)
    assert not answer.answered and "unknown verified query" in answer.error


def test_mcp_verified_tools():
    import mcp_server

    assert "- lapsed_customers(days: whole number from 1 to 3650):" in mcp_server.list_verified_queries()
    result = mcp_server.run_verified_query("repeat_customer_rate", {"year": 2025})
    assert result["columns"] == ["repeat_rate_pct", "repeat_customers", "buying_customers"]
    assert result["verified"].startswith("reviewed by") and len(result["rows"]) == 1
    assert "rejected" in mcp_server.run_verified_query("repeat_customer_rate", {"year": "DROP"})["error"]
    assert "rejected" in mcp_server.run_verified_query("nope")["error"]


def test_ui_labels_a_verified_answer(monkeypatch):
    from streamlit.testing.v1 import AppTest

    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    button = next(b for b in app.button if b.label == "What is the repeat customer rate for 2025?")
    button.click().run()
    assert not app.exception
    captions = [c.value for c in app.caption]
    assert "Verified answer: this query was reviewed by Ethan Z. on 2026-12-24 and ran unchanged." in captions
    # One row of figures is shown as figures, not as a one-line table.
    assert [(m.label, m.value) for m in app.metric] == [("Repeat rate", "99.05%"), ("Repeat customers", "1,975"), ("Buying customers", "1,994")]
    assert len(app.dataframe) == 0
