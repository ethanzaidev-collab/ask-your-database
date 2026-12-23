"""The agent loop: question -> SQL -> safety check -> run -> repair -> summary."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import duckdb

from .db import BUSINESS_NOTES, schema_text, table_names
from .guard import UnsafeSQL, check_sql
from .llm import LLM, SUMMARY_MARKER

SQL_SYSTEM = """\
You translate a business question into one DuckDB SQL query.

Rules:
- Use only the tables and columns in the schema. Never invent a column.
- Write a single read-only SELECT statement. No comments, no semicolon.
- Follow the business rules exactly when they apply.
- Give every output column a short, readable snake_case alias.
- Return only the columns the question asks for.
- If the question cannot be answered from this schema, do not guess.

Reply with JSON only, in one of these two shapes:
{"sql": "<query>", "chart": {"type": "bar" | "line" | "none", "x": "<column>", "y": "<column>"}}
{"sql": null, "reason": "<one sentence on what is missing>"}

Use "line" for a trend over time, "bar" for a comparison across categories,
and "none" for a single number or a wide table.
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
    if not isinstance(plan, dict) or "sql" not in plan:
        raise ValueError('reply JSON has no "sql" key')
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


def ask(
    question: str,
    con: duckdb.DuckDBPyConnection,
    llm: LLM,
    max_rows: int = 200,
    max_attempts: int = 2,
    timeout_s: float = 20.0,
) -> Answer:
    """Answer one question. Retries once with the error if the query fails."""
    allowed = table_names(con)
    base_prompt = (
        f"Schema:\n{schema_text(con)}\n\n"
        f"Business rules:\n{BUSINESS_NOTES}\n"
    )
    feedback = ""
    last_sql: str | None = None
    last_error: str | None = None

    for attempt in range(1, max_attempts + 1):
        raw = llm.complete(SQL_SYSTEM, f"{base_prompt}{feedback}\nQuestion: {question}")
        try:
            plan = parse_plan(raw)
        except ValueError as err:
            last_error = str(err)
            feedback = f"\nYour previous reply was rejected: {err}. Reply with JSON only.\n"
            continue

        if not plan.get("sql"):
            reason = plan.get("reason") or "This question can't be answered from the available data."
            return Answer(question, False, str(reason), attempts=attempt)

        last_sql = str(plan["sql"])
        try:
            safe_sql = check_sql(last_sql, allowed, max_rows)
            columns, rows = run_query(con, safe_sql, max_rows, timeout_s)
        except (UnsafeSQL, duckdb.Error) as err:
            last_error = str(err)
            feedback = (
                "\nYour previous query failed.\n"
                f"Query: {last_sql}\nError: {err}\n"
                "Write a corrected query.\n"
            )
            continue

        display_rows = [tuple(tidy_value(v) for v in row) for row in rows]
        return Answer(
            question=question,
            answered=True,
            summary=_summarize(llm, question, columns, display_rows),
            sql=safe_sql,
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
