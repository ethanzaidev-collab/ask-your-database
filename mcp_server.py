"""MCP server: lets any MCP client (Claude Desktop, IDE agents) query the database safely.

Run with:  python mcp_server.py
Set DATABASE_URL to use PostgreSQL; without it the bundled DuckDB sample is used.
"""

from __future__ import annotations

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # SDK 1.x used the name FastMCP for the same class
    from mcp.server.fastmcp import FastMCP as MCPServer

from askdb.database import open_database
from askdb.guard import UnsafeSQL, check_sql
from askdb.semantic import SemanticError, load_model
from askdb.verified import VerifiedError

mcp = MCPServer("ask-your-database")
MAX_ROWS = 200


def _run(sql: str, written_in: str | None = None) -> dict:
    db = open_database()
    try:
        safe_sql = check_sql(sql, db.table_names(), MAX_ROWS, dialect=db.dialect, read=written_in)
        columns, raw_rows = db.run(safe_sql, MAX_ROWS)
        rows = [[str(v) if v is not None else None for v in row] for row in raw_rows]
        return {"sql": safe_sql, "columns": columns, "rows": rows}
    except UnsafeSQL as err:
        return {"error": f"Query rejected: {err}"}
    except Exception as err:  # Database errors go back to the client as text.
        return {"error": f"Query failed: {err}"}
    finally:
        db.close()


@mcp.tool()
def get_catalog() -> str:
    """The governed metrics and dimensions, plus the business rules. Read this first."""
    return load_model().catalog_text()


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
    model = load_model()
    try:
        sql = model.compile(request)
    except SemanticError as err:
        return {"error": f"Request rejected: {err}"}
    return _run(sql, written_in=model.dialect)


@mcp.tool()
def list_verified_queries() -> str:
    """Queries an analyst has reviewed for specific recurring questions, with their parameters. Check these first."""
    return load_model().verified.list_text()


@mcp.tool()
def run_verified_query(name: str, params: dict | None = None) -> dict:
    """Run a verified query unchanged. Use it when the question asks exactly what the query answers."""
    model = load_model()
    try:
        query, sql = model.verified.render({"name": name, "params": params or {}})
    except VerifiedError as err:
        return {"error": f"Request rejected: {err}"}
    return {**_run(sql, written_in=model.dialect), "verified": query.provenance}


@mcp.tool()
def get_schema() -> str:
    """Tables, columns and sample values. Needed only for run_query."""
    db = open_database()
    try:
        return db.schema_text()
    finally:
        db.close()


@mcp.tool()
def run_query(sql: str) -> dict:
    """Run one read-only SELECT, in the connected database's dialect, for questions the catalog cannot express."""
    return _run(sql)


if __name__ == "__main__":
    mcp.run()
