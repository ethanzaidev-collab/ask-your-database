"""Load the sample shop data into PostgreSQL and create a read-only role for the agent.

    python scripts/load_sample_postgres.py postgresql://admin:password@localhost:5432/shop [--replace]

Prints the connection string of the read-only role. Put it in DATABASE_URL.
The agent should never connect with the admin account.

The sample uses the table names customers, products, orders and order_items. If any of them
already exists in that database the script stops, because loading would drop it. Pass --replace
only when those tables are an earlier copy of this sample.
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
    replace: bool = False,
) -> str:
    """Create the tables, copy the rows in, and return the DSN of a SELECT-only role.

    Refuses to touch a database that already has a table with one of the sample's names,
    unless ``replace`` is set: those names are common, and the tables would be dropped.
    """
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict

    password = password or secrets.token_urlsafe(18)
    rows = sample_rows(seed, n_customers, n_orders)
    with psycopg.connect(admin_dsn, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = ANY(%s)",
            [list(TABLES)],
        )
        existing = sorted(row[0] for row in cur.fetchall())
        if existing and not replace:
            raise SystemExit(
                f"These tables already exist and would be dropped: {', '.join(existing)}. "
                "Use an empty database, or pass --replace if they are an earlier copy of the sample."
            )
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
        # A runaway sort or join must not fill the server's disk before the statement timeout stops it.
        try:
            cur.execute(sql.SQL("ALTER ROLE {} SET temp_file_limit = '1GB'").format(sql.Identifier(role)))
        except psycopg.Error as err:  # needs a superuser; say so instead of failing the whole load
            print(f"Note: could not cap temporary files for {role} ({str(err).strip()}). Ask an administrator to set temp_file_limit.")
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
    arguments = [a for a in sys.argv[1:] if a != "--replace"]
    if len(arguments) != 1:
        raise SystemExit(__doc__)
    print("Loaded. Read-only connection for the agent:\n")
    print("DATABASE_URL=" + load_sample(arguments[0], replace="--replace" in sys.argv[1:]))
