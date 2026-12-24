"""Print the exact prompt given to the stand-in model for a blind run.

    python eval/blind_prompt.py dev > /tmp/blind_dev.txt
    python eval/blind_prompt.py test --suite adventureworks

The stand-in sees the system prompt, the shared part of the user message and,
per question, the conversation so far, the closest verified SQL and the question.
It never sees the reference queries. Its replies are saved as eval/blind_run_<split>.json
and graded with eval/replay_eval.py.

On a large database each question is shown the columns of only some tables. Printing
those for every question would repeat the same tables dozens of times, so the prompt
prints each table once and every request names the tables it was shown. The grader
fails any reply whose SQL uses a table that request was not shown.
With --round2 <replies file>, it prints the follow-up prompt for the requests whose
first reply asked to see more tables.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from run_eval import SUITES, case_history, load_cases, open_suite  # noqa: E402

from askdb.agent import SQL_SYSTEM, build_prompt, history_text, schema_section, verified_reference  # noqa: E402

INTRO = """\
You are standing in for a language-model API endpoint in a blind test of a data-question application. Your answers are graded automatically against a hidden answer key, so the test is valid only if you answer from the text below alone.

STRICT RULES FOR THIS TASK
- Do NOT use any tools at all: no file reads, no shell, no search, no MCP tools, no browsing. Do not look at any file in the working directory or on any connected machine.
- Treat each of the {count} requests as a separate, independent API request. For each one, imagine you received the SYSTEM PROMPT below as the system prompt, and as the user message the SHARED USER MESSAGE followed by that request's own text (its conversation so far, if any, and its question). Produce exactly the reply you would give to that single request.
- Do not let one request influence another. A request's "Conversation so far" belongs to that request only.
"""

LARGE = """\
- This database is large, so each request was shown the columns of only some tables. Every request names them on its "Columns shown for" line. For that request, imagine the user message contained the TABLE DETAILS entries of exactly those tables and of no others. Every other table was listed by name only: you do not know its columns for that request and must not use it. If a request needs such a table, reply {{"tables": ["<table name>"]}} for that request, as the note under the table list says.
"""

OUTRO = """\
===== OUTPUT FORMAT =====
Return ONLY one JSON array with {count} elements, no prose before or after, no code fences. Each element has this shape:
{{"id": "<request id>", "reply": <the JSON object you would have replied with for that request>}}
The "reply" value must itself follow one of the shapes from the system prompt. Keep any SQL on a single line inside its JSON string.
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("split", nargs="?", default="dev")
    parser.add_argument("--suite", choices=tuple(SUITES), default="shop")
    parser.add_argument("--round2", help="replies from the first round; print the prompt for requests that asked for tables")
    args = parser.parse_args()
    con, model = open_suite(args.suite)
    cases = load_cases(args.split, args.suite)
    docs = model.schema_docs
    asked: dict[str, list[str]] = {}
    if args.round2:
        for item in json.loads(Path(args.round2).read_text()):
            wanted = item["reply"].get("tables") if isinstance(item["reply"], dict) else None
            if wanted and not any(k in item["reply"] for k in ("verified", "semantic", "sql", "clarify")):
                asked[item["id"]] = docs.known(wanted)
        cases = [c for c in cases if c["id"] in asked]

    blocks, used = [], []
    for case in cases:
        history = case_history(case, con, model)
        block = f"--- request {case['id']} ---\n"
        if docs is not None:
            shown = schema_section(con, model, case["question"], history, asked.get(case["id"], []))[1]
            used += [t for t in shown if t not in used]
            block += f"Columns shown for this request: {', '.join(shown)}\n\n"
        if history:
            block += history_text(history) + "\n\n"
        reference = verified_reference(model, "duckdb", case["question"], history)
        if reference:
            block += reference + "\n\n"
        blocks.append(block + f"Question: {case['question']}\n")

    out = [INTRO.format(count=len(cases)) + (LARGE if docs is not None else "")]
    out.append("===== SYSTEM PROMPT (identical for every request) =====\n" + SQL_SYSTEM)
    if docs is None:
        shared = build_prompt(con, model, "").rsplit("\n\nQuestion:", 1)[0]
        out.append("===== SHARED USER MESSAGE (identical for every request) =====\n" + shared + "\n")
    else:
        section = docs.prompt_text([], docs.profile(_database(con)))
        shared = build_prompt(con, model, "", schema=section).rsplit("\n\nQuestion:", 1)[0]
        out.append("===== SHARED USER MESSAGE (identical for every request, except for which table details it held) =====\n" + shared + "\n")
        out.append("===== TABLE DETAILS (each request saw only the entries named on its own line) =====\n" + docs.detail_text(used, docs.profile(_database(con))) + "\n")
    out.append(f"===== THE {len(cases)} REQUESTS =====")
    out += blocks
    out.append(OUTRO.format(count=len(cases)))
    print("\n".join(out))


def _database(con):
    from askdb.database import as_database

    return as_database(con)


if __name__ == "__main__":
    main()
