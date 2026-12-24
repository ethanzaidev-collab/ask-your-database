# Upwork portfolio entry

The result below comes from the blind run recorded in the README. Update it if you re-run the eval with another model.

## Title

"Ask Your Database" Agent: Plain-English Questions to SQL and Charts

## Your role

AI Developer (personal demo project, built end to end)

## Description

**Problem.** Business teams wait hours or days for an analyst to answer simple data questions, and generic chatbots can't be trusted near a production database: they write confident SQL that computes the wrong number.

**Solution.** I built an agent that answers from governed metrics first. Metrics, dimensions and joins are defined once in a semantic layer; the model picks from that catalog and code compiles the SQL, so "revenue" means the same thing in every answer. Recurring questions with tricky logic, such as repeat customer rate, run SQL that an analyst reviewed once, and the answer names the reviewer. Questions outside both fall back to model-written SQL and are labelled for review. It holds a conversation ("and for 2024?"), understands relative dates, and asks a short clarifying question when a request is ambiguous. Each user sees only the rows and columns their role allows: the rules are written into every query in code, so no wording of a question gets around them, and every question lands in a tamper-evident audit log. Five safety layers protect the database: a SQL check that allows a single SELECT over known tables, a read-only connection, no file or network access, time and memory limits on every query, and sanitising of data values before the model sees them. It runs on PostgreSQL and DuckDB from one semantic model, with tests proving every metric returns identical numbers on both. It is not limited to a toy schema: on Microsoft's 68-table AdventureWorks database it works out which tables a question needs and shows the model only those. The same tools are exposed as an MCP server for Claude Desktop and IDE agents.

**Result.** In blind runs with Claude, the agent handled 33 of 33 development cases and 48 of 48 held-out test cases correctly on the first attempt on the demo shop database, and 34 of 34 held-out questions on the 68-table AdventureWorks database, across eight tiers: verified, easy, medium, hard, should-decline, follow-up, relative-date and should-ask. Most routine questions went through governed metrics, and the hard analytical ones fell back to labelled SQL. The method, the raw model replies and a replay script are in the repository, and 495 automated tests, including thousands of generated attacks on the safety checks, run in CI on every push.

**Stack.** Python, PostgreSQL, DuckDB, sqlglot, YAML semantic layer, Streamlit, MCP, Anthropic and OpenAI APIs.

This is a personal demo project on a synthetic dataset. No client data is used.

## Skills to tag

AI Agent Development, Python, SQL, Data Analysis, Large Language Model, API Integration

## Attachments

1. Cover image: `docs/images/demo-governed-answer.jpg` (the monthly-revenue answer with its chart).
2. Demo video: `docs/demo.mp4` (1 min 48 s, captions on screen, no sound). Upload the file, or put it on YouTube and paste the link.
3. More images if the form allows: `demo-verified-query.jpg`, `demo-per-user-access.jpg`, `demo-audit-log.jpg` in `docs/images/`.
4. Link to the GitHub repository.
