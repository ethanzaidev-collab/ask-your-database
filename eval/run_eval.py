"""Measure answer accuracy against a fixed test set.

    python eval/run_eval.py [--split dev|test|all]

A question passes when the agent's rows match the reference query's rows:
row order and column order are ignored, numbers match within half a cent, and
extra columns in the answer are allowed as long as every reference column is
there. Questions marked expect_refusal pass when the agent declines.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from decimal import Decimal
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb.agent import ask  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.llm import OfflineDemoLLM, get_llm  # noqa: E402

TOLERANCE = 0.0051  # half a cent: a rounded and an unrounded value still match
TIERS = ("easy", "medium", "hard", "refuse")


def load_cases(split: str = "all") -> list[dict]:
    cases = json.loads((ROOT / "eval" / "questions.json").read_text())
    return [c for c in cases if split == "all" or c["split"] == split]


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
    """True when both results hold the same rows, ignoring row and column order."""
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


def matches_reference(rows, gold) -> bool:
    """Like same_result, but the answer may carry extra columns beside the reference ones."""
    if same_result(rows, gold):
        return True
    if not rows or not gold or len(rows) != len(gold):
        return False
    width, wanted = len(rows[0]), len(gold[0])
    if not wanted < width <= 8:
        return False
    return any(
        same_result([tuple(row[i] for i in keep) for row in rows], gold)
        for keep in combinations(range(width), wanted)
    )


def grade(case: dict, answer, con) -> bool:
    if case.get("expect_refusal"):
        return not answer.answered and answer.error is None
    gold = con.execute(case["gold_sql"]).fetchall()
    return answer.answered and matches_reference(answer.rows, gold)


def report(results: list[tuple[dict, object, bool]]) -> int:
    """Print per-question lines and a per-tier table. Returns the number passed."""
    for case, answer, ok in results:
        path = answer.source or ("declined" if not answer.answered and answer.error is None else "failed")
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  [{case['tier']:<6}] [{path:<8}] {case['question']}")
        if not ok:
            print(f"      sql: {answer.sql}")
            if answer.error:
                print(f"      error: {answer.error}")
    print()
    for tier in TIERS:
        rows = [ok for case, _, ok in results if case["tier"] == tier]
        if rows:
            print(f"  {tier:<7} {sum(rows):>2}/{len(rows):<2} = {sum(rows) / len(rows):.0%}")
    passed = sum(ok for _, _, ok in results)
    answered = [a for _, a, _ in results if a.answered]
    governed = sum(a.source == "governed" for a in answered)
    print(f"  {'total':<7} {passed:>2}/{len(results):<2} = {passed / len(results):.0%}")
    if answered:
        print(f"  answered through the governed catalog: {governed}/{len(answered)}")
    return passed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=("dev", "test", "all"), default="all")
    args = parser.parse_args()
    if not DEFAULT_DB.exists():
        build_sample_db()
    con = connect_readonly(DEFAULT_DB)
    llm = get_llm()
    if isinstance(llm, OfflineDemoLLM):
        print("No API key found. The eval needs a real model; set ANTHROPIC_API_KEY or OPENAI_API_KEY.")
        return 1
    results = []
    for case in load_cases(args.split):
        answer = ask(case["question"], con.cursor(), llm)
        results.append((case, answer, grade(case, answer, con)))
    report(results)
    print(f"  model: {getattr(llm, 'model', 'unknown')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
