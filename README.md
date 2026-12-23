# Ask Your Database

[![tests](https://github.com/ethanzaidev-collab/ask-your-database/actions/workflows/tests.yml/badge.svg)](https://github.com/ethanzaidev-collab/ask-your-database/actions/workflows/tests.yml)

Ask a business question in plain English. Get the answer, a chart, and the exact SQL that produced it, from a database the agent can read but never change. Official metrics come from a semantic layer, so "revenue" means the same thing in every answer.

> Demo project by Ethan. It runs on a synthetic online-shop dataset (2,000 customers, 20,000 orders) that the repo generates itself, so there is no client data here.

## What it does

- **Answers from governed metrics first.** The model picks metrics and dimensions from a catalog, and code compiles the SQL. The model does not get to re-invent how revenue is calculated.
- **Falls back to SQL when it has to.** Questions the catalog can't express (medians, month-over-month change, retention) are answered with model-written SQL, and the answer is labelled so a reviewer knows to check it.
- **Shows its work.** Every answer includes the SQL that ran and which path produced it.
- **Fixes its own mistakes.** A rejected request or a failed query is fed back to the model for one more try.
- **Says no instead of guessing.** A question the data can't answer (profit margin, when there is no cost data) gets a clear "I can't answer that from this data".
- **Cannot damage the database.** Five independent layers, described below.
- **Gives clean numbers.** Money and ratios are rounded for reading in code, while the exact database values are kept for checks.
- **Works with other AI tools.** The same governed and guarded tools are exposed as an MCP server for Claude Desktop or an IDE agent.

## How it works

```
question
   │
   ▼
catalog + schema ──► model ──► JSON reply, one of three shapes
                                 │
        ┌────────────────────────┼─────────────────────────┐
        ▼                        ▼                         ▼
 {"semantic": ...}          {"sql": ...}          {"sql": null, reason}
 compiled in code           written by model      declined, no query
 from semantic/shop.yml     labelled for review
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
| SQL check (`askdb/guard.py`) | Anything that is not a single `SELECT`: updates, deletes, DDL, multiple statements, unknown tables, system schemas, file-reading functions. Adds a row limit. Applies to compiled and model-written SQL alike. |
| Read-only connection | The database is opened read-only, so a write would fail even if the check missed it. |
| No external access | DuckDB's file and network access is switched off for the session. |
| Resource limits | A query that runs past its time limit is stopped. Memory and threads are capped, and the session settings are locked so a query cannot lift them. |
| Untrusted data stays data | Sample values shown to the model come from the database, so they are flattened to short single-line labels. Text planted in a row cannot pose as instructions. Filter values in governed requests are always quoted and escaped. |

## Results

Blind runs on 23 December 2026, using Claude, one attempt per question with no retry:

| Split | Easy | Medium | Hard | Should decline | Total | Via governed catalog |
|---|---|---|---|---|---|---|
| Dev (20 questions) | 4/4 | 10/10 | 2/2 | 4/4 | **20/20** | 13 of 16 answers |
| Test, held out (30 questions) | 6/6 | 10/10 | 10/10 | 4/4 | **30/30** | 16 of 26 answers |

How the runs worked:

- A fresh Claude instance received exactly the system prompt, catalog and schema the app sends, and nothing else. It had no access to the reference queries.
- The prompt, the catalog and all 50 questions were committed before the test run. The dev run needed no tuning, so the test run used the same prompt.
- The raw replies are in `eval/blind_run_dev.json` and `eval/blind_run_test.json`. `python eval/replay_eval.py <file>` replays them through the real pipeline, and CI does this on every push.

Read these numbers with care:

- A perfect score means this question set no longer separates good from better on a four-table schema. It does not mean the agent is always right. Real warehouses have hundreds of tables, cryptic column names and dirty data, and published results on realistic benchmarks are well below 100%.
- The questions and reference queries were written by the same author as the system.
- Each split was answered in one model session, not as separate API calls, and inside a Claude session instead of through the API.
- Grading ignores row and column order, compares numbers within half a cent, and accepts extra columns beside the reference ones.

The useful result is the split in the last column: every easy and medium question the catalog covers went through governed metrics, and the hard analytical questions fell back to SQL and were labelled for review.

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

## Measuring accuracy

```bash
python eval/run_eval.py --split test          # live run, needs an API key
python eval/replay_eval.py eval/blind_run_test.json   # replay saved replies, no key needed
```

`eval/questions.json` holds 50 questions in four tiers (easy, medium, hard, should-decline), split into 20 for development and 30 held out for testing. Each answerable question has a hand-written reference query.

## Tests

```bash
python -m pytest -q
```

71 tests cover the semantic compiler (including every metric with every dimension it claims to support, and 15 kinds of invalid request), the SQL check, time and resource limits, hostile data values, the agent loop, the MCP tools, the grader and offline mode. They use a scripted stand-in for the model, so they need no API key.

## Adapting it to a real database

1. Point `connect_readonly` at your warehouse (Postgres, Snowflake, BigQuery) through a read-only role.
2. Write your metrics, dimensions and joins into a semantic model like `semantic/shop.yml`. This is where most of the accuracy comes from.
3. Write 30 to 50 questions your team really asks, with reference queries, into `eval/questions.json`. Keep some held out.
4. Run the eval, read the failures, extend the catalog, repeat.

## Project layout

```
semantic/shop.yml   metrics, dimensions, joins and business rules
askdb/
  semantic.py       validates governed requests and compiles them to SQL
  agent.py          question -> governed request or SQL -> check -> run -> repair -> summary
  guard.py          SQL safety check
  db.py             sample data, read-only connection, schema description
  llm.py            Anthropic, OpenAI and offline providers
app.py              Streamlit chat interface
mcp_server.py       MCP server with governed and guarded tools
eval/               question set, blind-run replies, live and replay graders
tests/              unit tests
```

## License

MIT
