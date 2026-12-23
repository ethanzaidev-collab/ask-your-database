"""Print the exact prompt given to the stand-in model for a blind run.

    python eval/blind_prompt.py dev > /tmp/blind_dev.txt

The stand-in sees the system prompt, the shared part of the user message and,
per question, the conversation so far, the closest verified SQL and the question. It never sees the
reference queries. Its replies are saved as eval/blind_run_<split>.json and
graded with eval/replay_eval.py.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from run_eval import case_history, load_cases  # noqa: E402

from askdb.agent import SQL_SYSTEM, build_prompt, history_text, verified_reference  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.semantic import load_model  # noqa: E402

INTRO = """\
You are standing in for a language-model API endpoint in a blind test of a data-question application. Your answers are graded automatically against a hidden answer key, so the test is valid only if you answer from the text below alone.

STRICT RULES FOR THIS TASK
- Do NOT use any tools at all: no file reads, no shell, no search, no MCP tools, no browsing. Do not look at any file in the working directory or on any connected machine.
- Treat each of the {count} requests as a separate, independent API request. For each one, imagine you received the SYSTEM PROMPT below as the system prompt, and as the user message the SHARED USER MESSAGE followed by that request's own text (its conversation so far, if any, and its question). Produce exactly the reply you would give to that single request.
- Do not let one request influence another. A request's "Conversation so far" belongs to that request only.
"""

OUTRO = """\
===== OUTPUT FORMAT =====
Return ONLY one JSON array with {count} elements, no prose before or after, no code fences. Each element has this shape:
{{"id": "<request id>", "reply": <the JSON object you would have replied with for that request>}}
The "reply" value must itself follow one of the shapes from the system prompt. Keep any SQL on a single line inside its JSON string.
"""


def main(split: str) -> None:
    if not DEFAULT_DB.exists():
        build_sample_db()
    con = connect_readonly(DEFAULT_DB)
    model = load_model()
    cases = load_cases(split)
    shared = build_prompt(con, model, "").rsplit("\n\nQuestion:", 1)[0]
    out = [INTRO.format(count=len(cases))]
    out.append("===== SYSTEM PROMPT (identical for every request) =====\n" + SQL_SYSTEM)
    out.append("===== SHARED USER MESSAGE (identical for every request) =====\n" + shared + "\n")
    out.append(f"===== THE {len(cases)} REQUESTS =====")
    for case in cases:
        history = case_history(case, con)
        block = f"--- request {case['id']} ---\n"
        if history:
            block += history_text(history) + "\n\n"
        reference = verified_reference(model, "duckdb", case["question"], history)
        if reference:
            block += reference + "\n\n"
        out.append(block + f"Question: {case['question']}\n")
    out.append(OUTRO.format(count=len(cases)))
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "dev")
