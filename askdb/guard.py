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
# Relations that belong to the database engine, not to the user. Never readable, whatever else is allowed.
_SYSTEM_RELATIONS = ("pg_", "duckdb_", "sqlite_", "pragma_", "information_schema")
# Functions sqlglot does not know by name are refused unless listed here. The engines have far too
# many functions to block the dangerous ones one by one: PostgreSQL's ts_stat('SELECT ...') runs the
# query in its argument, out of sight of this check. Standard SQL functions are known to sqlglot and
# need no entry; these are the harmless extras it does not model.
_EXTRA_FUNCTIONS = {
    "age", "array_position", "array_to_json", "array_to_string", "bit_length", "btrim", "cardinality",
    "clock_timestamp", "covar_pop", "covar_samp", "date_bin", "date_part", "datepart", "dayofyear", "decade",
    "entropy", "epoch", "epoch_ms", "every", "favg", "fsum", "geomean", "hash", "histogram", "iff", "isfinite",
    "isodow", "isoyear", "jaccard", "jaro_winkler_similarity", "json_agg", "json_array_length", "json_build_object",
    "json_extract_path_text", "json_object_agg", "jsonb_agg", "jsonb_build_object", "jsonb_extract_path_text",
    "kurtosis", "levenshtein", "list_contains", "list_distinct", "list_sort", "list_transform", "make_timestamp",
    "min_by", "now", "octet_length", "percentile_cont", "percentile_disc", "printf", "product", "quantile",
    "quantile_cont", "quantile_disc", "regexp_matches", "regr_intercept", "regr_r2", "regr_slope", "row_to_json",
    "skewness", "statement_timestamp", "str_split", "strftime", "string_split", "string_to_array", "struct_pack",
    "time_bucket", "to_date", "to_json", "to_jsonb", "to_number", "to_timestamp", "today", "transaction_timestamp",
    "weekofyear", "yearweek",
}
_BLOCKED_TEXT = re.compile(
    r"\b(read_\w+|\w+_scan|glob|getenv|pg_\w+|lo_\w+|dblink\w*|set_config|current_setting|\w*_to_xml\w*)\s*\(",
    re.IGNORECASE,
)


def visible_ctes(table: exp.Table) -> set[str]:
    """Lower-case names of the WITH queries that this table reference can see.

    A name defined in a WITH clause is only a stand-in for a table where SQL says it is in scope:
    in the body of the query that owns the WITH clause, and in the WITH queries written after it
    (and in itself, if the clause is RECURSIVE). Anywhere else the same name means the real table.
    Treating "a WITH query of that name exists somewhere" as enough would let
    ``SELECT * FROM pg_stats WHERE EXISTS (WITH pg_stats AS (SELECT 1) SELECT * FROM pg_stats)``
    read the real pg_stats through its outer reference.
    """
    names: set[str] = set()
    node: exp.Expression = table
    while node.parent is not None:
        parent = node.parent
        if isinstance(parent, exp.With):
            # ``node`` is one WITH query; it sees the ones before it, and itself when recursive.
            position = next(i for i, cte in enumerate(parent.expressions) if cte is node)
            reach = position + 1 if parent.args.get("recursive") else position
            names |= {cte.alias_or_name.lower() for cte in parent.expressions[:reach]}
            node = parent.parent if parent.parent is not None else parent  # step over the owner's body rule
            continue
        clause = parent.args.get("with_") or parent.args.get("with")
        if isinstance(clause, exp.With) and node is not clause:
            names |= {cte.alias_or_name.lower() for cte in clause.expressions}  # in the body: sees them all
        node = parent
    return names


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
    for cte in tree.find_all(exp.CTE):
        if cte.alias_or_name.lower().startswith(_SYSTEM_RELATIONS):
            raise UnsafeSQL(f"a WITH query may not take the name of a system table: {cte.alias_or_name}")
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Func) or not table.name:
            raise UnsafeSQL("table functions are not allowed")
        if table.args.get("db") or table.args.get("catalog"):
            raise UnsafeSQL(f"schema-qualified table is not allowed: {table.sql()}")
        name = table.name.lower()
        if name.startswith(_SYSTEM_RELATIONS):
            raise UnsafeSQL(f"system tables are not allowed: {table.name}")
        if name not in allowed and name not in visible_ctes(table):
            raise UnsafeSQL(f"unknown table: {table.name}")

    for cast in tree.find_all(exp.Cast):
        # 'secret_table'::regclass and its relatives look names up in the system catalog.
        if cast.to.sql().lower().startswith("reg"):
            raise UnsafeSQL(f"casts to {cast.to.sql()} are not allowed")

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
        if isinstance(func, exp.Anonymous) and func.name.lower() not in _EXTRA_FUNCTIONS:
            raise UnsafeSQL(f"function is not on the allowed list: {func.name}. Use standard SQL functions.")

    # Keep a small top-level LIMIT; replace a missing, huge or non-numeric one (LIMIT ALL).
    limit = tree.args.get("limit")
    wanted = limit.expression if limit is not None else None
    if not (isinstance(wanted, exp.Literal) and wanted.is_int and int(wanted.this) <= max_rows):
        tree = tree.limit(max_rows)
    return tree.sql(dialect=dialect)
