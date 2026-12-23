# Ask Your Database

[![tests](https://github.com/ethanzaidev-collab/ask-your-database/actions/workflows/tests.yml/badge.svg)](https://github.com/ethanzaidev-collab/ask-your-database/actions/workflows/tests.yml)

Ask a business question in plain English. Get the answer, a chart, and the exact SQL that produced it, from a database the agent can read but never change. Official metrics come from a semantic layer, so "revenue" means the same thing in every answer.

> Demo project by Ethan. It runs on a synthetic online-shop dataset (2,000 customers, 20,000 orders) that the repo generates itself, so there is no client data here.

## What it does

- **Answers from governed metrics first.** The model picks metrics and dimensions from a catalog, and code compiles the SQL. The model does not get to re-invent how revenue is calculated.
- **Falls back to SQL when it has to.** Questions the catalog can't express (medians, month-over-month change, retention) are answered with model-written SQL, and the answer is labelled so a reviewer knows to check it.
- **Shows its work.** Every answer includes the SQL that ran and which path produced it.
- **Holds a conversation.** Follow-ups such as "and for 2024?" or "only the Web channel" continue the previous request, and can refer to rows in the previous answer.
- **Understands relative dates.** "Last month" and "so far this year" are measured from a reference date defined in the semantic model.
- **Asks when the question is ambiguous.** "Top 5." gets a short clarifying question with clickable options, not a guess. It asks at most once.
- **Fixes its own mistakes.** A rejected request or a failed query is fed back to the model for one more try.
- **Says no instead of guessing.** A question the data can't answer (profit margin, when there is no cost data) gets a clear "I can't answer that from this data".
- **Cannot damage the database.** Five independent layers, described below.
- **Gives clean numbers.** Money and ratios are rounded for reading in code, while the exact database values are kept for checks.
- **Runs on DuckDB and PostgreSQL.** The semantic model is written once and translated to the connected database. Every metric returns the same numbers on both, and tests prove it.
- **Works with other AI tools.** The same governed and guarded tools are exposed as an MCP server for Claude Desktop or an IDE agent.

## How it works

```
question
   │
   ▼
catalog + schema + reference date + conversation so far ──► model ──► one JSON reply
                                 │
        ┌────────────────────────┼─────────────────────────┐
        ▼                        ▼                         ▼
 {"semantic": ...}          {"sql": ...}          {"sql": null, reason}  declined
 compiled in code           written by model      {"clarify": ...}       asks the user
 from semantic/shop.yml     labelled for review   (no query is run)
        │                        │
        └───────────┬────────────┘
                    ▼
        SQL safety check ──✗──► error fed back, one retry
                    ▼
        read-only DuckDB, time and memory limits
                    ▼
        rows ──► tidy numbers ──► plain-English summary
```

## The semantic layer

`semantic/shop.yml` is the single place where metrics, dimensions and joins are defined:

```yaml
metrics:
  revenue:
    description: Net sales from completed orders (quantity x price at sale x (1 - discount)).
    synonyms: [sales, turnover, income]
    base: order_items
    tables: [orders]
    sql: "SUM(order_items.quantity * order_items.unit_price * (1 - order_items.discount)) FILTER (WHERE orders.status = 'completed')"
dimensions:
  order_month: {table: orders, sql: "CAST(DATE_TRUNC('month', orders.order_date) AS DATE)"}
```

For "Which 3 countries had the highest revenue in 2025?" the model replies with a request, not a query:

```json
{"semantic": {"metrics": ["revenue"], "dimensions": ["country"],
              "filters": [{"dimension": "order_year", "op": "=", "value": 2025}],
              "order_by": [{"field": "revenue", "dir": "desc"}], "limit": 3}}
```

`askdb/semantic.py` validates it and builds the SQL: it finds the join path, applies the metric definition, quotes every filter value, and rejects anything the catalog doesn't allow (unknown names, metrics from different tables, a dimension with no join path). A rejection goes back to the model, which can correct the request or fall back to SQL.

Why this matters: when the model writes SQL freehand, its typical failure is a confident wrong number. When it picks from a catalog, its typical failure is a refusal. For a business user, the second is far safer.

## Safety: five layers

| Layer | What it stops |
|---|---|
| SQL check (`askdb/guard.py`) | Anything that is not a single `SELECT`: updates, deletes, DDL, multiple statements, unknown tables, system schemas, file-reading functions, and functions that reveal the server, the account or its privileges. Function names are checked after parsing, so quoting or schema-qualifying a name does not hide it. A missing, oversized or `LIMIT ALL` row limit is replaced with the cap. Applies to compiled and model-written SQL alike. |
| Read-only connection | DuckDB is opened read-only. On PostgreSQL the agent connects as a role that only has `SELECT` on the exposed tables, and every query runs in a `READ ONLY` transaction that is always rolled back, so nothing a query sets or changes can persist. |
| No external access | DuckDB's file and network access is switched off. On PostgreSQL the check blocks `pg_*`, large-object, `dblink` and query-to-XML functions, `SELECT INTO`, row locks, data-modifying CTEs and the system catalogs. |
| Resource limits | A query that runs past its time limit is stopped (an interrupt on DuckDB, `statement_timeout` on PostgreSQL). On DuckDB memory and threads are capped and the settings are locked. |
| Untrusted data stays data | Sample values shown to the model come from the database, so they are flattened to short single-line labels. Text planted in a row cannot pose as instructions. Filter values in governed requests are always quoted and escaped. |

## Results

Blind runs on 23 December 2026, using Claude, one attempt per question with no retry:

| Tier | What it tests | Dev | Test (held out) |
|---|---|---|---|
| Easy | One table, one metric | 4/4 | 6/6 |
| Medium | Joins, filters, grouping, top-N | 10/10 | 10/10 |
| Hard | Windows, medians, retention, period comparisons | 2/2 | 10/10 |
| Should decline | Missing data, write requests, an injection attempt | 4/4 | 4/4 |
| Follow-up | "And for 2024?", "only the refunded ones", "those three countries" | 3/3 | 4/4 |
| Relative | "Last month", "so far this year", a month named without a year | 2/2 | 3/3 |
| Should ask | Ambiguous questions such as "Top 5." or "How did we do in Q3?" | 2/2 | 3/3 |
| **Total** | | **27/27** | **40/40** |

Which path produced the answers, across both runs: 28 of the 30 easy and medium answers and all 12 follow-up and relative answers came from governed metrics, while 11 of the 12 hard analytical answers fell back to SQL and were labelled for review.

How the runs worked:

- A fresh Claude instance received exactly the system prompt, catalog, schema and conversation history the app sends, and nothing else. It had no access to the reference queries. `python eval/blind_prompt.py test` prints the prompt it was given.
- The prompt, the catalog and all 67 questions were committed before the test run. The dev run needed no tuning, so the test run used the same prompt.
- The raw replies are in `eval/blind_run_dev.json` and `eval/blind_run_test.json`. `python eval/replay_eval.py <file>` replays them through the real pipeline, and CI does this on every push.

Read these numbers with care:

- A perfect score means this question set no longer separates good from better on a four-table schema. It does not mean the agent is always right. Real warehouses have hundreds of tables, cryptic column names and dirty data, and published results on realistic benchmarks are well below 100%.
- The questions and reference queries were written by the same author as the system.
- Each split was answered in one model session, not as separate API calls, and inside a Claude session instead of through the API.
- Whether a question "should" get a clarifying question is a judgement call. The five should-ask cases were chosen to be plainly ambiguous.
- Grading ignores row and column order, compares numbers within half a cent, and accepts extra columns beside the reference ones.

## Run it

```bash
pip install -r requirements.txt
python scripts/build_sample_db.py     # creates data/shop.duckdb
cp .env.example .env                  # add an Anthropic or OpenAI key
streamlit run app.py
```

No API key? The app still starts in **offline demo mode**, which answers the four sample questions in the sidebar with fixed catalog requests. That mode is for trying the interface; it is not a model.

### MCP server

```bash
python mcp_server.py
```

| Tool | Purpose |
|---|---|
| `get_catalog` | Governed metrics, dimensions and business rules. |
| `query_metrics` | Query governed metrics; the SQL is compiled from the official definitions. |
| `get_schema` | Tables, columns and sample values, for the fallback. |
| `run_query` | One guarded, read-only `SELECT` for questions outside the catalog. |

## PostgreSQL

```bash
# Optional: load the sample data and create a SELECT-only role for the agent
python scripts/load_sample_postgres.py postgresql://admin:password@localhost:5432/shop

export DATABASE_URL=postgresql://askdb_ro:...@localhost:5432/shop   # printed by the script
streamlit run app.py        # or: python mcp_server.py
```

What changes and what doesn't:

- **The semantic model stays the same.** `semantic/shop.yml` is written once, and each compiled query is translated to the connected database with sqlglot. A test runs every metric alone and with every dimension it supports (107 combinations) on PostgreSQL and on DuckDB and requires identical results. That test caught a real bug: `QUARTER()` does not exist in PostgreSQL, so the model now uses the standard `EXTRACT(QUARTER FROM ...)`.
- **The model's saved answers carry over.** All 41 governed requests from the blind runs are replayed on PostgreSQL and checked against the reference results.
- **The SQL fallback is prompted in the PostgreSQL dialect.** Its safety and plumbing are tested on PostgreSQL. Its accuracy has only been measured on DuckDB, since the blind runs used the DuckDB prompt.
- **The database enforces the limits too.** Tests bypass the SQL check on purpose and confirm that PostgreSQL itself refuses writes, DDL and tables the role was not granted, cancels a slow query, and discards any setting a query tries to change.

Connect with a role that can only `SELECT` the tables you want exposed. The agent should never use an admin account.

## Measuring accuracy

```bash
python eval/run_eval.py --split test          # live run, needs an API key
python eval/replay_eval.py eval/blind_run_test.json   # replay saved replies, no key needed
```

`eval/questions.json` holds 67 cases in seven tiers, split into 27 for development and 40 held out for testing. Each answerable case has a hand-written reference query, and follow-up cases carry their earlier turns.

## Tests

```bash
python -m pytest -q
```

164 tests: 150 run anywhere, and 14 are PostgreSQL integration tests that run when `ASKDB_TEST_PG_DSN` is set (CI runs them against PostgreSQL 17). They cover the semantic compiler (every metric with every dimension it claims to support, and 15 kinds of invalid request), translation to PostgreSQL and result parity between the two databases, the SQL check for both dialects, time and resource limits, hostile data values, the agent loop, conversation history, clarifying questions, the MCP tools, the grader and offline mode. They use a scripted stand-in for the model, so they need no API key.

`tests/test_hardening.py` holds the adversarial cases: 37 bypass attempts against the SQL check (quoted and schema-qualified function names, hidden subqueries, shadowed table names, stacked statements), a runaway recursive query that must be stopped by the time limit, more than 400 malformed model replies that must never crash the agent, concurrent sessions, and a checksum on the sample data so the saved runs cannot drift silently. CI also runs `ruff check`.

## Adapting it to a real database

1. Set `DATABASE_URL` to a PostgreSQL role that only has `SELECT` on the tables to expose. Other warehouses need a small backend class like `PostgresDatabase` in `askdb/database.py`.
2. Write your metrics, dimensions and joins into a semantic model like `semantic/shop.yml` and point `SEMANTIC_MODEL` at it. This is where most of the accuracy comes from.
3. Write 30 to 50 questions your team really asks, with reference queries, into `eval/questions.json`. Keep some held out, and include follow-ups and vague questions.
4. Run the eval, read the failures, extend the catalog, repeat.

## Project layout

```
semantic/shop.yml   metrics, dimensions, joins and business rules
askdb/
  semantic.py       validates governed requests and compiles them to SQL
  agent.py          question + history -> governed request, SQL or a clarifying question -> check -> run -> repair -> summary
  guard.py          SQL safety check
  database.py       DuckDB and PostgreSQL backends behind one interface
  db.py             sample data, DuckDB connection and schema description
  llm.py            Anthropic, OpenAI and offline providers
app.py              Streamlit chat interface
mcp_server.py       MCP server with governed and guarded tools
scripts/            build the DuckDB sample, load the sample into PostgreSQL
eval/               question set, blind-run prompt and replies, live and replay graders
tests/              unit, PostgreSQL integration and adversarial tests
```

## License

MIT
