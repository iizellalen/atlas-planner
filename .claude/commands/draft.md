---
description: Show a reply draft for one email (you send it yourself)
argument-hint: "EMAIL_ID"
---
Run `.venv/bin/python -m planner.cli draft $ARGUMENTS`.

Show the recipient, the subject and the draft text so the user can copy it. Offer to rephrase it if they ask.
Never send it, and never use a mail-sending tool: the user sends every email themselves.
