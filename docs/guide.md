# Atlas: full guide

Install, settings, daily use, commands and troubleshooting. For what Atlas is, see the [README](../README.md).

## 1. Requirements

- macOS 12 or later (tested on 12.7, Intel). Check: `sw_vers -productVersion`
- Python 3.11 from [python.org](https://www.python.org/downloads/macos/). Check: `python3.11 --version`
- git (comes with the Xcode command line tools: `xcode-select --install`). Check: `git --version`
- Optional: Claude Code. Check: `claude --version`

No Homebrew packages and no Node are needed.

## 2. Install

```bash
git clone <this repository's URL> atlas
cd atlas
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
You should see no errors. Every command below uses `.venv/bin/python`, so it works with or without `activate`.

```bash
cp .env.example .env
open -e .env
```
TextEdit opens the file. You can close it unchanged for now.

First run:
```bash
.venv/bin/python -m planner.web
```
You should see `Atlas on http://localhost:8000  (Ctrl+C to stop)`. Open http://localhost:8000. Stop it with `Ctrl+C`.

## 3. Try it with no accounts (demo mode)

Demo mode is the default until `ADE_ICS_URL` is set. Run the app as above and open http://localhost:8000.
You should see the Desk with a "Demo data" badge and fake INSA-like classes, mail and tasks. Demo data lives in `data/demo.db` and never mixes with your real data.
Use the Demo / My data switch in the sidebar (More on the phone) to go back and forth.

## 4. Configure `.env`

Nothing is required to run Atlas. To open it from your phone you need `PLANNNER_PASSWORD_HASH`. Everything else is optional.
Secrets go only in `.env`. Never paste them in a chat or commit them (`.env` is git-ignored). After editing `.env`, restart the app.

**Core**

| Variable | Required? | What it is | Where to get it |
|---|---|---|---|
| `ATLAS_ABOUT` | No | One or two sentences about you, for Claude's briefs and job search | Write it yourself |
| `PLANNNER_PASSWORD_HASH` | Recommended (needed for phone access) | Hash of your login password | `.venv/bin/python -m planner.web.auth` prints the line |
| `PLANNNER_SECRET_KEY` | No | Signs the login cookie | Leave empty: generated into `data/secret_key` |
| `PLANNNER_HOST` / `PLANNNER_PORT` | No | Listen address, default `127.0.0.1` / `8000` | `0.0.0.0` for same-Wi-Fi phone access (§5) |
| `PLANNNER_PUBLIC_URL` | No | Base URL used in notification links | e.g. `http://192.168.1.20:8000` |
| `PLANNNER_TZ` | No | Time zone, default `Europe/Paris` | Keep it |
| `PLANNNER_DATA_DIR` | No | Data folder, default `data/` | Leave empty |
| `DATABASE_URL` | No | Real-mode database, default `data/plannner.db` | Leave empty (SQLite) |
| `PLANNNER_SESSION_DAYS` / `PLANNNER_SECURE_COOKIE` | No | Login length (30) / HTTPS-only cookie (false) | Leave as is |

**Timetable**

| Variable | Required? | What it is | Where to get it |
|---|---|---|---|
| `ADE_ICS_URL` | No (demo without it) | Secret iCal link of your ADE timetable | ADE → export / iCal → copy the .ics URL |
| `PERSONAL_ICS_URLS` | No | Read-only calendars, comma-separated | Google Calendar → your calendar → Secret address in iCal format |
| `MOODLE_ICS_URL` | No | Moodle deadlines | Moodle → Calendar → Export calendar → All events, Recent and next 60 days → Get calendar URL |

**Email** (read-only; `n` = 1 to 9; an account with empty `USER` is off)

| Variable | Required? | What it is | Where to get it |
|---|---|---|---|
| `EMAIL_n_LABEL` | No | Name shown on mail (`INSA`, `Perso`) | Your choice |
| `EMAIL_n_ROLE` | No | `school`, `personal`, `career` or `other` | Exam topics are read on `school` only |
| `EMAIL_n_HOST` | Yes, per account | IMAP server | INSA: `partage.insa-lyon.fr`. Gmail: `imap.gmail.com` |
| `EMAIL_n_USER` / `EMAIL_n_PASSWORD` | Yes, per account | Login and password | INSA: your INSA login. Gmail: an app password (below) |
| `EMAIL_n_FOLDER` | No | Folder to read, default `INBOX` | Keep it |
| `EMAIL_DIGEST` / `EMAIL_SEND_FROM` | No | Email the night digest to yourself, from account n | `true` / `1` |
| `SMTP_HOST` / `SMTP_PORT` | No | Outgoing server for the digest | Default `smtp.gmail.com` / `465` |

Gmail app password, once per Gmail account, signed in to that account:
1. myaccount.google.com → Security → turn on 2-Step Verification.
2. Go to myaccount.google.com/apppasswords, name it "Atlas", click Create, copy the 16 letters.
3. Put them in `EMAIL_2_PASSWORD=` (and a different one in `EMAIL_3_PASSWORD=`).

A new mailbox other than `school` reads nothing until you add allowed senders (or `*` for everyone) on the Secretary page.

**Notifications** (there is no Telegram channel)

| Variable | Required? | What it is | Where to get it |
|---|---|---|---|
| `NOTIFY_DRY_RUN` | No | `true` = messages only go to the outbox (Settings → Notifications) | Set `false` when you trust it |
| `NOTIFY_CHANNELS` | No | Order to try: `whatsapp`, `ntfy`, `email` | Default `whatsapp,ntfy` |
| `CALLMEBOT_PHONE` / `CALLMEBOT_APIKEY` | No | WhatsApp to yourself | callmebot.com → WhatsApp API: send their number "I allow callmebot to send me messages" |
| `NTFY_TOPIC` / `NTFY_SERVER` | No | Push via the ntfy iPhone app | Pick a long random topic, subscribe to it in the app |

**LLM** (off by default; everything works without it)

| Variable | Required? | What it is | Where to get it |
|---|---|---|---|
| `LLM_PROVIDER` | No | `off`, `gemini`, `groq` or `ollama` | Your choice |
| `GEMINI_API_KEY` / `GROQ_API_KEY` | With that provider | Free-tier key | aistudio.google.com/apikey / console.groq.com/keys |
| `LLM_MODEL` / `OLLAMA_URL` | No | Model name / local Ollama address | Leave empty for the defaults |

**Connected apps and extras** (read-only paths; empty = off)

| Variable | Required? | What it is | Where to get it |
|---|---|---|---|
| `NEXTUP_DB_PATH` | No | NextUp's `tasks.db` | `~/Library/Application Support/ReminderApp/tasks.db` (full path) |
| `GARMIN_DB_PATH` | No | Garmin dashboard's `garmin.db` | Full path to the file |
| `RESOURCES_BACKUP_FILE` | No | Resources' `resources-latest.json` | Resources → Data → folder backup |
| `FLIGHTS_DB_PATH` | No | Flight finder's `flightfinder.sqlite` | Full path to the file |
| `APPLE_DRY_RUN` | No | `true` = Apple sync only shows what it would write | Set `false` after §6 setup |
| `BUDDY_ICS_URL`, `DISCORD_WEBHOOK_URL`, `PLANNNER_HOOK_TOKEN`, `HEVY_API_KEY` | No | Study buddy calendar, accountability webhook, iOS Shortcut token, Hevy key | Extras page in the app |

## 5. Run it every day

Install the background jobs once (§6). They start Atlas at every login, so there is nothing to type each day. Open http://localhost:8000.
Without the jobs, start it by hand: `.venv/bin/python -m planner.web`.

### On your phone

First set a login password. Type one (10+ characters) twice, then put the printed `PLANNNER_PASSWORD_HASH=...` line in `.env` (keep only one such line):
```bash
.venv/bin/python -m planner.web.auth
```
Forgot it? Do the same again: the hash can't be turned back into the password.

**From anywhere (Tailscale, free, recommended).** Keep `PLANNNER_HOST=127.0.0.1`.
1. Install [Tailscale](https://tailscale.com/download/mac) on the Mac and the iPhone, and log in with the same account on both. On the Mac, open it from the Applications folder, not from Downloads.
2. On the Mac, start the phone copy of Atlas (it also starts at every login) and print its address:
   ```bash
   .venv/bin/python -m planner.apple.launchd phone-on
   tailscale ip -4
   ```
3. On the iPhone, open `http://<that address>:8000` in Safari (`http`, not `https`), log in, then Share → Add to Home Screen.

It works while both devices are connected to Tailscale and the Mac is awake (`sudo pmset -c sleep 0` stops it sleeping while plugged in, lid open). It uses the same data as Atlas on the Mac; the Terminal page and the Claude chat stay on the Mac. `phone-off` removes it.
For an `https` address, `tailscale serve --bg 8000` works instead of `phone-on`, as long as `tailscale serve status` then shows the address.

**Same Wi-Fi only (no Tailscale).** Set `PLANNNER_HOST=0.0.0.0` in `.env` (this turns off the Terminal page and the Claude chat), run `launchd install` (§6), and open `http://<address>:8000` with the address from `ipconfig getifaddr en0`. Don't combine it with `phone-on`.

The login lasts 30 days. After 5 wrong passwords, login pauses 10 minutes.

### Getting started on the work

Six features for when the plan is fine but the blocks don't get done. All are under More; none of them approves a week, moves an approved block or sends anything.

| Page | What you do there |
|---|---|
| **Earned plan** `/earned` | See how big your days are, and why. After a week where little got done, days start at your minimum per day (1 h unless you change it on that page). Finish 70% of a week and the next one grows by about a third, up to your own limits. Work due that week goes first, then exam revision; anything due that doesn't fit is named. "Use my full plan" lifts the limit for one week. |
| **Prove it** (on every revision block) | Press "Give me one question", work on paper, type your result or where you got stuck. You get feedback and the solution. Your confidence on the topic changes only if you press Apply. Past questions are on `/prove`. |
| **Stuck tasks** `/avoid` | A task carried 3 times asks what's in the way: not sure where to start, too big, stressful, or not worth it. You get a smaller version to accept or refuse, with Undo. The rest of the work stays in your list. |
| **Exam war room** `/warroom` | Every coming exam with its topics, past papers, days left and one next step. Type topics one per line, rate them with one tap, and log past papers with your score. |
| **Rejection debrief** `/debrief` | Log where each application stopped and which CV you sent. From 3 rejections it shows what they have in common, and suggests one fix of 45 min or less. |
| **Quant rep** `/quant` | One question a day (mental maths, probability, expected value, bets). A miss comes back after 1 day, then 3, 7 and 21. Works offline. |

On the Desk, "Next up" shows the one block to do today; the war room, stuck task and quant cards are below today's plan.

Good to know:
- The earned size applies the next time a week is planned or re-planned. Blocks you already approved stay.
- It needs at least 5 checked-in blocks. After two weeks with almost no check-ins, your normal limits come back.
- Prove it, Stuck tasks and the debrief's "sharper read" use Claude (your Pro plan), only when you press a button. If Claude is unavailable, a simpler built-in version answers.
- Claude's exam questions and solutions can contain mistakes: check against your course when something looks wrong.
- Switches: Earned plan and Quant rep have one on their page.

## 6. Background jobs (launchd)

```bash
.venv/bin/python -m planner.apple.launchd install
```
You should see `✅ com.plannner.web` and `✅ com.plannner.tick`. The web app restarts if it crashes; the tick runs every 5 minutes (imports, mail, briefs, nudges). With the phone copy on (§5) you also see `✅ com.plannner.phone`. Run `install` again to restart them all after changing `.env` or pulling code.

```bash
launchctl list | grep plannner
```
Two lines (three with the phone copy). A number in the first column for `com.plannner.web` means it is running. The tick shows `-` between runs.

Logs: `data/logs/web.log`, `web.err.log`, `tick.log`, `tick.err.log`, `phone.log`, `phone.err.log`. Try one tick by hand: `.venv/bin/python -m planner.jobs tick --dry-run`.

Uninstall: `.venv/bin/python -m planner.apple.launchd uninstall` prints `removed com.plannner.web` and `removed com.plannner.tick` (and the phone copy, if it is on; turn it back on with `phone-on`).

Apple Reminders and Calendar (optional):
```bash
.venv/bin/pip install -r requirements-mac.txt
.venv/bin/python -m planner.apple.eventkit allow
```
Allow both prompts. Then set `APPLE_DRY_RUN=false` when the Apple page shows what you expect.

## 7. Command line and Claude Code

The CLI is `bin/atlas COMMAND` (the same as `.venv/bin/python -m planner.cli COMMAND`); every command prints JSON.
Inside the Terminal page `atlas` is on the PATH, so plain `atlas COMMAND` works there. `bin/atlas --help` lists everything,
and `bin/atlas tasks move --help` explains one command.

| Command | What it does |
|---|---|
| `desk` | What needs you now, then today |
| `week show [--next]` / `today` / `replan` | This (or next) week's plan / today's blocks / the re-plan diff (you approve it in the app) |
| `tasks list` / `tasks add "Physique DM due Fri ~2h"` / `tasks move ID thu` / `tasks done ID` / `tasks half ID` | Tasks: list, quick add, move (an approved block becomes a proposal), check in |
| `checkin` / `checkin 12=done 13=half:75 14=missed` | Blocks waiting for a check-in / mark them |
| `earned` / `earned full-week [--next] [--off]` / `earned set-min 120` | How big your days are and why / lift the limit for one week / smallest day in minutes |
| `avoid list` / `avoid ask ID unclear\|too_big\|scary\|pointless` / `avoid accept ROW` / `avoid undo ROW` | Stuck tasks: a smaller version, use it, put it back |
| `warroom` / `warroom add-paper EXAM_ID "Physique 2025"` / `warroom paper-done ID [--score 12.5]` | Every coming exam and its next step / past papers |
| `prove list [--exam ID]` / `prove show ID` | Past exam-style questions (the solution only once you've answered) |
| `debrief` / `debrief log "Org" [--programme P] [--on YYYY-MM-DD] [--stopped screening] [--cv v1]` | What the rejections have in common / log one |
| `quant` / `quant answer "3/8"` / `quant stats` | Today's question / answer it / your scores |
| `events list [DAY]` / `events skip ID` / `events restore ID` | Classes and appointments of a day |
| `inbox [--account INSA]` / `draft ID` / `followups` / `mail list` | Triaged mail / a reply draft / replies you are waiting for / stored mail (no text) |
| `exams list` / `pending-topics` / `exam-emails` | Exams / topics to verify / exam-related school mail |
| `keep-topic ID` / `reject-topic ID` / `rename-topic ID "name"` / `set-confidence ID 1-5` | Topic decisions |
| `courses list` / `courses add "Name" --length 10h` / `debt` / `stats` | Courses, carried work, numbers |
| `settings show` / `memory show` / `feed` | Planning settings / what Atlas knows about you / everything new since the last thinking run |
| `propose-topics EXAM_ID "topic"...` / `propose-move ID "YYYY-MM-DD HH:MM"` | Proposals you approve in the app |
| `brief show [--date YYYY-MM-DD] [--weekly]` / `brief list` / `brief run [--weekly]` | The tech brief; `run` writes one in the background (a few minutes) |
| `crunch show [--date YYYY-MM-DD] [--weekly]` / `crunch list` / `crunch run [--weekly]` | The markets crunch (same idea) |
| `jobs search "title" [--location Paris,London] [--type spring\|summer2027\|offcycle\|any] [--save]` / `jobs list` / `jobs show\|add\|hide\|star ID` / `jobs searches` / `jobs run [ID]` / `jobs overview` / `jobs profile show\|build` / `jobs mail` | The Jobs tab: search (runs in the background), offers, Add to applications, your profile, job mail (sender, subject, date) |
| `newsletters list [--days 7]` / `newsletters mark ID newsletter\|not\|tech\|trading\|jobs\|other` | Your newsletters (sender, subject, date) / correct one (the sender is remembered) |

Claude Code:
```bash
claude
```
Run it in this folder, then type `/desk`, `/inbox`, `/draft ID`, `/followups`, `/week`, `/topics` or `/checkin`. Claude never sends mail or approves anything; you do that.

### Atlas's Claude (Pro plan, no API key)

Needs the `claude` CLI installed and logged in once in a normal terminal (`claude`, then `/login`).

- **Thinking runs**: at 07:15 and 19:00, plus Sunday 18:30 (plans next week), the 5-minute `tick` starts
  `claude -p` (model from Settings → Atlas's Claude, default `sonnet`). It reads `atlas feed` / `desk` / `week`,
  proposes the bigger things, and updates its memory. Result: "What Atlas thinks" on the Desk
  (Run now there). Turn it off or change the times / model in Settings → Atlas's Claude, which also lists each run's
  tokens. If the Mac was asleep on Sunday at 18:30, the planning run starts when it wakes, until Monday night
  (on Monday it plans the week that just started) and counts as that morning's run.
- **Undo**: small things Claude does right away (add a task, mark one done / half, your check-in, remember a fact)
  show a "↩ Undo" line in the chat and on the Desk card. Undo puts things back as they were; it refuses if you
  changed that task since, so your newer change isn't lost. Bigger changes (moving an approved block, deleting,
  the week) are proposals you approve.
- **Mail**: every mail is read (read-only) and kept on this Mac only, never sent anywhere else. Its text stays
  only until Claude's next thinking run has read it, and never more than a day; then only sender, subject and date
  stay (Inbox mails also keep their short preview). If a run fails, the text waits for the next one. Newsletters
  are the exception: kept 30 days for the tech brief.
  - Inbox → "Claude can't read this" (this mail) / "Let Claude read this" (undo) / "Never for this sender" (every
    mail from that address, past and future); "All mail, last 14 days" lists everything read, Inbox or not.
  - Secretary → per mailbox "Claude reads: All mail / Only the mails I pick" (with "pick", Claude reads nothing
    from that mailbox until you press "Let Claude read this"). "Show in the Inbox" senders / keywords only decide
    what you see in the Inbox, not what Claude reads. ✕ in the never-list gives a sender back to Claude.
- **Tech brief** (Brief tab): every day at 07:00 a ~3-minute read on all of tech (top 5 stories, launches, trends,
  the best of your newsletters), and every Sunday at 18:00 a ~5-minute weekly one. `claude -p` writes it in two
  runs: one searches the web without seeing your newsletters, one reads your "tech" newsletters with no tools. If the Mac was asleep it runs on wake (daily until 13:00, weekly until
  Monday 12:00). Run now and the archive are on the Brief tab; times, on/off and a "brief is ready" message (off by
  default) are in Settings → Atlas's Claude. Each brief uses part of your Pro plan's limits. A text copy goes to `data/briefs/`.
- **Markets crunch** (Crunch tab): every day at 06:45 a ~2-minute read (5 key moves, 3 things to understand,
  calendar ahead, 1 concept to learn with an interview question, sources), and every Sunday at 18:00 a weekly one.
  `claude -p` (no tools) writes it only from your "trading" newsletters and the free feeds in `config/newsletters.yaml`
  (switch feeds on/off under Crunch → Sources). If Claude fails: the optional free LLM, else headlines by source.
  Re-run now (once per 10 min), on/off, times, input budget and feeds are in Settings → Atlas's Claude. The morning
  brief gets one "📈 Markets: …" line; Sunday one "weekly crunch ready" line (dry-run unless notifications are on).
- **Jobs** (Jobs tab): type a job title, pick locations, type, start months (More: duration, languages, company
  type, open now, mail / web / both), then Search or Save search. `claude -p` runs twice: once on your
  job mail (newsletters in the "jobs" category) with no tools, once on free public pages without seeing the mail
  (it never logs in), and returns offers scored 0–100 (deadline, fit, prestige, eligibility, freshness: tap the
  score for the breakdown). Not-eligible offers go in a fold. Each card: Open link, Add to applications (an
  "Apply: …" task when it has a deadline), Star, Hide. Saved searches rerun every night from 03:00 (on wake if the
  Mac slept, before 07:00, at most 3); the morning brief gets one "💼 Jobs: …" line when something is new or due.
  Your profile (`data/jobs/profile.md`) is used for fit and eligibility: put your CV and LinkedIn PDF paths
  (LinkedIn → Profile → More → Save to PDF) under Jobs → Settings, press Import, read Claude's draft, then Save.
  Weights, locations, types and searches per night are under Jobs → Settings.
- **Newsletters**: detected automatically (mailing-list headers), kept 30 days for the brief and the crunch, and
  hidden from the Inbox, Desk and Claude's feed (the Inbox ends with a "Newsletters (N)" link to the Crunch tab).
  Wrong guess: "Is a newsletter" on Inbox mail, "Not a newsletter" under Brief → Newsletters, "Not a markets
  newsletter" under Crunch → Sources; Atlas remembers the sender. "tech" newsletters feed the brief, "trading" ones
  the crunch (`newsletters mark ID tech|trading` to change one).
- **Memory**: More → Memory (edit, delete, paste notes from claude.ai).
- **Chat** 💬: the same Claude, only on this Mac; "＋" starts a new conversation. Without claude, built-in rules answer.

## 8. Tests

```bash
.venv/bin/python -m pytest
```
About 970 tests; they need no account and no internet.

## 9. Update

```bash
git pull
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m planner.apple.launchd install
```
The last line restarts Atlas. There is no migration command: new database columns are added at startup.

## 10. Uninstall

If you started Atlas by hand, press `Ctrl+C` in its window. Then stop the jobs and back up before deleting anything:
```bash
.venv/bin/python -m planner.apple.launchd uninstall
ls ~/Library/LaunchAgents | grep plannner
mkdir -p ~/atlas-backup && cp -R data .env ~/atlas-backup/
rm -rf .venv
```
`ls` should print nothing. If it lists a file: `rm ~/Library/LaunchAgents/com.plannner.web.plist ~/Library/LaunchAgents/com.plannner.tick.plist`.
Delete `data/` and `.env` only if you no longer want them: `rm -rf data .env`. Then you can delete the folder itself.
On the iPhone: press and hold the Atlas icon → Remove App → Delete from Home Screen.

## 11. Troubleshooting

| Problem | Fix |
|---|---|
| `address already in use` on port 8000 | The launchd job already runs Atlas. Use it, or run `launchd uninstall` first. Check with `lsof -nP -iTCP:8000 -sTCP:LISTEN` |
| `Refusing to listen on 0.0.0.0 without a password` | Set `PLANNNER_PASSWORD_HASH` (§5), or go back to `PLANNNER_HOST=127.0.0.1` |
| Mailbox shows ❌ login failed | Check `EMAIL_n_HOST/USER/PASSWORD`. INSA host is `partage.insa-lyon.fr` |
| Gmail refuses the password | It needs an app password, not your normal one; 2-Step Verification must be on (§4) |
| "ADE isn't connected yet" or still demo data | Set `ADE_ICS_URL`, restart, switch to My data |
| launchd job not running | Run `.venv/bin/python -m planner.apple.launchd status`, read `data/logs/web.err.log`, then `install` again |
| Phone can't load the page (Tailscale) | Connected to Tailscale on both, same account? Mac awake? `http`, not `https`? The address changes if Tailscale sees the Mac as a new device: run `launchd install`, then `tailscale ip -4` |
| Phone can't load the page (Wi-Fi) | Same Wi-Fi? Mac awake? `PLANNNER_HOST=0.0.0.0` set and app restarted? Use the address from `ipconfig getifaddr en0` |
| `tailscale serve` says it started, but its status is `No serve config` | macOS didn't let Tailscale save the setting. Use `phone-on` (§5) |
| Tailscale: `UnsupportedParentBundleLocation` | It was opened from Downloads. Delete that copy, restart the Mac, open the one in Applications |
| EventKit access denied (or `No module named 'EventKit'`) | System Preferences → Security & Privacy → Privacy → Reminders / Calendars → allow Python. Missing module: install `requirements-mac.txt` |

| Tech brief "failed: …" | `Timed out` or a usage limit: press Run now later. `claude` not found: install it and run `/login` once. Details in `data/logs/brief.log` |
| Crunch says "Claude was unavailable" | Same causes as the brief (timeout, usage limit, `claude` not found); press Re-run now later (once per 10 min). Details in `data/logs/crunch.log`. A feed with ❌ under Crunch → Sources is skipped, the rest still run |
| A job search shows "❌" or "⚠️" | Same causes as the brief; ⚠️ = Claude's answer wasn't JSON (its raw text is shown under the results). Press Run now later. Details in `data/logs/jobs.log` |
| A mail I need disappeared from the Inbox | It was taken for a newsletter: Brief → Newsletters → "Not a newsletter" |

Messages not arriving: `NOTIFY_DRY_RUN=true` keeps them in the outbox (Settings → Notifications), which shows each status.

## 12. Backup and restore

All data is in `data/`: `plannner.db` (your data), `demo.db`, `app_state.json` (demo or real), `secret_key`, `cache/`, `logs/`. Secrets are in `.env`.

Back up (stop Atlas first so the database is not mid-write):
```bash
.venv/bin/python -m planner.apple.launchd uninstall
mkdir -p ~/atlas-backup && cp -R data .env ~/atlas-backup/
.venv/bin/python -m planner.apple.launchd install
```

Restore:
```bash
.venv/bin/python -m planner.apple.launchd uninstall
cp -R ~/atlas-backup/data ~/atlas-backup/.env .
.venv/bin/python -m planner.apple.launchd install
```

## Folder map

```
planner/        Python package: web/ (app), engine/ (planning), services/, ingest/, jobs/ (tick), notify/, apple/ (launchd, EventKit)
planner/cli.py  The command line Claude uses (bin/atlas runs it)
config/         Subject rules, mappings and the crunch's RSS feeds (YAML)
.claude/        Claude Code slash commands
tests/          pytest suite
data/           Your databases, logs, secret key (git-ignored)
.env            Your secrets (git-ignored)
```
