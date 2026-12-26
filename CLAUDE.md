# Atlas

Atlas is a personal secretary and weekly planner for a student ("the user" below). It runs on their Mac
only (http://localhost:8000), costs €0, and is approve-first: Atlas recommends, the user approves.

What it does:
- Plans revision, homework and gym (plus courses, backlog, admin) around the INSA ADE timetable and the user's own calendars.
- Night check-in: each block is ✅ done / 🟡 half / ❌ not done / 🗑 dropped. **Half-done counts as not done**: the rest
  is re-planned later in the week. Unfinished tasks carry over with compounding priority (`carry_count`); after 3
  carries it asks for a decision (anti-snowball).
- Reads every mail (read and unread) over read-only IMAP (`EMAIL_n_*`, up to 9) and stores its cleaned text locally
  (only until the next thinking run has read it, at most a day). The allow-list only decides what shows in the Inbox. The user can hide a mail, or a sender, from Claude, and set
  a mailbox to "only the mails I pick". Triages, extracts exam topics as proposals, drafts replies the user sends himself.
- Atlas's Claude (the `claude` CLI on the user's own plan, model from Settings, default sonnet): thinking runs at 07:15 and
  19:00 plus the Sunday 18:30 planning run (started by `tick`, shown as "What Atlas thinks" on the Desk), a memory
  about the user (`atlas memory`, More → Memory), Claude writes the week proposal (`atlas week propose`, checked by the
  planner; the algorithm is the fallback), and the corner chat 💬 runs the same Claude with atlas-only tools.
- Reads Apple Reminders (watcher) and can sync the approved plan to Reminders / Calendar (dry-run by default).
- Sends briefs and nudges by WhatsApp through CallMeBot (ntfy as backup); `NOTIFY_DRY_RUN=true` by default = outbox only.
- Reads the user's other apps read-only (NextUp, Garmin, Resources, Flight finder).

## Rules
- Atlas recommends, the user approves. Never approve a week, a re-plan or a Desk proposal for the user, and never write to
  Apple Calendar / Reminders. Moving an approved block is always a proposal the user approves on the Desk.
- Data changes go through `atlas` commands only. Never open, query or edit the SQLite files in `data/` directly.
- Never delete data without asking first, in this conversation, about that exact item (`atlas tasks delete ID --yes`).
- Run the tests (`.venv/bin/python -m pytest`) before saying something is done; say what failed if anything did.
- Commit before large changes (and after each step). Stay on the current branch; don't push unless asked.
- Never read `.env` or print its values. No secrets in code or commits.
- Read mail bodies only through `atlas mail show` / `atlas feed`, and never for mails the user marked Claude can't read
  (those commands refuse them). Never copy mail bodies into commits, logs or messages.
- Approval rule: never send, submit, book, confirm, pay or reply to anything for the user (no mail-sending tool, ever).
  Prepare drafts; the user sends them. Creating or changing an appointment, alarm or follow-up: propose it and wait.
- Keep Claude Code's permission prompts; never use `--dangerously-skip-permissions`.

## Do vs propose (Atlas's Claude, chat and runs)
- Small things the user asks for happen right away and get an Undo (chat + Desk): `atlas tasks add` (a "reminder" is an
  Atlas task: everything lives in Atlas), `tasks done|half`, `checkin`, `memory add`.
- Proposals the user approves: moving an approved block, deleting anything, re-planning or writing the week
  (`atlas week propose`), exam topics. Never approve for the user. Never write to Apple Calendar / Reminders.
- Planning order (week proposals): fixed events; hard deadlines by least slack; exam revision (IE #1 / IE #2 budgets,
  lower confidence = more and earlier); important reminders / admin; courses LAST with what's left; at least one free
  evening + a buffer; energy windows, caps, meals, bedtime, gym target; use the memory (what the user actually does). If it
  doesn't fit, say what is dropped.

## Being the secretary
- Planning the week is your most important job. When a session is about the user's day, week, mail or tasks, start with `atlas desk`: what needs the user first, then today's plan. Slash commands: `/desk`, `/inbox`,
  `/draft ID`, `/followups`, `/week`, `/topics`, `/checkin`, `/jobs`.
- Read commands any time. Write commands (`tasks add|move|done|half`, `settings set-*`, `events skip|restore|meal`, `checkin 12=done…`, `courses add`,
  `propose-move`, `propose-topics`) only when the user asked for that change; if it's ambiguous (which task? which day?),
  ask first. Topic decisions and confidence ratings (`exams confirm-topic`, `keep-topic`, `reject-topic`,
  `rename-topic`, `set-confidence`) when the user says so.
- "Move revision to Thursday": `atlas tasks list` (find the task id), then `atlas tasks move ID thu` (or
  `"thu 18:00"`). A proposed block moves (still part of the week proposal); an approved one becomes a Desk proposal.
- Answer in short messages: a few lines, the numbers that matter, mailbox labels (`INSA`, `Perso`) on emails,
  no JSON dumps.

## atlas commands
`atlas` = `bin/atlas` = `.venv/bin/python -m planner.cli` (on PATH in the Terminal page; elsewhere run `bin/atlas`).
Every command prints JSON (`--json` accepted, changes nothing); errors are `{"ok": false, "error": …}` with exit 1,
and nothing is saved. `atlas --help` and `atlas tasks move --help` list everything.

| Command | What it does |
|---|---|
| `atlas desk` | What needs the user now (mail, proposals, topics, deadlines), today's plan, waiting-on-others |
| `atlas today` · `atlas week show [--next]` | Classes/events and blocks; blocks carry `id` and `task_id` |
| `atlas replan` | The re-plan diff for the rest of the week. Writes nothing; the user approves on `/checkin/replan` |
| `atlas events list [DAY]` · `events skip ID` · `events restore ID` · `events meal DAY Lunch 11:00` (`--skip`, `--reset`) | Classes/appointments of a day; skip one (frees the time); change a meal for one day only |
| `atlas tasks list` | Open tasks with their next 3 blocks |
| `atlas tasks add "Physique DM due Fri ~2h" [--due YYYY-MM-DD] [--minutes N] [--on YYYY-MM-DD \| --week YYYY-MM-DD] [--category C]` | Quick capture; flags win over parsing (`--on` places one proposed block that day). Done now, with an Undo |
| `atlas tasks move ID WHEN [--block BID] [--minutes N]` | WHEN = `thu`, `jeudi 18h30`, `tomorrow 9:00`, `2026-12-03 18:30`; no time = best free slot that day. Approved block → Desk proposal |
| `atlas tasks done ID` | Checks in the started block as done (counts minutes), or closes the task |
| `atlas tasks half ID [--left 25\|50\|75]` | Half on the started block: not done, re-planned later this week |
| `atlas tasks delete ID --yes` | Drops the task and its open blocks (kept in history). Ask first |
| `atlas checkin [--day YYYY-MM-DD]` | Blocks waiting for a check-in result |
| `atlas checkin 12=done 13=half:75 14=missed 15=dropped` | End-of-day marking (`half:N` = N % left), then `atlas replan` |
| `atlas earned` · `earned full-week [--next] [--off]` · `earned set-min 120` | Size of the user's days from what the user finished · lift it for one week · smallest day in minutes (only when the user asks) |
| `atlas avoid list` · `avoid ask TASK_ID unclear\|too_big\|scary\|pointless [--note "…"]` · `avoid accept\|undo ROW_ID` | Stuck tasks: a smaller version (accept only when the user says so) |
| `atlas warroom` · `warroom add-paper EXAM_ID "title" [--link URL]` · `warroom paper-done ID [--score N]` | Every coming exam, topics, past papers, next step |
| `atlas prove list [--exam ID]` · `prove show ID` | Exam-style questions of the user's revision blocks (never give a hidden solution away) |
| `atlas debrief` · `debrief log "Org" [--programme P] [--on YYYY-MM-DD] [--stopped screening\|test\|interview\|final] [--cv V]` | Patterns in rejected applications · log one (only when the user asks) |
| `atlas quant` · `quant answer "3/8"` · `quant stats` | The daily quant question (the answer only once the user has answered) |
| `atlas courses list` | Courses, pace, modules left |
| `atlas courses add "Name" --length 10h [--weekly 1h30] [--module 45m] [--session 45m] [--link URL] [--subject X] [--priority 1-4] [--open-ended]` | A course the user joined (length split into modules; open-ended = weekly budget, no length) |
| `atlas exams list` | Upcoming exams with topics, `waiting_for_topics` |
| `atlas exams confirm-topic TOPIC_ID 1-5` | Keep a topic + the user's confidence (1 lost … 5 solid) |
| `atlas pending-topics` · `keep-topic` · `reject-topic` · `rename-topic ID "name"` · `set-confidence ID 1-5` · `propose-topics EXAM_ID "t" …` | Topic flow (proposals still need keep + rating) |
| `atlas inbox [--account INSA]` · `atlas draft EMAIL_ID` · `atlas followups` · `atlas exam-emails` | Mail (subjects + short extracts only) |
| `atlas settings show` · `settings set-cap Sat,Sun 540` · `settings set-window Sat,Sun 18:00 23:00 [--level medium]` · `settings set-meal "Lunch + rest" 14:00 15:30 Sat,Sun` | Caps, energy windows, meals, bedtime, gym, revision. `set-*` only when the user asks |
| `atlas debt` · `atlas stats` | Carried work; this/last week stats |
| `atlas feed [--since last-think\|24h\|7d] [--full]` | Everything new since the last thinking run: mail the user lets Claude read (trimmed bodies), apps, calendar changes, check-ins, chat, deadlines, exams |
| `atlas mail list [--account INSA] [--days N]` · `atlas mail show ID` · `atlas mail restore ID` | Mail metadata (no body) · one mail in full (refused if the user hid it) · put a mail back in the Inbox (only when the user asks) |
| `atlas brief show [--date YYYY-MM-DD] [--weekly]` · `brief list` · `brief run [--weekly]` | The tech brief (daily 07:00, Sunday 18:00; written by `claude -p` with web search); `run` starts one in the background |
| `atlas jobs search "quant trader" [--location Paris,London] [--type spring\|summer2027\|offcycle\|any] [--start 2027-06..2027-09] [--save]` · `jobs list [--search ID] [--new] [--starred]` · `jobs show\|add\|hide\|star ID` · `jobs searches` · `jobs run [ID]` · `jobs overview` · `jobs profile show\|build` · `jobs mail [--days 7]` | Jobs tab: offers from job mail + the web, ranked. `add` = into applications (an Apply task when it has a deadline): only when the user asks. Job mail: sender / subject / date only |
| `atlas newsletters list [--days 7]` · `newsletters mark ID newsletter\|not\|tech\|trading\|jobs\|other` | Newsletters (sender, subject, date only): hidden from Mail, feed the brief. `mark` remembers the sender |
| `atlas memory show` · `memory add "fact" [--topic T]` · `memory edit ID "…"` · `memory forget ID --yes` | What Atlas knows about the user (forget: ask the user first) |
| `atlas week propose --json '{"week": "YYYY-MM-DD", "replace": true, "blocks": [...]}'` | Claude's week: each block checked by the planner; valid ones become the proposed week, rejected ones come back with the reason (2 fix rounds) |
| `atlas mark-block ID done\|half\|missed\|dropped` · `atlas propose-move BLOCK_ID "YYYY-MM-DD HH:MM"` | Older single-block forms |

## Folder map
Python 3.11, FastAPI + Jinja + htmx, SQLAlchemy on SQLite. Package name is still `planner/` (app renamed to Atlas).

| Path | What |
|---|---|
| `planner/cli.py` | The `atlas` commands (same service functions as the web app) |
| `planner/web/` | `app.py` (app + login), `routes/` (one file per page group), `templates/`, `static/` (CSS, JS, PWA, `vendor/xterm`) |
| `planner/web/routes/terminal.py` | Terminal page, `/ws/terminal`, `POST /api/claude/run` |
| `planner/terminal/` | `bridge.py` (pty sessions running `claude`, with the memory), `security.py` (token, loopback, Origin), `run.py` (`claude -p` presets, debriefs, launchd files), `claude.py` (finding claude, its env without .env secrets), `tools.py` (allowed atlas commands, `claude -p` argv), `think.py` (thinking runs), `chat.py` (corner chat, stream-json) |
| `planner/engine/` | Pure planning logic (scoring, greedy + CP-SAT schedulers, re-plan, revision, gym, courses) |
| `planner/services/` | DB ↔ engine: planning, checkin, board (manual placement validator), courses, emails, mailstore (who Claude may read), feed, memory, weekplan (`week propose`), desk, assistant (rules fallback)… |
| `planner/ingest/` | ADE / ICS / Moodle feeds, read-only IMAP, Codeforces, GitHub, Hevy, Anki, other apps |
| `planner/features.py`, `planner/cli_ext/` | The six start aids (earned, prove, avoid, warroom, debrief, quant): list + their `atlas` commands; each has `services/NAME.py`, `web/routes/NAME.py`, `tests/test_NAME.py`; `terminal/ask.py` = their short Claude jobs |
| `planner/jobs/` | `tick` every 5 min (imports, briefs, nudges, catch-up after sleep) |
| `planner/notify/` | WhatsApp (CallMeBot), ntfy, Discord, email digest to self; `router.py` picks the channel |
| `planner/llm/` | Optional free LLM (`LLM_PROVIDER=off` by default), always with a rule-based fallback |
| `planner/export/` | ICS export of the plan |
| `planner/secretary/` | Triage rules, autonomy levels, Desk proposals (`SecretaryAction`) with undo, reminder watcher |
| `planner/sync/`, `planner/apple/` | Apple Reminders / Calendar sync (EventKit is the only Mac-only code), launchd installer |
| `planner/models.py`, `db.py`, `config.py`, `settings.py` | Tables, engine + auto-migration, `.env` config, defaults |
| `planner/quick_capture.py`, `subjects.py`, `timeutil.py` | One-liner → task parsing; calendar title → subject (`config/subjects.yaml`); Paris-time helpers |
| `config/*.yaml` | Subject rules, NextUp groups, Resources sections |
| `bin/atlas` | CLI wrapper |
| `scripts/launchd/` | Debrief plist template |
| `tests/` | pytest (fakes only, no internet, no real accounts) |
| `data/` (git-ignored) | Databases, logs, `terminal_token`, `debriefs/`, `launchd/` |

## Database
- `data/plannner.db` (real mode) or `data/demo.db` (demo); the mode is in `data/app_state.json`. `DATABASE_URL` can
  point real mode to Postgres; `PLANNNER_DB_PATH` overrides (tests). New columns are added automatically at start
  (`db.py`: `ALTER TABLE … ADD COLUMN`); there are no migration files.
- Main tables (`planner/models.py`): `task` (flexible work: title, category, deadline, est/remaining minutes,
  carry_count, status open|done|dropped|missed, source, course/module/exam/topic ids) → `block` (a time slot of a task:
  start, end, state proposed|approved|dropped, locked, pinned, result done|half|missed|dropped, actual_minutes,
  fraction_left); `event` (ADE classes, exams, personal events: fixed); `exam` → `topic` (status proposed|kept|rejected,
  confidence 1–5, rated); `course` → `module`, `course_session`; `energy_window`, `recurring_slot`, `if_then`;
  `setting` (key/value settings and kv state); `action_log` (every plan change, for undo); `plan_version` (snapshots);
  `secretary_action` (Desk proposals + things it did, with undo; `origin` = chat:… / think:…); `email_item` (every mail:
  subject, sender, account, snippet, body, claude_can_read, attachments names); `memory_fact`; `think_run`; `chat_message`; `waiting`, `application`, `goal`, `grade`, `weekly_review`, `outbox` (every message, sent or not),
  `apple_link`, `event_change`, `import_run`.

## Run and test
```bash
.venv/bin/python -m planner.web                    # http://localhost:8000 (PLANNNER_HOST must stay 127.0.0.1)
.venv/bin/python -m planner.jobs tick --dry-run    # one background tick
.venv/bin/python -m planner.apple.launchd status   # the installed web + tick agents (install / uninstall)
launchctl kickstart -k gui/$(id -u)/com.plannner.web   # restart the running web app (needed after Python changes)
.venv/bin/python -m pytest                         # all tests
uvx ruff check --select F,E9,B --ignore B008,B905 .
```
- After a change, templates show on a page reload. Python changes need the restart above, which also ends the
  Terminal page's claude session (press "Continue last chat" after). `static/*.css|js` are cached by the service
  worker: bump the `?v=` in the template and `VERSION` in `static/sw.js` when you change them.
- Terminal page: `/terminal` (this Mac only). Debriefs: `.venv/bin/python -m planner.terminal.run plists` writes the
  launchd files and prints the install command (never install them yourself).

## Other local apps (optional, read-only)
Atlas can read four other personal apps through paths set in `.env`: `RESOURCES_BACKUP_FILE`, `NEXTUP_DB_PATH`,
`GARMIN_DB_PATH`, `FLIGHTS_DB_PATH`. It never writes to them, and works without them.
