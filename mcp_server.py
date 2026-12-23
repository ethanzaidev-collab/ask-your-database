"""MCP server: lets any MCP client (Claude Desktop, IDE agents) query the database safely.

Run with:  python mcp_server.py
"""

from __future__ import annotations

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # SDK 1.x used the name FastMCP for the same class
    from mcp.server.fastmcp import FastMCP as MCPServer

from askdb.agent import run_query as execute_query
from askdb.db import BUSINESS_NOTES, DEFAULT_DB, build_sample_db, connect_readonly, schema_text, table_names
from askdb.guard import UnsafeSQL, check_sql

mcp = MCPServer("ask-your-database")
MAX_ROWS = 200


def _connect():
    if not DEFAULT_DB.exists():
        build_sample_db()
    return connect_readonly(DEFAULT_DB)


@mcp.tool()
def get_schema() -> str:
    """Tables, columns, sample values and the business rules for metrics."""
    con = _connect()
    try:
        return f"{schema_text(con)}\n\nBusiness rules:\n{BUSINESS_NOTES}"
    finally:
        con.close()


@mcp.tool()
def run_query(sql: str) -> dict:
    """Run one read-only SELECT. Returns columns and up to 200 rows, or an error."""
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


if __name__ == "__main__":
    mcp.run()
