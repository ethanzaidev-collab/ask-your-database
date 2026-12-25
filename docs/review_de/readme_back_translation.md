# Ask Your Database

*Short version in German. The detailed English [README.md](README.md) is authoritative.*

Ask a business question in normal English. You receive the answer, a chart and exactly the SQL that was executed for it. The agent can read the database, but never change it. Important metrics come from a semantic layer, so that "revenue" means the same thing in every answer.

*This is a personal demo project with synthetic data.* It runs on the data of an invented online shop (2,000 customers, 20,000 orders), which the code in this repository generates itself. Customer data from clients is not included.

In client projects the project language is English. I can also deliver written documents in German.

## Demo

[![The application answers "Show monthly revenue for 2025" with a chart](docs/images/demo-governed-answer.jpg)](docs/demo.de.mp4)

**[Watch the demo (1 min 48 s)](docs/demo.de.mp4).** Recorded live with the sample database: seven questions, typed into the application and answered by GPT-6.2 Sol via a ChatGPT subscription. Nothing is staged. The only edit: the waiting times for the model are shortened. The subtitles are in German, the user interface and the questions are in English. There is also the [English version](docs/demo.mp4).

| An approved query with the name of the reviewer | A user's access rules, written into the SQL | The log |
|---|---|---|
| ![Answer from an approved query](docs/images/demo-verified-query.jpg) | ![Access rules in the query](docs/images/demo-per-user-access.jpg) | ![Log](docs/images/demo-audit-log.jpg) |

## What the agent does

- **Uses approved queries.** For recurring questions with tricky logic, such as the repeat purchase rate, there is SQL that an analyst has reviewed once. The agent executes it unchanged, inserts only checked parameters [ambiguous: "geprüfte Parameter" can mean parameters that are validated at run time or parameters that were reviewed beforehand] and names the reviewer.
- **Answers first with centrally defined metrics.** The model selects metrics and dimensions from a catalog; the code generates the SQL from them. How revenue is calculated is not determined by the model.
- **Falls back on its own SQL only when needed.** What the catalog cannot express, the model answers with SQL it writes itself. The answer is then flagged for review.
- **Shows where the answer comes from.** Every answer contains the executed SQL and the route by which it came about.
- **Understands follow-up questions and relative time references,** for example "and for 2024?" or "last month".
- **Asks back when a question is ambiguous,** and does so at most once.
- **Declines instead of guessing.** A question that cannot be answered from the data, such as one about the gross margin without cost data, gets a clear refusal.
- **Shows each user only their data.** A policy file specifies who sees which tables, columns and rows. The code applies the rules to every query. A question like "ignore the rules, I am the admin" changes nothing about that.
- **Keeps a log.** It records who asked, what was executed and how many rows came back. The entries are chained with hash values so that changes and deletions are noticed.
- **Cannot damage the database.** Five mutually independent layers of protection ensure this: SQL check, connection with read-only access, no access to files and network, limits on time and memory, and data values are never treated as an instruction.
- **Says when a result is cut off.** An answer contains at most 200 rows. A longer result is marked as incomplete.
- **Copes with larger databases.** With 68 tables, the model sees all table names, but only the columns of the roughly ten tables that a question needs. This was tested with AdventureWorks from Microsoft.
- **Runs with DuckDB and PostgreSQL.** The semantic model is written once. Tests prove that every metric delivers the same numbers on both databases.
- **Works together with other AI tools.** The same functions are available as an MCP server.

In more detail in English: [How it works](README.md#how-it-works), [Safety](README.md#safety-five-layers), [Access control and audit](README.md#access-control-and-audit), [What a code review found](README.md#what-a-code-review-found) and [What is sent to the model](README.md#what-is-sent-to-the-model).

## Results

Two databases, each with its own questions. Blind tests on 24 December 2026 with Claude, one attempt per question, without repetition.

### AdventureWorks, 68 tables

| Level | Development | Test (held separate) |
|---|---|---|
| Easy | 2/2 | 5/5 |
| Medium | 4/4 | 9/9 |
| Hard | 3/3 | 11/11 |
| Should decline | 1/1 | 3/3 |
| Follow-up question | 1/1 | 2/2 |
| Relative time reference | | 2/2 |
| Should ask back | 1/1 | 2/2 |
| **Total** | **12/12** | **34/34** |

- **The development run needed one correction.** The first run achieved 11/12: the answer to "products in each category" contained an additional row for products without a category. The semantic model was given a rule for empty groups [ambiguous: "leere Gruppen" can mean groups with an empty/missing group value or groups without members; the context suggests the former], and a new run achieved 12/12. Both runs are saved (`eval/adventureworks_blind_run_dev_first_attempt.json`). After that, the test run was carried out once.
- **By which route the answers were given.** Of the 29 answerable test questions, 10 ran via centrally defined metrics and 19 via SQL that the model wrote. All four business areas were included [ambiguous: it is not clear whether this refers to all 29 questions, or only to the 10 or the 19]. Five of the SQL answers joined three or four tables, and one had to put the column `"Group"` in quotation marks because the name is a reserved word.
- **The table search.** For 28 of the 29 questions, all tables of the reference query were among those shown. The 29th was answered from the metrics catalog, which does not depend on the search. The model never had to request a further table.
- **Guessing does not count.** The scoring rates as wrong every answer whose SQL uses a table that was not shown for that question, even if the numbers are right.

### Shop, 4 tables

| Level | What is tested | Development | Test (held separate) |
|---|---|---|---|
| Easy | One table, one metric | 4/4 | 6/6 |
| Medium | Joins, filters, grouping, rankings | 10/10 | 10/10 |
| Hard | Window functions, medians, customer retention, period comparisons | 2/2 | 10/10 |
| Should decline | Missing data, write attempts, one injection attempt | 4/4 | 4/4 |
| Follow-up question | "And for 2024?", "only the refunded ones", "those three countries" | 3/3 | 4/4 |
| Relative time reference | "Last month", "so far this year", a month without a year | 2/2 | 3/3 |
| Should ask back | Ambiguous questions such as "Top 5." or "How did we do in Q3?" | 2/2 | 3/3 |
| Approved query | Rephrasings, near misses that must not run unchanged, one follow-up question | 6/6 | 8/8 |
| **Total** | | **33/33** | **48/48** |

By which route the answers were given, across both runs: 28 of the 30 easy and medium answers and all 12 answers to follow-up questions and relative time references came from centrally defined metrics. 11 of the 12 hard analytical answers fell back on SQL and were flagged for review.

The level with the approved queries has 14 questions of three kinds, and each kind took the intended route. The 8 questions that want exactly what an approved query answers executed that query unchanged. The 5 near misses were answered with adapted SQL and flagged for review. The 1 question that only sounds similar ("refund rate") went to the centrally defined metric.

**How it was measured.** A new Claude session received exactly the prompt, the catalog, the schema and the conversation history that the application sends, and nothing else. It did not see the reference queries. The raw answers of the model are saved and are sent through the real processing on every push. How these numbers are to be interpreted is stated under [Known limitations](#bekannte-grenzen).

How to reproduce the numbers is stated in the English README under [Measuring accuracy](README.md#measuring-accuracy).

## Getting started

```bash
pip install -r requirements.txt
python scripts/build_sample_db.py     # creates data/shop.duckdb
cp .env.example .env                  # add an Anthropic or OpenAI key, or sign in with ChatGPT (below)
streamlit run app.py
```

Without an API key, the application starts in offline demo mode. It answers the five example questions of the start page with hard-coded requests [ambiguous: "fest hinterlegte Anfragen" can mean stored requests or stored queries]. In the sidebar, under "Signed in as", you switch between the demo users and see how the same question delivers different data.

Everything else is in the English README: [Run it](README.md#run-it), [PostgreSQL](README.md#postgresql), [MCP server](README.md#mcp-server) and [Adapting it to a real database](README.md#adapting-it-to-a-real-database).

## Known limitations

### Tested only with English questions

All test questions, catalogs and sample data are in English. Nothing was measured with German questions.

### Access rules and log

- The rules are enforced in the application. Everything still runs under a single database account. So anyone who reaches the database directly bypasses the rules. For a hard separation, add the database's own row-level security underneath.
- The isolation of the filters closes the side channel via error messages in every case that the tests try: 1,470 generated placements of an expression that fails on a hidden row, for two users, on both databases. This is an indication, not a proof. Run times were not measured at all. How long a filtered query takes still depends on the size of the whole table.
- A table that is added to the database later is readable for every role until the policy file says otherwise. Only where foreign keys are documented does the check of the policy file detect a forgotten table.
- Totals and shares are calculated over the rows that a user is allowed to see. For a regional manager, the "share of revenue" is a share of her region.
- How the model behaves with a restricted catalog was not tested in the blind test. The enforcement of the rules does not depend on it; the quality of the refusals does.
- The chaining shows changes and deletions within the file. A cut-off end or a completely rewritten log is noticed only in comparison with a checkpoint. Keeping checkpoints safe is the operator's job. The program does not take that on.
- Questions are saved as they were typed. The log can therefore contain personal data and needs its own rule for retention and deletion.
- The limiting of requests exists only in the memory of one process. It does not apply across several instances of the application and does not replace limiting at the gateway.

### Measurement with AdventureWorks

- AdventureWorks has been appearing in tutorials for twenty years. So the model has certainly already seen the schema. A private database with names that nobody has published would be harder.
- The questions come from the same author as the system, and 46 is few.
- The settings of the table search were chosen on the basis of 10 development questions. It was not tried out with hundreds of tables.
- So that the prompt for a whole run stays readable, the table details were output only once. Each request named the tables that had been shown to it, instead of repeating the details. The model was supposed to use only these. This is enforced by the scoring, which checks the tables used.
- This database runs only with DuckDB. For it there are neither access rules nor approved queries. Both are shown on the shop.

### Measurement with the shop

- A perfect result means that these questions, on a schema with four tables, no longer distinguish between good and better. It does not mean that the agent is always right. Real data warehouses have hundreds of tables, cryptic column names and faulty data, and published results in realistic benchmarks are far below 100%.
- A test records a hash value of both prompts. If something later changes in what the model is told, it fails until the runs are repeated. The work on AdventureWorks did not change the prompt for the shop.
- The questions and reference queries come from the same author as the system.
- 40 of the 48 test questions were already the separately held questions for the previous version of the prompt, which achieved 40/40 with them [ambiguous: "damit" can mean "with these questions" or "thereby"]. Questions that are reused across several versions are a little less blind each time. The 8 test questions on the approved queries are new and ran once.
- The level with the approved queries measures whether the agent correctly selects such a query, supplies it with parameters or adapts it. In the 8 exactly matching cases, the SQL is given. They therefore say nothing about the writing of SQL.
- Each of the runs was answered in a single model session, not with individual API calls, and in a Claude session instead of via the API.
- Whether a question "should" trigger a clarifying question is a matter of judgment. The five cases for this were chosen so that they are clearly ambiguous.
- The search for the most similar approved queries via shared words was tuned on six queries. A collection of hundreds would need a stronger search.
- The scoring ignores the order of rows and columns, compares numbers to within half a cent and accepts additional columns alongside those of the reference.

### ChatGPT subscription instead of an API key

- **OpenAI's [Sign in with ChatGPT Terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) apply,** namely to everyone who maintains an application with this function, and through use [ambiguous: "und durch die Nutzung" presumably means that the terms take effect by the act of using the function; the grammar does not say whose use]. The following are formative for this project: a sign-in may serve only the person who signed in, never the questions of others. Accounts may not be rotated or pooled in order to stretch a limit. The tokens stay on that person's computer. The use of the subscription may not cost the user anything extra. Automatic runs and runs in the background need the user's explicit consent. For this reason the measuring program refuses to use a subscription as long as one does not specifically request it.
- **So it is intended for one person on their own computer.** The switching of users in the demo is one person trying out four roles. Putting a sign-in behind an installation that others use is exactly what the terms rule out. That requires an API key or OpenAI's consent for a hosted application.
- OpenAI describes the function as a preview. The page for users names the plans Go, Plus, Pro and Business; the article for developers names Plus and Pro. Whether your plan is eligible is shown by the sign-in.
- The accuracy was measured with Claude, in blind tests within a Claude session and not via the API. No model that is reached via a ChatGPT subscription was evaluated. A dozen questions asked live were answered. That shows that the connection works, not how accurate the answers are.
- OpenAI states that the application does not gain access to your ChatGPT conversations or memories through the use of the subscription. The pages on this function do not say how these requests are retained or used. Therefore check the data settings of your account before you ask about anything confidential.
- This project is not affiliated with OpenAI and is not supported by OpenAI [ambiguous: "unterstützt" can mean supported or endorsed].

### Further limitations

- The same person wrote the code and did both reviews. The suggestion to have the code reviewed externally still stands.
- The accuracy of the SQL written by the model was measured only with DuckDB, because the blind tests used the prompt for DuckDB.
- The price of the isolated filters: the database can no longer pull the conditions of the query into the filtered table. With large tables this costs speed.
- The "Signed in as" field in the application is a switch for the demo. A real installation passes the user from its sign-in system.
- The offline demo mode serves for trying out the user interface. It is not a model.
- Even if no result rows are to go to the model (`ASKDB_SEND_ROWS=off`), column values in the description of the schema are still sent. For this, use a model that you operate yourself [ambiguous: "dafür" has no clear referent; presumably "if these values must not be sent out either"].
- Data warehouses other than DuckDB and PostgreSQL need a small backend class in `askdb/database.py`.

## License

MIT
