# Upwork portfolio entry

The result below comes from the blind run recorded in the README. Update it if you re-run the eval with another model.

## Title

"Ask Your Database" Agent: Plain-English Questions to SQL and Charts

## Your role

AI Developer (personal demo project, built end to end)

## Description

**Problem.** Business teams wait hours or days for an analyst to answer simple data questions, and generic chatbots can't be trusted near a production database.

**Solution.** I built an agent that turns a plain-English question into SQL, runs it on a read-only connection, and returns the answer with a chart and the exact query for review. Metric definitions (for example, "revenue counts completed orders only") are set once and applied to every question. Five safety layers protect the database: a SQL check that allows a single SELECT over known tables, a read-only connection, no file or network access, time and memory limits on every query, and sanitising of data values before the model sees them. The same guarded query tool is also exposed as an MCP server for Claude Desktop and IDE agents.

**Result.** In a blind run on a fixed test set of 14 questions, the agent got 14 of 14 right on the first attempt with Claude (method and raw model replies are in the repository). It declines questions the data can't answer instead of guessing, and blocks every write attempt. 39 automated tests cover the safety check and the agent loop.

**Stack.** Python, DuckDB, sqlglot, Streamlit, MCP, Anthropic and OpenAI APIs.

This is a personal demo project on a synthetic dataset. No client data is used.

## Skills to tag

AI Agent Development, Python, SQL, Data Analysis, Large Language Model, API Integration

## Attachments

1. Cover image: screenshot of the monthly-revenue answer with the chart visible.
2. Demo video (90 seconds, see `demo_video_script.md`).
3. Link to the GitHub repository.
