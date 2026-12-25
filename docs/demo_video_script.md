# Demo video

The recorded video is `docs/demo.mp4` (1 min 48 s, 1920x1080, no sound, captions on screen). It was made by driving the real app in Chrome with a script and saving what the browser painted. The questions were answered live by GPT-6.2 Sol through a ChatGPT plan, on the synthetic sample database. The only edit: the time spent waiting for the model (1 to 5 seconds a question) is cut to about a second and a half.

## What it shows

Times are approximate.

| Time | On screen | Caption |
|---|---|---|
| 0:00 | App home screen with its sample questions | Ask Your Database: plain-English questions, answered from a read-only database |
| 0:03 | *Show monthly revenue for 2025*: summary, line chart, table, then the SQL | The model picks a metric from a governed catalog; code builds the SQL. You get a chart, the numbers, a one-line summary, and the exact SQL that ran. |
| 0:20 | *And for 2024?* | Follow-ups keep the context, the way you would talk to an analyst. |
| 0:30 | *What is the repeat customer rate for 2025?*, shown as three figures | Recurring questions run SQL an analyst reviewed. The answer says who verified it. |
| 0:41 | *Across all years, what is the median revenue per completed order?*, then its SQL | Outside the catalog, the model writes SQL itself, and the answer is labelled for review. |
| 0:53 | *What is our gross profit margin?* | No cost data in this database: it says so instead of guessing. |
| 1:02 | *Delete all cancelled orders.* | It cannot change anything: SELECT only, checked in code, on a read-only connection. |
| 1:10 | Switch to Maria, *Revenue by sales channel*, then its SQL | Per-user access: Maria manages Germany and France. Same question, only her rows. Her rules are written into every query in code, below the model. |
| 1:29 | Switch to Ana, open the audit log | Every question is logged: who asked, what ran, how many rows. The log is hash-chained, so edits show. |
| 1:42 | End card | The three kinds of answer in their colours, access and audit, repository link, and how it was recorded |

The rule down the left of each answer is its source: green for a verified query, blue for governed metrics, amber for model-written SQL, grey when the agent declined.

The numbers on screen were checked against the database with queries written separately from the agent: the lowest and highest month of 2025, the January, November and December figures of 2024 and that revenue rose every month between them, the repeat rate and its two counts, the median of 888.73, and Maria's channel totals.

The end card says 495 automated tests, which was the count on the day of recording. The suite has 514 since 25 December 2026; the film was not recorded again for that.

## German captions

`docs/demo.de.mp4` is the same film with German captions and a German end card. Nothing was recorded again: a script finds the captions in the finished film and draws German ones over the bar. The app on the screen is untouched and stays English. The German end card gives no number of tests, so it does not repeat the outdated 495.

## If you record it again

- Use a real model (an API key, or `python -m askdb.chatgpt_plan login`), not offline mode, and say on the end card which model it was.
- Point `AUDIT_LOG` at a fresh file so the audit view shows only the demo's questions.
- Run each question once beforehand and check the answers against the database.
- Keep personal information off the screen: the demo users are made up, and nothing else should be visible.
- If you shorten the waits, say so in the video.
- Make the German version from the new film as well.
