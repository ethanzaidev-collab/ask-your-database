"""SQL safety check: one read-only SELECT over known tables, with a row cap.

The database never sees the text that was submitted. The query is parsed, the syntax tree is
checked, and new SQL is written out from that tree, without comments. That new text is then read
back and checked again, because it is what will run: a rule that holds for the tree but not for
the text written from it would be no rule at all.
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType


class UnsafeSQL(ValueError):
    """The query is not a single read-only SELECT over allowed tables."""


def _types(*names: str) -> tuple[type, ...]:
    # Class names differ slightly between sqlglot versions; keep what exists.
    return tuple(t for t in (getattr(exp, n, None) for n in names) if t is not None)


_FORBIDDEN = _types(
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable",
    "TruncateTable", "Command", "Copy", "Attach", "Detach", "Pragma", "Set",
    "Use", "Transaction", "Commit", "Rollback", "Grant", "Into", "Lock",
    "Operator",  # OPERATOR(schema.+): an operator picked by name from another schema
)
_QUERY = _types("Query") or _types("Select", "Union", "Intersect", "Except")
_BLOCKED_FUNCTIONS = {
    "glob", "getenv", "getvariable", "current_setting", "set_config", "system", "xpath",
    # Reveal the server, the account or the session, or touch sequences.
    "version", "current_user", "session_user", "current_role", "current_database", "current_catalog",
    "current_schema", "current_schemas", "current_query", "nextval", "setval", "currval", "lastval",
    "user", "system_user", "getpgusername",
}
# Functions that read files, run other queries, change settings, stall the server or probe privileges.
_BLOCKED_PREFIXES = ("read_", "pg_", "lo_", "dblink", "inet_", "has_", "txid_", "to_reg")
_CALL_NAME = re.compile(r'^"?(\w+)"?\s*\(')  # the name in front of the opening parenthesis
# The account and session values that SQL lets you write as bare words, with no parentheses.
_KEYWORD_VALUES = {"current_user", "session_user", "current_role", "current_catalog", "current_schema"}
_BLOCKED_KEYWORDS = re.compile(r"\b(" + "|".join(sorted(_KEYWORD_VALUES)) + r")\b", re.IGNORECASE)
# PostgreSQL has two more, and they are short enough to be ordinary names elsewhere: an unquoted
# ``user`` there is never a column, it is the name of the database account.
_POSTGRES_KEYWORD_VALUES = {"user", "system_user"}
# Relations that belong to the database engine, not to the user. Never readable, whatever else is allowed.
_SYSTEM_RELATIONS = ("pg_", "duckdb_", "sqlite_", "pragma_", "information_schema")
_BLOCKED_TEXT = re.compile(
    r"\b(read_\w+|\w+_scan|glob|getenv|pg_\w+|lo_\w+|dblink\w*|set_config|current_setting|\w*_to_xml\w*)\s*\(",
    re.IGNORECASE,
)

# Functions sqlglot does not know by name are refused unless listed here. The engines have far too
# many functions to block the dangerous ones one by one: PostgreSQL's ts_stat('SELECT ...') runs the
# query in its argument, and DuckDB's stats(column) reports the smallest and largest value stored
# in the table, whatever row filter sits in front of it. Standard SQL functions are known to sqlglot
# and need no entry. The names below were read one by one against the function catalogs of DuckDB
# and PostgreSQL: each computes a value from its arguments and nothing else. A test lists every
# function in both catalogs that this check lets through and fails when that list changes.
_NUMBERS = {
    "acosd", "asind", "atan2d", "atand", "bin", "bit_count", "cosd", "cotd", "erf", "erfc", "even", "fdiv",
    "fmod", "gamma", "gcd", "greatest_common_divisor", "isfinite", "lcm", "least_common_multiple", "lgamma",
    "min_scale", "nextafter", "num_nonnulls", "num_nulls", "random_normal", "round_even", "roundbankers",
    "scale", "signbit", "sind", "tand", "to_base", "to_bin", "to_oct", "trim_scale",
}
_TEXT = {
    "base64", "bit_length", "btrim", "casefold", "convert_from", "convert_to", "damerau_levenshtein", "format_bytes",
    "formatreadablesize", "hamming", "ilike_escape", "jaccard", "jaro_similarity", "jaro_winkler_similarity",
    "left_grapheme", "length_grapheme", "levenshtein", "like_escape", "mismatches", "nfc_normalize",
    "not_ilike_escape", "not_like_escape", "octet_length", "ord", "parse_ident", "prefix", "printf", "quote_ident",
    "quote_literal", "quote_nullable", "regexp_escape", "regexp_match", "regexp_matches", "regexp_split_to_array",
    "regexp_split_to_table", "right_grapheme", "sha224", "str_split", "string_split", "string_to_array",
    "string_to_table", "strip_accents", "strlen", "substring_grapheme", "suffix", "to_ascii", "unistr",
    "url_decode", "url_encode", "uuid_extract_timestamp", "uuid_extract_version", "uuidv4", "uuidv7",
}
_DATES = {
    "age", "century", "clock_timestamp", "current_localtime", "date_bin", "date_part", "date_sub", "date_subtract",
    "datepart", "datesub", "dayofyear", "decade", "epoch", "epoch_ms", "epoch_ns", "epoch_us", "era",
    "get_current_timestamp", "isodow", "isoyear", "julian", "make_timestamp", "make_timestamp_ns",
    "make_timestamptz", "microsecond", "millennium", "millisecond", "nanosecond", "normalized_interval", "now",
    "statement_timestamp", "strftime", "time_bucket", "timeofday", "timezone", "timezone_hour", "timezone_minute",
    "to_centuries", "to_date", "to_decades", "to_hours", "to_microseconds", "to_millennia", "to_milliseconds",
    "to_minutes", "to_months", "to_number", "to_quarters", "to_seconds", "to_timestamp", "to_weeks", "to_years",
    "today", "transaction_timestamp", "try_strptime", "weekofyear", "yearweek",
}
_AGGREGATES = {
    "arbitrary", "arg_max_nulls_last", "arg_min_nulls_last", "count_star", "covar_pop", "covar_samp", "entropy",
    "every", "favg", "fsum", "geomean", "geometric_mean", "histogram", "histogram_exact", "kahan_sum", "kurtosis",
    "kurtosis_pop", "mad", "mean", "min_by", "percentile_cont", "percentile_disc", "product", "quantile",
    "quantile_cont", "quantile_disc", "range_agg", "range_intersect_agg", "regr_intercept", "regr_r2", "regr_slope",
    "reservoir_quantile", "sem", "skewness", "sum_no_overflow", "sumkahan", "wavg", "weighted_avg",
}
_LISTS = {
    "array_cosine_distance", "array_cosine_similarity", "array_cross_product", "array_dims", "array_distance",
    "array_dot_product", "array_extract", "array_fill", "array_grade_up", "array_has_any", "array_indexof",
    "array_inner_product", "array_lower", "array_ndims", "array_pop_back", "array_pop_front", "array_position",
    "array_positions", "array_push_back", "array_push_front", "array_reduce", "array_replace", "array_resize",
    "array_sample", "array_select", "array_shuffle", "array_to_json", "array_to_string", "array_transform",
    "array_unique", "array_upper", "array_value", "array_where", "array_zip", "cardinality", "generate_subscripts",
    "grade_up", "list_any_value", "list_apply", "list_approx_count_distinct", "list_avg", "list_bool_and",
    "list_bool_or", "list_cat", "list_contains", "list_cosine_similarity", "list_count", "list_distinct",
    "list_dot_product", "list_element", "list_extract", "list_first", "list_grade_up", "list_has_all",
    "list_indexof", "list_inner_product", "list_last", "list_median", "list_mode", "list_pack", "list_position",
    "list_product", "list_reduce", "list_resize", "list_reverse", "list_select", "list_sort", "list_stddev_pop",
    "list_stddev_samp", "list_string_agg", "list_sum", "list_transform", "list_unique", "list_var_pop",
    "list_var_samp", "list_where", "list_zip", "trim_array", "unpivot_list",
}
_STRUCTURES = {
    "daterange", "element_at", "enum_code", "enum_first", "enum_last", "enum_range", "enum_range_boundary", "iff",
    "int4range", "int8range", "isempty", "lower_inc", "lower_inf", "map_concat", "map_contains",
    "map_contains_entry", "map_contains_value", "map_entries", "map_extract", "map_extract_value", "numrange",
    "range_merge", "row", "row_to_json", "struct_concat", "struct_contains", "struct_extract_at", "struct_has",
    "struct_indexof", "struct_insert", "struct_keys", "struct_pack", "struct_position", "struct_update",
    "struct_values", "tsrange", "tstzrange", "union_extract", "union_tag", "union_value", "upper_inc", "upper_inf",
}
_JSON = {
    "from_json_strict", "json_agg", "json_array_elements", "json_array_elements_text", "json_array_length",
    "json_build_array", "json_build_object", "json_contains", "json_each", "json_each_text", "json_exists",
    "json_extract_path_text", "json_group_array", "json_group_object", "json_merge_patch", "json_object_agg",
    "json_object_keys", "json_pretty", "json_quote", "json_structure", "json_transform", "json_transform_strict",
    "json_typeof", "json_valid", "json_value", "jsonb_agg", "jsonb_array_elements", "jsonb_array_elements_text",
    "jsonb_array_length", "jsonb_build_array", "jsonb_build_object", "jsonb_each", "jsonb_each_text",
    "jsonb_extract_path", "jsonb_extract_path_text", "jsonb_insert", "jsonb_object", "jsonb_object_agg",
    "jsonb_object_keys", "jsonb_path_exists", "jsonb_path_match", "jsonb_path_query", "jsonb_path_query_array",
    "jsonb_path_query_first", "jsonb_pretty", "jsonb_set", "jsonb_strip_nulls", "jsonb_typeof", "to_json",
    "to_jsonb",
}
_TEXT_SEARCH = {  # the ones that only compute; ts_stat and ts_rewrite run a query and stay refused
    "phraseto_tsquery", "plainto_tsquery", "to_tsquery", "to_tsvector", "ts_headline", "ts_rank", "ts_rank_cd",
    "websearch_to_tsquery",
}
_EXTRA_FUNCTIONS = _NUMBERS | _TEXT | _DATES | _AGGREGATES | _LISTS | _STRUCTURES | _JSON | _TEXT_SEARCH | {"hash"}
# Functions that may stand where a table stands. They make rows out of their arguments and read no table.
_SERIES = _types("GenerateSeries", "ExplodingGenerateSeries")
_ROW_FUNCTIONS = {
    "generate_subscripts", "json_array_elements", "json_array_elements_text", "json_each", "json_each_text",
    "json_object_keys", "jsonb_array_elements", "jsonb_array_elements_text", "jsonb_each", "jsonb_each_text",
    "jsonb_object_keys", "regexp_split_to_table", "string_to_table",
}
_STRING_TOKENS = {kind for kind in TokenType if "STRING" in kind.name}


def makes_rows_from_arguments(table: exp.Table) -> bool:
    """True for ``FROM generate_series(...)`` and the few functions like it, which read no table."""
    source = table.this
    if _SERIES and isinstance(source, _SERIES):
        return True
    return isinstance(source, exp.Anonymous) and source.name.lower() in _ROW_FUNCTIONS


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


def _parse(text: str, dialect: str) -> exp.Expression:
    try:
        statements = [s for s in sqlglot.parse(text, read=dialect) if s is not None]
    except SqlglotError as err:
        raise UnsafeSQL(f"could not parse SQL: {err}") from err
    if len(statements) != 1:
        raise UnsafeSQL("exactly one statement is allowed")
    return statements[0]


def _inspect(tree: exp.Expression, allowed: set[str], dialect: str) -> None:
    """Every rule about what a query may contain. Raises UnsafeSQL on the first one broken."""
    if not isinstance(tree, _QUERY):
        raise UnsafeSQL("only SELECT queries are allowed")
    if _FORBIDDEN and next(tree.find_all(*_FORBIDDEN), None) is not None:
        raise UnsafeSQL("only read-only SELECT queries are allowed")

    for cte in tree.find_all(exp.CTE):
        if cte.alias_or_name.lower().startswith(_SYSTEM_RELATIONS):
            raise UnsafeSQL(f"a WITH query may not take the name of a system table: {cte.alias_or_name}")
    for table in tree.find_all(exp.Table):
        if makes_rows_from_arguments(table):
            continue  # its arguments are checked like any other expression below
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

    keywords = _KEYWORD_VALUES | (_POSTGRES_KEYWORD_VALUES if dialect == "postgres" else set())
    for column in tree.find_all(exp.Column):
        word = column.this
        if not column.table and isinstance(word, exp.Identifier) and not word.quoted and word.name.lower() in keywords:
            raise UnsafeSQL(
                f'account and session values are not allowed: {word.name} (write "{word.name}" in double quotes if it is a column)'
            )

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


def _scan(sql: str, dialect: str) -> None:
    """A second, cruder look at the SQL that will run: its words, with no syntax tree in between.

    Text inside string literals is left out, so a product called 'Glob (large)' is not mistaken for
    a call to glob(). A quoted identifier counts as a name in front of a parenthesis ("pg_sleep"(1)
    is a call) but not as a bare keyword ("current_role" in quotes is a column).
    """
    try:
        tokens = sqlglot.tokenize(sql, read=dialect)
    except SqlglotError as err:
        raise UnsafeSQL(f"could not read the query back: {err}") from err
    code = [token for token in tokens if token.token_type not in _STRING_TOKENS]
    if _BLOCKED_TEXT.search(" ".join(token.text for token in code)):
        raise UnsafeSQL("file and system functions are not allowed")
    if _BLOCKED_KEYWORDS.search(" ".join(token.text for token in code if token.token_type != TokenType.IDENTIFIER)):
        raise UnsafeSQL("account and session values are not allowed")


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
    try:
        return _checked(text, {t.lower() for t in allowed_tables}, max_rows, dialect, read or dialect)
    except UnsafeSQL:
        raise
    except Exception as err:  # noqa: BLE001 - the parser library failing on odd input is a refusal, never a crash
        raise UnsafeSQL(f"could not process SQL ({type(err).__name__})") from err


def _checked(text: str, allowed: set[str], max_rows: int, dialect: str, read: str) -> str:
    tree = _parse(text, read)
    _inspect(tree, allowed, dialect)

    # Keep a small top-level LIMIT; replace a missing, huge or non-numeric one (LIMIT ALL).
    limit = tree.args.get("limit")
    wanted = limit.expression if limit is not None else None
    if not (isinstance(wanted, exp.Literal) and wanted.is_int and int(wanted.this) <= max_rows):
        tree = tree.limit(max_rows)

    # What runs is the text written out here, so that text is what has to pass: read it back, apply
    # every rule again, and insist that writing it out once more gives the same text.
    written = tree.sql(dialect=dialect, comments=False)
    for _ in range(3):
        _scan(written, dialect)
        again = _parse(written, dialect)
        _inspect(again, allowed, dialect)
        settled = again.sql(dialect=dialect, comments=False)
        if settled == written:
            return written
        written = settled
    raise UnsafeSQL("the query does not read the same way twice")
