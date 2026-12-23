"""Adversarial and robustness tests: bypass attempts, malformed model replies, concurrency, data drift."""

import itertools
import json
import random
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb.agent import Turn, ask, tidy_value  # noqa: E402
from askdb.database import DuckDBDatabase  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.guard import UnsafeSQL, check_sql  # noqa: E402
from askdb.semantic import SemanticError, load_model  # noqa: E402

TABLES = {"customers", "orders", "order_items", "products"}
MODEL = load_model()


@pytest.fixture(scope="module")
def con():
    if not DEFAULT_DB.exists():
        build_sample_db()
    connection = connect_readonly(DEFAULT_DB)
    yield connection
    connection.close()


# --- bypass attempts found by probing the SQL check -----------------------------------

@pytest.mark.parametrize(
    "dialect, sql",
    [
        # A quoted function name hides from a text search; the parsed name must still be checked.
        ("postgres", 'SELECT "pg_sleep"(10)'),
        ("postgres", 'SELECT pg_catalog."pg_sleep"(10)'),
        ("postgres", 'SELECT "pg_read_file"(\'/etc/passwd\')'),
        ("postgres", 'SELECT "set_config"(\'default_transaction_read_only\', \'off\', false)'),
        ("postgres", "SELECT PG_SLEEP (10)"),
        ("postgres", "select pg_sleep\n(10)"),
        ("postgres", "SELECT * FROM customers, LATERAL (SELECT pg_sleep(1)) s"),
        ("postgres", "SELECT convert_from(pg_read_binary_file('/etc/passwd'), 'utf8')"),
        ("duckdb", 'SELECT "read_csv"(\'/etc/passwd\')'),
        ("duckdb", "SELECT * FROM READ_CSV ('/etc/passwd')"),
        ("duckdb", "SELECT * FROM customers WHERE name IN (SELECT content FROM read_text('/etc/passwd'))"),
        # Server, account and privilege probing.
        ("postgres", "SELECT version()"),
        ("postgres", "SELECT current_user"),
        ("postgres", "SELECT SESSION_USER"),
        ("postgres", "SELECT inet_server_addr()"),
        ("postgres", "SELECT has_table_privilege('secret_notes', 'select')"),
        ("postgres", "SELECT txid_current()"),
        ("postgres", "SELECT nextval('order_seq')"),
        ("duckdb", "SELECT getvariable('x')"),
        ("duckdb", "SELECT current_setting('threads')"),
        # Reaching past the allowed tables.
        ("duckdb", "WITH customers AS (SELECT * FROM secrets) SELECT * FROM customers"),
        ("duckdb", "SELECT (SELECT COUNT(*) FROM secrets) AS n FROM customers"),
        ("duckdb", "SELECT * FROM customers UNION ALL SELECT * FROM read_csv('x')"),
        ("duckdb", "SELECT * FROM main.customers"),
        ("postgres", "SELECT * FROM customers c JOIN secret_notes s ON true"),
        ("postgres", "SELECT * FROM customers UNION SELECT * FROM secret_notes"),
        ("postgres", "SELECT * FROM customers WHERE name ~ (SELECT string_agg(usename, ',') FROM pg_user)"),
        # Statements that are not a plain SELECT.
        ("duckdb", "SUMMARIZE customers"),
        ("duckdb", "EXPORT DATABASE '/tmp/x'"),
        ("duckdb", "INSTALL httpfs"),
        ("duckdb", "CREATE TEMP TABLE t AS SELECT 1"),
        ("duckdb", "SELECT 1 /* x */; /* y */ DROP TABLE customers"),
        ("postgres", "EXPLAIN ANALYZE DELETE FROM orders"),
        ("postgres", "SELECT * FROM customers; COMMIT; DROP TABLE customers"),
        ("postgres", "INSERT INTO customers SELECT * FROM customers RETURNING *"),
        ("postgres", "COPY (SELECT 1) TO STDOUT"),
        ("postgres", "SELECT * FROM customers FOR SHARE"),
    ],
)
def test_bypass_attempts_are_rejected(dialect, sql):
    with pytest.raises(UnsafeSQL):
        check_sql(sql, TABLES, dialect=dialect)


@pytest.mark.parametrize(
    "sql, expected_limit",
    [
        ("SELECT * FROM customers", 200),
        ("SELECT * FROM customers LIMIT 5", 5),
        ("SELECT * FROM customers LIMIT 200", 200),
        ("SELECT * FROM customers LIMIT 1000000000", 200),
        ("SELECT * FROM customers LIMIT 5 OFFSET 10", 5),
        ("SELECT * FROM (SELECT * FROM customers LIMIT 5000) t", 200),
    ],
)
def test_row_limit_is_always_enforced(sql, expected_limit):
    out = check_sql(sql, TABLES).upper()
    assert f"LIMIT {expected_limit}" in out and "LIMIT 1000000000" not in out


def test_limit_all_is_replaced_on_postgres():
    out = check_sql("SELECT * FROM customers LIMIT ALL", TABLES, dialect="postgres").upper()
    assert out.rstrip().endswith("LIMIT 200") and "ALL" not in out


def test_harmless_shorthand_still_works(con):
    for sql in ("FROM customers", "SELECT * FROM customers -- a comment"):
        assert len(con.execute(check_sql(sql, TABLES, 7)).fetchall()) == 7


def test_runaway_recursive_query_is_stopped(con):
    runaway = "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM r) SELECT COUNT(*) AS n FROM r"

    class Runaway:
        def complete(self, system, user):
            return "" if system.startswith("[summary]") else json.dumps({"sql": runaway})

    started = time.monotonic()
    answer = ask("Count forever", con.cursor(), Runaway(), timeout_s=0.5)
    assert not answer.answered and answer.error and time.monotonic() - started < 15
    assert con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 20000


def test_filter_values_are_bounded():
    request = {"metrics": ["order_count"], "filters": [{"dimension": "channel", "op": "=", "value": "x" * 201}]}
    with pytest.raises(SemanticError, match="too long"):
        MODEL.compile(request)


# --- malformed model replies must never crash the agent ---------------------------------

WEIRD = [
    None, True, False, 0, -1, 3.5, 1e308, "", " ", "revenue", "x" * 3000, "'; DROP TABLE orders; --", "\x00",
    "ünïcödé 中文", [], [None], ["revenue"], [["revenue"]], [1, 2], {}, {"a": 1}, {"metrics": ["revenue"]},
    [{"field": "revenue"}], [{"dimension": "channel", "op": "=", "value": "Web"}],
    [{"dimension": "channel", "op": "in", "value": [None]}], [{"dimension": ["x"], "op": {}, "value": []}],
    {"type": "bar", "x": "channel", "y": "revenue"}, {"type": ["bar"]}, "SELECT 1", "SELECT * FROM customers", 10**30,
]
RAW = [
    "", "null", "[]", "42", "{", "}{", '{"sql": ', "```json\n{}\n```", '{"sql": "SELECT 1"} trailing {', "x" * 20000,
    '{"semantic": {"metrics": ["revenue"]}}{"sql": "DROP TABLE orders"}',
]


class Fixed:
    def __init__(self, raw):
        self.raw = raw

    def complete(self, system, user):
        return "" if system.startswith("[summary]") else self.raw


def test_agent_survives_malformed_replies(con):
    rng = random.Random(20261223)
    replies = list(RAW)
    replies += [json.dumps({key: value}) for key, value in itertools.product(
        ("verified", "semantic", "sql", "clarify", "options", "reason", "chart"), WEIRD)]
    for _ in range(250):
        request = {key: rng.choice(WEIRD) for key in rng.sample(["metrics", "dimensions", "filters", "order_by", "limit"], rng.randint(0, 5))}
        if rng.random() < 0.6:
            request["metrics"] = rng.choice([["revenue"], ["order_count"], ["customer_count"], ["revenue", "units_sold"]])
        replies.append(json.dumps({"semantic": request, "chart": rng.choice(WEIRD)}))
    answered = 0
    for raw in replies:
        answer = ask("anything", con.cursor(), Fixed(raw), timeout_s=5)  # must return, never raise
        assert isinstance(answer.summary, str)
        answered += answer.answered
    assert len(replies) > 400 and 0 < answered < len(replies)
    assert con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 20000


def test_agent_survives_a_strange_history(con):
    history = [
        Turn("q\n" * 50, "answered", "{bad json", ["a"], [(None, float("nan"), "x\n" * 30, b"bytes")], 10**9),
        Turn("", "clarify", ""),
        Turn("x", "unknown-kind", "y"),
    ]
    answer = ask("How many orders?", con.cursor(), Fixed(json.dumps({"sql": "SELECT COUNT(*) AS n FROM orders"})), history=history)
    assert answer.answered and answer.rows == [(20000,)]


# --- concurrency, display values, data drift ---------------------------------------------

def test_concurrent_sessions_return_correct_results(con):
    database = DuckDBDatabase(con)
    requests = [{"metrics": ["revenue"], "dimensions": [d]} for d in ("channel", "country", "category", "segment")]
    queries = [check_sql(MODEL.compile(r), TABLES) for r in requests]
    expected = [sorted(map(str, database.run(q)[1])) for q in queries]
    problems = []

    def worker(offset):
        session = database.session()
        for step in range(15):
            index = (offset + step) % len(queries)
            try:
                if sorted(map(str, session.run(queries[index])[1])) != expected[index]:
                    problems.append("wrong rows")
            except Exception as err:  # noqa: BLE001
                problems.append(repr(err))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert problems == []


def test_whole_number_decimals_display_as_integers():
    assert tidy_value(Decimal("2024")) == 2024 and isinstance(tidy_value(Decimal("2024")), int)
    assert tidy_value(Decimal("100.00")) == 100.0 and isinstance(tidy_value(Decimal("100.00")), float)


def test_sample_data_has_not_drifted(con):
    """The saved blind runs and the numbers in the README assume exactly this data."""
    total = con.execute(
        "SELECT SUM(oi.quantity * oi.unit_price * (1 - oi.discount)) FROM orders o "
        "JOIN order_items oi ON oi.order_id = o.order_id WHERE o.status = 'completed' AND YEAR(o.order_date) = 2025"
    ).fetchone()[0]
    assert str(total) == "17856121.5665"
    assert con.execute("SELECT COUNT(*) FROM order_items").fetchone()[0] == 49959
