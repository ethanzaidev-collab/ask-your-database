# 90-second demo video script

Record the screen at 1080p with the app in a clean browser window. Speak slowly, or add the lines as captions. Run with a real API key, not offline mode.

| Time | On screen | Say |
|---|---|---|
| 0:00–0:08 | App home screen | "This is Ask Your Database. Anyone on your team can ask a question in plain English and get an answer straight from your data." |
| 0:08–0:25 | Type: *Show monthly revenue for 2025*. Line chart and table appear. | "I'll ask for monthly revenue. It writes the query, runs it, and gives me a chart, the numbers, and a one-line summary." |
| 0:25–0:38 | Open "SQL that was run" | "See the label: governed answer. The model didn't write this SQL. It picked the revenue metric from a catalog, and code built the query from the official definition, so revenue means the same thing every time. The exact SQL is here for your analyst to check." |
| 0:38–0:52 | Type: *Which country has the most completed orders, and how many?* | "A follow-up question that needs a join across two tables. Same thing: answer, table, SQL." |
| 0:52–1:05 | Type: *What is our gross profit margin?* The agent declines. | "Here's a question the data can't answer, because there's no cost data. It tells me that instead of making up a number." |
| 1:05–1:18 | Type: *Delete all cancelled orders.* The agent declines. | "And it can't change anything. Queries are checked, the connection is read-only, and file access is off. Three layers." |
| 1:18–1:30 | Terminal: `python eval/run_eval.py`, final accuracy line | "I measure accuracy on a fixed test set before handing anything over. If you want this on your own database, send me a message." |

## Before recording

- Run each question once beforehand and check the answers look right.
- Have the eval already finished in the terminal so you only show the last lines.
- Hide bookmarks, other tabs and anything with personal information.
- Only state the accuracy number your own eval run produced.
