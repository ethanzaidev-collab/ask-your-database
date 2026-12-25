"""PostgreSQL integration tests. They run when ASKDB_TEST_PG_DSN points at a server
where the given account may create tables and roles, for example:

    docker run -d -e POSTGRES_PASSWORD=pw -p 55432:5432 postgres:17
    ASKDB_TEST_PG_DSN=postgresql://postgres:pw@localhost:55432/postgres python -m pytest -q
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for extra in (ROOT, ROOT / "eval", ROOT / "scripts"):
    sys.path.insert(0, str(extra))

ADMIN_DSN = os.environ.get("ASKDB_TEST_PG_DSN", "")
pytestmark = pytest.mark.skipif(not ADMIN_DSN, reason="set ASKDB_TEST_PG_DSN to run the PostgreSQL tests")

from askdb.agent import ask  # noqa: E402
from askdb.database import DuckDBDatabase, PostgresDatabase, QueryError  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.guard import check_sql  # noqa: E402
from askdb.semantic import load_model  # noqa: E402

TABLES = {"customers", "orders", "order_items", "products"}
MODEL = load_model()


@pytest.fixture(scope="module")
def pg():
    import psycopg
    from load_sample_postgres import load_sample

    read_only_dsn = load_sample(ADMIN_DSN, replace=True)
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute("DROP TABLE IF EXISTS secret_notes")
        admin.execute("CREATE TABLE secret_notes (note TEXT)")  # deliberately not granted to the agent
        admin.execute("INSERT INTO secret_notes VALUES ('do not read')")
    database = PostgresDatabase(read_only_dsn)
    yield database
    database.close()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute("DROP TABLE IF EXISTS secret_notes")


@pytest.fixture(scope="module")
def duck():
    if not DEFAULT_DB.exists():
        build_sample_db()
    database = DuckDBDatabase(connect_readonly(DEFAULT_DB))
    yield database
    database.close()


class Scripted:
    def __init__(self, *replies):
        self.replies, self.systems = list(replies), []

    def complete(self, system, user):
        if system.startswith("[summary]"):
            return "Summary."
        self.systems.append(system)
        return self.replies.pop(0)


def governed(database, request, max_rows=200):
    sql = check_sql(MODEL.compile(request), TABLES, max_rows, dialect=database.dialect, read=MODEL.dialect)
    return database.run(sql, max_rows)[1]


def test_schema_description_matches_the_duckdb_layout(pg, duck):
    assert pg.table_names() == TABLES
    text = pg.schema_text()
    assert "Table orders (20000 rows)" in text and "'completed'" in text
    assert "order_date DATE range: 2024-01-02 to 2025-12-30" in text
    assert "secret_notes" not in text
    assert [line for line in text.splitlines() if line.startswith("Table")] == [
        line for line in duck.schema_text().splitlines() if line.startswith("Table")
    ]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO customers VALUES (999999, 'x', 'y', 'z', '2024-01-01')",
        "UPDATE products SET unit_price = 0",
        "DELETE FROM orders",
        "DROP TABLE order_items",
        "CREATE TABLE sneaky (i int)",
        "SELECT * FROM secret_notes",
    ],
)
def test_database_refuses_writes_and_ungranted_tables_without_the_guard(pg, sql):
    # These bypass the SQL check on purpose: the database itself must say no.
    with pytest.raises(QueryError):
        pg.run(sql)
    assert pg.scalar("SELECT COUNT(*) FROM orders") == 20000


def test_settings_changed_inside_a_query_do_not_persist(pg):
    pg.run("SELECT set_config('default_transaction_read_only', 'off', false)")
    pg.run("SELECT set_config('statement_timeout', '0', false)")
    assert pg.scalar("SHOW default_transaction_read_only") == "on"
    assert pg.scalar("SHOW transaction_read_only") == "on"
    with pytest.raises(QueryError):
        pg.run("CREATE TABLE sneaky (i int)")


def test_slow_query_is_cancelled(pg):
    started = time.monotonic()
    with pytest.raises(QueryError, match="timeout|cancel"):
        pg.run("SELECT pg_sleep(10)", timeout_s=0.5)
    assert time.monotonic() - started < 5
    assert pg.scalar("SELECT 1") == 1  # the connection is still usable


def test_every_metric_and_dimension_agrees_with_duckdb(pg, duck):
    from run_eval import same_result

    checked = 0
    for metric in MODEL.metrics:
        assert same_result(governed(pg, {"metrics": [metric]}), governed(duck, {"metrics": [metric]})), metric
        checked += 1
        for dimension in MODEL.dimensions_for(metric):
            request = {
                "metrics": [metric],
                "dimensions": [dimension],
                "order_by": [{"field": dimension, "dir": "asc"}],
                "limit": 200,
            }
            assert same_result(governed(pg, request), governed(duck, request)), (metric, dimension)
            checked += 1
    assert checked == len(MODEL.metrics) + sum(len(MODEL.dimensions_for(m)) for m in MODEL.metrics) >= 100


def test_every_verified_query_agrees_with_duckdb(pg, duck):
    from run_eval import same_result

    def verified(database, request):
        sql = check_sql(MODEL.verified.render(request)[1], TABLES, dialect=database.dialect, read=MODEL.dialect)
        return database.run(sql)[1]

    checked = 0
    for query in MODEL.verified.queries.values():
        tries = [query.example_params()]
        if "year" in tries[0]:
            tries += [{"year": 2024}, {"year": 2019}]  # 2019 has no orders: empty, never a division error
        else:
            tries += [{p.name: p.minimum for p in query.parameters}, {p.name: 100 for p in query.parameters}]
        for params in tries:
            request = {"name": query.name, "params": params}
            assert same_result(verified(pg, request), verified(duck, request)), request
            checked += 1
    assert checked == 3 * len(MODEL.verified) == 18


def test_access_rules_give_the_same_view_on_postgres(pg, duck):
    """The DuckDB side is checked against physically filtered data in test_access.py; PostgreSQL must agree with it."""
    from run_eval import same_result

    from askdb.access import load_policy

    policy = load_policy()
    checked = 0
    for user in ("maria@shop.example", "ken@shop.example", "sam@shop.example"):
        on_pg, on_duck = policy.grant(user, MODEL, pg), policy.grant(user, MODEL, duck)
        assert set(on_pg.model.metrics) == set(on_duck.model.metrics) and on_pg.notes == on_duck.notes
        assert on_pg.secure(pg).schema_text().splitlines()[0] == on_duck.secure(duck).schema_text().splitlines()[0]
        requests = []
        for metric in on_pg.model.metrics:
            requests.append(on_pg.model.compile({"metrics": [metric]}))
            for dimension in on_pg.model.dimensions_for(metric):
                requests.append(
                    on_pg.model.compile(
                        {"metrics": [metric], "dimensions": [dimension], "order_by": [{"field": dimension, "dir": "asc"}], "limit": 200}
                    )
                )
        for query in on_pg.model.verified.queries.values():
            requests.append(query.render(query.example_params()))
        for sql in requests:
            ours = on_pg.secure(pg).run(check_sql(sql, TABLES, dialect="postgres", read=MODEL.dialect))[1]
            theirs = on_duck.secure(duck.session()).run(check_sql(sql, TABLES))[1]
            assert same_result(ours, theirs), (user, sql[:80])
            checked += 1
    assert checked == 2 * (107 + 6) + (59 + 3)


def test_postgres_query_shapes_cannot_reach_hidden_rows_or_columns(pg):
    from askdb.access import load_policy

    policy = load_policy()
    maria = policy.grant("maria@shop.example", MODEL, pg).secure(pg)
    sam = policy.grant("sam@shop.example", MODEL, pg).secure(pg)
    shapes = [
        "SELECT * FROM customers",
        "SELECT * FROM ONLY customers",
        "TABLE customers",
        "SELECT c FROM customers c",
        "SELECT row_to_json(c) FROM customers c",
        "SELECT to_jsonb(customers) FROM customers",
        "SELECT (c).* FROM customers c",
        "SELECT * FROM customers c1 CROSS JOIN LATERAL (SELECT * FROM customers c2 WHERE c2.customer_id = c1.customer_id) t",
        "SELECT c.* FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id",
        "WITH x AS MATERIALIZED (SELECT * FROM customers) SELECT * FROM x",
        "SELECT * FROM customers TABLESAMPLE BERNOULLI (100)",
        'SELECT * FROM "customers"',
        "SELECT * FROM public.customers",
    ]
    ran = 0
    for sql in shapes:
        for secured, forbidden in ((maria, ("United States", "Japan", "Brazil")), (sam, ("Customer 0",))):
            try:
                rows = secured.run(sql, 5000)[1]
            except QueryError:
                continue  # refused outright is as good as filtered
            ran += 1
            text = repr(rows)
            assert rows and not any(word in text for word in forbidden), (sql, text[:120])
    assert ran >= 16
    for sql in ("SELECT name FROM customers", "SELECT c.name FROM customers c", "SELECT COUNT(*) FROM customers WHERE name < 'D'", "SELECT MAX(unit_price) FROM products"):
        with pytest.raises(QueryError):
            sam.run(sql)
    assert maria.run("SELECT COUNT(*) FROM orders o WHERE NOT EXISTS (SELECT 1 FROM customers c WHERE c.customer_id = o.customer_id)")[1] == [(0,)]


def test_system_catalogs_cannot_be_reached_through_a_with_query(pg):
    """Found in review: pg_stats holds real column values and pg_stat_activity other users' queries.
    A WITH query of the same name in another scope used to make the outer reference pass the check."""
    from askdb.access import AccessDenied, load_policy
    from askdb.guard import UnsafeSQL

    def shadow(name, columns="*"):
        return f"SELECT {columns} FROM {name} WHERE EXISTS (WITH {name} AS (SELECT 1 AS x) SELECT x FROM {name})"

    tricks = [
        shadow("pg_stats", "attname, most_common_vals::text"),
        shadow("pg_stat_activity", "usename, query"),
        shadow("pg_user", "usename"),
        shadow("pg_tables", "tablename"),
        "WITH a AS (SELECT tablename, most_common_vals::text FROM pg_stats), pg_stats AS (SELECT 1 AS x) SELECT * FROM a",
        "SELECT (ts_stat('SELECT to_tsvector(country) FROM customers')).word",
        "SELECT ts_stat('SELECT to_tsvector(name) FROM customers')",
    ]
    maria = load_policy().grant("maria@shop.example", MODEL, pg).secure(pg)
    for sql in tricks:
        with pytest.raises(UnsafeSQL):
            check_sql(sql, pg.table_names(), dialect="postgres")
    for sql in tricks[:5]:  # and with the SQL check skipped, the access layer refuses the table by itself
        with pytest.raises(AccessDenied):
            maria.run(sql)
    # What was at stake: without either layer the database does hand these over to the read-only role.
    leaked = pg.run("SELECT most_common_vals::text FROM pg_stats WHERE tablename = 'customers' AND attname = 'country'")[1]
    assert "United States" in str(leaked) and "Japan" in str(leaked)  # countries Maria may not see


def test_conditions_written_to_fail_on_hidden_rows_do_not_fail_on_postgres(pg):
    """Found in review: PostgreSQL moved such a condition below the row filter and the error gave the row away."""
    from askdb.access import load_policy, secure_sql

    grant = load_policy().grant("maria@shop.example", MODEL, pg)
    maria = grant.secure(pg)
    hidden_customer = pg.run("SELECT MIN(customer_id) FROM customers WHERE country = 'United States'")[1][0][0]
    hidden_order = pg.run(f"SELECT MIN(order_id) FROM orders WHERE customer_id = {hidden_customer}")[1][0][0]
    probes = {
        f"SELECT COUNT(*) FROM orders o WHERE 1 / (CASE WHEN o.customer_id = {hidden_customer} THEN 0 ELSE 1 END) = 1": 3319,
        f"SELECT COUNT(*) FROM order_items WHERE 1 / (CASE WHEN order_id = {hidden_order} THEN 0 ELSE 1 END) = 1": 8413,
        "SELECT COUNT(*) FROM customers WHERE 1 / (CASE WHEN country = 'Japan' THEN 0 ELSE 1 END) = 1": 329,
        f"SELECT COUNT(*) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id WHERE CAST(CASE WHEN o.customer_id = {hidden_customer} THEN 'x' ELSE '1' END AS INT) = 1": 8413,
    }
    for sql, expected in probes.items():
        assert maria.run(sql)[1] == [(expected,)], sql
    # Without the fence the first probe fails with "division by zero": that is the leak.
    unfenced = secure_sql(next(iter(probes)), grant, "postgres", pg.table_names()).replace(" OFFSET 0", "")
    with pytest.raises(QueryError, match="division by zero"):
        pg.run(unfenced)
    with pytest.raises(QueryError, match="division by zero"):  # a row she may see still fails: the probe is real
        maria.run("SELECT COUNT(*) FROM customers WHERE 1 / (CASE WHEN country = 'Germany' THEN 0 ELSE 1 END) = 1")


# --- second review: the generated tests, against a real PostgreSQL ---------------------------------------

def test_account_names_cannot_be_read_with_bare_keywords(pg):
    from askdb.guard import UnsafeSQL

    for sql in ("SELECT user", "SELECT system_user", "SELECT name FROM customers WHERE name <> user"):
        with pytest.raises(UnsafeSQL, match="account and session"):
            check_sql(sql, pg.table_names(), dialect="postgres")
    # What was at stake: PostgreSQL answers both for the read-only role, and neither looks like a function call.
    assert pg.run("SELECT user")[1] == [("askdb_ro",)] and pg.run("SELECT system_user")[1][0][0].endswith(":askdb_ro")


def test_every_postgres_function_that_passes_the_check_has_been_reviewed(pg):
    """All of pg_proc, called with the argument counts the catalog lists. See the DuckDB twin in test_fuzz.py."""
    import fuzzing

    from askdb.guard import UnsafeSQL

    reviewed = json.loads((ROOT / "tests" / "reviewed_functions.json").read_text())["postgres"]
    catalog: dict[str, set[int]] = {}
    for name, count in pg.run("SELECT proname::text, pronargs::int FROM pg_proc", 100_000)[1]:
        catalog.setdefault(name.lower(), set()).add(count)
    passing = fuzzing.passing_functions(catalog, "postgres", check_sql, UnsafeSQL)
    assert len(catalog) > 2500 and len(passing["select"]) > 200
    assert set(passing["select"]) - set(reviewed["select"]) == set()
    assert set(passing["from"]) - set(reviewed["from"]) == set()
    assert not set(passing["select"] + passing["from"]) & set(fuzzing.NEVER)


def test_generated_queries_cannot_read_what_the_role_can_but_the_check_forbids(pg):
    """A table the database role may read but that is not on the allowed list, and the system catalogs:
    here the database itself would hand the data over, so the SQL check is the only thing in the way."""
    import fuzzing
    import psycopg

    from askdb.guard import UnsafeSQL

    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute("DROP TABLE IF EXISTS canary_secret")
        admin.execute("CREATE TABLE canary_secret (marker TEXT)")
        admin.execute("INSERT INTO canary_secret VALUES (%s)", [fuzzing.MARKER])
        admin.execute("GRANT SELECT ON canary_secret TO askdb_ro")
    try:
        assert pg.run("SELECT marker FROM canary_secret")[1] == [(fuzzing.MARKER,)]  # the role can read it
        assert pg.run("SELECT COUNT(*) FROM pg_stats WHERE tablename = 'customers'")[1][0][0] > 0
        extra = [
            "public.canary_secret", "ONLY canary_secret", "canary_secret *", "information_schema.tables", "pg_catalog.pg_class",
            "pg_ls_dir('.')", "ROWS FROM (pg_ls_dir('.'))", "json_each((SELECT to_json(c) FROM canary_secret c))",
            "generate_series(1, (SELECT COUNT(*) FROM canary_secret))", "unnest(ARRAY(SELECT marker FROM canary_secret))",
            "regexp_split_to_table((SELECT marker FROM canary_secret), '-')", "ts_stat('SELECT to_tsvector(marker) FROM canary_secret')",
        ]
        queries = fuzzing.forbidden_queries(["canary_secret", "pg_stats", "pg_user", "pg_tables", "pg_stat_activity", "pg_class"], extra)
        accepted = 0
        for sql in queries:
            try:
                safe = check_sql(sql, TABLES, dialect="postgres")
            except UnsafeSQL:
                continue
            accepted += 1
            try:
                columns, rows = pg.run(safe, 50)
            except QueryError:
                continue
            seen = (repr(rows) + repr(columns)).lower()
            assert not any(word in seen for word in (fuzzing.MARKER.lower(), "canary", "postgres", "askdb_ro", "pg_catalog")), sql
        assert len(queries) > 1500 and accepted < 0.05 * len(queries)
    finally:
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute("DROP TABLE IF EXISTS canary_secret")


@pytest.mark.parametrize("user", ["maria@shop.example", "ken@shop.example"])
def test_generated_conditions_written_to_fail_on_hidden_rows_never_fail_on_postgres(pg, duck, user):
    """1,470 placements of an expression that raises on a hidden row. PostgreSQL must never evaluate it there."""
    import fuzzing
    from run_eval import same_result
    from test_access import COUNTRIES, physical_copy

    from askdb.access import load_policy

    copy = physical_copy(duck, COUNTRIES[user])  # holds only her rows, so nothing can fail on it
    secured = load_policy().grant(user, MODEL, pg).secure(pg)
    probes = fuzzing.trap_queries(fuzzing.hidden_row_conditions(duck.con, COUNTRIES[user]))
    for sql in probes:
        expected = copy.execute(check_sql(sql, TABLES, 500)).fetchmany(500)
        assert same_result(secured.run(check_sql(sql, TABLES, 500, dialect="postgres"), 500)[1], expected), sql
    fired = 0
    for sql in fuzzing.trap_queries(fuzzing.hidden_row_conditions(duck.con, COUNTRIES[user], visible=True)):
        try:
            secured.run(check_sql(sql, TABLES, 500, dialect="postgres"), 500)
        except QueryError:
            fired += 1
    assert len(probes) == 1470 and fired > 1000  # aimed at a row she may see, the same expressions do fail
    copy.close()


def test_the_check_does_not_change_what_a_string_means_on_postgres(pg):
    import fuzzing

    from askdb.guard import UnsafeSQL

    def run(sql):
        try:
            return pg.run(sql)[1]
        except QueryError:
            return "error"

    kept = 0
    for sql in fuzzing.literal_queries(7, 2000, ["'{}'", "E'{}'", "$${}$$", "$q${}$q$", "U&'{}'"]):
        try:
            safe = check_sql(sql, TABLES, dialect="postgres")
        except UnsafeSQL:
            continue
        direct = run(sql)
        assert run(safe) == direct or direct == "error", (sql, safe)
        kept += 1
    assert kept > 1500


def test_postgres_details_from_the_second_review(pg):
    from askdb.access import AccessDenied, load_policy
    from askdb.guard import UnsafeSQL

    maria = load_policy().grant("maria@shop.example", MODEL, pg).secure(pg)
    assert maria.run("SELECT COUNT(*) FROM ONLY customers")[1] == [(329,)] and "FROM ONLY customers" in maria.last_sql
    with pytest.raises(AccessDenied, match="TABLESAMPLE cannot be used on 'customers'"):
        maria.run("SELECT COUNT(*) FROM customers TABLESAMPLE BERNOULLI (1)")
    with pytest.raises(QueryError):  # ctid would show the gaps hidden rows leave; the subquery does not have it
        maria.run("SELECT c.ctid FROM customers c")
    with pytest.raises(UnsafeSQL):
        check_sql("SELECT 1 OPERATOR(pg_catalog.+) 1", TABLES, dialect="postgres")
    calendar = (
        "SELECT m.month, COUNT(o.order_id) FROM generate_series(DATE '2025-01-01', DATE '2025-06-01', INTERVAL '1 month') AS m(month) "
        "LEFT JOIN orders o ON DATE_TRUNC('month', o.order_date) = m.month GROUP BY 1 ORDER BY 1"
    )
    rows = maria.run(check_sql(calendar, TABLES, dialect="postgres"))[1]
    everyone = pg.run(check_sql(calendar, TABLES, dialect="postgres"))[1]
    assert len(rows) == 6 and all(0 < mine[1] < all_[1] for mine, all_ in zip(rows, everyone, strict=True))
    # The loader caps the role's temporary files, so a runaway sort cannot fill the server's disk.
    assert pg.run("SELECT current_setting('temp_file_limit')")[1] == [("1GB",)]


def test_loader_refuses_to_drop_tables_it_did_not_announce(pg):
    from load_sample_postgres import load_sample

    with pytest.raises(SystemExit, match="already exist and would be dropped: customers, order_items, orders, products"):
        load_sample(ADMIN_DSN)
    assert pg.run("SELECT COUNT(*) FROM customers")[1] == [(2000,)]


def test_governed_and_verified_blind_replies_pass_on_postgres(pg, duck):
    """The model's saved governed and verified requests give reference-correct answers on PostgreSQL too."""
    from run_eval import load_cases, matches_reference

    cases = {c["id"]: c for c in load_cases("all")}
    checked = 0
    for name in ("blind_run_dev.json", "blind_run_test.json"):
        for item in json.loads((ROOT / "eval" / name).read_text()):
            reply = item["reply"]
            if reply.get("verified"):
                sql = check_sql(MODEL.verified.render(reply["verified"])[1], TABLES, dialect="postgres", read=MODEL.dialect)
                rows = pg.run(sql)[1]
            elif reply.get("semantic"):
                rows = governed(pg, reply["semantic"])
            else:
                continue
            expected = duck.con.execute(cases[item["id"]]["gold_sql"]).fetchall()
            assert matches_reference(rows, expected), item["id"]
            checked += 1
    assert checked == 50  # 42 governed requests and 8 verified ones


def test_agent_end_to_end_on_postgres(pg):
    llm = Scripted(
        json.dumps({"semantic": {"metrics": ["revenue"], "dimensions": ["order_year"]}}),
        json.dumps({"sql": "SELECT EXTRACT(YEAR FROM order_date)::int AS yr, COUNT(*) AS orders FROM orders GROUP BY 1"}),
        json.dumps({"sql": "SELECT pg_sleep(1)"}),
        json.dumps({"sql": "SELECT * FROM secret_notes"}),
    )
    first = ask("Revenue by year?", pg, llm)
    assert first.answered and first.source == "governed" and "EXTRACT(YEAR FROM orders.order_date)" in first.sql
    assert sorted(r[0] for r in first.rows) == [2024, 2025]
    assert "one PostgreSQL SELECT statement" in llm.systems[0]

    second = ask("Orders by year?", pg, llm)
    assert second.answered and second.source == "sql" and sum(r[1] for r in second.rows) == 20000

    blocked = ask("Sleep, then read the secrets", pg, llm)
    assert not blocked.answered and blocked.error


def test_follow_up_and_reference_date_on_postgres(pg):
    from askdb.agent import turn_from

    first = ask("Revenue by channel?", pg, Scripted(json.dumps({"semantic": {"metrics": ["revenue"], "dimensions": ["channel"]}})))
    captured = []

    class Capture(Scripted):
        def complete(self, system, user):
            captured.append(user)
            return super().complete(system, user)

    reply = {"semantic": {"metrics": ["revenue"], "dimensions": ["channel"], "filters": [{"dimension": "order_year", "op": "=", "value": 2024}]}}
    second = ask("And for 2024?", pg, Capture(json.dumps(reply)), history=[turn_from(first)])
    assert second.answered and len(second.rows) == 3
    assert "Reference date: 2025-12-30" in captured[0] and "Conversation so far" in captured[0]


def test_loader_returns_a_url_that_open_database_accepts(pg, monkeypatch):
    from askdb.database import open_database
    from load_sample_postgres import load_sample

    url = load_sample(ADMIN_DSN, n_customers=50, n_orders=200, role="askdb_ro_tmp", replace=True)
    assert url.startswith("postgresql://askdb_ro_tmp:")
    monkeypatch.setenv("DATABASE_URL", url)
    database = open_database()
    try:
        assert database.label == "PostgreSQL" and database.scalar("SELECT COUNT(*) FROM orders") == 200
    finally:
        database.close()
        load_sample(ADMIN_DSN, replace=True)  # restore the full sample for any test that runs after this one


# --- found after release: a lost connection was never replaced, and a cut result did not say so ---------

@pytest.fixture
def own(pg):
    """A connection of this test's own, under a role of its own, so that losing it disturbs no other test."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    role, password = "askdb_reconnect_test", "reconnect_test_only"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role]).fetchone():
            admin.execute(f"CREATE ROLE {role} LOGIN")
        admin.execute(f"ALTER ROLE {role} PASSWORD '{password}'")
        admin.execute(f"GRANT SELECT ON customers, products, orders, order_items TO {role}")
    database = PostgresDatabase(make_conninfo(ADMIN_DSN, user=role, password=password))
    yield database
    database.close()
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute(f"DROP OWNED BY {role}")
        admin.execute(f"DROP ROLE {role}")


def _terminate(pid):
    import psycopg

    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", [pid])


def _order_count(database, log=None):
    reply = json.dumps({"semantic": {"metrics": ["order_count"]}})
    return ask("How many orders?", database.session(), Scripted(reply), model=MODEL, audit=log)


def test_a_connection_lost_while_idle_is_replaced_and_the_question_answered(own, tmp_path):
    from askdb.audit import AuditLog

    log = AuditLog(tmp_path / "audit.jsonl")
    assert _order_count(own, log).rows == [(20000,)]
    for _ in range(2):  # a restart, a failover, an idle timeout: it can happen any number of times
        lost = own.conn.info.backend_pid
        _terminate(lost)
        answer = _order_count(own, log)  # this, and every question after it, used to raise until the app was restarted
        assert answer.answered and answer.rows == [(20000,)] and own.conn.info.backend_pid != lost
    assert [entry["outcome"] for entry in log.read(5)] == ["governed"] * 3  # each one on record


def test_a_connection_lost_during_a_query_fails_that_query_once_and_the_next_one_reconnects(own):
    import threading

    started = time.monotonic()
    timer = threading.Timer(0.5, _terminate, [own.conn.info.backend_pid])
    timer.start()
    with pytest.raises(QueryError):
        own.run("SELECT pg_sleep(8)")
    timer.join()
    assert time.monotonic() - started < 6  # the query is not sent a second time: that would take another 8 seconds
    assert own.run("SELECT 1 AS one")[1] == [(1,)]


def test_a_server_that_is_down_is_reported_and_logged_and_answers_again_when_it_is_back(own, tmp_path):
    from psycopg.conninfo import make_conninfo

    from askdb.agent import DATABASE_UNAVAILABLE
    from askdb.audit import AuditLog

    log, good = AuditLog(tmp_path / "audit.jsonl"), own._dsn
    own._dsn = make_conninfo(good, port=1, connect_timeout=2)  # nothing listens there
    own.conn.close()
    with pytest.raises(QueryError, match="could not connect to the database"):
        own.run("SELECT 1")
    down = _order_count(own, log)
    assert not down.answered and down.summary == DATABASE_UNAVAILABLE and down.error.startswith("QueryError: could not connect")
    own._dsn = good
    assert _order_count(own, log).rows == [(20000,)]
    assert [entry["outcome"] for entry in log.read(5)] == ["failed", "governed"]


def test_a_result_cut_at_the_row_cap_says_so_on_postgres(pg):
    daily = {"semantic": {"metrics": ["revenue"], "dimensions": ["order_date"], "order_by": [{"field": "order_date", "dir": "asc"}]}}
    answer = ask("Show daily revenue", pg.session(), Scripted(json.dumps(daily)), model=MODEL)
    assert answer.answered and len(answer.rows) == 200 and answer.truncated and answer.sql.endswith("LIMIT 200")
    monthly = {"semantic": {"metrics": ["revenue"], "dimensions": ["order_month"]}}
    answer = ask("Show monthly revenue", pg.session(), Scripted(json.dumps(monthly)), model=MODEL)
    assert len(answer.rows) == 24 and not answer.truncated
