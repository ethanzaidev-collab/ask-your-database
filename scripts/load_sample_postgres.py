"""Load the sample shop data into PostgreSQL and create a read-only role for the agent.

    python scripts/load_sample_postgres.py postgresql://admin:password@localhost:5432/shop

Prints the connection string of the read-only role. Put it in DATABASE_URL.
The agent should never connect with the admin account.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from askdb.db import SAMPLE_DDL, sample_rows  # noqa: E402

TABLES = ("customers", "products", "orders", "order_items")


def load_sample(
    admin_dsn: str,
    role: str = "askdb_ro",
    password: str | None = None,
    seed: int = 7,
    n_customers: int = 2000,
    n_orders: int = 20000,
) -> str:
    """Create the tables, copy the rows in, and return the DSN of a SELECT-only role."""
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict

    password = password or secrets.token_urlsafe(18)
    rows = sample_rows(seed, n_customers, n_orders)
    with psycopg.connect(admin_dsn, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS order_items, orders, products, customers")
        for statement in SAMPLE_DDL.split(";"):
            if statement.strip():
                cur.execute(statement)
        for table in TABLES:
            with cur.copy(sql.SQL("COPY {} FROM STDIN").format(sql.Identifier(table))) as copy:
                for row in rows[table]:
                    copy.write_row(row)
            cur.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(table)))

        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
        verb = "ALTER" if cur.fetchone() else "CREATE"
        cur.execute(
            sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
        )
        # Least privilege: the role can read these four tables and nothing else.
        cur.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(sql.Identifier(role)))
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
        cur.execute(
            sql.SQL("GRANT SELECT ON {} TO {}").format(
                sql.SQL(", ").join(sql.Identifier(t) for t in TABLES), sql.Identifier(role)
            )
        )
    target = conninfo_to_dict(admin_dsn)
    host, port = target.get("host") or "localhost", target.get("port") or 5432
    database = target.get("dbname") or target.get("user") or "postgres"
    return f"postgresql://{quote(role, safe='')}:{quote(password, safe='')}@{host}:{port}/{database}"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    print("Loaded. Read-only connection for the agent:\n")
    print("DATABASE_URL=" + load_sample(sys.argv[1]))
