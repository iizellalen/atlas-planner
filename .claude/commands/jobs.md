---
description: New job matches and application deadlines from the Jobs tab
---
Run `.venv/bin/python -m planner.cli jobs overview`.

In at most 6 lines: new matches per saved search this week, the top 3 not yet added (company, title, score, deadline),
then deadlines in the next 14 days. Point to http://localhost:8000/jobs for the rest.
Never add an offer to the user's applications unless the user asks (`atlas jobs add ID`), and never apply for the user.
