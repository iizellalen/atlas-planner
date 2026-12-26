---
description: Night check-in, block by block
---
Run `.venv/bin/python -m planner.cli today`.

Take today's approved blocks that have no result yet, in time order. For each one, show its time and title and ask: done / half (how much is left: 25, 50 or 75%) / missed / dropped. One block at a time.

For a revision block (its title starts with "Révision"), also ask how well I know the topic now (1–5) and add `--confidence N`.

For each answer run `.venv/bin/python -m planner.cli mark-block ID RESULT` (for half add `--left 25|50|75`). If it returns `"ok": false` (for example a big-rock block skipped without a reason), tell me the error and ask again.

At the end: one-line summary per block, then remind me that the re-plan for the rest of the week is on the Check-in page of the app (it needs my approval there).
