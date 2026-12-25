"""Database backends behind one small interface, so the agent is not tied to one engine.

DuckDB runs the bundled sample. PostgreSQL is the first production backend:
every query runs inside a READ ONLY transaction with a statement timeout, and
the transaction is always rolled back, so nothing a query does can persist.
"""

from __future__ import annotations

import contextlib
import os
import threading
from typing import Any, Protocol

import duckdb

from . import db as _duck


class QueryError(RuntimeError):
    """The database rejected or stopped a query."""


class Database(Protocol):
    dialect: str  # sqlglot dialect name
    label: str  # name shown to the model

    def table_names(self) -> set[str]: ...
    def schema_text(self) -> str: ...
    def run(self, sql: str, max_rows: int = 200, timeout_s: float = 20.0) -> tuple[list[str], list[tuple]]: ...
    def scalar(self, sql: str) -> Any: ...
    def session(self) -> Database: ...
    def close(self) -> None: ...


class DuckDBDatabase:
    dialect = "duckdb"
    label = "DuckDB"

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self.con = con

    def table_names(self) -> set[str]:
        return _duck.table_names(self.con)

    def schema_text(self) -> str:
        return _duck.schema_text(self.con)

    def scalar(self, sql: str) -> Any:
        return self.con.execute(sql).fetchone()[0]

    def run(self, sql: str, max_rows: int = 200, timeout_s: float = 20.0) -> tuple[list[str], list[tuple]]:
        timer = threading.Timer(timeout_s, self.con.interrupt)
        timer.start()
        try:
            cursor = self.con.execute(sql)
            return [d[0] for d in cursor.description], cursor.fetchmany(max_rows)
        except duckdb.Error as err:
            raise QueryError(str(err)) from err
        finally:
            timer.cancel()

    def session(self) -> DuckDBDatabase:
        # One cursor per request keeps a shared connection thread-safe.
        return DuckDBDatabase(self.con.cursor())

    def close(self) -> None:
        self.con.close()


_PG_TEXT = {"character varying", "text", "character"}
_PG_DATES = {"date", "timestamp without time zone", "timestamp with time zone"}
_EXACT_COUNT_LIMIT = 1_000_000


class PostgresDatabase:
    """PostgreSQL through psycopg 3. Connect with a role that only has SELECT on the tables to expose."""

    dialect = "postgres"
    label = "PostgreSQL"

    def __init__(self, dsn: str, schema: str = "public") -> None:
        import psycopg
        from psycopg import sql

        self._psycopg, self._sql = psycopg, sql
        self.schema = schema
        self._dsn = dsn
        self.conn = psycopg.connect(dsn, autocommit=True)
        self._lock = threading.Lock()

    def _execute(self, query: Any, params: Any = None, max_rows: int = 200, timeout_s: float = 20.0):
        """Run one query in a read-only transaction that is always rolled back.

        The app keeps one connection for as long as it runs, and connections do not last: the server
        restarts, fails over, or drops one that sat idle. A lost connection is replaced here. If it is
        found dead before the caller's query was sent, the query goes out once more on the new one.
        A connection lost while the query was running fails that query, which is not sent twice;
        the next one connects again.
        """
        sql = self._sql
        with self._lock:
            for last_try in (False, True):
                if self.conn.closed:
                    try:
                        self.conn = self._psycopg.connect(self._dsn, autocommit=True)
                    except self._psycopg.Error as err:
                        raise QueryError(f"could not connect to the database: {str(err).strip()}") from err
                sent = False
                try:
                    with self.conn.cursor() as cur:
                        try:
                            cur.execute("BEGIN TRANSACTION READ ONLY")
                            cur.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(int(timeout_s * 1000))))
                            cur.execute(sql.SQL("SET LOCAL search_path = {}").format(sql.Identifier(self.schema)))
                            sent = True
                            cur.execute(query, params)
                            if cur.description is None:
                                raise QueryError("the statement did not return rows")
                            return [d.name for d in cur.description], cur.fetchmany(max_rows)
                        finally:
                            # Always roll back: nothing a query sets or changes outlives it.
                            with contextlib.suppress(self._psycopg.Error):
                                cur.execute("ROLLBACK")
                except self._psycopg.Error as err:
                    if self.conn.closed and not sent and not last_try:
                        continue
                    raise QueryError(str(err).strip()) from err

    def run(self, sql: str, max_rows: int = 200, timeout_s: float = 20.0) -> tuple[list[str], list[tuple]]:
        return self._execute(sql, None, max_rows, timeout_s)

    def scalar(self, sql: str) -> Any:
        _, rows = self._execute(sql, None, 1)
        return rows[0][0] if rows else None

    def table_names(self) -> set[str]:
        _, rows = self._execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_type IN ('BASE TABLE', 'VIEW')",
            [self.schema],
            max_rows=10_000,
        )
        return {r[0].lower() for r in rows}

    def schema_text(self, max_values: int = 12) -> str:
        """Same layout as the DuckDB description. Only tables the role may read are listed."""
        sql = self._sql
        _, columns = self._execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = %s ORDER BY table_name, ordinal_position",
            [self.schema],
            max_rows=100_000,
        )
        by_table: dict[str, list[tuple[str, str]]] = {}
        for table, column, dtype in columns:
            by_table.setdefault(table, []).append((column, dtype))

        lines = []
        for table, cols in by_table.items():
            name = sql.Identifier(self.schema, table)
            _, estimate = self._execute(
                "SELECT c.reltuples::bigint FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = %s",
                [self.schema, table],
            )
            approx = estimate[0][0] if estimate else -1
            if approx > _EXACT_COUNT_LIMIT:
                lines.append(f"Table {table} (about {approx} rows)")
            else:
                _, count = self._execute(sql.SQL("SELECT COUNT(*) FROM {}").format(name))
                lines.append(f"Table {table} ({count[0][0]} rows)")
            for column, dtype in cols:
                col = sql.Identifier(column)
                line = f"  - {column} {dtype.upper()}"
                if dtype in _PG_TEXT:
                    # Sample a bounded slice so this stays cheap on large tables.
                    _, values = self._execute(
                        sql.SQL(
                            "SELECT DISTINCT {c} FROM (SELECT {c} FROM {t} LIMIT 20000) s "
                            "WHERE {c} IS NOT NULL ORDER BY 1 LIMIT {n}"
                        ).format(c=col, t=name, n=sql.Literal(max_values + 1))
                    )
                    if 0 < len(values) <= max_values:
                        line += " values: " + ", ".join(_duck._safe_value(v[0]) for v in values)
                elif dtype in _PG_DATES:
                    _, span = self._execute(sql.SQL("SELECT MIN({c}), MAX({c}) FROM {t}").format(c=col, t=name))
                    if span and span[0][0] is not None:
                        line += f" range: {span[0][0]} to {span[0][1]}"
                lines.append(line)
        return "\n".join(lines)

    def session(self) -> PostgresDatabase:
        return self  # queries are serialised by the lock

    def close(self) -> None:
        self.conn.close()


def as_database(target: Any) -> Database:
    """Accept a Database or a raw DuckDB connection."""
    if isinstance(target, duckdb.DuckDBPyConnection):
        return DuckDBDatabase(target)
    if hasattr(target, "run") and hasattr(target, "dialect"):
        return target
    raise TypeError(f"not a database: {type(target).__name__}")


def open_database() -> Database:
    """DATABASE_URL=postgresql://... selects PostgreSQL, DUCKDB_PATH a DuckDB file; otherwise the bundled sample."""
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    url = os.environ.get("DATABASE_URL", "")
    if url.startswith(("postgres://", "postgresql://")):
        return PostgresDatabase(url, os.environ.get("DATABASE_SCHEMA", "public"))
    if url:
        # Never fall back to the sample silently: the user believes they are on their own data.
        raise ValueError("DATABASE_URL must start with postgresql:// (leave it unset for the DuckDB sample)")
    path = os.environ.get("DUCKDB_PATH", "")
    if path:
        if not os.path.exists(path):
            raise ValueError(f"DUCKDB_PATH points to {path}, which does not exist")
        return DuckDBDatabase(_duck.connect_readonly(path))
    if not _duck.DEFAULT_DB.exists():
        _duck.build_sample_db()
    return DuckDBDatabase(_duck.connect_readonly(_duck.DEFAULT_DB))
