Plan my next week. You are my secretary and the plan is your most important job. Follow CLAUDE.md strictly: use only `.venv/bin/python -m planner.cli`, never open data/ or .env, read mail only through `atlas mail show` / `atlas feed` (never mail the user hid, never quote it at length), never approve anything. Read `atlas memory show` first.

STEP 1 - READ (run these, do not skip any):
desk, week --next, today, tasks, courses, exams, pending-topics, debt, stats, inbox, followups.
Also run `--help` and use any other read command that helps.

STEP 2 - UNDERSTAND. Tell me in 5 lines max:
- what is fixed next week (classes, exams, appointments) and where the real free time is
- deadlines and exams in the next 14 days, and which topics still lack confidence or are waiting
- what slipped last week (carry-overs, debt) and what is stuck
- anything from mail or follow-ups that needs a task, a draft or a decision from me
- my energy and load (Garmin line in the desk if present)

STEP 3 - PROPOSE the week as a day-by-day table: time, block, subject, why this slot. Rules:
- Never overlap classes or exams, never plan inside sleep or the wind-down before bed, respect daily caps and 10 min between blocks.
- Hard deadlines first (least slack before the deadline, not just priority), then exam revision (lower confidence = more and earlier sessions, last one the day before), then important reminders / admin, then courses LAST with what's left. Keep at least one free evening.
- Put the hardest work in my high-energy windows. Keep blocks 20-60 min, one chunk of the same task per day when possible.
- Include gym at my weekly target on the lightest days, and one buffer slot for catch-up.
- If it does not fit, say exactly what does not fit and what you would drop or shrink. Do not squeeze it in.
- Compare with the week the app already generated (week --next): list only the differences and why yours is better or worse.

STEP 4 - ASK. End with at most 3 questions you need answered, and the exact list of changes you would make, each as a `propose-move` or `tasks add`. Do NOT run any change yet. Wait for my yes, then run only the ones I approve (for a whole week: `atlas week propose --json '…'`, which the planner checks). I approve the week myself in the app.

Keep every message short: numbers that matter, no JSON dumps.