"""Measure answer accuracy against a fixed test set.

    python eval/run_eval.py [--split dev|test|all] [--suite shop|adventureworks]

A question passes when the agent's rows match the reference query's rows:
row order and column order are ignored, numbers match within half a cent, and
extra columns in the answer are allowed as long as every reference column is
there. Questions marked expect_refusal pass when the agent declines.

With --save FILE every reply of the model is kept, in the form eval/replay_eval.py reads, and the
one-sentence summaries, which are not graded, are not requested. Each question is asked once. If the
provider fails, which is no answer, the run stops; the same command goes on with the questions left.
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

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

from askdb.agent import Turn, ask, turn_from  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.guard import visible_ctes  # noqa: E402
from askdb.llm import OfflineDemoLLM, get_llm  # noqa: E402
from askdb.semantic import load_model  # noqa: E402

TOLERANCE = 0.0051  # half a cent: a rounded and an unrounded value still match
TIERS = ("easy", "medium", "hard", "refuse", "followup", "relative", "clarify", "verified")


# Each suite is a database, its semantic model and its questions.
SUITES = {
    "shop": {"questions": "questions.json", "db": DEFAULT_DB, "model": None},
    "adventureworks": {
        "questions": "adventureworks_questions.json",
        "db": ROOT / "data" / "adventureworks.duckdb",
        "model": ROOT / "semantic" / "adventureworks.yml",
    },
}


def load_cases(split: str = "all", suite: str = "shop") -> list[dict]:
    cases = json.loads((ROOT / "eval" / SUITES[suite]["questions"]).read_text())
    return [c for c in cases if split == "all" or c["split"] == split]


def open_suite(suite: str = "shop"):
    """A read-only connection to the suite's database, and its semantic model."""
    path = SUITES[suite]["db"]
    if suite == "shop" and not path.exists():
        build_sample_db()
    if not path.exists():
        raise SystemExit(f"{path} is missing. Build it with: python scripts/build_adventureworks.py")
    return connect_readonly(path), load_model(SUITES[suite]["model"])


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
    for (kind_a, x), (kind_b, y) in zip(a, b, strict=True):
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


def case_history(case: dict, con, model=None) -> list[Turn]:
    """Rebuild the earlier turns of a follow-up case by replaying its scripted replies."""
    turns: list[Turn] = []
    for step in case.get("history", []):

        class Scripted:
            def complete(self, system: str, user: str, reply=step["reply"]) -> str:
                return "" if system.startswith("[summary]") else json.dumps(reply)

        answer = ask(step["question"], con.cursor(), Scripted(), max_attempts=1, model=model, history=turns)
        turns.append(turn_from(answer))
    return turns


def used_unseen_table(answer) -> str | None:
    """On a large database: a table the model's own SQL uses although it was never shown its columns."""
    if answer.source != "sql" or answer.tables_shown is None:
        return None
    shown = {t.lower() for t in answer.tables_shown}
    try:
        tree = sqlglot.parse_one(answer.sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return "(unreadable SQL)"
    for table in tree.find_all(exp.Table):
        if table.name and table.name.lower() not in shown and table.name.lower() not in visible_ctes(table):
            return table.name
    return None


def grade(case: dict, answer, con) -> bool:
    if case.get("expect_clarify"):
        return bool(answer.clarification)
    if case.get("expect_refusal"):
        return not answer.answered and answer.error is None and not answer.clarification
    gold = con.execute(case["gold_sql"]).fetchall()
    # A right answer built on columns the model was not shown is a guess, or a leak in the test: it fails.
    return answer.answered and matches_reference(answer.rows, gold) and used_unseen_table(answer) is None


def report(results: list[tuple[dict, object, bool]]) -> int:
    """Print per-question lines and a per-tier table. Returns the number passed."""
    for case, answer, ok in results:
        if answer.clarification:
            path = "asked"
        else:
            path = answer.source or ("declined" if not answer.answered and answer.error is None else "failed")
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  [{case['tier']:<8}] [{path:<8}] {case['question']}")
        if not ok:
            print(f"      sql: {answer.sql}")
            if answer.error:
                print(f"      error: {answer.error}")
            if answer.answered and used_unseen_table(answer):
                print(f"      used a table whose columns were not shown: {used_unseen_table(answer)}")
    print()
    for tier in TIERS:
        rows = [ok for case, _, ok in results if case["tier"] == tier]
        if rows:
            print(f"  {tier:<8} {sum(rows):>2}/{len(rows):<2} = {sum(rows) / len(rows):.0%}")
    passed = sum(ok for _, _, ok in results)
    answered = [a for _, a, _ in results if a.answered]
    governed = sum(a.source == "governed" for a in answered)
    verified = sum(a.source == "verified" for a in answered)
    print(f"  {'total':<8} {passed:>2}/{len(results):<2} = {passed / len(results):.0%}")
    if answered:
        print(f"  answered through the governed catalog: {governed}/{len(answered)}")
        print(f"  answered with a verified query: {verified}/{len(answered)}")
    return passed


class Recorder:
    """Passes requests on to the model and keeps its replies. Summaries are not graded, so none is requested."""

    def __init__(self, llm) -> None:
        self.llm, self.replies, self.failure = llm, [], None

    def complete(self, system: str, user: str) -> str:
        if system.startswith("[summary]"):
            return ""
        try:
            text = self.llm.complete(system, user)
        except Exception as err:
            self.failure = err
            raise
        try:
            self.replies.append(json.loads(text[text.find("{") : text.rfind("}") + 1]))
        except ValueError:
            self.replies.append(text)  # not JSON: kept as it came, and it fails in the replay as it did here
        return text


def entry(case: dict, replies: list, answer, ok: bool, model) -> dict:
    """What is saved for one question: the first attempt as the replay reads it, then what the app's retry added."""
    first, rest = replies[0], replies[1:]
    out = {"id": case["id"], "reply": first}
    looked = isinstance(first, dict) and "tables" in first and not {"verified", "semantic", "sql", "clarify"} & set(first)
    if looked and rest and model.schema_docs is not None and model.schema_docs.known(first["tables"]):
        out["then"] = rest.pop(0)  # a second look at the schema, which is part of the first attempt
    if rest:
        out["retry"] = rest
    return out | {"attempts": answer.attempts, "passed": ok}


def record(cases: list[dict], con, llm, model, path: Path) -> int:
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    done = {e["id"] for e in saved}
    for case in cases:
        if case["id"] in done:
            continue
        recorder = Recorder(llm)
        answer = ask(case["question"], con.cursor(), recorder, model=model, history=case_history(case, con, model))
        if recorder.failure is not None:
            print(f"Stopped at {case['id']}: {answer.error}\nNothing was saved for it. Run the same command again to go on.")
            return 2
        saved.append(entry(case, recorder.replies, answer, grade(case, answer, con), model))
        path.write_text("[\n" + ",\n".join(json.dumps(e, ensure_ascii=False) for e in saved) + "\n]\n", encoding="utf-8")
        print(f"{'PASS' if saved[-1]['passed'] else 'FAIL'}  {case['id']}  attempts {answer.attempts}", flush=True)
    passed = sum(e["passed"] for e in saved)
    retried = sum(e["attempts"] > 1 for e in saved)
    print(f"{passed}/{len(saved)} passed with the app's one retry, which {retried} questions used. First attempts: replay {path.name}.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=("dev", "test", "all"), default="all")
    parser.add_argument("--suite", choices=tuple(SUITES), default="shop")
    parser.add_argument("--use-chatgpt-plan", action="store_true", help="run this batch on the signed-in ChatGPT plan")
    parser.add_argument("--save", type=Path, help="keep the model's replies in this file, for eval/replay_eval.py")
    args = parser.parse_args()
    con, model = open_suite(args.suite)
    llm = get_llm()
    if isinstance(llm, OfflineDemoLLM):
        print("No API key found. The eval needs a real model; set ANTHROPIC_API_KEY or OPENAI_API_KEY.")
        return 1
    if type(llm).__name__ == "ChatGPTPlanLLM" and not args.use_chatgpt_plan:
        # A batch of questions is an automated run, and it draws on a personal plan: that needs the
        # account holder's express go-ahead, not a provider picked up automatically.
        print("This would run the whole eval on your ChatGPT plan. Pass --use-chatgpt-plan to do that on purpose, or set an API key.")
        return 1
    if args.save:
        return record(load_cases(args.split, args.suite), con, llm, model, args.save)
    results = []
    for case in load_cases(args.split, args.suite):
        answer = ask(case["question"], con.cursor(), llm, model=model, history=case_history(case, con, model))
        results.append((case, answer, grade(case, answer, con)))
    report(results)
    print(f"  model: {getattr(llm, 'model', 'unknown')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
