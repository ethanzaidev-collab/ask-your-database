"""Measure answer accuracy against a fixed test set.

    python eval/run_eval.py

A question passes when the agent's result rows equal the gold query's rows
(row order and column order ignored, numbers rounded to 2 decimals). Questions
marked expect_refusal pass when the agent declines instead of guessing.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb.agent import ask  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.llm import OfflineDemoLLM, get_llm  # noqa: E402


def normalize(value):
    if isinstance(value, bool) or value is None:
        return str(value)
    if isinstance(value, (int, float, Decimal)):
        return f"{round(float(value), 2):.2f}"
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def as_bag(rows) -> Counter:
    return Counter(tuple(sorted(normalize(v) for v in row)) for row in rows)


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
            ok = answer.answered and as_bag(answer.rows) == as_bag(gold)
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
