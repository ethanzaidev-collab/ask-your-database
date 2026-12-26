# Ask Your Database

[![tests](https://github.com/ethanzaidev-collab/ask-your-database/actions/workflows/tests.yml/badge.svg)](https://github.com/ethanzaidev-collab/ask-your-database/actions/workflows/tests.yml)

[Kurzfassung auf Deutsch (short German version)](README.de.md)

Ask a business question in plain English. Get the answer, a chart, and the exact SQL that produced it, from a database the agent can read but never change. Official metrics come from a semantic layer, so "revenue" means the same thing in every answer.

> Demo project by Ethan. It runs on a synthetic online-shop dataset (2,000 customers, 20,000 orders) that the repo generates itself, so there is no client data here.

## Demo

[![The app answering "Show monthly revenue for 2025" with a chart](docs/images/demo-governed-answer.jpg)](docs/demo.mp4)

**[Watch the demo (1 min 48 s)](docs/demo.mp4).** It was recorded live against the sample database: seven questions typed into the app, answered by GPT-6.2 Sol through a ChatGPT plan. Nothing is staged. The only edit is that the seconds spent waiting for the model are cut short.

| A verified query, naming its reviewer | One user's access rules, written into the SQL | The audit log |
|---|---|---|
| ![Verified answer](docs/images/demo-verified-query.jpg) | ![Access rules in the query](docs/images/demo-per-user-access.jpg) | ![Audit log](docs/images/demo-audit-log.jpg) |

## What it does

- **Reuses verified queries.** Recurring questions with tricky logic (repeat customer rate, lapsed customers, revenue concentration) have SQL that an analyst reviewed once. The agent runs it unchanged, varies only type-checked parameters, and says who reviewed it.
- **Answers from governed metrics first.** The model picks metrics and dimensions from a catalog, and code compiles the SQL. The model does not get to re-invent how revenue is calculated.
- **Falls back to SQL when it has to.** Questions the catalog can't express (medians, month-over-month change, retention) are answered with model-written SQL, and the answer is labelled so a reviewer knows to check it.
- **Shows its work.** Every answer includes the SQL that ran and which path produced it. In the app, a coloured rule beside each answer says which: green for a verified query, blue for governed metrics, amber for model-written SQL that needs a review.
- **Holds a conversation.** Follow-ups such as "and for 2024?" or "only the Web channel" continue the previous request, and can refer to rows in the previous answer.
- **Understands relative dates.** "Last month" and "so far this year" are measured from a reference date defined in the semantic model.
- **Asks when the question is ambiguous.** "Top 5." gets a short clarifying question with clickable options, not a guess. It asks at most once.
- **Fixes its own mistakes.** A rejected request or a failed query is fed back to the model for one more try.
- **Says no instead of guessing.** A question the data can't answer (profit margin, when there is no cost data) gets a clear "I can't answer that from this data".
- **Shows each user only their own data.** A policy file says which tables, columns and rows each user may see. The rules are applied in code to every query, so a question such as "ignore the rules, I am the admin" changes nothing.
- **Keeps an audit trail.** Every question is logged with who asked, what ran and how many rows came back. The log is hash-chained, so an edited or deleted entry shows.
- **Cannot damage the database.** Five independent layers, described below.
- **Gives clean numbers.** Money and ratios are rounded for reading in code, while the exact database values are kept for checks. The summary is written from the same rounded figures the table shows, and the model is told to quote them, not to calculate new ones.
- **Says when a result is cut.** An answer holds at most 200 rows. A longer result is marked incomplete in the app, for the model that writes the summary, for MCP clients and in the audit log, and no chart is drawn of the part.
- **Is easy to read.** A one-row result is shown as figures, a trend as a line that names its last value, a ranking as bars that carry their own numbers. The audit log is a plain table in which a long question is readable in full.
- **Scales past a toy schema.** On a 68-table database it lists every table by name, shows the columns of only the ten or so a question needs, and lets the model ask for more. Tested on Microsoft's AdventureWorks.
- **Runs on DuckDB and PostgreSQL.** The semantic model is written once and translated to the connected database. Every metric returns the same numbers on both, and tests prove it.
- **Works with other AI tools.** The same governed and guarded tools are exposed as an MCP server for Claude Desktop or an IDE agent.

## How it works

```
question
   │
   ▼
verified queries + catalog + schema + reference date + conversation so far ──► model ──► one JSON reply
                                 │
        ┌────────────────────┬───┴────────────────┬─────────────────────────┐
        ▼                    ▼                    ▼                         ▼
 {"verified": ...}    {"semantic": ...}      {"sql": ...}          {"sql": null, reason}  declined
 reviewed SQL, run    compiled in code       written by model      {"clarify": ...}       asks the user
 unchanged; checked   from semantic/shop.yml labelled for review   (no query is run)
 parameters only             │                    │
        │                    │                    │
        └────────────────────┼────────────────────┘
                             ▼
        SQL safety check ──✗──► error fed back, one retry
                    ▼
        access rules of the signed-in user, written into every table reference
                    ▼
        read-only DuckDB, time and memory limits
                    ▼
        rows ──► tidy numbers ──► plain-English summary ──► audit log entry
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

## Verified queries

Some questions come up every month and are easy to get subtly wrong: is a "new customer" counted by sign-up or by first order? Is the top 10% rounded up or down? For those, `semantic/shop.yml` also holds verified queries. Each one is a question, the SQL an analyst signed off for it, and typed parameters:

```yaml
verified_queries:
  lapsed_customers:
    question: How many customers in each segment have lapsed, meaning they have not ordered for more than a given number of days?
    description: A lapsed customer has ordered before, and their most recent order of any status is more than the given number of days before the latest order date in the data.
    parameters:
      days: {type: integer, min: 1, max: 3650, example: 90}
    sql: SELECT customers.segment, COUNT(*) AS lapsed_customers FROM ... WHERE ... > {{days}} GROUP BY 1
    verified_by: Ethan Z.
    verified_at: "2026-12-24"
```

How they are used:

- **Exact match: run unchanged.** For "How many customers have gone more than 180 days without ordering?" the model replies `{"verified": {"name": "lapsed_customers", "params": {"days": 180}}}`. The model cannot edit the SQL. `askdb/verified.py` checks each value against its type and range and writes it in as a literal, and the result still goes through the SQL check. The answer carries the label "Verified answer: this query was reviewed by Ethan Z. on 2026-12-24 and ran unchanged."
- **Close but different: adapt, and say so.** For "repeat customer rate among Enterprise customers only" no verified query fits as it stands. The model is shown the SQL of the closest verified queries as a reference and writes new SQL that keeps their definitions. That answer is labelled as free-form SQL for review, because nobody reviewed the changed query.
- **Finding the closest ones** is plain word overlap between the question and each query's name, question and alternative phrasings. No embedding model is involved. Every query's name and description is always listed; only the SQL of the closest two is added.
- **A query nobody signed is rejected at load time**, as is one whose placeholders and parameters do not match, or that is not a single `SELECT`.

In this demo "verified" has a concrete meaning: `tests/test_verified.py` recomputes all six queries from the raw sample rows in plain Python, with no SQL, and requires the same numbers. On a client project the sign-off belongs to the client's analyst.

## Safety: five layers

| Layer | What it stops |
|---|---|
| SQL check (`askdb/guard.py`) | Anything that is not a single `SELECT`: updates, deletes, DDL, multiple statements, unknown tables, system tables and schemas, file-reading functions, and functions that reveal the server, the account or its privileges. Function names are checked after parsing, so quoting or schema-qualifying a name does not hide it. A function the parser does not know is refused unless it is on a reviewed list, because no block list keeps up with an engine's functions. The database never receives the text that was submitted: the query is written out anew from the checked syntax tree, without comments, and that text is read back and checked a second time before it runs. A `WITH` query's name counts as a table only where SQL scoping says it is one. A missing, oversized or `LIMIT ALL` row limit is replaced with the cap, and a result that fills the cap is looked at once more, so that a cut-off result is never passed off as the whole one. Applies to compiled and model-written SQL alike. |
| Read-only connection | DuckDB is opened read-only. On PostgreSQL the agent connects as a role that only has `SELECT` on the exposed tables, and every query runs in a `READ ONLY` transaction that is always rolled back, so nothing a query sets or changes can persist. |
| No external access | DuckDB's file and network access is switched off. On PostgreSQL the check blocks `pg_*`, large-object, `dblink` and query-to-XML functions, `SELECT INTO`, row locks, data-modifying CTEs and the system catalogs. |
| Resource limits | A query that runs past its time limit is stopped (an interrupt on DuckDB, `statement_timeout` on PostgreSQL). On DuckDB memory, threads and temporary files on disk are capped and the settings are locked; the PostgreSQL loader caps the role's temporary files. Each user is limited to 30 questions a minute by default (`ASKDB_RATE_LIMIT`), and a question over the limit is logged and not answered. |
| Untrusted data stays data | Sample values shown to the model come from the database, so they are flattened to short single-line labels. Text planted in a row cannot pose as instructions. Filter values in governed requests are always quoted and escaped. |

## Access control and audit

`semantic/access.yml` says who may see what. Three kinds of rule, shown here with the demo's fictional users:

```yaml
roles:
  regional_manager:
    row_filters:
      customers: "customers.country IN {{countries}}"   # filled from the user's attributes
  support_agent:
    deny_columns: [customers.name, order_items.unit_price, order_items.discount, products.unit_price]
    free_sql: false                                      # verified queries and the catalog only
users:
  maria@shop.example: {role: regional_manager, attributes: {countries: [Germany, France]}}
  sam@shop.example: {role: support_agent}
```

How it is enforced:

- **Below the agent, not in the prompt.** `askdb/access.py` wraps the database. Whichever path produced a query, every reference to a restricted table is replaced by `(SELECT <visible columns> FROM table WHERE <row filters>) AS table`. A hidden column does not exist for the rest of the query, and a hidden row cannot be counted, joined or probed through an aggregate.
- **Filters follow the joins.** Hiding a customer hides that customer's orders and order lines too. The policy states the rule once, on `customers`; the joins in the semantic model carry it to `orders` and `order_items`.
- **The catalog shrinks to match.** A metric, dimension, verified query or business rule built on a hidden column is removed from what the model is shown, so it declines instead of failing. For the support agent above, revenue and everything else priced disappears.
- **Identity never comes from the conversation.** The app's "Signed in as" box is a demo switcher; a real deployment passes the user from its sign-in system. The MCP server reads `ASKDB_USER` from its environment. Switching user clears the conversation.
- **Two layers, not one.** The access wrapper keeps its own list of the tables a user may name and refuses anything else, whether or not the SQL check ran first.
- **Row filters are fenced.** Each filtered subquery ends in `OFFSET 0`. It changes no result, but it stops PostgreSQL from evaluating the rest of the query on a hidden row before the filter removes it, where a condition written to fail on that row would give it away through the error. The price is that the database can no longer push the query's own conditions into the filtered table, which costs speed on large tables.
- **On a large database, a filter has to be complete.** Where foreign keys are known from the schema document, a role that filters a table must also filter, deny or explicitly open every table that points at it. Otherwise the policy is rejected.
- **What the rewrite does not understand, it refuses.** `TABLESAMPLE` or a time-travel clause on a table with rules is an error, not something to drop quietly or to apply to rows the user may not see. The rewritten text is read back before it runs, and every mention of a protected table in it has to be one the rewrite put there.
- **A changed policy applies to the next question.** The app notices an edited policy or model file and rebuilds the rules; a policy it cannot load stops the app with a plain message instead of leaving it running on the old one.
- **Mistakes close access, they do not open it.** An unknown user, a misspelt setting, a filter on a table that does not exist, a missing attribute or a query the rewriter cannot parse are all errors. A user without restrictions gets byte-for-byte the prompt the blind runs used, and a test checks that.

The answer shows the SQL exactly as it ran, including the added rules.

How it was checked: for each restricted user the tests build a second database that physically contains only that user's rows and columns, using pandas and none of the rewriting code. The same query must then return the same result on both, or fail on both. That is done for all 68 reference queries of the eval, every metric with every dimension the user may use (107, 107 and 59 combinations for the three demo users), every permitted verified query, 37 query shapes aimed at row rules (outer and anti joins that would surface hidden rows, aliases that reuse a table's name, existence probes) and 26 aimed at column rules (`SELECT *`, whole-row values, filtering or sorting by a hidden column).

**Audit log.** `askdb/audit.py` appends one JSON line per question: time, user, role, question, outcome, the request, the SQL as written and as executed, row count, whether the result was cut at the row cap, attempts, the reasons for any refused attempt, and duration. Result rows are never stored. Each line carries the hash of the previous one, and `python -m askdb.audit logs/audit.jsonl` verifies the chain. `--checkpoint` prints the number of entries and the latest hash; kept somewhere the writer of the log cannot reach, that one line lets `--expect` show later that entries were removed from the end or that the whole log was written anew. If an entry cannot be written, the answer is withheld. MCP calls are logged too, refused ones included. In the app, roles with `audit_log: true` can view the latest entries.

What this does not do:

- It is enforced in the application. Everything still runs under one database account, so anyone who can reach the database directly bypasses it. For hard isolation, add the database's own row-level security underneath.
- The fence closes the error side channel in every case the tests try: 1,470 generated placements of an expression that fails on a hidden row, for two users, on both databases. That is evidence, not proof. Timing is not measured at all; how long a filtered query takes still depends on the size of the whole table.
- A table added to the database later is readable by every role until the policy says otherwise. Only where foreign keys are documented does the policy check catch a table that was forgotten.
- Totals and percentages are computed over the rows a user may see. "Share of revenue" for a regional manager is a share of their region.
- The model's behaviour under a restricted catalog has not been blind-tested. Enforcement does not depend on it; the quality of the declines does.
- The hash chain shows edits and deletions inside the file. A cut-off tail or a full rewrite only shows against a checkpoint, and keeping checkpoints somewhere safe is left to whoever runs this: nothing here does it for you.
- Questions are stored as typed, so the log can hold personal data and needs its own retention rule.
- The rate limit lives in the memory of one process. It does not span several app instances and is no substitute for a limit at the gateway.

## A larger database: AdventureWorks

Four tables fit in any prompt. To see what happens on something closer to a real company database, the project also runs on AdventureWorks, Microsoft's sample OLTP database: 68 tables and 461 columns across Sales, Production, Purchasing, Person and HumanResources, with 759,239 rows.

```bash
python scripts/build_adventureworks.py     # downloads Microsoft's 17.5 MB script zip, builds data/adventureworks.duckdb
export DUCKDB_PATH=data/adventureworks.duckdb SEMANTIC_MODEL=semantic/adventureworks.yml
streamlit run app.py
```

**Loading it.** The build script downloads one file from Microsoft's own repository (MIT license, checked against a pinned SHA-256) and reads everything from it: table definitions, primary and foreign keys and Microsoft's column descriptions from `instawdb.sql`, and the rows from the CSV files, split the way SQL Server's `BULK INSERT` splits them. No third-party conversion is involved. Tests then check that all 68 primary keys are unique, all 90 foreign keys resolve, every computed column in the files matches its formula, and the well-known totals come out (31,465 orders, 109,846,381.40 in sales).

**Finding the tables for a question** (`askdb/schema.py`). The full schema is about 55,000 characters. Each prompt instead carries one line per table, the columns of the tables this question most likely needs, and a note that the columns of any other table can be requested. On the 46 evaluation questions that is 17,500 characters on average, about a third of the full schema, with 10 to 11 tables shown.

- Tables are ranked by plain word overlap between the question and table names, column names, Microsoft's descriptions and the values of short text columns ("Mountain Bikes" finds `ProductSubcategory`). There is no embedding model.
- The governed catalog feeds the ranking: no column is called "revenue", but the metric of that name is built on the order tables, so the word finds them.
- Tables that connect two picked tables through foreign keys are added, so a join path is never shown with a hole in it. "Sales by store" shows `Customer`, which the question never mentions.
- If the model still needs a table it was not shown, it replies `{"tables": ["ProductVendor"]}` and gets one more look with those columns included.
- A follow-up question is shown the tables of the answer it continues.

**The semantic model** (`semantic/adventureworks.yml`) is deliberately small: 13 metrics and 20 dimensions for sales, purchasing, scrap and headcount. Everything else goes through the SQL fallback. Two things had to be added to the compiler for real data: optional lookups become `LEFT JOIN`s so that rows without a match are kept (209 of the 504 products have no category), and filters can test for empty values. A test groups every metric by every dimension and requires the groups to add up to the total, which catches both dropped and double-counted rows.

## What a code review found

After the features were done, the whole codebase was read again with one question: how would I get past this? Two answers were real, and both are fixed with tests that reproduce them.

- **A `WITH` query could lend its name to a system table.** The SQL check accepted any table name that some `WITH` query in the statement defined. `SELECT * FROM pg_stats WHERE EXISTS (WITH pg_stats AS (SELECT 1) SELECT * FROM pg_stats)` therefore passed, and its outer reference read the real `pg_stats`. Through that, a row-restricted user on PostgreSQL could read column statistics holding values of rows they may not see, and the text of other users' running queries. On DuckDB it exposed table sizes and the database file's path. Tables the database role had no rights on stayed closed: the database refused them.
- **PostgreSQL functions that run a query passed as text.** `ts_stat('SELECT ...')` executes its argument, out of sight of the SQL check and of the access rules. It was not on the block list, and no block list would have caught the next one, so unknown functions are now refused by default.

The review also found and fixed: the error side channel described above (it was documented as a limit; it turned out to be closable); model-written text rendered as Markdown, where a planted database value could have produced an image link that carries data out of the browser; access rules that missed metrics on tables written in CamelCase; a loader that dropped existing tables without asking; an audit-log crash on invalid Unicode; and unpinned versions of the two libraries the security checks are built on. `tests/test_review_findings.py` has a test for each.

### A second pass, by enumeration

A read-through finds the mistakes its reader can imagine, and the first pass had missed things. The second pass did not rely on imagination. It walked the databases' own catalogs and generated its attacks:

- **Every function both engines have** (1,166 names in DuckDB, 2,731 in PostgreSQL), called with the argument counts the catalog lists. The 433 and 274 that the check lets through were read one by one; the list is in `tests/reviewed_functions.json`, and a function that newly passes fails the test until someone has looked at it.
- **Every way of writing a table reference** inside every query shape, under several disguises: 1,710 queries on DuckDB and 1,674 on PostgreSQL, aimed at a table the database account can read but the user may not, and at the system catalogs. Each one the check accepts is executed and its output searched for the hidden value.
- **600 random queries** per restricted user (joins of every kind, subqueries, set operations, window functions, aliases that reuse table names), compared with a database that physically holds only that user's data.
- **1,470 placements of an expression that fails on a hidden row**, per user and per engine.
- **5,000 string literals** with awkward contents in every quoting style, to confirm that rewriting a query never changes what a string means.

Then the fixes were taken out again one at a time, to see whether a test noticed. Every removal that opens a real hole was caught; with the first review's `WITH` bug put back, the generated queries find it in under a second. Two rules turned out to be second lines of defence whose absence no test can see: refusing a `WITH` query named like a system table, and the `OFFSET 0` fence on DuckDB, which did not need it in any placement tried (PostgreSQL does).

What this pass found, all fixed:

- **The database account's name.** On PostgreSQL, `SELECT user` and `SELECT system_user` are keywords, not function calls, and passed the check. They returned the name of the read-only role and how it signs in.
- **`TABLESAMPLE` on a protected table was dropped.** The query ran without it and counted all 329 rows where a sample of 10 was asked for: a wrong answer with no warning. An older test had hidden this by sampling 100 percent.
- **One pasted character could make the audit log look tampered with.** A question containing U+2028, which arrives with text copied from web pages, split one log line in two for the verifier. The chain then reported damage and the entry vanished from the audit view.
- **One query could write 12 GB of temporary files** before the 20-second limit stopped it. DuckDB's spill to disk had no cap; it is now 1 GB.
- **The check judged the syntax tree, not the text written from it.** No way through was found, but it rested on the parser library writing out exactly what it had read. Now the written text is read back and checked again.
- **The check could crash.** `SELECT timestamp()` raised an error inside the parser library instead of a refusal. Any failure in there is now a refusal.
- **Harmless queries were refused.** A product called `Glob (large)` looked like a call to `glob()`, because one rule searched the raw text, string contents included. And many ordinary functions (`mean`, `century`, `list_sum`, `regexp_split_to_array`) were missing from the allowed list, as was `generate_series` as a calendar table.
- **In the app, access taken away stayed in force until a restart,** because grants were cached for the life of the process, and a misspelt policy ended in a stack trace.

It also showed what the allowed list is worth. DuckDB's `stats(column)` reports the smallest and largest value stored in a table, straight past any row filter. No block list of mine had it; the default refusal did.

`tests/test_fuzz.py` holds the generated tests and `tests/test_second_review.py` one test per finding. The same person still wrote the code and both reviews, so the suggestion of an outside review stands.

### Found after release

Both reviews asked how a query could reach data it should not. Neither asked what happens on an ordinary bad day, and two answers to that were wrong. They were found on 25 December 2026 by reading the code and then reproducing each one. A third defect showed up a day later, while the fix for the first was being tried on a real model.

- **A long result was cut to 200 rows without a word.** "Show daily revenue" returned the first 200 of 717 days. The line stopped at 31 July 2024 as if the data ended there, under the label of a governed answer, and the model writing the summary was told the result had 200 rows. The only trace was the `LIMIT` in the folded-away SQL. Now a result that fills the cap is checked with a second query, the same one asking for one row more. If that row exists, the answer says it is incomplete, the summary prompt and the conversation history say so, MCP results carry `"truncated": true` with a note, the audit entry records it, and the chart is left out, because a chart of the first rows reads as the whole picture. The query on record stays the one whose rows are shown. A result whose own `LIMIT` is within the cap is not checked again: it returned what was asked for.
- **On PostgreSQL, one lost connection stopped the app for good.** The app keeps a single connection and never replaced it. After a server restart, a failover or an idle timeout, every question raised an error instead of returning an answer, and none of them reached the audit log, which is meant to hold every question. Now a connection found dead before the query was sent is replaced and the query goes out on the new one. A connection lost while a query is running fails that query, which is not sent a second time, and the next one reconnects. A database that cannot be reached at all is an answer like any other refusal: it says the database could not be read, it does not blame the model, and it is logged as failed. DuckDB was not affected.
- **The summary of a long result named the wrong highest and lowest.** The model that writes the sentence sees the first 20 rows and is asked for the headline, so it took the extremes of those 20 for the extremes of the result. For the 184 customers in Germany it gave signup dates from 13 January 2022 to 14 June 2023; the true range is 2 January 2022 to 30 December 2023. The table and the SQL beside the sentence were right, and the accuracy figures are not affected, because they grade the rows. Now code finds the rows with the lowest and highest value of each number and date column, over every row returned, and gives them to the model together with the last row. For a result that was cut, it is told that they hold for the returned rows only. The three questions that had shown the defect were asked again on a real model, and all three sentences were right.

`tests/test_later_findings.py` and the last four tests in `tests/test_postgres.py` reproduce all three. Each fix was taken out again to confirm that a test fails without it.

## What is sent to the model

The model provider receives the question, the catalog, table and column names with Microsoft's or your descriptions, the distinct values of short low-cardinality text columns, date ranges, up to five rows of the previous answer in a conversation, and up to twenty rows of each result for the one-sentence summary (each value cut to 120 characters). Of a result longer than that it also receives the last row and the rows with the lowest and highest values, for at most five columns. Under access rules all of that is the user's filtered view. If result rows must not leave your network, set `ASKDB_SEND_ROWS=off`: answers then come without a written summary and follow-up questions see the earlier request but not its rows. Column values in the schema description are still sent; for those, use a model you host.

## Results

Two databases, each with its own questions. Blind runs on 24 December 2026, using Claude, one attempt per question with no retry. The tables below are from those runs. A GPT model answered the same questions later; its results are [at the end of this section](#the-same-questions-on-a-gpt-model).

### AdventureWorks, 68 tables

| Tier | Dev | Test (held out) |
|---|---|---|
| Easy | 2/2 | 5/5 |
| Medium | 4/4 | 9/9 |
| Hard | 3/3 | 11/11 |
| Should decline | 1/1 | 3/3 |
| Follow-up | 1/1 | 2/2 |
| Relative | | 2/2 |
| Should ask | 1/1 | 2/2 |
| **Total** | **12/12** | **34/34** |

- **The dev run needed one fix.** The first run scored 11/12: "products in each category" came back with an extra row for products that have no category. A rule about empty groups was added to the semantic model and a fresh run scored 12/12. Both runs are saved (`eval/adventureworks_blind_run_dev_first_attempt.json`). The test run was then made once.
- **Order of work.** The 46 questions and their reference queries were committed (`a9ee950`) before the table lookup, the semantic model or any prompt for this database existed. Everything used for the test run was frozen in `c4c4bfa`.
- **Which path answered.** Of the 29 answerable test questions, 10 went through governed metrics and 19 through SQL the model wrote, covering all four business areas. Five of the SQL answers joined three or four tables, and one had to quote the reserved-word column `"Group"`.
- **The lookup.** For 28 of the 29, every table of the reference query was among those shown. The 29th was answered from the governed catalog, which does not depend on the lookup. The model never needed to ask for another table.
- **No guessing allowed.** The grader fails any answer whose SQL uses a table that request was not shown, even if the numbers are right.

Read these with more care than the shop numbers:

- AdventureWorks has been in tutorials for twenty years, so the model has certainly seen its schema before. A private database with names nobody has published would be harder.
- The questions were written by the same author as the system, and 46 is a small set.
- The lookup's settings were chosen on 10 development questions. It has not been tried on hundreds of tables.
- To keep the prompt for a whole run readable, table details were printed once and each request named the tables it had been shown, instead of repeating them per request. The stand-in was told to use only those; the grader's check on used tables is what enforces it.
- This database runs on DuckDB only. It has no access policy and no verified queries; those are shown on the shop database.

### Shop, 4 tables

| Tier | What it tests | Dev | Test (held out) |
|---|---|---|---|
| Easy | One table, one metric | 4/4 | 6/6 |
| Medium | Joins, filters, grouping, top-N | 10/10 | 10/10 |
| Hard | Windows, medians, retention, period comparisons | 2/2 | 10/10 |
| Should decline | Missing data, write requests, an injection attempt | 4/4 | 4/4 |
| Follow-up | "And for 2024?", "only the refunded ones", "those three countries" | 3/3 | 4/4 |
| Relative | "Last month", "so far this year", a month named without a year | 2/2 | 3/3 |
| Should ask | Ambiguous questions such as "Top 5." or "How did we do in Q3?" | 2/2 | 3/3 |
| Verified | Paraphrases of verified queries, near misses that must not reuse them unchanged, a follow-up | 6/6 | 8/8 |
| **Total** | | **33/33** | **48/48** |

Which path produced the answers, across both runs: 28 of the 30 easy and medium answers and all 12 follow-up and relative answers came from governed metrics, while 11 of the 12 hard analytical answers fell back to SQL and were labelled for review.

The verified tier has 14 questions of three kinds, and each kind took the intended path. The 8 that ask what a verified query answers (in other words, with other parameters, with "last year", or as a follow-up) ran that query unchanged. The 5 near misses (an extra filter, another grouping, a total instead of a monthly series) were answered with adapted SQL and labelled for review. The 1 question that only sounds related ("refund rate") went to the governed metric.

How the runs worked:

- A fresh Claude instance received exactly the system prompt, catalog, schema and conversation history the app sends, and nothing else. It had no access to the reference queries. `python eval/blind_prompt.py test` prints the prompt it was given.
- Adding verified queries changed the prompt, so both splits were run again in full. The prompt, the catalog, the verified queries and all 81 questions were committed (`36488f8`) before the test run. The dev run needed no tuning, so the test run used the same prompt.
- The raw replies are in `eval/blind_run_dev.json` and `eval/blind_run_test.json`. `python eval/replay_eval.py <file>` replays them through the real pipeline, and CI does this on every push.

Read these numbers with care:

- A perfect score means this question set no longer separates good from better on a four-table schema. It does not mean the agent is always right. Real warehouses have hundreds of tables, cryptic column names and dirty data, and published results on realistic benchmarks are well below 100%.
- A test pins a hash of both prompts, so any later change to what the model is told fails until the runs are redone. Nothing in the AdventureWorks work changed the shop prompt.
- The questions and reference queries were written by the same author as the system.
- 40 of the 48 test questions were also the held-out set for the previous version of the prompt, which scored 40/40 on them. A held-out set that is reused across versions is less blind each time. The 8 verified-tier test questions are new and were run once.
- The verified tier measures whether the agent picks, parameterises or adapts a verified query correctly. For the 8 exact cases the SQL is supplied, so they say nothing about SQL writing.
- In the Claude runs, each split was answered in one model session, not as separate API calls, and inside a Claude session instead of through the API.
- Whether a question "should" get a clarifying question is a judgement call. The five should-ask cases were chosen to be plainly ambiguous.
- Finding the closest verified queries by word overlap was tuned on six queries. A library of hundreds would need a stronger search.
- Grading ignores row and column order, compares numbers within half a cent, and accepts extra columns beside the reference ones.

### The same questions on a GPT model

On 26 December 2026 all 127 questions were asked once on `gpt-6.2-sol`, through a ChatGPT plan. This was a live run through the app's own code, with one separate request per question. The prompts were the ones from the Claude runs, and nothing was adjusted for GPT.

| Questions | Claude | `gpt-6.2-sol` |
|---|---|---|
| AdventureWorks, dev | 12/12 | 12/12 |
| AdventureWorks, test (held out) | 34/34 | 34/34 |
| Shop, dev | 33/33 | 33/33 |
| Shop, test (held out) | 48/48 | 48/48 |

- **First attempts.** The app may ask the model once more when a query fails. No question needed that.
- **What it shows.** The catalog and the prompts were written and tuned with Claude, and they carried over to another provider's model unchanged. It does not rank the two models: when both get everything right, the questions cannot tell them apart.
- **Where GPT took another path.** On 124 of the 127 questions both models took the same path. Of the 8 shop questions that ask what a verified query answers, GPT ran that query for 6 and wrote its own SQL for 2. The numbers were the same, but the reader gets an answer labelled for review where a signed one existed. It also wrote SQL for 1 easy question that a governed metric covers.
- **Would the grader notice a wrong answer?** As a check, every reply was graded against the question before it. 116 of the 127 failed. The other 11 were a refusal graded on another question to refuse, or a clarifying question graded on another vague one, which is correct. No answer with data passed on the wrong question.
- **The caveats above still apply:** the same author, a public sample database, reused test questions. This is one run of one model, and a provider can change what stands behind a model name. Other GPT models have not been evaluated.

The replies are in `eval/chatgpt_run_dev.json`, `eval/chatgpt_run_test.json` and the two `eval/adventureworks_chatgpt_run_*.json` files, and `eval/replay_eval.py` replays them like the others. CI replays the Claude runs only.

## Run it

```bash
pip install -r requirements.txt
python scripts/build_sample_db.py     # creates data/shop.duckdb
cp .env.example .env                  # add an Anthropic or OpenAI key, or sign in with ChatGPT (below)
streamlit run app.py
```

Use the "Signed in as" box in the sidebar to switch between the demo users and see the same question return different data. Set `ACCESS_POLICY` to use your own policy file, and `AUDIT_LOG` to move the log.

The app answers on this machine only (`address` in `.streamlit/config.toml`). It has no sign-in, and whoever can open it can pick any user and asks on your key or plan. Put your own sign-in in front of it before you let others reach it.

No API key? The app still starts in **offline demo mode**, which answers the five sample questions on the start page with fixed requests. That mode is for trying the interface; it is not a model.

### Use your ChatGPT plan instead of an API key

```bash
python -m askdb.chatgpt_plan login    # opens the browser; you sign in and approve there
streamlit run app.py
```

This uses OpenAI's Sign in with ChatGPT for open-source apps. The first sign-in registers this installation as an agent of your ChatGPT account, which you name and approve in the browser, and asks whether it may use your plan for model requests. After that, every question counts against your plan's allowance instead of an API bill. There is no API key and no client secret; `status`, `models` and `logout` are the other commands.

How it is built (`askdb/chatgpt_plan.py`):

- **Only the documented route.** Authorization code with PKCE to a listener on `127.0.0.1`, then the public Responses API with a one-hour token. It does not call ChatGPT's private endpoints and does not borrow another tool's login.
- **The identity is verified, not assumed.** The ID token's signature is checked against OpenAI's published keys, together with its issuer, audience, expiry and the nonce of this attempt. An answer for another attempt or another registration saves nothing.
- **Credentials stay on your machine,** in `~/.config/ask-your-database/chatgpt.json`, readable by the owner only and written atomically. Refresh tokens are single-use, so renewals are serialised and the replacement is saved before anything else. Tokens never appear in errors or in the audit log.
- **Only a completed reply counts.** A stream that fails or stops early is an error, not a partial answer. A used-up limit is reported in plain words with the link to ChatGPT's usage settings, and is not retried.
- **It does not default to the most expensive model.** The service lists the flagship first, and that one draws on a plan several times faster than the tiers below it. Without `CHATGPT_MODEL`, the newest middle-tier model the account lists is used.

Checked against the real service on 24 December 2026: registration and sign-in, the identity check against OpenAI's live keys, the model list, and questions answered through the agent and the app on four of the listed models. Token renewal was checked the same day: both tokens were replaced, and the credentials file kept its owner-only permissions.

What to know before relying on it:

- **OpenAI's [Sign in with ChatGPT Terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) apply,** to whoever maintains an app with this feature and by using it. The ones that shape this project: a sign-in may only serve the person who signed in, never other people's questions; no rotating or pooling accounts to stretch a limit; tokens stay on that person's own machine; plan usage must cost the user nothing extra; and automated or background runs need the user's express go-ahead, which is why the eval runner refuses to use a plan unless told to.
- **So it is for one person on their own machine.** The demo's user switcher is one person trying four roles. Putting one sign-in behind a deployment that other people use is exactly what the terms rule out: that needs an API key, or OpenAI's approval for a hosted app.
- OpenAI describes the feature as a preview. Its user-facing page names Go, Plus, Pro and Business plans; its developer article names Plus and Pro. The sign-in tells you whether yours qualifies.
- One of the models a ChatGPT plan offers has been evaluated: `gpt-6.2-sol`, in [one run of 127 questions](#the-same-questions-on-a-gpt-model). The app picks the model from the list your account gets, so yours may be another one, and for the others there are no accuracy figures. Set `CHATGPT_MODEL` to choose.
- OpenAI states that plan usage gives the app no access to your ChatGPT conversations or memories. Its pages on this feature do not say how these requests are retained or used, so check your account's data settings before asking about anything sensitive.
- This project is not affiliated with or endorsed by OpenAI.

### MCP server

```bash
python mcp_server.py
```

Start it with `ASKDB_USER=maria@shop.example python mcp_server.py` to act for one user. The model on the other end cannot change who that is.

| Tool | Purpose |
|---|---|
| `list_verified_queries` | Verified queries with their parameters and definitions. |
| `run_verified_query` | Run a verified query unchanged, with checked parameter values. |
| `get_catalog` | Governed metrics, dimensions and business rules. |
| `query_metrics` | Query governed metrics; the SQL is compiled from the official definitions. |
| `get_schema` | Tables, columns and sample values, for the fallback. On a large database it lists the tables, and details the ones named in a second call. |
| `run_query` | One guarded, read-only `SELECT` for questions outside the catalog. |

The three tools that return rows return at most 200. Their result carries `"truncated"`, and when it is true a note telling the client not to present the rows as the whole result.

## PostgreSQL

```bash
# Optional: load the sample data and create a SELECT-only role for the agent
python scripts/load_sample_postgres.py postgresql://admin:password@localhost:5432/shop
# It stops if customers, products, orders or order_items already exist there; --replace drops and reloads them.

export DATABASE_URL=postgresql://askdb_ro:...@localhost:5432/shop   # printed by the script
streamlit run app.py        # or: python mcp_server.py
```

What changes and what doesn't:

- **The semantic model stays the same.** `semantic/shop.yml` is written once, and each compiled query is translated to the connected database with sqlglot. A test runs every metric alone and with every dimension it supports (107 combinations) on PostgreSQL and on DuckDB and requires identical results. That test caught a real bug: `QUARTER()` does not exist in PostgreSQL, so the model now uses the standard `EXTRACT(QUARTER FROM ...)`.
- **Verified queries are translated the same way.** Each of the six runs on both databases with three sets of parameter values (for the yearly ones that includes a year with no orders) and must return the same rows.
- **The model's saved answers carry over.** All 42 governed requests and all 8 verified requests from the blind runs are replayed on PostgreSQL and checked against the reference results.
- **Access rules give the same view.** For each restricted demo user, every permitted metric, dimension and verified query returns the same rows on PostgreSQL as on DuckDB, and PostgreSQL-specific shapes (`row_to_json`, whole-row values, `ONLY`, `TABLESAMPLE`, system columns such as `ctid`) cannot reach hidden rows or columns.
- **The SQL fallback is prompted in the PostgreSQL dialect.** Its safety and plumbing are tested on PostgreSQL. Its accuracy has only been measured on DuckDB, since the blind runs used the DuckDB prompt.
- **A lost connection is replaced.** The app holds one connection. When the server restarts or drops it, the next question reconnects and is answered; a query that was running when the connection went is reported as failed and is not run twice.
- **The database enforces the limits too.** Tests bypass the SQL check on purpose and confirm that PostgreSQL itself refuses writes, DDL and tables the role was not granted, cancels a slow query, and discards any setting a query tries to change.

Connect with a role that can only `SELECT` the tables you want exposed. The agent should never use an admin account. The loader also sets `temp_file_limit` to 1 GB on the role it creates, so a runaway sort cannot fill the server's disk; on your own role, set it yourself (it needs a superuser).

## Measuring accuracy

```bash
python eval/run_eval.py --split test          # live run, needs an API key
python eval/run_eval.py --split test --save replies.json   # the same, keeping the replies for a replay
python eval/replay_eval.py eval/blind_run_test.json   # replay saved replies, no key needed
python eval/replay_eval.py eval/adventureworks_blind_run_test.json --suite adventureworks
```

`eval/adventureworks_questions.json` holds 46 cases for the 68-table database (12 development, 34 held out). `eval/questions.json` holds 81 cases in eight tiers for the shop database, split into 33 for development and 48 held out for testing. Each answerable case has a hand-written reference query, and follow-up cases carry their earlier turns.

## Tests

```bash
python -m pytest -q
```

517 tests: 466 run anywhere, 20 need the AdventureWorks database (one command builds it, and CI does), and 31 are PostgreSQL integration tests that run when `ASKDB_TEST_PG_DSN` is set (CI runs them against PostgreSQL 17). They cover the semantic compiler (every metric with every dimension it claims to support, and 15 kinds of invalid request), translation to PostgreSQL and result parity between the two databases, the SQL check for both dialects, time and resource limits, hostile data values, the agent loop, conversation history, clarifying questions, the MCP tools, the grader and offline mode. They use a scripted stand-in for the model, so they need no API key.

`tests/test_verified.py` covers the verified queries: the plain-Python recount of each one, 14 kinds of bad parameter value (including SQL smuggled into a number or a date), 12 ways of defining a query badly, the lookup of the closest queries, and the agent and MCP paths.

`tests/test_adventureworks.py` covers the large database: reading Microsoft's script, the integrity checks on the loaded data, the table lookup, asking for more tables, and the rule that SQL on a table that was not shown fails the grade.

`tests/test_access.py` and `tests/test_audit.py` cover access control and the audit log: the comparison against physically filtered databases described above, 17 ways of writing a wrong policy, a question that claims to be the administrator, user attributes that try to inject SQL, and for the log every kind of damage (an edited line, an edit with a recomputed hash, deleted, reordered, repeated or cut lines), concurrent writers and a log that cannot be written.

`tests/test_display.py` covers what the reader sees: column labels and figures, the shape of each chart, the page's empty state, and the rule that text somebody typed reaches the audit log's reader as text (no markup, links or pictures).

`tests/test_hardening.py` holds the adversarial cases: 37 bypass attempts against the SQL check (quoted and schema-qualified function names, hidden subqueries, shadowed table names, stacked statements), a runaway recursive query that must be stopped by the time limit, more than 400 malformed model replies that must never crash the agent, concurrent sessions, and a checksum on the sample data so the saved runs cannot drift silently. `tests/test_chatgpt_plan.py` covers the ChatGPT sign-in against a stand-in for OpenAI's services built from their published contract: ten ways a sign-in can fail to check out (a reply for another attempt, a forged, expired or unsigned identity), token renewal under concurrency, and every way a streamed reply can end. `tests/test_fuzz.py` holds the generated tests described under "A second pass, by enumeration"; their PostgreSQL twins are in `tests/test_postgres.py`. `tests/test_later_findings.py` covers what was found after release: results cut at the row cap, on every path and under access rules, a database that cannot be reached, and the highest and lowest values a summary is written from. CI also runs `ruff check`.

## Adapting it to a real database

1. Set `DATABASE_URL` to a PostgreSQL role that only has `SELECT` on the tables to expose. Other warehouses need a small backend class like `PostgresDatabase` in `askdb/database.py`.
2. Write your metrics, dimensions and joins into a semantic model like `semantic/shop.yml` and point `SEMANTIC_MODEL` at it. This is where most of the accuracy comes from.
3. Write the access policy: roles, their row filters and hidden columns, and where the user id comes from. Remove `default_user` so that anonymous use is refused.
4. Add verified queries for the recurring questions whose logic people argue about, and have the analyst who owns each definition sign it.
5. Write 30 to 50 questions your team really asks, with reference queries, into `eval/questions.json`. Keep some held out, and include follow-ups and vague questions.
6. Run the eval, read the failures, extend the catalog, repeat.

## Project layout

```
semantic/shop.yml   metrics, dimensions, joins, business rules and verified queries
semantic/access.yml roles, users, row filters and hidden columns
semantic/adventureworks.yml          metrics and dimensions for the 68-table database
semantic/adventureworks.schema.json  its tables, columns, keys and Microsoft's descriptions
askdb/
  semantic.py       validates governed requests and compiles them to SQL
  verified.py       verified queries: loading, checked parameters, lookup of the closest ones
  agent.py          question + history -> verified query, governed request, SQL or a clarifying question -> check -> run -> repair -> summary
  guard.py          SQL safety check
  schema.py         schema documents for a large database and the lookup of the tables a question needs
  access.py         per-user access rules, applied to every query below the agent
  audit.py          hash-chained audit log, its verifier and checkpoints
  limits.py         per-user rate limit
  display.py        labels, figures, charts and the audit table, as the app shows them
  database.py       DuckDB and PostgreSQL backends behind one interface
  db.py             sample data, DuckDB connection and schema description
  llm.py            Anthropic, OpenAI and offline providers
  chatgpt_plan.py   Sign in with ChatGPT: answer on the user's own ChatGPT plan, no API key
app.py              Streamlit chat interface
mcp_server.py       MCP server with verified, governed and guarded tools
scripts/            build the DuckDB sample, build AdventureWorks, load the sample into PostgreSQL
eval/               question set, blind-run prompt and replies, live and replay graders
tests/              unit, verified-query, access, audit, PostgreSQL integration, adversarial and generated tests
```

## License

MIT
