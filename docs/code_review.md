# What a code review found

The long version of [the section in the README](../README.md#what-a-code-review-found): two reviews by the author, and what turned up after the release. All of it is fixed.

## The first pass, by reading

After the features were done, the whole codebase was read again with one question: how would I get past this? Two answers were real, and both are fixed with tests that reproduce them.

- **A `WITH` query could lend its name to a system table.** The SQL check accepted any table name that some `WITH` query in the statement defined. `SELECT * FROM pg_stats WHERE EXISTS (WITH pg_stats AS (SELECT 1) SELECT * FROM pg_stats)` therefore passed, and its outer reference read the real `pg_stats`. Through that, a row-restricted user on PostgreSQL could read column statistics holding values of rows they may not see, and the text of other users' running queries. On DuckDB it exposed table sizes and the database file's path. Tables the database role had no rights on stayed closed: the database refused them.
- **PostgreSQL functions that run a query passed as text.** `ts_stat('SELECT ...')` executes its argument, out of sight of the SQL check and of the access rules. It was not on the block list, and no block list would have caught the next one, so unknown functions are now refused by default.

The review also found and fixed: the error side channel described under [Access control and audit](../README.md#access-control-and-audit) (it was documented as a limit; it turned out to be closable); model-written text rendered as Markdown, where a planted database value could have produced an image link that carries data out of the browser; access rules that missed metrics on tables written in CamelCase; a loader that dropped existing tables without asking; an audit-log crash on invalid Unicode; and unpinned versions of the two libraries the security checks are built on. `tests/test_review_findings.py` has a test for each.

## A second pass, by enumeration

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

## Found after release

Both reviews asked how a query could reach data it should not. Neither asked what happens on an ordinary bad day, and two answers to that were wrong. They were found on 25 December 2026 by reading the code and then reproducing each one. A third defect showed up a day later, while the fix for the first was being tried on a real model.

- **A long result was cut to 200 rows without a word.** "Show daily revenue" returned the first 200 of 717 days. The line stopped at 31 July 2024 as if the data ended there, under the label of a governed answer, and the model writing the summary was told the result had 200 rows. The only trace was the `LIMIT` in the folded-away SQL. Now a result that fills the cap is checked with a second query, the same one asking for one row more. If that row exists, the answer says it is incomplete, the summary prompt and the conversation history say so, MCP results carry `"truncated": true` with a note, the audit entry records it, and the chart is left out, because a chart of the first rows reads as the whole picture. The query on record stays the one whose rows are shown. A result whose own `LIMIT` is within the cap is not checked again: it returned what was asked for.
- **On PostgreSQL, one lost connection stopped the app for good.** The app keeps a single connection and never replaced it. After a server restart, a failover or an idle timeout, every question raised an error instead of returning an answer, and none of them reached the audit log, which is meant to hold every question. Now a connection found dead before the query was sent is replaced and the query goes out on the new one. A connection lost while a query is running fails that query, which is not sent a second time, and the next one reconnects. A database that cannot be reached at all is an answer like any other refusal: it says the database could not be read, it does not blame the model, and it is logged as failed. DuckDB was not affected.
- **The summary of a long result named the wrong highest and lowest.** The model that writes the sentence sees the first 20 rows and is asked for the headline, so it took the extremes of those 20 for the extremes of the result. For the 184 customers in Germany it gave signup dates from 13 January 2022 to 14 June 2023; the true range is 2 January 2022 to 30 December 2023. The table and the SQL beside the sentence were right, and the accuracy figures are not affected, because they grade the rows. Now code finds the rows with the lowest and highest value of each number and date column, over every row returned, and gives them to the model together with the last row. For a result that was cut, it is told that they hold for the returned rows only. The three questions that had shown the defect were asked again on a real model, and all three sentences were right.

`tests/test_later_findings.py` and the last four tests in `tests/test_postgres.py` reproduce all three. Each fix was taken out again to confirm that a test fails without it.
