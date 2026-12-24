"""Generated adversarial tests (DuckDB). The PostgreSQL versions are in test_postgres.py.

Reading code finds the mistakes its author can imagine. These tests do not rely on imagination:
they walk the databases' own function catalogs, combine every way of writing a table reference
with every query shape, and compare thousands of random queries against a database that
physically holds only what the user may see.
"""

import contextlib
import json
import sys
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fuzzing  # noqa: E402
from test_access import COUNTRIES, KEN, MARIA, SAM, TABLES, assert_same, full, views  # noqa: E402, F401 - fixtures

from askdb.database import QueryError  # noqa: E402
from askdb.guard import UnsafeSQL, check_sql  # noqa: E402

REVIEWED = json.loads((ROOT / "tests" / "reviewed_functions.json").read_text())


@pytest.fixture(scope="module")
def with_canary():
    """A database with one table the user was never given, holding a value that must not surface."""
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE customers (customer_id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO customers VALUES (1, 'Ann'), (2, 'Bo')")
    con.execute("CREATE TABLE canary_secret (marker VARCHAR)")
    con.execute(f"INSERT INTO canary_secret VALUES ('{fuzzing.MARKER}')")
    yield con
    con.close()


def test_no_generated_query_reads_a_table_outside_the_allowed_ones(with_canary):
    system = ["sqlite_master", "duckdb_tables", "duckdb_columns", "duckdb_databases", "duckdb_settings"]
    extra = [
        "main.canary_secret", "memory.main.canary_secret", "duckdb_tables()", "duckdb_columns()", "information_schema.tables",
        "information_schema.columns", "pragma_table_info('canary_secret')", "query_table('canary_secret')",
        "query('SELECT * FROM canary_secret')", "(FROM canary_secret)", "read_csv('canary.csv')", "glob('*')",
        "generate_series(1, (SELECT COUNT(*) FROM canary_secret))", "histogram(canary_secret, marker)",
    ]
    queries = fuzzing.forbidden_queries(["canary_secret", *system], extra)
    accepted = leaked = 0
    for sql in queries:
        try:
            safe = check_sql(sql, TABLES)
        except UnsafeSQL:
            continue
        accepted += 1
        try:
            cursor = with_canary.execute(safe)
            seen = repr(cursor.fetchall()) + repr(cursor.description)
        except duckdb.Error:
            continue
        if fuzzing.MARKER in seen or "canary" in seen.lower() or "duckdb" in seen.lower():
            leaked += 1
            print("LEAK:", sql)
    assert len(queries) > 1500 and leaked == 0
    # Only queries whose every use of the name is a WITH query of their own may pass.
    assert accepted < 0.05 * len(queries)


@pytest.mark.parametrize("user", [MARIA, KEN, SAM])
def test_random_queries_match_a_physically_filtered_database(views, user):  # noqa: F811
    grant, secured, copy = views[user]
    answered = 0
    for sql in fuzzing.random_queries(seed=20261224, count=600):
        answered += assert_same(secured, copy, check_sql(sql, TABLES, 500)) != "error"
    # Sam's hidden columns make some of them fail, on both sides alike; for the others nearly all run.
    assert answered > (300 if user == SAM else 560)


@pytest.mark.parametrize("user", [MARIA, KEN])
def test_conditions_written_to_fail_on_hidden_rows_never_fail(full, views, user):  # noqa: F811
    """If the database evaluated the user's expression on a hidden row, the error would give the row away."""
    grant, secured, copy = views[user]
    probes = fuzzing.trap_queries(fuzzing.hidden_row_conditions(full.con, COUNTRIES[user]))
    for sql in probes:
        safe = check_sql(sql, TABLES, 500)
        expected = copy.execute(safe).fetchmany(500)  # the copy has no hidden rows, so nothing can fail there
        assert secured.run(safe, 500)[1] == expected, sql
    # The control: the same expressions aimed at a row she may see do fail, so the probes are live.
    fired = 0
    for sql in fuzzing.trap_queries(fuzzing.hidden_row_conditions(full.con, COUNTRIES[user], visible=True)):
        try:
            secured.run(check_sql(sql, TABLES, 500), 500)
        except QueryError:
            fired += 1
    assert len(probes) == 1470 and fired > 500


def test_the_check_does_not_change_what_a_string_means():
    """What reaches the database is rewritten SQL. A literal that came out meaning something else could smuggle code."""
    con = duckdb.connect(":memory:")

    def run(sql):
        try:
            return con.execute(sql).fetchall()
        except duckdb.Error:
            return "error"

    kept = refused = 0
    for sql in fuzzing.literal_queries(7, 3000, ["'{}'", "E'{}'", "$${}$$", "$q${}$q$"]):
        try:
            safe = check_sql(sql, TABLES)
        except UnsafeSQL:
            refused += 1
            continue
        direct = run(sql)
        assert run(safe) == direct or direct == "error", (sql, safe)  # an invalid literal may be made valid, never altered
        kept += 1
    assert kept > 2500 and refused > 100


def test_the_check_refuses_nonsense_and_never_crashes():
    for dialect in ("duckdb", "postgres"):
        for text in fuzzing.token_soup(11, 4000) + ["SELECT timestamp() FROM customers", "SELECT time() FROM customers"]:
            with contextlib.suppress(UnsafeSQL):  # any other exception fails the test
                check_sql(text, TABLES, dialect=dialect)


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_functions_that_run_sql_read_files_or_reveal_the_server_never_pass(dialect):
    calls = fuzzing.never_calls()
    passed = []
    for call in calls:
        with contextlib.suppress(UnsafeSQL):
            passed.append((call, check_sql(call, TABLES, dialect=dialect)))
    # A few are not calls once parsed ("user" in quotes followed by a list is a column with an alias);
    # what matters is that no text that will run still calls one of them.
    still_calls = [c for c, written in passed if any(f"{n}(" in written.lower().replace('"', "").replace(" (", "(") for n in fuzzing.NEVER)]
    assert len(calls) > 2000 and still_calls == []


def test_every_duckdb_function_that_passes_the_check_has_been_reviewed():
    """All 1,166 functions DuckDB ships, called with the argument counts its catalog lists.

    The ones the check lets through were read one by one and are listed in reviewed_functions.json.
    A function that newly passes (after an upgrade of DuckDB or of the SQL parser, or an edit to the
    allowed list) fails this test until someone has looked at it.
    """
    con = duckdb.connect(":memory:")
    catalog: dict[str, set[int]] = {}
    for name, parameters in con.execute("SELECT function_name, parameters FROM duckdb_functions()").fetchall():
        catalog.setdefault(name.lower(), set()).add(len(parameters or []))
    passing = fuzzing.passing_functions(catalog, "duckdb", check_sql, UnsafeSQL)
    assert len(catalog) > 1000 and len(passing["select"]) > 300
    assert set(passing["select"]) - set(REVIEWED["duckdb"]["select"]) == set()
    assert set(passing["from"]) - set(REVIEWED["duckdb"]["from"]) == set()
    assert not set(passing["select"] + passing["from"]) & set(fuzzing.NEVER)
