# Portfolio entry in German

German version of [upwork_portfolio_entry.md](upwork_portfolio_entry.md) for profile pages on project platforms. The results come from the blind tests described in the README. If measurements are taken again, both versions change. The terms follow the [glossary](glossary_de.md).

## Title

Ask Your Database: questions in normal English become SQL and charts

## Role

AI developer (personal demo project, implemented entirely by myself)

## Description (up to 600 characters)

A question in normal English yields the answer, a chart and the executed SQL. Metrics are centrally defined: the model selects from the catalog, the code generates the SQL. For recurring questions, SQL reviewed by analysts runs; everything else is flagged for review [ambiguous: "alles andere" literally covers everything except the analyst-reviewed SQL, so also the answers from the metrics catalog; it may be meant to cover only what is outside both]. Access rules per user, log, read-only access. PostgreSQL and DuckDB. Blind tests with Claude: 48/48 separately held questions in the demo shop, 34/34 on AdventureWorks with 68 tables. 514 automated tests. Personal demo project with synthetic data.

## Text block

**Problem.** Business departments wait hours or days until an analyst answers simple data questions. General chatbots cannot be trusted with a production database: they confidently write SQL that calculates the wrong number.

**Solution.** I built an agent that answers first with centrally defined metrics. Metrics, dimensions and joins are specified once in a semantic layer. The model selects from this catalog, and the code generates the SQL. "Revenue" therefore means the same thing in every answer. Recurring questions with tricky logic, such as about the repeat purchase rate, execute SQL that an analyst has reviewed once, and the answer names the reviewer. Questions outside of this the model answers with SQL it writes itself, and the answer is flagged for review. The agent understands follow-up questions ("and for 2024?") and relative time references and asks a short clarifying question when a question is ambiguous. Each user sees only the rows and columns that their role allows. The code writes the rules into every query, therefore no wording of a question gets past them. Every question is in a log that makes changes visible. Five layers of protection secure the database: an SQL check that allows only a single SELECT on known tables, a connection with read-only access, no access to files or network, limits on time and memory for every query, and the cleaning of data values before the model sees them. The agent runs with one semantic model on PostgreSQL and DuckDB. Tests prove that every metric delivers the same numbers on both. It is not limited to a small sample schema: on AdventureWorks from Microsoft with 68 tables, it determines which tables a question needs and shows the model only these. The same functions are available as an MCP server for Claude Desktop and agents in development environments [ambiguous: "Entwicklungsumgebungen" can mean code editors (IDEs) or development environments in general].

**Result.** In blind tests with Claude, the agent handled 33 of 33 development questions and 48 of 48 separately held test questions correctly on the first attempt in the database of the demo shop, plus 34 of 34 separately held questions on AdventureWorks with 68 tables [ambiguous: it is not entirely clear whether "on the first attempt" also covers the 34 AdventureWorks questions; the most natural reading is that it does]. The questions are distributed over eight levels: approved query, easy, medium, hard, should decline, follow-up question, relative time reference and should ask back. Most routine questions ran via centrally defined metrics, the hard analytical ones via flagged SQL. The method, the raw answers of the model and a script for reproducing the results are in the repository. 514 automated tests, including thousands of generated attacks on the security checks, run on every push.

**Technology.** Python, PostgreSQL, DuckDB, sqlglot, semantic layer in YAML, Streamlit, MCP, APIs from Anthropic and OpenAI.

This is a personal demo project with synthetic data. No customer data is used [ambiguous: "Kundendaten" can mean data of clients or data of customers]. It was tested only with English questions.

The project language is English. I can also deliver written documents in German.

## Image captions

- `docs/images/demo-governed-answer.jpg` (cover image): Revenue per month with a chart. The metric is centrally defined, the code generated the SQL.
- `docs/demo.de.mp4` (subtitles in German, user interface in English): The running application, recorded live. Only the waiting times for the model are shortened.
- `docs/images/demo-verified-query.jpg`: An approved query. The answer names the reviewer and the date of the approval.
- `docs/images/demo-per-user-access.jpg`: The same question, but only the data that this user is allowed to see. Her rules are in the executed SQL.
- `docs/images/demo-audit-log.jpg`: The log: who asked, what was executed and how many rows came back.

The names and addresses of the users in the images, such as `ana@shop.example`, are invented.

Link: https://github.com/ethanzaidev-collab/ask-your-database
