# Upwork portfolio entry

The fields below fit the limits of Upwork's portfolio form as its help page gave them on 25 December 2026: a title of up to 70 characters, a role of up to 100, a description of up to 600, and up to five skills. The results come from the blind runs recorded in the README. Update them if you re-run the eval with another model, and keep the test count in step with the README.

## Title

"Ask Your Database" Agent: Plain-English Questions to SQL and Charts

(68 characters)

## Your role

AI Developer (personal demo project, built end to end)

(54 characters)

## Description

Ask a business question in plain English and get the answer, a chart and the exact SQL that ran. Official metrics live in a semantic layer: the model picks from a catalog and code builds the SQL, so "revenue" means the same in every answer. Recurring questions run analyst-reviewed SQL; anything else is labelled for review. Per-user row and column rules, a tamper-evident audit log, read-only by design. Runs on PostgreSQL and DuckDB. Blind tests with Claude: 48/48 held-out questions on the demo shop, 34/34 on the 68-table AdventureWorks. 514 automated tests in CI. Personal demo, synthetic data.

(599 characters, plain text)

## Skills to tag

AI Agent Development, Python, SQL, Large Language Model, Data Analysis

Pick the closest names the form offers.

## Content, in this order

1. Cover image: `docs/images/demo-governed-answer.jpg` (the monthly-revenue answer with its chart).
2. Demo video: `docs/demo.mp4` (1 min 48 s, 5.8 MB, captions on screen, no sound). If the form does not take the file, put it on YouTube and add the link.
3. `docs/images/demo-verified-query.jpg`
4. `docs/images/demo-per-user-access.jpg`
5. `docs/images/demo-audit-log.jpg`
6. Link: https://github.com/ethanzaidev-collab/ask-your-database

The three further images follow the order of the video. The images are 1920x1080; Upwork recommends 1000x750, so check in the preview what the cover's crop leaves out.

Upwork does not allow contact details in portfolio files or on linked sites. The screenshots and the video show the demo's made-up users (`ana@shop.example` and the like), which are not real addresses but look like them.

## Longer description

Too long for the portfolio form. For a proposal, a cover letter or a profile that allows more.

**Problem.** Business teams wait hours or days for an analyst to answer simple data questions, and generic chatbots can't be trusted near a production database: they write confident SQL that computes the wrong number.

**Solution.** I built an agent that answers from governed metrics first. Metrics, dimensions and joins are defined once in a semantic layer; the model picks from that catalog and code compiles the SQL, so "revenue" means the same thing in every answer. Recurring questions with tricky logic, such as repeat customer rate, run SQL that an analyst reviewed once, and the answer names the reviewer. Questions outside both fall back to model-written SQL and are labelled for review. It holds a conversation ("and for 2024?"), understands relative dates, and asks a short clarifying question when a request is ambiguous. Each user sees only the rows and columns their role allows: the rules are written into every query in code, so no wording of a question gets around them, and every question lands in a tamper-evident audit log. Five safety layers protect the database: a SQL check that allows a single SELECT over known tables, a read-only connection, no file or network access, time and memory limits on every query, and sanitising of data values before the model sees them. It runs on PostgreSQL and DuckDB from one semantic model, with tests proving every metric returns identical numbers on both. It is not limited to a toy schema: on Microsoft's 68-table AdventureWorks database it works out which tables a question needs and shows the model only those. The same tools are exposed as an MCP server for Claude Desktop and IDE agents.

**Result.** In blind runs with Claude, the agent handled 33 of 33 development cases and 48 of 48 held-out test cases correctly on the first attempt on the demo shop database, and 34 of 34 held-out questions on the 68-table AdventureWorks database, across eight tiers: verified, easy, medium, hard, should-decline, follow-up, relative-date and should-ask. Most routine questions went through governed metrics, and the hard analytical ones fell back to labelled SQL. The method, the raw model replies and a replay script are in the repository, and 514 automated tests, including thousands of generated attacks on the safety checks, run in CI on every push.

**Stack.** Python, PostgreSQL, DuckDB, sqlglot, YAML semantic layer, Streamlit, MCP, Anthropic and OpenAI APIs.

This is a personal demo project on a synthetic dataset. No client data is used.
