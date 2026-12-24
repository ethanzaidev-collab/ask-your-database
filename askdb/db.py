"""Sample database, read-only connections and schema description."""

from __future__ import annotations

import csv
import os
import random
import tempfile
from datetime import date, timedelta
from pathlib import Path

import duckdb

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "shop.duckdb"

_COUNTRIES = [
    ("United States", 30), ("United Kingdom", 12), ("Germany", 10),
    ("Singapore", 8), ("Australia", 8), ("Canada", 8), ("France", 7),
    ("Japan", 6), ("Netherlands", 6), ("Brazil", 5),
]
_SEGMENTS = [("Consumer", 60), ("Small Business", 30), ("Enterprise", 10)]
_CATEGORIES = {
    "Audio": (25, 320),
    "Wearables": (40, 450),
    "Smart Home": (15, 260),
    "Accessories": (5, 80),
    "Computing": (120, 1800),
}
_CHANNELS = [("Web", 55), ("Mobile App", 35), ("Marketplace", 10)]
_STATUSES = [("completed", 86), ("refunded", 6), ("cancelled", 5), ("pending", 3)]
_DISCOUNTS = [0, 0, 0, 0, 0.05, 0.10, 0.20]

_DDL = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name VARCHAR,
    country VARCHAR,
    segment VARCHAR,
    signup_date DATE
);
CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    name VARCHAR,
    category VARCHAR,
    unit_price DECIMAL(10, 2)
);
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    order_date DATE,
    status VARCHAR,
    channel VARCHAR
);
CREATE TABLE order_items (
    order_id INTEGER,
    product_id INTEGER,
    quantity INTEGER,
    unit_price DECIMAL(10, 2),
    discount DECIMAL(4, 2)
);
"""

SAMPLE_DDL = _DDL  # plain SQL that DuckDB and PostgreSQL both accept


def _pick(rng: random.Random, weighted: list[tuple[str, int]]) -> str:
    names = [n for n, _ in weighted]
    weights = [w for _, w in weighted]
    return rng.choices(names, weights)[0]


def sample_rows(seed: int = 7, n_customers: int = 2000, n_orders: int = 20000) -> dict[str, list[tuple]]:
    """Generate the synthetic shop data. Same seed, same rows, whatever the database."""
    rng = random.Random(seed)

    customers = []
    for i in range(1, n_customers + 1):
        signup = date(2022, 1, 1) + timedelta(days=rng.randrange(730))
        customers.append(
            (i, f"Customer {i:04d}", _pick(rng, _COUNTRIES), _pick(rng, _SEGMENTS), signup.isoformat())
        )

    products = []
    pid = 0
    for category, (low, high) in _CATEGORIES.items():
        for k in range(1, 13):
            pid += 1
            products.append((pid, f"{category} Item {k:02d}", category, f"{rng.uniform(low, high):.2f}"))

    orders, items = [], []
    for oid in range(1, n_orders + 1):
        # Triangular distribution: order volume grows over the two years.
        day = int(rng.triangular(0, 730, 730))
        order_date = date(2024, 1, 1) + timedelta(days=min(day, 730))
        orders.append(
            (oid, rng.randint(1, n_customers), order_date.isoformat(), _pick(rng, _STATUSES), _pick(rng, _CHANNELS))
        )
        for product in rng.sample(products, rng.randint(1, 4)):
            items.append((oid, product[0], rng.randint(1, 3), product[3], rng.choice(_DISCOUNTS)))

    return {"customers": customers, "products": products, "orders": orders, "order_items": items}


def build_sample_db(
    path: Path | str = DEFAULT_DB,
    seed: int = 7,
    n_customers: int = 2000,
    n_orders: int = 20000,
) -> Path:
    """Create the synthetic online-shop database as a DuckDB file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    tables = sample_rows(seed, n_customers, n_orders)

    con = duckdb.connect(str(path))
    try:
        con.execute(_DDL)
        with tempfile.TemporaryDirectory() as tmp:
            for table, rows in tables.items():
                csv_path = Path(tmp) / f"{table}.csv"
                with csv_path.open("w", newline="") as fh:
                    csv.writer(fh).writerows(rows)
                con.execute(f"COPY {table} FROM '{csv_path.as_posix()}' (HEADER false)")
    finally:
        con.close()
    return path


def connect_readonly(path: Path | str = DEFAULT_DB) -> duckdb.DuckDBPyConnection:
    """Open the database read-only, with file and network access switched off and resources capped.

    A query that needs more than the memory limit spills to temporary files beside the database.
    Left uncapped, one runaway join wrote 12 GB there before the 20-second limit stopped it, so the
    spill is capped too (DUCKDB_TEMP_LIMIT, default 1GB); a query that needs more fails instead.
    """
    return duckdb.connect(
        str(path),
        read_only=True,
        config={
            "enable_external_access": "false",
            "memory_limit": os.environ.get("DUCKDB_MEMORY_LIMIT") or "1GB",
            "max_temp_directory_size": os.environ.get("DUCKDB_TEMP_LIMIT") or "1GB",
            "threads": "2",
            "lock_configuration": "true",  # queries cannot change these settings
        },
    )


def _safe_value(value: object, limit: int = 40) -> str:
    """Make a database value safe to show to the model.

    Values come from the data, so they are untrusted: a row could hold text
    written to look like instructions. Collapse whitespace, drop control
    characters and cap the length so a value stays a short, single-line label.
    """
    text = " ".join(str(value).split())
    text = "".join(ch for ch in text if ch.isprintable())
    if len(text) > limit:
        text = text[:limit] + "..."
    return repr(text)


def table_names(con: duckdb.DuckDBPyConnection) -> set[str]:
    rows = con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    ).fetchall()
    return {r[0].lower() for r in rows}


def schema_text(con: duckdb.DuckDBPyConnection, max_values: int = 12) -> str:
    """Describe tables, columns and low-cardinality values for the model."""
    columns = con.execute(
        """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'main'
        ORDER BY table_name, ordinal_position
        """
    ).fetchall()
    by_table: dict[str, list[tuple[str, str]]] = {}
    for table, column, dtype in columns:
        by_table.setdefault(table, []).append((column, dtype))

    lines = []
    for table, cols in by_table.items():
        count = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        lines.append(f"Table {table} ({count} rows)")
        for column, dtype in cols:
            line = f"  - {column} {dtype}"
            if dtype == "VARCHAR":
                distinct = con.execute(
                    f'SELECT COUNT(DISTINCT "{column}") FROM "{table}"'
                ).fetchone()[0]
                if distinct <= max_values:
                    values = con.execute(
                        f'SELECT DISTINCT "{column}" FROM "{table}" ORDER BY 1'
                    ).fetchall()
                    line += " values: " + ", ".join(_safe_value(v[0]) for v in values)
            elif dtype == "DATE":
                low, high = con.execute(
                    f'SELECT MIN("{column}"), MAX("{column}") FROM "{table}"'
                ).fetchone()
                line += f" range: {low} to {high}"
            lines.append(line)
    return "\n".join(lines)
