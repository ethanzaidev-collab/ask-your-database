"""Regression tests for two defects found after release (25 December 2026).

1. A result longer than the row cap was cut to the cap without a word. "Show daily revenue" came back
   with the first 200 of 717 days, drawn as a line that stops in July 2024, under the label of a
   governed answer. The only trace was the LIMIT in the folded-away SQL.
2. A database that could not be reached raised out of ask(): no answer, and no entry in the audit log.
   With PostgreSQL that happened for good after one lost connection, because the app keeps a single
   connection and never replaced it. The reconnecting itself is tested in test_postgres.py.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_access import MARIA, TABLES, full  # noqa: E402, F401 - fixtures

from askdb.access import load_policy  # noqa: E402
from askdb.agent import DATABASE_UNAVAILABLE, ask, history_text, turn_from  # noqa: E402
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
