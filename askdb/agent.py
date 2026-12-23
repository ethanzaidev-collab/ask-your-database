"""The agent loop: question -> governed metrics or SQL -> safety check -> run -> repair -> summary."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import duckdb

from .db import schema_text, table_names
from .guard import UnsafeSQL, check_sql
from .llm import LLM, SUMMARY_MARKER
from .semantic import SemanticError, SemanticModel, load_model

SQL_SYSTEM = """\
You answer business questions about a database. Reply with one JSON object and nothing else.

Prefer the governed catalog. It holds the company's official metrics and the dimensions they can be grouped or filtered by. Whenever the question can be expressed with it, reply:
{"semantic": {"metrics": ["<metric>"], "dimensions": ["<dimension>"], "filters": [{"dimension": "<dimension>", "op": "<op>", "value": <value>}], "order_by": [{"field": "<metric or dimension>", "dir": "asc" | "desc"}], "limit": <whole number or null>}, "chart": <chart>}
Filter operators: "=", "!=", ">", ">=", "<", "<=", "in" (value is a list) and "between" (value is [low, high], both included). Write dates as "YYYY-MM-DD".
A request returns one column per dimension and per metric, named after them. Leave out "dimensions" for a single total.

Only when the catalog cannot express the question, write the SQL yourself:
{"sql": "<one DuckDB SELECT statement>", "chart": <chart>}
SQL rules: use only tables and columns in the schema, never invent a column; a single read-only SELECT with no comments and no semicolon; apply the catalog's metric definitions and business rules when they are relevant; give output columns short snake_case aliases; return only the columns the question asks for.

If the data cannot answer the question, or the question asks to change data, do not guess:
{"sql": null, "reason": "<one sentence on what is missing>"}

<chart> is {"type": "bar" | "line" | "none", "x": "<output column>", "y": "<output column>"}. Use "line" for a trend over time, "bar" for a comparison across categories, and "none" for a single number or a wide table.
"""

SUMMARY_SYSTEM = f"""{SUMMARY_MARKER}
You explain a query result to a business user in one or two plain sentences.
State the answer with the key numbers. Use only the rows you are given.
Do not mention SQL, tables or columns.
"""


@dataclass
class Answer:
    question: str
    answered: bool
    summary: str
    sql: str | None = None
    source: str | None = None  # "governed" (compiled from the catalog) or "sql" (written by the model)
    request: dict[str, Any] | None = None  # the governed request, when source == "governed"
    columns: list[str] = field(default_factory=list)
    rows: list[tuple[Any, ...]] = field(default_factory=list)  # exact values from the database
    display_rows: list[tuple[Any, ...]] = field(default_factory=list)  # numbers tidied for people
    chart: dict[str, str] | None = None
    attempts: int = 0
    error: str | None = None


def tidy_value(value: Any) -> Any:
    """Round a fractional number for display; leave everything else untouched.

    Values of 1 or more keep 2 decimals (37023.3250 -> 37023.33). Smaller
    values keep 4 significant digits, so a ratio like 0.054321 stays readable
    as 0.05432 instead of collapsing to 0.05.
    """
    if isinstance(value, bool) or not isinstance(value, (float, Decimal)):
        return value
    number = Decimal(str(value))
    if not number.is_finite():
        return value
    if number == 0 or abs(number) >= 1:
        step = Decimal("0.01")
    else:
        step = Decimal(1).scaleb(number.adjusted() - 3)
    return float(number.quantize(step, rounding=ROUND_HALF_UP))


def parse_plan(raw: str) -> dict[str, Any]:
    """Pull the JSON object out of a model reply (tolerates code fences)."""
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("reply did not contain a JSON object")
    try:
        plan = json.loads(raw[start : end + 1])
    except json.JSONDecodeError as err:
        raise ValueError(f"reply was not valid JSON: {err}") from err
    if not isinstance(plan, dict) or not ("sql" in plan or "semantic" in plan):
        raise ValueError('reply JSON needs a "semantic" or "sql" key')
    return plan


def _clean_chart(chart: Any, columns: list[str]) -> dict[str, str] | None:
    if not isinstance(chart, dict) or chart.get("type") not in ("bar", "line"):
        return None
    x, y = chart.get("x"), chart.get("y")
    if x in columns and y in columns and x != y:
        return {"type": chart["type"], "x": x, "y": y}
    return None


def _summarize(llm: LLM, question: str, columns: list[str], rows: list[tuple]) -> str:
    if not rows:
        return "The query ran, but no rows matched."
    preview = "\n".join(str(tuple(str(v) for v in row)) for row in rows[:20])
    prompt = (
        f"Question: {question}\n"
        f"Columns: {', '.join(columns)}\n"
        f"Rows (first {min(len(rows), 20)} of {len(rows)}):\n{preview}"
    )
    try:
        text = llm.complete(SUMMARY_SYSTEM, prompt).strip()
    except Exception:  # A failed summary should not hide a good result.
        text = ""
    return text or f"Returned {len(rows)} row(s)."


def run_query(
    con: duckdb.DuckDBPyConnection, sql: str, max_rows: int = 200, timeout_s: float = 20.0
) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Run an already-checked query, stopping it if it runs longer than timeout_s."""
    timer = threading.Timer(timeout_s, con.interrupt)
    timer.start()
    try:
        cursor = con.execute(sql)
        return [d[0] for d in cursor.description], cursor.fetchmany(max_rows)
    finally:
        timer.cancel()


def build_prompt(con: duckdb.DuckDBPyConnection, model: SemanticModel, question: str, feedback: str = "") -> str:
    """The user message sent to the model for one question."""
    return (
        f"Governed catalog:\n{model.catalog_text()}\n\n"
        f"Schema (for the SQL fallback):\n{schema_text(con)}\n"
        f"{feedback}\nQuestion: {question}"
    )


def ask(
    question: str,
    con: duckdb.DuckDBPyConnection,
    llm: LLM,
    max_rows: int = 200,
    max_attempts: int = 2,
    timeout_s: float = 20.0,
    model: SemanticModel | None = None,
) -> Answer:
    """Answer one question. Retries once with the error if the first try fails."""
    model = model or load_model()
    allowed = table_names(con)
    feedback = ""
    last_sql: str | None = None
    last_error: str | None = None

    for attempt in range(1, max_attempts + 1):
        raw = llm.complete(SQL_SYSTEM, build_prompt(con, model, question, feedback))
        try:
            plan = parse_plan(raw)
        except ValueError as err:
            last_error = str(err)
            feedback = f"\nYour previous reply was rejected: {err}. Reply with JSON only.\n"
            continue

        request = plan.get("semantic")
        try:
            if request:
                source = "governed"
                last_sql = model.compile(request)
            elif plan.get("sql"):
                source, request = "sql", None
                last_sql = str(plan["sql"])
            else:
                reason = plan.get("reason") or "This question can't be answered from the available data."
                return Answer(question, False, str(reason), attempts=attempt)
            safe_sql = check_sql(last_sql, allowed, max_rows)
            columns, rows = run_query(con, safe_sql, max_rows, timeout_s)
        except SemanticError as err:
            last_error = str(err)
            feedback = (
                "\nYour previous semantic request was rejected.\n"
                f"Request: {json.dumps(request)}\nReason: {err}\n"
                "Fix the request, or write SQL if the catalog cannot express the question.\n"
            )
            continue
        except (UnsafeSQL, duckdb.Error) as err:
            last_error = str(err)
            feedback = (
                "\nYour previous query failed.\n"
                f"Query: {last_sql}\nError: {err}\n"
                "Write a corrected reply.\n"
            )
            continue

        display_rows = [tuple(tidy_value(v) for v in row) for row in rows]
        return Answer(
            question=question,
            answered=True,
            summary=_summarize(llm, question, columns, display_rows),
            sql=safe_sql,
            source=source,
            request=request if source == "governed" else None,
            columns=columns,
            rows=rows,
            display_rows=display_rows,
            chart=_clean_chart(plan.get("chart"), columns),
            attempts=attempt,
        )

    return Answer(
        question,
        False,
        "I couldn't produce a working query for that question.",
        sql=last_sql,
        attempts=max_attempts,
        error=last_error,
    )
