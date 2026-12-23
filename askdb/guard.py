"""SQL safety check: one read-only SELECT over known tables, with a row cap."""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


class UnsafeSQL(ValueError):
    """The query is not a single read-only SELECT over allowed tables."""


def _types(*names: str) -> tuple[type, ...]:
    # Class names differ slightly between sqlglot versions; keep what exists.
    return tuple(t for t in (getattr(exp, n, None) for n in names) if t is not None)


_FORBIDDEN = _types(
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable",
    "TruncateTable", "Command", "Copy", "Attach", "Detach", "Pragma", "Set",
    "Use", "Transaction", "Commit", "Rollback", "Grant", "Into", "Lock",
)
_QUERY = _types("Query") or _types("Select", "Union", "Intersect", "Except")
_BLOCKED_FUNCTIONS = {
    "glob", "getenv", "getvariable", "current_setting", "set_config", "system", "xpath",
    # Reveal the server, the account or the session, or touch sequences.
    "version", "current_user", "session_user", "current_role", "current_database", "current_catalog",
    "current_schema", "current_schemas", "current_query", "nextval", "setval", "currval", "lastval",
}
# Functions that read files, run other queries, change settings, stall the server or probe privileges.
_BLOCKED_PREFIXES = ("read_", "pg_", "lo_", "dblink", "inet_", "has_", "txid_")
# The same account and session values, written as bare keywords with no parentheses.
_CALL_NAME = re.compile(r'^"?(\w+)"?\s*\(')  # the name in front of the opening parenthesis
_BLOCKED_KEYWORDS = re.compile(
    r"\b(current_user|session_user|current_role|current_catalog|current_schema)\b", re.IGNORECASE
)
_BLOCKED_TEXT = re.compile(
    r"\b(read_\w+|\w+_scan|glob|getenv|pg_\w+|lo_\w+|dblink\w*|set_config|current_setting|\w*_to_xml\w*)\s*\(",
    re.IGNORECASE,
)


def check_sql(
    sql: str,
    allowed_tables: set[str],
    max_rows: int = 200,
    dialect: str = "duckdb",
    read: str | None = None,
) -> str:
    """Return a safe, row-limited version of ``sql`` or raise UnsafeSQL.

    ``dialect`` is the database the query will run on. ``read`` is the dialect
    the query was written in when that differs: governed SQL is authored once
    and translated to whichever database is connected.
    """
    text = (sql or "").strip().rstrip(";").strip()
    if not text:
        raise UnsafeSQL("empty query")
    if _BLOCKED_TEXT.search(text):
        raise UnsafeSQL("file and system functions are not allowed")
    if _BLOCKED_KEYWORDS.search(text):
        raise UnsafeSQL("account and session values are not allowed")

    try:
        statements = [s for s in sqlglot.parse(text, read=read or dialect) if s is not None]
    except SqlglotError as err:
        raise UnsafeSQL(f"could not parse SQL: {err}") from err
    if len(statements) != 1:
        raise UnsafeSQL("exactly one statement is allowed")

    tree = statements[0]
    if not isinstance(tree, _QUERY):
        raise UnsafeSQL("only SELECT queries are allowed")
    if _FORBIDDEN and next(tree.find_all(*_FORBIDDEN), None) is not None:
        raise UnsafeSQL("only read-only SELECT queries are allowed")

    allowed = {t.lower() for t in allowed_tables}
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Func) or not table.name:
            raise UnsafeSQL("table functions are not allowed")
        if table.args.get("db") or table.args.get("catalog"):
            raise UnsafeSQL(f"schema-qualified table is not allowed: {table.sql()}")
        name = table.name.lower()
        if name not in allowed and name not in cte_names:
            raise UnsafeSQL(f"unknown table: {table.name}")

    for dot in tree.find_all(exp.Dot):
        if isinstance(dot.expression, exp.Func):
            raise UnsafeSQL("schema-qualified functions are not allowed")

    for func in tree.find_all(exp.Func):
        # A function can hide behind quotes ("pg_sleep"(1)) or a parser alias (version() is parsed
        # as CURRENT_VERSION), so check every name it goes by, including how it will be written out.
        names = {func.sql_name().lower()}
        if isinstance(func, exp.Anonymous) and func.name:
            names.add(func.name.lower())
        written = _CALL_NAME.match(func.sql(dialect=dialect))
        if written:
            names.add(written.group(1).lower())
        for name in names:
            if (
                name.startswith(_BLOCKED_PREFIXES)
                or name.endswith("_scan")
                or "_to_xml" in name
                or name in _BLOCKED_FUNCTIONS
            ):
                raise UnsafeSQL(f"function is not allowed: {name}")

    # Keep a small top-level LIMIT; replace a missing, huge or non-numeric one (LIMIT ALL).
    limit = tree.args.get("limit")
    wanted = limit.expression if limit is not None else None
    if not (isinstance(wanted, exp.Literal) and wanted.is_int and int(wanted.this) <= max_rows):
        tree = tree.limit(max_rows)
    return tree.sql(dialect=dialect)
