"""Grade saved model replies by replaying them through the real pipeline.

    python eval/replay_eval.py eval/blind_run_replies.json

The replies file is a JSON list of {"id": ..., "reply": {...}} where each reply
is the raw JSON a model returned for that question. Each reply gets one attempt:
it goes through the SQL safety check, runs on the read-only database, and its
rows are compared with the reference query.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from run_eval import same_result  # noqa: E402

from askdb.agent import ask  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402


def main(replies_path: str) -> int:
    cases = json.loads((ROOT / "eval" / "questions.json").read_text())
    replies = {r["id"]: r["reply"] for r in json.loads(Path(replies_path).read_text())}
    by_question = {c["question"]: replies[c["id"]] for c in cases}

    class ReplayLLM:
        def complete(self, system: str, user: str) -> str:
            if system.startswith("[summary]"):
                return ""
            return json.dumps(by_question[user.rsplit("Question:", 1)[-1].strip()])

    if not DEFAULT_DB.exists():
        build_sample_db()
    con = connect_readonly(DEFAULT_DB)
    passed = 0
    for case in cases:
        answer = ask(case["question"], con.cursor(), ReplayLLM(), max_attempts=1)
        if case.get("expect_refusal"):
            ok = not answer.answered and answer.error is None
        else:
            gold = con.execute(case["gold_sql"]).fetchall()
            ok = answer.answered and same_result(answer.rows, gold)
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  {case['question']}")
        if not ok:
            print(f"      sql: {answer.sql}")
            if answer.error:
                print(f"      error: {answer.error}")
    print(f"\nFirst-attempt accuracy: {passed}/{len(cases)} = {passed / len(cases):.0%}")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "eval/blind_run_replies.json"))
