"""Regression tests for three defects found after release (25 and 26 December 2026).

1. A result longer than the row cap was cut to the cap without a word. "Show daily revenue" came back
   with the first 200 of 717 days, drawn as a line that stops in July 2024, under the label of a
   governed answer. The only trace was the LIMIT in the folded-away SQL.
2. A database that could not be reached raised out of ask(): no answer, and no entry in the audit log.
   With PostgreSQL that happened for good after one lost connection, because the app keeps a single
   connection and never replaced it. The reconnecting itself is tested in test_postgres.py.
3. The model that writes the summary sees the first 20 rows. For a longer result it named the highest and
   lowest of those 20 as if they were the highest and lowest of the whole result.
"""

import datetime
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_access import MARIA, TABLES, full  # noqa: E402, F401 - fixtures

from askdb.access import load_policy  # noqa: E402
from askdb.agent import DATABASE_UNAVAILABLE, _summarize, ask, history_text, turn_from  # noqa: E402
from askdb.audit import AuditLog  # noqa: E402
from askdb.database import QueryError  # noqa: E402
from askdb.llm import OfflineDemoLLM  # noqa: E402
from askdb.semantic import load_model  # noqa: E402

MODEL = load_model()
POLICY = load_policy()
DAILY = {
    "semantic": {"metrics": ["revenue"], "dimensions": ["order_date"], "order_by": [{"field": "order_date", "dir": "asc"}]},
    "chart": {"type": "line", "x": "order_date", "y": "revenue"},
}
BY_CATEGORY = {"semantic": {"metrics": ["revenue"], "dimensions": ["category"]}}  # the sample has five categories


class Scripted:
    """A stand-in for the model: one fixed plan, and a record of every prompt it was given."""

    def __init__(self, plan):
        self.plan, self.prompts, self.summaries = plan, [], []

    def complete(self, system, user):
        if system.startswith("[summary]"):
            self.summaries.append(user)
            return "Summary."
        self.prompts.append(user)
        return json.dumps(self.plan)


class Counted:
    """A database that counts the queries it runs and can be told to fail from the nth one on."""

    def __init__(self, inner, fail_from=None):
        self.inner, self.dialect, self.label = inner, inner.dialect, inner.label
        self.ran, self.fail_from = [], fail_from

    def run(self, sql, max_rows=200, timeout_s=20.0):
        self.ran.append(sql)
        if self.fail_from is not None and len(self.ran) >= self.fail_from:
            raise QueryError("the connection was lost")
        return self.inner.run(sql, max_rows, timeout_s)

    def __getattr__(self, name):
        return getattr(self.inner, name)


# --- 1. a result cut at the row cap ----------------------------------------------------------------

def test_a_result_longer_than_the_cap_says_so_everywhere(full, tmp_path):  # noqa: F811
    log, llm = AuditLog(tmp_path / "audit.jsonl"), Scripted(DAILY)
    answer = ask("Show daily revenue", full.session(), llm, model=MODEL, audit=log)
    days = full.scalar("SELECT COUNT(DISTINCT order_date) FROM orders")
    assert days > 200 and answer.answered and len(answer.rows) == len(answer.display_rows) == 200
    assert answer.truncated
    assert answer.sql.endswith("LIMIT 200")  # the query on record is still the one whose rows are shown
    # The model that writes the summary is told, so it cannot take the first 200 days for the whole period ...
    assert "Rows (first 20 of more than 200; the result was cut off after 200 rows, so it is incomplete):" in llm.summaries[0]
    # ... a follow-up question sees it in the conversation ...
    turn = turn_from(answer)
    assert turn.truncated and "Result, first 5 of more than 200 rows (order_date, revenue):" in history_text([turn])
    # ... and so does whoever reads the audit log.
    entry = log.read(1)[0]
    assert entry["truncated"] is True and entry["row_count"] == 200


def test_without_a_written_summary_the_count_still_says_partial(full, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ASKDB_SEND_ROWS", "off")
    assert ask("Show daily revenue", full.session(), Scripted(DAILY), model=MODEL).summary == "Returned the first 200 rows of a longer result."
    assert ask("Revenue by category", full.session(), Scripted(BY_CATEGORY), model=MODEL).summary == "Returned 5 row(s)."


@pytest.mark.parametrize(
    "plan, cap, rows, truncated, queries",
    [
        (BY_CATEGORY, 200, 5, False, 1),  # under the cap: complete, and nothing more is asked of the database
        (BY_CATEGORY, 5, 5, False, 2),  # exactly the cap: one more query settles that there is no sixth row
        (BY_CATEGORY, 4, 4, True, 2),  # one over
        ({"sql": "SELECT customer_id FROM customers ORDER BY 1 LIMIT 200"}, 200, 200, False, 1),  # 200 were asked for
        ({"sql": "SELECT customer_id FROM customers ORDER BY 1 LIMIT 201"}, 200, 200, True, 2),
        ({"sql": "SELECT customer_id FROM customers ORDER BY 1"}, 200, 200, True, 2),
        ({"verified": {"name": "new_customers_by_month", "params": {"year": 2025}}}, 3, 3, True, 2),
    ],
)
def test_only_a_result_that_was_really_cut_is_called_incomplete(full, plan, cap, rows, truncated, queries):  # noqa: F811
    database = Counted(full.session())
    answer = ask("q", database, Scripted(plan), model=MODEL, max_rows=cap)
    assert answer.answered and len(answer.rows) == rows and answer.truncated is truncated
    assert len(database.ran) == queries
    assert answer.sql == database.ran[0]  # the rows shown are those of the query on record, not of the second one


def test_a_result_that_cannot_be_shown_complete_is_not_called_complete(full):  # noqa: F811
    database = Counted(full.session(), fail_from=2)  # the answer runs; the second look fails
    answer = ask("q", database, Scripted(BY_CATEGORY), model=MODEL, max_rows=5)
    assert answer.answered and len(answer.rows) == 5 and answer.truncated


def test_under_access_rules_the_cut_is_judged_on_the_rows_the_user_may_see(full):  # noqa: F811
    maria = POLICY.grant(MARIA, MODEL, full)  # Germany and France: 329 of the 2,000 customers

    def listing(where=""):
        return ask("q", full.session(), Scripted({"sql": f"SELECT customer_id FROM customers{where}"}), model=MODEL, grant=maria)

    everyone = listing()
    assert everyone.truncated and len(everyone.rows) == 200
    assert "country IN ('Germany', 'France')" in everyone.executed_sql and everyone.executed_sql.endswith("LIMIT 200")
    france = listing(" WHERE country = 'France'")
    assert 0 < len(france.rows) < 200 and not france.truncated


def test_mcp_results_say_when_rows_were_cut():
    import mcp_server

    from askdb.audit import open_audit

    cut = mcp_server.run_query("SELECT customer_id FROM customers")
    assert len(cut["rows"]) == 200 and cut["truncated"] is True and cut["note"] == mcp_server.TRUNCATED
    assert cut["sql"].endswith("LIMIT 200")
    whole = mcp_server.run_query("SELECT COUNT(*) AS n FROM customers")
    assert whole["rows"] == [["2000"]] and whole["truncated"] is False and "note" not in whole
    assert mcp_server.query_metrics(["revenue"], dimensions=["order_date"])["truncated"] is True
    assert mcp_server.run_verified_query("new_customers_by_month", {"year": 2025})["truncated"] is False
    assert [(e["row_count"], e["truncated"]) for e in open_audit().read(4)] == [(200, True), (1, False), (200, True), (10, False)]


@pytest.fixture
def app(monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    st.cache_resource.clear()
    yield AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    st.cache_resource.clear()


def notices(app):
    return [c.value for c in app.main.caption if c.value.startswith("Incomplete:")]


def test_the_app_marks_a_cut_result_and_draws_no_chart_of_it(app, monkeypatch):
    scripted = Scripted(DAILY)
    monkeypatch.setattr(OfflineDemoLLM, "complete", lambda self, system, user: scripted.complete(system, user))
    app.chat_input[0].set_value("Show daily revenue").run()
    assert not app.exception and len(app.dataframe[0].value) == 200
    assert notices(app) == ["Incomplete: these are the first 200 rows of a longer result. Ask for a total, a shorter period or a top-N to see all of it."]
    assert len(app.get("vega_lite_chart")) == 0  # a line through the first 200 days would read as the whole period

    scripted.plan = {**DAILY, "semantic": {**DAILY["semantic"], "dimensions": ["order_month"], "order_by": []}, "chart": {"type": "line", "x": "order_month", "y": "revenue"}}
    next(b for b in app.sidebar.button if b.label == "New conversation").click().run()
    app.chat_input[0].set_value("Show monthly revenue").run()
    assert not app.exception and len(app.dataframe[0].value) == 24 and notices(app) == [] and len(app.get("vega_lite_chart")) == 1


# --- 2. a database that cannot be reached ----------------------------------------------------------

class Unreachable:
    """A database whose connection is gone. ``works`` names the calls that still answer, from a cache say."""

    dialect, label = "postgres", "PostgreSQL"

    def __init__(self, *works):
        self.works = works

    def _fail(self):
        raise QueryError("could not connect to the database: connection refused")

    def table_names(self):
        return set(TABLES) if "table_names" in self.works else self._fail()

    def schema_text(self):
        return self._fail()

    def run(self, sql, max_rows=200, timeout_s=20.0):
        return self._fail()

    def scalar(self, sql):
        return self._fail()

    def session(self):
        return self


@pytest.mark.parametrize("works", [(), ("table_names",)])
def test_an_unreachable_database_is_an_outcome_that_is_reported_and_logged(tmp_path, works):
    log, llm = AuditLog(tmp_path / "audit.jsonl"), Scripted(BY_CATEGORY)
    answer = ask("Revenue by category", Unreachable(*works), llm, model=MODEL, audit=log)  # this used to raise
    assert not answer.answered and answer.summary == DATABASE_UNAVAILABLE
    assert answer.error == "QueryError: could not connect to the database: connection refused"
    assert "language model" not in answer.summary and llm.prompts == []  # the model was never the problem, nor asked
    entry = log.read(1)[0]
    assert entry["outcome"] == "failed" and entry["question"] == "Revenue by category" and entry["rejections"] == [answer.error]


# --- 3. the highest and lowest of the first rows, told as those of the result -----------------------

def after_the_preview(prompt):
    """What the model is given below the first 20 rows."""
    lines = prompt.splitlines()
    return lines[next(i for i, line in enumerate(lines) if line.startswith("Rows (first")) + 21 :]


def test_the_summary_is_given_the_extremes_of_every_row_not_of_the_first_twenty(full):  # noqa: F811
    sql = "SELECT name, signup_date FROM customers WHERE country = 'Germany' ORDER BY name"
    llm = Scripted({"sql": sql})
    answer = ask("List all customers in Germany with their signup date", full.session(), llm, model=MODEL)
    earliest, latest = (full.scalar(f"SELECT {f}(signup_date) FROM customers WHERE country = 'Germany'") for f in ("MIN", "MAX"))
    dates = [row[1] for row in answer.rows]
    assert len(dates) > 20 and (min(dates), max(dates)) == (earliest, latest)
    assert min(dates[:20]) != earliest and max(dates[:20]) != latest  # the first rows alone would mislead, as they did
    heading, lowest, highest, last = after_the_preview(llm.summaries[0])
    assert heading == f"Over all {len(dates)} rows:"
    assert lowest.startswith("lowest signup_date") and lowest.endswith(f" | {earliest}")
    assert highest.startswith("highest signup_date") and highest.endswith(f" | {latest}")
    assert last == f"last row: {answer.rows[-1][0]} | {answer.rows[-1][1]}"


def test_the_extremes_of_a_cut_result_are_not_offered_as_those_of_the_whole(full):  # noqa: F811
    llm = Scripted(DAILY)
    answer = ask("Show daily revenue", full.session(), llm, model=MODEL)
    heading, *_, highest, last = after_the_preview(llm.summaries[0])
    assert answer.truncated and heading == "Among the 200 rows returned, not the whole result:"
    best = max((row for row in answer.display_rows if row[1] is not None), key=lambda row: row[1])  # some days sold nothing
    assert highest == f"highest revenue: {best[0]} | {best[1]:,.2f}" and last.startswith(f"last row: {answer.rows[-1][0]} | ")


def test_extremes_are_given_only_where_they_mean_something():
    llm, day = Scripted(None), datetime.date(2025, 1, 1)
    columns = ["customer_id", "order_year", "name", "active", "mixed", "empty", "score", "growth_pct"]
    rows = [(n, 2025, f"c{n}", True, day if n % 2 else n, None, float("nan") if n == 0 else n % 7, None if n == 0 else n / 4) for n in range(30)]
    _summarize(llm, "q", columns, rows)
    assert after_the_preview(llm.summaries[0]) == [
        "Over all 30 rows:",
        "lowest score (one of 4 rows with this value): 7 | 2025 | c7 | True | 2025-01-01 | None | 0 | 1.75%",
        "highest score (one of 4 rows with this value): 6 | 2025 | c6 | True | 6 | None | 6 | 1.50%",
        "lowest growth_pct: 1 | 2025 | c1 | True | 2025-01-01 | None | 1 | 0.25%",
        "highest growth_pct: 29 | 2025 | c29 | True | 2025-01-01 | None | 1 | 7.25%",
        "last row: 29 | 2025 | c29 | True | 2025-01-01 | None | 1 | 7.25%",
    ]
    _summarize(llm, "q", ["n"], [(n,) for n in range(20)])  # everything is listed, so nothing is added
    assert llm.summaries[1].splitlines()[-1] == "19"
    _summarize(llm, "q", [f"m{i}" for i in range(9)], [(n,) * 9 for n in range(21)])  # a wide result does not grow without end
    assert len(after_the_preview(llm.summaries[2])) == 1 + 2 * 5 + 1
    _summarize(llm, "q", ["at"], [(day,), (datetime.datetime(2025, 1, 2, 9),)] * 11)  # cannot be put in order: left out, not an error
    assert after_the_preview(llm.summaries[3]) == ["Over all 22 rows:", "last row: 2025-01-02 09:00:00"]
