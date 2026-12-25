"""MCP server: lets any MCP client (Claude Desktop, IDE agents) query the database safely.

Run with:  python mcp_server.py
Set DATABASE_URL to use PostgreSQL; without it the bundled DuckDB sample is used.
Set ASKDB_USER to the user the server acts for. The access policy decides what that user may
see, and every query is written to the audit log. The model on the other end cannot change either.
"""

from __future__ import annotations

import os
import time

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # SDK 1.x used the name FastMCP for the same class
    from mcp.server.fastmcp import FastMCP as MCPServer

from askdb.access import AccessDenied, load_policy
from askdb.agent import cut_off
from askdb.audit import open_audit
from askdb.database import open_database
from askdb.guard import UnsafeSQL, check_sql
from askdb.limits import limiter_from_env
from askdb.semantic import SemanticError, load_model
from askdb.verified import VerifiedError

mcp = MCPServer("ask-your-database")
MAX_ROWS = 200
LIMITER = limiter_from_env()  # per user, for this server process; ASKDB_RATE_LIMIT=off disables it
TOO_MANY = "Rate limit: too many requests in a short time. Wait a moment and try again."
TRUNCATED = (
    f"Incomplete: only the first {MAX_ROWS} rows are returned and the result has more. Do not present these rows "
    "as the whole result. Aggregate, filter or add a LIMIT so that the result fits."
)


def _context():
    """The database and catalog as the server's user may see them. Raises AccessDenied for an unknown user."""
    database, model = open_database(), load_model()
    policy = load_policy(model=model)
    if policy is None:
        return database, model, None
    try:
        grant = policy.grant(os.environ.get("ASKDB_USER"), model, database)
    except Exception:
        database.close()
        raise
    return grant.secure(database), grant.model, grant


def _record(tool: str, grant, started: float, result, label=None, sql=None, request=None):
    """Write the call to the audit log. A call that cannot be logged returns an error instead of its result."""
    error = result.get("error") if isinstance(result, dict) else None
    if isinstance(result, str) and result.startswith(("Access denied", "Rate limit")):
        error = result
    if not error:
        outcome = "answered"
    else:
        outcome = "denied" if error.startswith("Access denied") else "limited" if error.startswith("Rate limit") else "failed"
    try:
        open_audit().record(
            user=grant.user if grant else os.environ.get("ASKDB_USER"),
            role=grant.role if grant else None,
            origin=f"mcp:{tool}",
            database=label,
            outcome=outcome,
            request=request,
            sql=sql,
            executed_sql=result.get("sql") if isinstance(result, dict) else None,
            row_count=len(result.get("rows", [])) if isinstance(result, dict) else 0,
            truncated=bool(result.get("truncated")) if isinstance(result, dict) else False,
            rejections=[error] if error else [],
            duration_ms=round(1000 * (time.monotonic() - started)),
        )
    except OSError as err:
        return {"error": f"Withheld: the call could not be written to the audit log ({err})"}
    return result


def _serve(tool: str, build, request: dict | None = None) -> dict:
    """Run one data request for the server's user. ``build(model, grant)`` returns (sql, dialect it is written in).

    Every call is logged, whatever its outcome: a refused request is as much a part of the record as an answer.
    """
    started = time.monotonic()
    if LIMITER is not None and not LIMITER.allow(os.environ.get("ASKDB_USER")):
        return _record(tool, None, started, {"error": TOO_MANY}, request=request)
    try:
        db, model, grant = _context()
    except AccessDenied as err:
        return _record(tool, None, started, {"error": f"Access denied: {err}"}, request=request)
    sql = None
    try:
        sql, written_in = build(model, grant)
        allowed = db.table_names()
        safe_sql = check_sql(sql, allowed, MAX_ROWS, dialect=db.dialect, read=written_in)
        columns, raw_rows = db.run(safe_sql, MAX_ROWS)
        rows = [[str(v) if v is not None else None for v in row] for row in raw_rows]
        result = {"sql": getattr(db, "last_sql", None) or safe_sql, "columns": columns, "rows": rows}
        # A result that fills the row cap may be the start of a longer one; the client is told when it is.
        result["truncated"] = cut_off(db, sql, safe_sql, raw_rows, allowed, MAX_ROWS, written_in)
        if result["truncated"]:
            result["note"] = TRUNCATED
    except AccessDenied as err:
        result = {"error": f"Access denied: {err}"}
    except (SemanticError, VerifiedError) as err:
        result = {"error": f"Request rejected: {err}"}
    except UnsafeSQL as err:
        result = {"error": f"Query rejected: {err}"}
    except Exception as err:  # Database errors go back to the client as text.
        result = {"error": f"Query failed: {err}"}
    finally:
        db.close()
    return _record(tool, grant, started, result, db.label, sql, request)


def _describe(tool: str, render) -> str:
    """Text for the server's user: the catalog, the verified queries or the schema. Only refusals are logged."""
    started = time.monotonic()
    if LIMITER is not None and not LIMITER.allow(os.environ.get("ASKDB_USER")):
        logged = _record(tool, None, started, TOO_MANY)
        return logged if isinstance(logged, str) else logged["error"]
    try:
        db, model, _ = _context()
    except AccessDenied as err:
        logged = _record(tool, None, started, f"Access denied: {err}")
        return logged if isinstance(logged, str) else logged["error"]
    try:
        return render(db, model)
    finally:
        db.close()


@mcp.tool()
def get_catalog() -> str:
    """The governed metrics and dimensions, plus the business rules. Read this first."""
    return _describe("get_catalog", lambda db, model: model.catalog_text())


@mcp.tool()
def query_metrics(
    metrics: list[str],
    dimensions: list[str] | None = None,
    filters: list[dict] | None = None,
    order_by: list[dict] | None = None,
    limit: int | None = None,
) -> dict:
    """Query governed metrics. Preferred over run_query: the SQL is built from the official definitions.

    filters: [{"dimension": name, "op": "=", "value": ...}] with ops =, !=, >, >=, <, <=, in, between.
    order_by: [{"field": metric or dimension name, "dir": "asc" or "desc"}].
    """
    request = {
        "metrics": metrics,
        "dimensions": dimensions or [],
        "filters": filters or [],
        "order_by": order_by or [],
        "limit": limit,
    }
    return _serve("query_metrics", lambda model, grant: (model.compile(request), model.dialect), request)


@mcp.tool()
def list_verified_queries() -> str:
    """Queries an analyst has reviewed for specific recurring questions, with their parameters. Check these first."""
    return _describe("list_verified_queries", lambda db, model: model.verified.list_text())


@mcp.tool()
def run_verified_query(name: str, params: dict | None = None) -> dict:
    """Run a verified query unchanged. Use it when the question asks exactly what the query answers."""
    request = {"name": name, "params": params or {}}
    found = {}

    def build(model, grant):
        found["query"], sql = model.verified.render(request)
        return sql, model.dialect

    result = _serve("run_verified_query", build, request)
    return result if "error" in result else {**result, "verified": found["query"].provenance}


@mcp.tool()
def get_schema(tables: list[str] | None = None) -> str:
    """Tables, columns and sample values. Needed only for run_query.

    On a large database, call it without arguments for the list of tables, then with the names
    of the tables you need to see their columns, keys and descriptions.
    """

    def render(db, model) -> str:
        docs = model.schema_docs
        if docs is None:
            return db.schema_text()
        grant = getattr(db, "grant", None)
        hidden = grant.denied_tables if grant else frozenset()
        hidden_columns = grant.denied_columns if grant else frozenset()
        uncounted = frozenset(t for t, rule in grant.rules.items() if rule.predicates) if grant else frozenset()
        wanted = docs.known(tables or [], hidden)
        if not wanted:
            return "Tables (call get_schema again with the names you need):\n" + docs.directory_text(hidden, uncounted)
        return docs.detail_text(wanted, docs.profile(db), hidden, hidden_columns, uncounted)

    return _describe("get_schema", render)


@mcp.tool()
def run_query(sql: str) -> dict:
    """Run one read-only SELECT, in the connected database's dialect, for questions the catalog cannot express."""

    def build(model, grant):
        if grant is not None and not grant.free_sql:
            raise AccessDenied("free-form SQL is not available to this user")
        return sql, None

    return _serve("run_query", build)


if __name__ == "__main__":
    mcp.run()
