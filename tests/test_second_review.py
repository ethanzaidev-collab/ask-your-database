"""Regression tests for the second review pass (24 December 2026).

The first pass was a read-through, and it missed things. This pass went by enumeration: every
function in both databases' catalogs, every way of writing a table reference, thousands of
generated queries (see test_fuzz.py). This file holds one test for each defect that turned up.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_access import KEN, MARIA, SAM, TABLES, assert_same, full, views  # noqa: E402, F401 - fixtures

import askdb.guard as guard  # noqa: E402
from askdb.access import DEFAULT_POLICY, AccessDenied, load_policy  # noqa: E402
from askdb.agent import ask  # noqa: E402
from askdb.audit import _TAIL, AuditLog  # noqa: E402
from askdb.database import DuckDBDatabase, QueryError  # noqa: E402
from askdb.db import DEFAULT_DB, connect_readonly  # noqa: E402
from askdb.guard import UnsafeSQL, check_sql  # noqa: E402
from askdb.limits import RateLimiter, limiter_from_env  # noqa: E402
from askdb.semantic import load_model  # noqa: E402

MODEL = load_model()
POLICY = load_policy()


class Counting:
    """A scripted model that counts how often it was asked."""

    def __init__(self, reply):
        self.reply, self.calls = json.dumps(reply), 0

    def complete(self, system, user):
        if system.startswith("[summary]"):
            return "Summary."
        self.calls += 1
        return self.reply


# --- 1. the database account could be read with a bare keyword --------------------------------------

def test_bare_account_keywords_are_refused():
    """On PostgreSQL ``SELECT user`` returned the account name and ``SELECT system_user`` how it signed in."""
    for sql in (
        "SELECT user",
        "SELECT system_user",
        "SELECT USER FROM customers",
        "SELECT COUNT(*) FROM customers WHERE name = user",
        "SELECT name FROM customers ORDER BY system_user",
        "SELECT current_role",
    ):
        with pytest.raises(UnsafeSQL, match="account and session"):
            check_sql(sql, TABLES, dialect="postgres")
    for sql in ("SELECT current_role", "SELECT session_user", "SELECT name FROM customers WHERE name = current_catalog", "SELECT CURRENT_SCHEMA"):
        for dialect in ("duckdb", "postgres"):
            with pytest.raises(UnsafeSQL):
                check_sql(sql, TABLES, dialect=dialect)
    # A column of that name is still usable: quoted, or reached through its table.
    assert check_sql('SELECT "user" FROM customers', TABLES, dialect="postgres") == 'SELECT "user" FROM customers LIMIT 200'
    assert check_sql("SELECT c.user FROM customers c", TABLES, dialect="postgres") == "SELECT c.user FROM customers AS c LIMIT 200"
    assert check_sql("SELECT name AS user FROM customers", TABLES, dialect="postgres")
    assert check_sql('SELECT name AS "current_role" FROM customers', TABLES, dialect="postgres")
    assert check_sql("SELECT user FROM customers", TABLES) == 'SELECT "user" FROM customers LIMIT 200'  # DuckDB: a column


# --- 2. words inside strings were mistaken for function calls ---------------------------------------

@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_words_inside_strings_and_quoted_names_are_not_mistaken_for_calls(dialect):
    """A product called 'Glob (large)' made the whole query look like a call to glob()."""
    for sql in (
        "SELECT * FROM products WHERE name = 'Glob (large)'",
        "SELECT * FROM customers WHERE name LIKE '%current_user%'",
        "SELECT * FROM products WHERE name = 'read_only (v2)'",
        "SELECT * FROM products WHERE category = 'pg_dump (tools)'",
        "SELECT 'session_user' AS label FROM customers",
        'SELECT name AS "current_role" FROM customers',
        "SELECT name /* glob( */ FROM customers",
        "SELECT name FROM customers -- pg_sleep(10)",
    ):
        check_sql(sql, TABLES, dialect=dialect)
    for sql in (
        "SELECT glob('*')",
        'SELECT "glob"(\'*\')',
        'SELECT "pg_sleep"(1)',
        "SELECT read_csv('x')",
        "SELECT 'it''s', pg_backend_pid()",
        "SELECT $$it's$$, getenv('HOME')",
        "SELECT /* ' */ pg_sleep(1) /* ' */",
        "SELECT '--', current_setting('x')",
        "SELECT name FROM customers WHERE 'a' = current_user",
    ):
        with pytest.raises(UnsafeSQL):
            check_sql(sql, TABLES, dialect=dialect)


# --- 3. only the syntax tree was checked, not the text written from it ------------------------------

def test_the_text_that_will_run_is_what_gets_checked(monkeypatch):
    real, seen = guard._inspect, []

    def watching(tree, allowed, dialect):
        seen.append(tree.sql(dialect=dialect, comments=False))
        return real(tree, allowed, dialect)

    monkeypatch.setattr(guard, "_inspect", watching)
    written = check_sql("SELECT name -- a note\nFROM customers /* another */", TABLES)
    assert written == "SELECT name FROM customers LIMIT 200"  # comments never reach the database
    assert len(seen) == 2 and seen[1] == written  # the second look is at exactly the text returned

    # Even if the first look were fooled, the text is judged again on its own.
    looks = []

    def fooled_once(tree, allowed, dialect):
        looks.append(1)
        return None if len(looks) == 1 else real(tree, allowed, dialect)

    monkeypatch.setattr(guard, "_inspect", fooled_once)
    with pytest.raises(UnsafeSQL, match="unknown table"):
        check_sql("SELECT * FROM secret_notes", TABLES)


def test_a_query_whose_written_form_changes_is_settled_before_it_runs():
    """PostgreSQL has no ROUND(double precision, integer); the parser adds a cast on the second writing."""
    sql = "SELECT ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY unit_price), 2) FROM products"
    written = check_sql(sql, TABLES, dialect="postgres")
    assert check_sql(written, TABLES, dialect="postgres") == written and "AS DECIMAL" in written


# --- 4. a parser failure crashed the check instead of refusing --------------------------------------

def test_a_parser_failure_is_a_refusal():
    with pytest.raises(UnsafeSQL, match="could not process SQL"):
        check_sql("SELECT timestamp() FROM customers", TABLES, dialect="postgres")


# --- 5. what the allowed list of functions is for ----------------------------------------------------

def test_duckdb_stats_reads_past_a_row_filter_and_is_refused(views):  # noqa: F811
    """stats() reports the smallest and largest value stored in the table. No block list had it."""
    grant, secured, copy = views[MARIA]
    with pytest.raises(UnsafeSQL, match="not on the allowed list: stats"):
        check_sql("SELECT stats(country) FROM customers", TABLES)
    # What is at stake: with the SQL check skipped, the access rules alone do not stop it.
    assert "Australia" in str(secured.run("SELECT stats(country) FROM customers LIMIT 1")[1])  # not one of her countries
    assert secured.run("SELECT MIN(country) FROM customers")[1] == [("France",)]


def test_functions_newly_on_the_allowed_list_work(full):  # noqa: F811
    for sql in (
        "SELECT mean(unit_price), mad(unit_price), kurtosis_pop(unit_price) FROM products",
        "SELECT century(order_date), millennium(order_date), date_sub('day', DATE '2025-01-01', order_date) FROM orders",
        "SELECT strip_accents(name), regexp_split_to_array(name, ' '), damerau_levenshtein(name, 'x') FROM customers",
        "SELECT list_sum([1, 2]), list_avg([1, 2]), gcd(12, 18), bit_count(7)",
    ):
        assert full.run(check_sql(sql, TABLES))[1]


# --- 6. things attached to a protected table were dropped without a word ----------------------------

def test_a_sample_of_a_protected_table_is_refused_not_dropped(views):  # noqa: F811
    """It used to run without the sample: 329 rows counted where 10 were asked for."""
    grant, secured, copy = views[MARIA]
    with pytest.raises(AccessDenied, match="TABLESAMPLE cannot be used on 'customers'"):
        secured.run("SELECT COUNT(*) FROM customers TABLESAMPLE RESERVOIR (10 ROWS)")
    with pytest.raises(AccessDenied, match="TABLESAMPLE"):
        secured.run("SELECT COUNT(*) FROM orders o TABLESAMPLE BERNOULLI (1) JOIN products p ON true")
    assert secured.run("SELECT COUNT(*) FROM customers USING SAMPLE 10")[1] == [(10,)]  # a sample of the query's rows
    assert secured.run("SELECT COUNT(*) FROM products TABLESAMPLE RESERVOIR (10 ROWS)")[1] == [(10,)]  # no rules on products


def test_a_calendar_from_generate_series_is_allowed_and_reads_no_table(views):  # noqa: F811
    sql = (
        "SELECT m.month, COUNT(o.order_id) AS orders FROM generate_series(DATE '2025-01-01', DATE '2025-06-01', INTERVAL 1 MONTH) AS m(month) "
        "LEFT JOIN orders o ON DATE_TRUNC('month', o.order_date) = m.month GROUP BY 1 ORDER BY 1"
    )
    safe = check_sql(sql, TABLES)
    for user in (MARIA, KEN, SAM):
        grant, secured, copy = views[user]
        assert len(assert_same(secured, copy, safe)) == 6
    for sql in (
        "SELECT * FROM read_csv('x.csv')",
        "SELECT * FROM duckdb_tables()",
        "SELECT * FROM query('SELECT 1')",
        "SELECT * FROM glob('*')",
        "SELECT * FROM histogram(customers, name)",
        "SELECT * FROM generate_series(1, (SELECT COUNT(*) FROM secret_notes))",
        "SELECT * FROM range(3), LATERAL (SELECT * FROM secret_notes) s",
    ):
        with pytest.raises(UnsafeSQL):
            check_sql(sql, TABLES)


# --- 7. one query could write gigabytes of temporary files ------------------------------------------

def test_duckdb_spill_to_disk_is_capped(tmp_path, monkeypatch):
    """Measured before the cap: 12 GB written by one runaway join before the 20-second limit stopped it."""
    con = connect_readonly(DEFAULT_DB)
    settings = dict(con.execute("SELECT name, value FROM duckdb_settings() WHERE name IN ('max_temp_directory_size', 'memory_limit')").fetchall())
    con.close()
    assert settings == {"max_temp_directory_size": "953.6 MiB", "memory_limit": "953.6 MiB"}

    copy = tmp_path / "shop.duckdb"
    copy.write_bytes(DEFAULT_DB.read_bytes())
    monkeypatch.setenv("DUCKDB_MEMORY_LIMIT", "100MB")
    monkeypatch.setenv("DUCKDB_TEMP_LIMIT", "50MB")
    database = DuckDBDatabase(connect_readonly(copy))
    runaway = "SELECT COUNT(*) FROM (SELECT DISTINCT a.order_id, b.order_id, a.product_id, b.product_id FROM order_items a, order_items b) d"
    started = time.monotonic()
    with pytest.raises(QueryError, match="Out of Memory"):
        database.run(runaway, timeout_s=30)
    assert time.monotonic() - started < 25
    database.close()
    assert sum(f.stat().st_size for f in tmp_path.rglob("*") if f.is_file()) < copy.stat().st_size + 60_000_000


# --- 8. the audit log ----------------------------------------------------------------------------------

@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", "\x1c", "\x0b", "\r"])
def test_a_question_with_an_unusual_line_break_does_not_break_the_log(tmp_path, separator):
    """U+2028 arrives with text pasted from web pages. It made the log look tampered with and hid the entry."""
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record(user="maria", question=f"first{separator}second")
    log.record(user="maria", question="next")
    result = log.verify()
    assert result["ok"] and result["entries"] == 2
    assert [entry["question"] for entry in log.read(5)] == [f"first{separator}second", "next"]


def test_an_entry_longer_than_the_tail_window_keeps_the_chain(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record(user="u", question="before")
    log.record(user="u", request={f"k{n}": "x" * 4000 for n in range(50)}, rejections=["y" * 4000] * 50)
    assert len(log.path.read_bytes().splitlines()[1]) > _TAIL
    log.record(user="u", question="after")
    assert log.verify()["ok"] and log.verify()["entries"] == 3
    assert [entry.get("question") for entry in log.read(2)] == [None, "after"]


def test_a_checkpoint_shows_a_shortened_log_and_a_rewritten_one(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for number in range(5):
        log.record(user="u", question=f"question {number}")
    checkpoint = log.verify()["checkpoint"]
    assert checkpoint.startswith("5:") and len(checkpoint) == 2 + 64
    for number in range(2):
        log.record(user="u", question=f"later {number}")
    assert log.verify(checkpoint)["ok"]  # a log that only grew still contains the checkpoint

    rows = log.path.read_text().splitlines()
    log.path.write_text("\n".join(rows[:3]) + "\n")
    assert log.verify()["ok"]  # the chain alone cannot tell
    assert "entries are missing from the end" in log.verify(checkpoint)["problem"]

    log.path.unlink()
    for number in range(7):
        log.record(user="u", question=f"a different history {number}")
    assert log.verify()["ok"]  # a rebuilt chain is a valid chain
    assert "the log was written anew" in log.verify(checkpoint)["problem"]

    assert AuditLog(tmp_path / "none.jsonl").verify()["checkpoint"] == "0:" + "0" * 64
    with pytest.raises(ValueError, match="checkpoint"):
        log.verify("nonsense")


def test_audit_command_line_prints_and_checks_checkpoints(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for number in range(4):
        log.record(user="u", question=f"question {number}")

    def run(*arguments):
        done = subprocess.run([sys.executable, "-m", "askdb.audit", str(log.path), *arguments], cwd=ROOT, capture_output=True, text=True)
        return done.returncode, done.stdout.strip()

    assert run() == (0, "4 entries verified")
    code, checkpoint = run("--checkpoint")
    assert code == 0 and checkpoint == log.verify()["checkpoint"]
    assert run("--expect", checkpoint) == (0, "4 entries verified")
    log.path.write_text("\n".join(log.path.read_text().splitlines()[:2]) + "\n")
    assert run() == (0, "2 entries verified")
    assert run("--expect", checkpoint) == (1, "BROKEN: the log has 2 entries but the checkpoint was taken at 4: entries are missing from the end")


# --- 9. nothing limited how fast one user could ask --------------------------------------------------

def test_rate_limiter_counts_per_user_and_forgets_old_calls():
    now = [0.0]
    limiter = RateLimiter(2, 60, clock=lambda: now[0])
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a") and not limiter.allow("a")
    assert limiter.allow("b") and limiter.allow(None)
    now[0] = 59.9
    assert not limiter.allow("a")
    now[0] = 60.0
    assert limiter.allow("a")
    with pytest.raises(ValueError):
        RateLimiter(0, 60)


def test_rate_limit_setting(monkeypatch):
    monkeypatch.delenv("ASKDB_RATE_LIMIT")
    assert (limiter_from_env().calls, limiter_from_env().seconds) == (30, 60.0)
    monkeypatch.setenv("ASKDB_RATE_LIMIT", "5/10")
    assert (limiter_from_env().calls, limiter_from_env().seconds) == (5, 10.0)
    monkeypatch.setenv("ASKDB_RATE_LIMIT", "off")
    assert limiter_from_env() is None
    monkeypatch.setenv("ASKDB_RATE_LIMIT", "often")
    with pytest.raises(ValueError, match="ASKDB_RATE_LIMIT"):
        limiter_from_env()


def test_a_question_over_the_limit_is_logged_and_not_answered(full, tmp_path):  # noqa: F811
    log = AuditLog(tmp_path / "audit.jsonl")
    limiter = RateLimiter(1, 60)
    llm = Counting({"semantic": {"metrics": ["order_count"]}})
    maria, ken = POLICY.grant(MARIA, MODEL, full), POLICY.grant(KEN, MODEL, full)

    def question(grant):
        return ask("How many orders?", full.session(), llm, model=MODEL, grant=grant, audit=log, limiter=limiter)

    assert question(maria).answered and llm.calls == 1
    second = question(maria)
    assert not second.answered and second.summary.startswith("Too many questions") and llm.calls == 1  # the model was not asked
    assert question(ken).answered  # another user has a count of their own
    assert [(entry["user"], entry["outcome"]) for entry in log.read(5)] == [(MARIA, "governed"), (MARIA, "limited"), (KEN, "governed")]


def test_mcp_server_limits_requests(monkeypatch):
    import mcp_server

    from askdb.audit import open_audit

    monkeypatch.setenv("ASKDB_USER", MARIA)
    monkeypatch.setattr(mcp_server, "LIMITER", RateLimiter(2, 60))
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM customers")["rows"] == [["329"]]
    assert "- revenue:" in mcp_server.get_catalog()
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM customers") == {"error": mcp_server.TOO_MANY}
    assert mcp_server.get_schema() == mcp_server.TOO_MANY
    assert [entry["outcome"] for entry in open_audit().read(5)] == ["answered", "limited", "limited"]


# --- 10. the app ---------------------------------------------------------------------------------------

def _fresh_app(monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    st.cache_resource.clear()
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)


def test_app_stops_with_a_plain_message_when_the_policy_is_wrong(tmp_path, monkeypatch):
    """A misspelt setting used to end in a stack trace. The app must stop, and say why, without one."""
    policy = yaml.safe_load(DEFAULT_POLICY.read_text())
    policy["roles"]["support_agent"]["deny_colums"] = ["customers.name"]  # the typo
    bad = tmp_path / "access.yml"
    bad.write_text(yaml.safe_dump(policy))
    monkeypatch.setenv("ACCESS_POLICY", str(bad))
    app = _fresh_app(monkeypatch).run()
    assert not app.exception
    assert app.error[0].value == "Ask Your Database is not set up correctly, so it is not answering questions."
    assert "PolicyError" in app.code[0].value and "deny_colums" in app.code[0].value
    assert len(app.chat_input) == 0 and len(app.sidebar.selectbox) == 0  # nothing can be asked


def test_app_applies_an_edited_policy_without_a_restart(tmp_path, monkeypatch):
    """Grants were cached for the life of the process: access taken away stayed in force until a restart."""
    import streamlit as st

    policy = yaml.safe_load(DEFAULT_POLICY.read_text())
    path = tmp_path / "access.yml"
    path.write_text(yaml.safe_dump(policy))
    monkeypatch.setenv("ACCESS_POLICY", str(path))
    app = _fresh_app(monkeypatch).run()
    app.sidebar.selectbox[0].set_value(MARIA).run()
    assert any("IN ('Germany', 'France')" in c.value for c in app.caption)

    policy["users"][MARIA]["attributes"]["countries"] = ["Japan"]
    path.write_text(yaml.safe_dump(policy))
    later = path.stat().st_mtime_ns + 2_000_000_000
    os.utime(path, ns=(later, later))  # make sure the change is visible whatever the clock's resolution
    app.run()
    assert not app.exception
    captions = " ".join(c.value for c in app.caption)
    assert "IN ('Japan')" in captions and "Germany" not in captions
    st.cache_resource.clear()
