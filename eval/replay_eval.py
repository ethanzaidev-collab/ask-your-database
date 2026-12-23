"""Grade saved model replies by replaying them through the real pipeline.

    python eval/replay_eval.py eval/blind_run_test.json [--min 28]

The replies file is a JSON list of {"id": ..., "reply": {...}}, where each reply
is the raw JSON a model returned for that question. Each reply gets a single
attempt: it is compiled or checked, run on the read-only database, and compared
with the reference query. With --min, the exit code is 1 if fewer pass.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from run_eval import case_history, grade, load_cases, report  # noqa: E402

from askdb.agent import ask  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("replies")
    parser.add_argument("--min", type=int, default=0, help="fail if fewer questions pass")
    args = parser.parse_args()

    replies = {r["id"]: r["reply"] for r in json.loads(Path(args.replies).read_text())}
    cases = [c for c in load_cases("all") if c["id"] in replies]
    by_question = {c["question"]: replies[c["id"]] for c in cases}

    class ReplayLLM:
        def complete(self, system: str, user: str) -> str:
            if system.startswith("[summary]"):
                return ""
            return json.dumps(by_question[user.rsplit("Question:", 1)[-1].strip()])

    if not DEFAULT_DB.exists():
        build_sample_db()
    con = connect_readonly(DEFAULT_DB)
    results = []
    for case in cases:
        answer = ask(
            case["question"], con.cursor(), ReplayLLM(), max_attempts=1, history=case_history(case, con)
        )
        results.append((case, answer, grade(case, answer, con)))
    passed = report(results)
    return 0 if passed >= args.min else 1


if __name__ == "__main__":
    raise SystemExit(main())
