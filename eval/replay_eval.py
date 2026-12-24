"""Grade saved model replies by replaying them through the real pipeline.

    python eval/replay_eval.py eval/blind_run_test.json [--suite shop|adventureworks] [--min 28]

The replies file is a JSON list of {"id": ..., "reply": {...}}, where each reply
is the raw JSON a model returned for that question. Each reply gets a single
attempt: it is compiled or checked, run on the read-only database, and compared
with the reference query. With --min, the exit code is 1 if fewer pass.

On a large database a first reply may be {"tables": [...]}, a request to see the
columns of more tables. The entry then carries the model's second reply as "then".
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from run_eval import SUITES, case_history, grade, load_cases, open_suite, report  # noqa: E402

from askdb.agent import ask  # noqa: E402


def replay(path: Path | str, suite: str = "shop"):
    """[(case, answer, passed)] for every saved reply."""
    saved = {r["id"]: [r["reply"], *([r["then"]] if "then" in r else [])] for r in json.loads(Path(path).read_text())}
    cases = [c for c in load_cases("all", suite) if c["id"] in saved]
    con, model = open_suite(suite)
    results = []
    for case in cases:
        replies = list(saved[case["id"]])

        class ReplayLLM:
            def complete(self, system: str, user: str, replies=replies) -> str:
                if system.startswith("[summary]"):
                    return ""
                return json.dumps(replies.pop(0)) if replies else "{}"

        answer = ask(
            case["question"], con.cursor(), ReplayLLM(), max_attempts=1, model=model, history=case_history(case, con, model)
        )
        results.append((case, answer, grade(case, answer, con)))
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("replies")
    parser.add_argument("--suite", choices=tuple(SUITES), default="shop")
    parser.add_argument("--min", type=int, default=0, help="fail if fewer questions pass")
    args = parser.parse_args()
    passed = report(replay(args.replies, args.suite))
    return 0 if passed >= args.min else 1


if __name__ == "__main__":
    raise SystemExit(main())
