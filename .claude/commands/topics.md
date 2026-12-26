---
description: Verify and rate the exam topics waiting for you, one exam at a time
---
Run `.venv/bin/python -m planner.cli pending-topics`.

If nothing is pending: run `.venv/bin/python -m planner.cli exams`. For exams with `"waiting_for_topics": true`, run `.venv/bin/python -m planner.cli exam-emails`. If an email's `extract` lists topics for one of those exams (`matched_exam_id`), propose them with `propose-topics EXAM_ID "topic 1" "topic 2" …` using the words of the extract only (never invent topics), then continue below with the new pending topics. If there's nothing to propose, say so in one line and stop.

Otherwise go through the topics **one exam at a time** (soonest exam first). For each exam, show its name and date, then list its topics numbered, each with its current status. For every topic ask me: keep / rename (give the new name) / reject, and a confidence 1–5 (1 = never seen, 5 = could teach it). I can answer for several topics at once, e.g. "1 keep 3, 2 rename Séries de Fourier 2, 3 reject".

Run the matching commands for each answer:
- keep → `keep-topic ID`, then `set-confidence ID N`
- rename → `rename-topic ID "new name"`, then `set-confidence ID N`
- reject → `reject-topic ID`

If a command returns `"ok": false`, tell me the error and ask again for that topic. Don't run any other kind of command.

At the end: a short summary (kept / renamed / rejected per exam), then run `.venv/bin/python -m planner.cli exams` and tell me which exams now have ready topics. Revision sessions are created for ready topics the next time I generate the week (lower confidence = more and earlier sessions).
