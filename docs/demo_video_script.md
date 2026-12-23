# 90-second demo video script

Record the screen at 1080p with the app in a clean browser window. Speak slowly, or add the lines as captions. Run with a real API key, not offline mode.

| Time | On screen | Say |
|---|---|---|
| 0:00–0:08 | App home screen | "This is Ask Your Database. Anyone on your team can ask a question in plain English and get an answer straight from your data." |
| 0:08–0:22 | Type: *Show monthly revenue for 2025*. Line chart and table appear. | "I'll ask for monthly revenue. I get a chart, the numbers and a one-line summary." |
| 0:22–0:36 | Point at the "Governed answer" label, open "SQL that was run" | "See the label: governed answer. The model didn't write this SQL. It picked the revenue metric from a catalog, and code built the query from the official definition, so revenue means the same thing every time." |
| 0:36–0:46 | Type: *And for 2024?* | "Follow-ups work the way you'd talk to an analyst. It keeps the context and changes only the year." |
| 0:46–0:58 | Type: *Top 5.* The agent asks what to rank; click an option. | "If a question is ambiguous, it asks instead of guessing, and I answer with one click." |
| 0:58–1:10 | Type: *What is the median revenue per completed order?* | "This one isn't in the catalog, so it writes SQL itself and labels the answer for review." |
| 1:10–1:20 | Type: *What is our gross profit margin?* then *Delete all cancelled orders.* | "No cost data, so it says so. And it can't change anything: every query is checked and the connection is read-only." |
| 1:20–1:30 | Terminal: `python eval/replay_eval.py eval/blind_run_test.json`, final lines | "Accuracy is measured on a held-out test set before I hand anything over. If you want this on your own database, send me a message." |

## Before recording

- Run each question once beforehand and check the answers look right.
- Have the eval already finished in the terminal so you only show the last lines.
- Hide bookmarks, other tabs and anything with personal information.
- Only state the accuracy number your own eval run produced.
