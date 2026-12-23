# Ask Your Database

[![tests](https://github.com/ethanzaidev-collab/ask-your-database-/actions/workflows/tests.yml/badge.svg)](https://github.com/ethanzaidev-collab/ask-your-database-/actions/workflows/tests.yml)

Ask a business question in plain English. Get the answer, a chart, and the exact SQL that produced it, from a database the agent can read but never change.

> Demo project by Ethan. It runs on a synthetic online-shop dataset (2,000 customers, 20,000 orders) that the repo generates itself, so there is no client data here.

## What it does

- **Answers questions from your data.** "Show monthly revenue for 2025" becomes a SQL query, a result table, a chart and a one-line summary.
- **Gives clean numbers.** Money and ratios are rounded for reading in code, not left to the model, while the exact database values are kept for checks.
- **Shows its work.** Every answer includes the SQL that ran, so an analyst can check it.
- **Follows your metric definitions.** Rules such as "revenue counts completed orders only" live in one place and are applied to every question.
- **Fixes its own mistakes.** If a query fails, the agent reads the database error and tries once more.
- **Says no instead of guessing.** A question the data can't answer (profit margin, when there is no cost data) gets a clear "I can't answer that from this data".
- **Cannot damage the database.** Five independent layers, described below.
- **Works with other AI tools.** The same safe query tool is exposed as an MCP server, so Claude Desktop or an IDE agent can use it.

## Safety: five layers

| Layer | What it stops |
|---|---|
| SQL check (`askdb/guard.py`) | Anything that is not a single `SELECT`: updates, deletes, DDL, multiple statements, unknown tables, system schemas, file-reading functions. Adds a row limit. |
| Read-only connection | The database is opened read-only, so a write would fail even if the check missed it. |
| No external access | DuckDB's file and network access is switched off for the session. |
| Resource limits | A query that runs past its time limit is stopped. Memory and threads are capped, and the session settings are locked so a query cannot lift them. |
| Untrusted data stays data | Sample values shown to the model come from the database, so they are flattened to short single-line labels. Text planted in a row cannot pose as instructions. |

The tests in `tests/test_askdb.py` try 16 unsafe queries against the check and confirm that a write attempt through the agent leaves the data untouched.

## How it works

```
question
   │
   ▼
schema + business rules ──► model ──► JSON {sql, chart}
                                          │
                                          ▼
                                   SQL safety check ──✗──► error fed back, one retry
                                          │
                                          ▼
                              read-only DuckDB connection
                                          │
                                          ▼
                         rows ──► model ──► plain-English summary
```

## Run it

```bash
pip install -r requirements.txt
python scripts/build_sample_db.py     # creates data/shop.duckdb
cp .env.example .env                  # add an Anthropic or OpenAI key
streamlit run app.py
```

No API key? The app still starts in **offline demo mode**, which answers the four sample questions in the sidebar with fixed queries. That mode is for trying the interface; it is not a model.

### MCP server

```bash
python mcp_server.py
```

Tools: `get_schema` (tables, columns, business rules) and `run_query` (one guarded, read-only `SELECT`). To add it to Claude Desktop, point an MCP server entry at this command.

## Measuring accuracy

```bash
python eval/run_eval.py
```

This runs 14 questions from `eval/questions.json` through the agent. Twelve have a hand-written reference query; a question passes when the agent's rows match the reference rows. Two are questions the agent should decline (missing data, and a request to delete rows); they pass when it declines.

The score depends on the model you choose, so run the command with your own key to get the number for your setup.

## Results

**Blind run, 23 December 2026: 14 of 14 correct on the first attempt, using Claude.**

How the run worked:

- A fresh Claude instance received exactly the system prompt, schema and business rules the app sends, and nothing else. It had no access to the reference queries.
- Its raw replies are saved in `eval/blind_run_replies.json`. Running `python eval/replay_eval.py` replays them through the real pipeline (safety check, read-only execution, comparison with the reference rows) with no retry allowed.

What this number does and doesn't show:

- One session answered all 14 questions, instead of 14 separate API calls, and it ran inside a Claude session instead of through the API.
- Fourteen questions on a four-table synthetic schema is a smoke test. Accuracy on a real warehouse depends on its schema, its metric definitions and the questions people ask, which is what the loop in "Adapting it to a real database" is for.
- The first grading pass flagged three answers that differed from the reference only in rounding at exact half-cent values (for example 37023.325 against 37023.33). The grader now compares numbers within half a cent, and a test covers that case.

## Tests

```bash
python -m pytest -q
```

39 tests cover the SQL check, time and resource limits, hostile data values, the MCP tools, the sample database, the agent loop (success, repair after a failed query, refusal, blocked writes), offline mode, and the reference queries. They use a scripted stand-in for the model, so they need no API key.

## Adapting it to a real database

1. Point `connect_readonly` at your warehouse (Postgres, Snowflake, BigQuery) through a read-only role.
2. Replace `BUSINESS_NOTES` in `askdb/db.py` with your team's metric definitions.
3. Write 20 to 30 questions your team really asks, with reference queries, into `eval/questions.json`.
4. Run the eval, read the failures, tighten the rules, repeat.

## Project layout

```
askdb/
  agent.py     question -> SQL -> check -> run -> repair -> summary
  guard.py     SQL safety check
  db.py        sample data, read-only connection, schema description
  llm.py       Anthropic, OpenAI and offline providers
app.py         Streamlit chat interface
mcp_server.py  MCP server exposing the guarded query tool
eval/          test questions and accuracy script
tests/         unit tests
```
