"""Measure answer accuracy against a fixed test set.

    python eval/run_eval.py

A question passes when the agent's result rows equal the gold query's rows
(row order and column order ignored, numbers compared within half a cent). Questions
marked expect_refusal pass when the agent declines instead of guessing.
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb.agent import ask  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.llm import OfflineDemoLLM, get_llm  # noqa: E402


TOLERANCE = 0.0051  # half a cent: a rounded and an unrounded value still match


def _canon(row) -> list[tuple[str, object]]:
    out = []
    for value in row:
        if isinstance(value, bool) or value is None:
            out.append(("s", str(value)))
        elif isinstance(value, (int, float, Decimal)):
            out.append(("n", float(value)))
        elif isinstance(value, datetime):
            out.append(("s", value.date().isoformat()))
        elif isinstance(value, date):
            out.append(("s", value.isoformat()))
        else:
            out.append(("s", str(value)))
    return sorted(out, key=lambda item: (item[0], str(item[1]) if item[0] == "s" else item[1]))


def _row_match(a, b) -> bool:
    if len(a) != len(b):
        return False
    for (kind_a, x), (kind_b, y) in zip(a, b):
        if kind_a != kind_b:
            return False
        if kind_a == "n":
            if abs(x - y) > TOLERANCE:
                return False
        elif x != y:
            return False
    return True


def same_result(rows_a, rows_b) -> bool:
    """True when both results hold the same rows, ignoring row and column order.

    Numbers match within half a cent, so 5.675 equals a reference of 5.67 or 5.68.
    """
    left = [_canon(r) for r in rows_a]
    right = [_canon(r) for r in rows_b]
    if len(left) != len(right):
        return False
    for row in left:
        for i, candidate in enumerate(right):
            if _row_match(row, candidate):
                del right[i]
                break
        else:
            return False
    return True


def main() -> int:
    if not DEFAULT_DB.exists():
        build_sample_db()
    con = connect_readonly(DEFAULT_DB)
    llm = get_llm()
    if isinstance(llm, OfflineDemoLLM):
        print("No API key found. The eval needs a real model; set ANTHROPIC_API_KEY or OPENAI_API_KEY.")
        return 1

    cases = json.loads((ROOT / "eval" / "questions.json").read_text())
    passed = 0
    for case in cases:
        answer = ask(case["question"], con.cursor(), llm)
        if case.get("expect_refusal"):
            ok = not answer.answered
        else:
            gold = con.execute(case["gold_sql"]).fetchall()
            ok = answer.answered and same_result(answer.rows, gold)
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  {case['question']}")
        if not ok:
            print(f"      sql: {answer.sql}")
            if answer.error:
                print(f"      error: {answer.error}")

    total = len(cases)
    print(f"\nAccuracy: {passed}/{total} = {passed / total:.0%}  (model: {getattr(llm, 'model', 'unknown')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
