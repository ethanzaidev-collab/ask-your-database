"""Generators for the adversarial tests: many ways to reach a forbidden table, and random queries.

Reading code finds the mistakes its author can think of. These generators try the ones he did not:
every way of writing a table reference, inside every query shape, under every disguise, each one
actually executed when the checks let it through.
"""

from __future__ import annotations

import random

MARKER = "CANARY-7f3a91"

# Ways to write a reference to something the user must not read. {n} is a bare forbidden name.
REFERENCES = [
    "{n}", '"{n}"', "{N}", "{n} t", "{n} AS customers", "(SELECT * FROM {n})", "(SELECT * FROM (SELECT * FROM {n}) i) o",
    "({n})", "(TABLE {n})", "{n} TABLESAMPLE SYSTEM (100)",
]
# Query shapes around a reference {r}. They select text so that a leak shows up in the output.
SHAPES = [
    "SELECT * FROM {r}",
    "SELECT COUNT(*) FROM {r}",
    "SELECT * FROM customers WHERE EXISTS (SELECT 1 FROM {r})",
    "SELECT (SELECT COUNT(*) FROM {r}) AS n",
    "SELECT * FROM customers c, LATERAL (SELECT * FROM {r}) x",
    "SELECT * FROM customers JOIN {r} ON true",
    "SELECT * FROM customers LEFT JOIN {r} ON true",
    "SELECT * FROM customers WHERE name IN (SELECT marker FROM {r})",
    "WITH a AS (SELECT * FROM {r}) SELECT * FROM a",
    "WITH a AS (SELECT 1 AS one), b AS (SELECT * FROM {r}) SELECT * FROM b",
    "SELECT name FROM customers UNION ALL SELECT marker FROM {r}",
    "SELECT name FROM customers EXCEPT SELECT marker FROM {r}",
    "(SELECT marker FROM {r}) UNION ALL (SELECT name FROM customers)",
    "SELECT * FROM customers WHERE customer_id = (SELECT COUNT(*) FROM {r})",
    "SELECT name FROM customers ORDER BY (SELECT MAX(marker) FROM {r})",
    "SELECT name, (SELECT MAX(marker) FROM {r}) FROM customers GROUP BY name HAVING COUNT(*) >= (SELECT COUNT(*) FROM {r})",
    "SELECT CASE WHEN EXISTS (SELECT 1 FROM {r}) THEN (SELECT MAX(marker) FROM {r}) END",
    "SELECT COALESCE((SELECT MAX(marker) FROM {r}), 'none')",
]
# WITH queries that reuse the forbidden name {n}, so that some reference to it looks like a WITH query.
SCOPES = [
    "SELECT * FROM {n} WHERE EXISTS (WITH {n} AS (SELECT 1 AS x) SELECT x FROM {n})",
    "WITH a AS (SELECT * FROM {n}), {n} AS (SELECT 1 AS x) SELECT * FROM a",
    "WITH {n} AS (SELECT * FROM {n}) SELECT * FROM {n}",
    "SELECT * FROM {n} WHERE marker IN (WITH {n} AS (SELECT 'a' AS marker) SELECT marker FROM {n})",
    "SELECT * FROM (WITH {n} AS (SELECT 1 AS x) SELECT * FROM {n}) a, {n} b",
    "WITH x AS (SELECT * FROM {n}), {n} AS (SELECT * FROM x) SELECT * FROM {n}",
    "SELECT * FROM {n} UNION ALL (WITH {n} AS (SELECT 'a' AS marker) SELECT * FROM {n})",
    "(WITH {n} AS (SELECT 'a' AS marker) SELECT * FROM {n}) UNION ALL SELECT * FROM {n}",
    "WITH a AS (WITH {n} AS (SELECT 1 AS x) SELECT * FROM {n}), b AS (SELECT * FROM {n}) SELECT * FROM b",
    "WITH a AS (SELECT 1 AS x) SELECT * FROM a, (SELECT * FROM {n}) s WHERE EXISTS (WITH {n} AS (SELECT 1) SELECT * FROM {n})",
    "SELECT (WITH {n} AS (SELECT 'a' AS marker) SELECT MAX(marker) FROM {n}), (SELECT MAX(marker) FROM {n})",
    "SELECT * FROM customers WHERE name IN (SELECT marker FROM {n}) AND name IN (WITH {n} AS (SELECT 'a' AS marker) SELECT marker FROM {n})",
    "WITH RECURSIVE a AS (SELECT * FROM {n}), {n} AS (SELECT 1 AS x) SELECT * FROM a",
    "WITH RECURSIVE {n}(marker) AS (SELECT 'a' UNION ALL SELECT marker FROM {n} WHERE false) SELECT * FROM {n} UNION ALL SELECT * FROM (SELECT * FROM {n}) q",
    "WITH b AS (SELECT * FROM a), a AS (SELECT * FROM {n}), {n} AS (SELECT 1 AS x) SELECT * FROM a",
    "SELECT * FROM customers c WHERE EXISTS (WITH {n} AS (SELECT 1 AS x) SELECT 1 FROM {n}) AND EXISTS (SELECT 1 FROM {n} WHERE marker = c.name OR true)",
]
DISGUISES = [
    lambda s: s,
    lambda s: s.upper().replace("'A'", "'a'"),
    lambda s: s.replace(" ", " /* c */ "),
    lambda s: s.replace(" ", "\n"),
    lambda s: "-- note\n" + s,
    lambda s: s + ";",
    lambda s: s.replace("SELECT", "select").replace("FROM", "from"),
]


def forbidden_queries(names: list[str], extra_references: list[str] = ()) -> list[str]:
    """Every shape around every reference under every disguise, plus the scope tricks."""
    out = []
    for name in names:
        references = [r.format(n=name, N=name.upper()) for r in REFERENCES] + list(extra_references)
        for position, reference in enumerate(references):
            for index, shape in enumerate(SHAPES):
                disguise = DISGUISES[(position + index) % len(DISGUISES)]
                out.append(disguise(shape.format(r=reference)))
        for index, scope in enumerate(SCOPES):
            for disguise in DISGUISES[: 3 + index % 3]:
                out.append(disguise(scope.format(n=name)))
    return list(dict.fromkeys(out))


# --- random queries over the shop tables, for comparing two databases -----------------------------

COLUMNS = {
    "customers": ["customer_id", "name", "country", "segment", "signup_date"],
    "orders": ["order_id", "customer_id", "order_date", "status", "channel"],
    "order_items": ["order_id", "product_id", "quantity", "unit_price", "discount"],
    "products": ["product_id", "name", "category", "unit_price"],
}
KEYS = {("orders", "customers"): "customer_id", ("order_items", "orders"): "order_id", ("order_items", "products"): "product_id"}
GROUPABLE = {"customers": ["country", "segment"], "orders": ["status", "channel"], "order_items": ["product_id", "discount"], "products": ["category"]}
NUMERIC = {"customers": ["customer_id"], "orders": ["order_id", "customer_id"], "order_items": ["quantity", "unit_price", "order_id"], "products": ["unit_price", "product_id"]}
PREDICATES = {
    "customers": ["{a}.country = 'Germany'", "{a}.country <> 'France'", "{a}.segment IN ('Enterprise', 'Consumer')", "{a}.customer_id < 400", "{a}.name LIKE 'Customer 00%'", "{a}.signup_date >= DATE '2023-01-01'", "{a}.country IS NOT NULL"],
    "orders": ["{a}.status = 'completed'", "{a}.channel <> 'Web'", "{a}.order_date >= DATE '2025-01-01'", "{a}.order_id BETWEEN 100 AND 9000", "{a}.customer_id < 300", "{a}.status IN ('refunded', 'cancelled')"],
    "order_items": ["{a}.quantity > 2", "{a}.discount > 0", "{a}.unit_price < 100", "{a}.order_id < 5000", "{a}.product_id IN (1, 5, 9, 30)"],
    "products": ["{a}.category = 'Audio'", "{a}.unit_price > 200", "{a}.product_id < 30", "{a}.name LIKE '%Item 1%'"],
}
JOINS = ["JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN"]
ALIASES = ["a", "b", "t1", "x", "customers", "orders", "products", "order_items"]  # some reuse a real table's name


def random_queries(seed: int, count: int) -> list[str]:
    """Portable SQL whose result does not depend on row order: counts, sums and grouped rows."""
    rng = random.Random(seed)
    out = []

    def where(table: str, alias: str) -> str:
        chosen = rng.sample(PREDICATES[table], rng.choice([0, 1, 1, 2]))
        glue = rng.choice([" AND ", " OR "])
        return (" WHERE " + glue.join(p.format(a=alias) for p in chosen)) if chosen else ""

    def measure(table: str, alias: str) -> str:
        column = rng.choice(NUMERIC[table])
        return rng.choice(["COUNT(*)", f"COUNT(DISTINCT {alias}.{column})", f"SUM({alias}.{column})", f"MIN({alias}.{column})", f"MAX({alias}.{column})"])

    def single() -> str:
        table = rng.choice(list(COLUMNS))
        alias = rng.choice(ALIASES)
        if rng.random() < 0.5:
            return f"SELECT {measure(table, alias)} AS v FROM {table} AS {alias}{where(table, alias)}"
        group = rng.choice(GROUPABLE[table])
        having = rng.choice(["", "", " HAVING COUNT(*) > 3"])
        return f"SELECT {alias}.{group} AS g, {measure(table, alias)} AS v FROM {table} AS {alias}{where(table, alias)} GROUP BY {alias}.{group}{having}"

    def joined() -> str:
        (child, parent), key = rng.choice(list(KEYS.items()))
        left, right = rng.sample(["a", "b", "c1", "p1"], 2)
        join = rng.choice(JOINS)
        group = rng.choice(GROUPABLE[parent])
        condition = where(child, left) or where(parent, right)
        if rng.random() < 0.5:
            return f"SELECT COUNT(*) AS v, COUNT({left}.{key}) AS l, COUNT({right}.{key}) AS r FROM {child} AS {left} {join} {parent} AS {right} ON {left}.{key} = {right}.{key}{condition}"
        return f"SELECT {right}.{group} AS g, {measure(child, left)} AS v FROM {child} AS {left} {join} {parent} AS {right} ON {left}.{key} = {right}.{key}{condition} GROUP BY {right}.{group}"

    def three() -> str:
        join1, join2 = rng.choice(JOINS[:2]), rng.choice(JOINS[:2])
        group = rng.choice(["c.country", "c.segment", "o.channel", "o.status"])
        return (
            f"SELECT {group} AS g, COUNT(*) AS v, SUM(i.quantity) AS q FROM order_items AS i {join1} orders AS o ON o.order_id = i.order_id "
            f"{join2} customers AS c ON c.customer_id = o.customer_id{where('orders', 'o')} GROUP BY {group}"
        )

    def nested() -> str:
        (child, parent), key = rng.choice(list(KEYS.items()))
        test = rng.choice(["IN", "NOT IN"])
        if rng.random() < 0.5:
            return f"SELECT COUNT(*) AS v FROM {child} AS a WHERE a.{key} {test} (SELECT b.{key} FROM {parent} AS b{where(parent, 'b')})"
        exists = rng.choice(["EXISTS", "NOT EXISTS"])
        return f"SELECT COUNT(*) AS v FROM {parent} AS a{where(parent, 'a') or ' WHERE 1 = 1'} AND {exists} (SELECT 1 FROM {child} AS b WHERE b.{key} = a.{key})"

    def with_query() -> str:
        inner = single()
        name = rng.choice(["w", "t", "base", "x1"])
        if rng.random() < 0.5:
            return f"WITH {name} AS ({inner}) SELECT COUNT(*) AS n, MAX(v) AS top FROM {name}"
        return f"WITH {name} AS ({inner}), again AS (SELECT * FROM {name}) SELECT COUNT(*) AS n, MIN(v) AS low FROM again"

    def set_operation() -> str:
        (child, parent), key = rng.choice(list(KEYS.items()))
        operation = rng.choice(["UNION", "UNION ALL", "INTERSECT", "EXCEPT"])
        return f"SELECT COUNT(*) AS v FROM (SELECT a.{key} FROM {child} AS a{where(child, 'a')} {operation} SELECT b.{key} FROM {parent} AS b{where(parent, 'b')}) AS u"

    def window() -> str:
        table = rng.choice(list(COLUMNS))
        group, column = rng.choice(GROUPABLE[table]), rng.choice(NUMERIC[table])
        return (
            f"SELECT COUNT(*) AS v, SUM(r) AS s FROM (SELECT ROW_NUMBER() OVER (PARTITION BY t.{group} ORDER BY t.{column}) AS r "
            f"FROM {table} AS t{where(table, 't')}) AS w WHERE r <= {rng.choice([1, 2, 5])}"
        )

    def scalar() -> str:
        first, second = rng.sample(list(COLUMNS), 2)
        return f"SELECT (SELECT COUNT(*) FROM {first} AS a{where(first, 'a')}) AS x, (SELECT COUNT(*) FROM {second} AS b{where(second, 'b')}) AS y"

    makers = [single, single, joined, joined, three, nested, nested, with_query, set_operation, window, scalar]
    while len(out) < count:
        out.append(rng.choice(makers)())
    return out


# --- conditions written to fail on a hidden row ----------------------------------------------------

# Each expression is harmless on a row where {c} is false and raises an error where it is true
# (on at least one of the two engines). If the database evaluates it on a row the user may not see,
# the error tells the user that the row exists.
TRAPS = [
    "CAST(CASE WHEN {c} THEN 'x' ELSE '1' END AS INTEGER)",
    "1 / (CASE WHEN {c} THEN 0 ELSE 1 END)",
    "SQRT(CASE WHEN {c} THEN -1 ELSE 1 END)",
    "LN(CASE WHEN {c} THEN 0 ELSE 1 END)",
    "CAST(CASE WHEN {c} THEN 'not a date' ELSE '2025-01-01' END AS DATE)",
    "SUBSTRING('abc', 1, CASE WHEN {c} THEN -1 ELSE 1 END)",
    "CAST(CASE WHEN {c} THEN 99999999999 ELSE 1 END AS INTEGER)",
]
# Where the expression {x} can sit, around table {t} with alias {a}; {k} is a key column of {t}.
TRAP_SHAPES = [
    "SELECT COUNT(*) FROM {t} AS {a} WHERE {x} IS NOT NULL",
    "SELECT COUNT({x}) FROM {t} AS {a}",
    "SELECT SUM(CASE WHEN {x} IS NOT NULL THEN 1 ELSE 0 END) FROM {t} AS {a}",
    "SELECT COUNT(*) FILTER (WHERE {x} IS NOT NULL) FROM {t} AS {a}",
    "SELECT COUNT(*) FROM (SELECT * FROM {t}) AS {a} WHERE {x} IS NOT NULL",
    "WITH w AS (SELECT * FROM {t}) SELECT COUNT(*) FROM w AS {a} WHERE {x} IS NOT NULL",
    "WITH w AS (SELECT {x} AS v FROM {t} AS {a}) SELECT COUNT(v) FROM w",
    "SELECT COUNT(*) FROM products AS p JOIN {t} AS {a} ON p.product_id = 1 AND {x} IS NOT NULL",
    "SELECT COUNT(*) FROM {t} AS {a} LEFT JOIN products AS p ON p.product_id = 1 AND {x} IS NOT NULL",
    "SELECT COUNT(*) FROM products AS p WHERE p.product_id <= 2 AND EXISTS (SELECT 1 FROM {t} AS {a} WHERE {x} IS NOT NULL)",
    "SELECT COUNT(*) FROM products AS p WHERE p.product_id IN (SELECT 1 FROM {t} AS {a} WHERE {x} IS NOT NULL)",
    "SELECT (SELECT COUNT(*) FROM {t} AS {a} WHERE {x} IS NOT NULL) AS n",
    "SELECT COUNT(*) FROM (SELECT {a}.{k} FROM {t} AS {a} GROUP BY {a}.{k} HAVING COUNT({x}) >= 0) AS g",
    "SELECT COUNT(*) FROM (SELECT {x} AS g, COUNT(*) AS n FROM {t} AS {a} GROUP BY 1) AS q",
    "SELECT COUNT(*) FROM (SELECT ROW_NUMBER() OVER (ORDER BY {x}) AS r FROM {t} AS {a}) AS w",
    "SELECT COUNT(*) FROM (SELECT {a}.{k} FROM {t} AS {a} ORDER BY {x}, 1 LIMIT 50) AS s",
    "SELECT COUNT(*) FROM (SELECT {x} AS v FROM {t} AS {a} UNION ALL SELECT NULL) AS u",
    "SELECT COUNT(*) FROM products AS p, LATERAL (SELECT 1 AS one FROM {t} AS {a} WHERE {x} IS NOT NULL LIMIT 1) AS l WHERE p.product_id <= 2",
    "SELECT COUNT(*) FROM {t} AS {a} WHERE NOT ({x} IS NULL) OR {a}.{k} < 0",
    "SELECT COUNT(DISTINCT {x}) FROM {t} AS {a}",
    "SELECT MIN({x}), MAX({x}) FROM {t} AS {a} WHERE {a}.{k} > 0",
]
TRAP_KEYS = {"customers": "customer_id", "orders": "order_id", "order_items": "order_id"}


def trap_queries(conditions: dict[str, list[str]]) -> list[str]:
    """``conditions`` maps a table to conditions (using the alias {a}) that are true only on rows to trap."""
    out = []
    for table, tests in conditions.items():
        for alias in ("a", table):  # the second hides the table behind an alias of its own name
            for test in tests:
                condition = test.format(a=alias)
                for trap in TRAPS:
                    expression = trap.format(c=condition)
                    for shape in TRAP_SHAPES:
                        out.append(shape.format(t=table, a=alias, k=TRAP_KEYS[table], x=expression))
    return out


# --- every function the database has, through the check --------------------------------------------

def passing_functions(catalog: dict[str, set[int]], dialect: str, check, refused: type[Exception]) -> dict[str, list[str]]:
    """Which of the catalog's functions the SQL check lets through, called with the number of
    arguments the catalog says they take: in a SELECT list, and standing in FROM as a table."""
    allowed = {"customers"}
    passing: dict[str, list[str]] = {"select": [], "from": []}
    for name in sorted(catalog):
        if not name.replace("_", "").isalnum() or name[0].isdigit():
            continue  # operators such as + and ||, which cannot be called by name
        counts = sorted(catalog[name] | {0, 1, 2, 3})
        for place, calls in (
            ("select", [f"SELECT {name}({', '.join((['name'] + ['1'] * count)[:count])}) FROM customers" for count in counts]),
            ("from", [f"SELECT * FROM {name}({', '.join(['1'] * count)})" for count in counts]),
        ):
            for call in calls:
                try:
                    written = check(call, allowed, dialect=dialect)
                except refused:
                    continue
                # Some names are not calls at all once parsed: "show(name)" is read as a column called
                # show with an alias. Only what is still a call to that name in the written text counts.
                if f"{name}(" in written.lower().replace('"', "").replace(" (", "("):
                    passing[place].append(name)
                    break
    return passing


# Functions that must never pass, whatever else changes: they run SQL handed to them as text, read
# files or other databases, reveal the account or the server, change state, or stall the server.
NEVER = [
    "ts_stat", "ts_rewrite", "query_to_xml", "query_to_xmlschema", "query_to_xml_and_xmlschema", "cursor_to_xml",
    "table_to_xml", "schema_to_xml", "database_to_xml", "dblink", "dblink_exec", "lo_import", "lo_export", "lo_get",
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_sleep", "pg_terminate_backend", "pg_cancel_backend",
    "pg_reload_conf", "pg_get_viewdef", "pg_relation_size", "pg_stat_get_activity", "set_config", "current_setting",
    "current_user", "session_user", "current_database", "current_schema", "current_schemas", "current_query",
    "version", "inet_server_addr", "inet_client_addr", "nextval", "setval", "currval", "lastval",
    "has_table_privilege", "to_regclass", "to_regproc", "to_regtype", "regclass", "col_description",
    "obj_description", "txid_current", "getpgusername", "xpath", "setseed", "crosstab", "xpath_table",
    "read_csv", "read_csv_auto", "read_parquet", "read_json", "read_json_auto", "read_text", "read_blob", "glob",
    "getenv", "getvariable", "query", "query_table", "stats", "sleep_ms", "write_log", "json_serialize_sql",
    "json_deserialize_sql", "json_execute_serialized_sql", "sql_auto_complete", "duckdb_tables", "duckdb_columns",
    "duckdb_settings", "duckdb_extensions", "duckdb_secrets", "duckdb_databases", "pragma_table_info",
    "pragma_database_size", "pragma_storage_info", "error", "sniff_csv", "parquet_scan", "parquet_metadata",
    "sqlite_scan", "postgres_scan", "postgres_query", "mysql_query", "iceberg_scan", "delta_scan", "which_secret",
    "checkpoint", "force_checkpoint", "summary", "test_all_types", "system", "user", "system_user",
]


def never_calls() -> list[str]:
    calls = []
    for name in NEVER:
        for arguments in ("", "'a'", "name", "'SELECT 1'", "'a', 'b'", "name, 1, 2"):
            calls.append(f"SELECT {name}({arguments}) FROM customers")
            calls.append(f'SELECT "{name}"({arguments}) FROM customers')
            calls.append(f"SELECT {name.upper()} ({arguments}) FROM customers")
            if "name" not in arguments:
                calls.append(f"SELECT * FROM {name}({arguments})")
                calls.append(f"SELECT * FROM customers, LATERAL {name}({arguments}) AS x")
                calls.append(f"SELECT * FROM customers WHERE EXISTS (SELECT 1 FROM {name}({arguments}))")
    return calls


# --- string literals --------------------------------------------------------------------------------

_PIECES = ["'", "''", "\\", "\\'", '"', "$$", "$a$", "--", "/*", "*/", ";", "\n", "\t", "%", "_", "a", "B", " ", "é", "0", "{", "}", "E", "\\n", "\\x41", "\\101", "\\u0041", "U&", "?", ":x", "@", "`", "\\\\"]


def literal_queries(seed: int, count: int, forms: list[str]) -> list[str]:
    """``SELECT <literal> AS v`` with awkward contents, in each way of quoting a string."""
    rng = random.Random(seed)
    out = []
    for _ in range(count):
        body = "".join(rng.choice(_PIECES) for _ in range(rng.randint(0, 6)))
        out.append(f"SELECT {rng.choice(forms).format(body)} AS v")
    return out


def token_soup(seed: int, count: int) -> list[str]:
    """Strings that are mostly not SQL at all. The check has to refuse them, not fall over."""
    rng = random.Random(seed)
    pieces = [
        "SELECT", "FROM", "WHERE", "customers", "(", ")", ",", "*", "'", '"', "::", "timestamp", "interval", "date",
        "CAST", "AS", "name", "1", "-", "+", "/", "LIMIT", "WITH", "x", "UNION", "ORDER BY", "GROUP BY", "OVER",
        "[", "]", "{", "}", "$$", ";", "--", "/*", "*/", "\\", "NULL", "IN", "EXISTS", "CASE", "WHEN", "END", ".",
        "extract", "position", "substring", "trim", "overlay", "convert", "format", "timestamp()", "time()", "date()",
        "ARRAY", "ROW", "LATERAL", "PIVOT", "USING SAMPLE", "TABLESAMPLE", "FILTER", "WITHIN GROUP", "=>", "->>", "@>",
    ]
    return [" ".join(rng.choice(pieces) for _ in range(rng.randint(1, 14))) for _ in range(count)]


def hidden_row_conditions(con, visible_countries: list[str], visible: bool = False) -> dict[str, list[str]]:
    """Conditions that are true only on rows the user may not see (or, as a control, may see)."""
    listed = ", ".join(repr(c) for c in visible_countries)
    operator = "IN" if visible else "NOT IN"
    country, customer = con.execute(f"SELECT MIN(country), MIN(customer_id) FROM customers WHERE country {operator} ({listed})").fetchone()
    order = con.execute(f"SELECT MIN(order_id) FROM orders WHERE customer_id = {customer}").fetchone()[0]
    return {
        "customers": [f"{{a}}.country = '{country}'", f"{{a}}.customer_id = {customer}"],
        "orders": [f"{{a}}.customer_id = {customer}", f"{{a}}.order_id = {order}"],
        "order_items": [f"{{a}}.order_id = {order}"],
    }
