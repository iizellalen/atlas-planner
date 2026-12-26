---
description: Triaged mail from all your mailboxes
argument-hint: "[account label, e.g. INSA]"
---
Run `.venv/bin/python -m planner.cli inbox` (add `--account $ARGUMENTS` if a label was given).

List at most 10 emails, one line each: `[label] ⏰/⚡/ℹ️ subject — sender · due date`, deadlines first, with the email id.
End with: "`/draft ID` for a reply draft." Never send, reply or change anything.
