"""MCP server: lets any MCP client (Claude Desktop, IDE agents) query the database safely.

Run with:  python mcp_server.py
"""

from __future__ import annotations

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # SDK 1.x used the name FastMCP for the same class
    from mcp.server.fastmcp import FastMCP as MCPServer

from askdb.agent import run_query as execute_query
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly, schema_text, table_names
from askdb.guard import UnsafeSQL, check_sql
from askdb.semantic import SemanticError, load_model

mcp = MCPServer("ask-your-database")
MAX_ROWS = 200


def _connect():
    if not DEFAULT_DB.exists():
        build_sample_db()
    return connect_readonly(DEFAULT_DB)


def _run(sql: str) -> dict:
    con = _connect()
    try:
        safe_sql = check_sql(sql, table_names(con), MAX_ROWS)
        columns, raw_rows = execute_query(con, safe_sql, MAX_ROWS)
        rows = [[str(v) if v is not None else None for v in row] for row in raw_rows]
        return {"sql": safe_sql, "columns": columns, "rows": rows}
    except UnsafeSQL as err:
        return {"error": f"Query rejected: {err}"}
    except Exception as err:  # Database errors go back to the client as text.
        return {"error": f"Query failed: {err}"}
    finally:
        con.close()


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
    try:
        sql = load_model().compile(request)
    except SemanticError as err:
        return {"error": f"Request rejected: {err}"}
    return _run(sql)


@mcp.tool()
def get_schema() -> str:
    """Tables, columns and sample values. Needed only for run_query."""
    con = _connect()
    try:
        return schema_text(con)
    finally:
        con.close()


@mcp.tool()
def run_query(sql: str) -> dict:
    """Run one read-only SELECT for questions the governed catalog cannot express."""
    return _run(sql)


if __name__ == "__main__":
    mcp.run()
