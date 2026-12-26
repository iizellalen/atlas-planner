# Atlas

A week planner for students that runs on your own Mac. Atlas reads your timetable, exams, tasks and mail, proposes a realistic week, and changes nothing until you approve it.

I built it for my own prépa at INSA Lyon, so the timetable import and exam rules follow INSA's formats. You can try everything in demo mode without any account.

![The Desk: what needs you now, then today's plan](docs/screenshots/desk.png)

![A week planned around classes](docs/screenshots/week.png)

## What it does

- **Plans the week** around classes: homework, exam revision, gym and courses, with daily limits, meals and free time kept.
- **Re-plans from what really happened.** Each evening you mark blocks done, half or missed, and the rest moves later in the week.
- **Helps you start**: one tiny first step per block, and smaller versions of tasks you keep postponing.
- **Sorts your mail** (read-only), spots exam topics and deadlines, and drafts replies that you send yourself.
- **Uses Claude if you have it**: a planning assistant, a tech brief and an internship search, through the Claude Code CLI. Without it, simpler built-in rules answer.

## Try it

You need macOS 12 or later and Python 3.11.

```bash
git clone <this repository's URL> atlas
cd atlas
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m planner.web
```

Open http://localhost:8000. Atlas starts in demo mode with invented data.

To use your own calendar and mail, copy `.env.example` to `.env` and follow the [full guide](docs/guide.md). Every setting is optional. The [demo tour](docs/demo-tour.md) shows each feature.

## How it works

| Part | Role |
|---|---|
| `planner/engine/` | The planning rules, as plain Python with no database: scoring, scheduling, revision spacing, re-planning. An optional solver uses Google OR-Tools. |
| `planner/services/` | Connects the engine to the database |
| `planner/web/` | The web app: FastAPI, Jinja templates and htmx, installable on a phone |
| `planner/ingest/` | Calendar feeds, read-only IMAP, and a few public APIs |
| `planner/terminal/` | Runs Claude with a short list of allowed commands |
| `planner/cli.py` | The `atlas` command line, used by Claude and by hand |

Data is stored in SQLite. Run the tests with `.venv/bin/python -m pytest` (about 970; they need no account or internet).

## Security and privacy

- Atlas runs on your Mac and listens on `localhost` only by default. Set a password anyway: `.venv/bin/python -m planner.web.auth`.
- Passwords and private links stay in `.env`, and your data in `data/`. Git ignores both.
- Mail access is read-only. Atlas can't reply to anyone; the only email it can send is an optional digest to yourself.
- If you connect Claude, the mail you let it read is sent to Anthropic as part of the request. You can hide a message, a sender or a whole mailbox.
- Email can contain hidden instructions meant to trick an AI. So the brief and job-search runs that read mail have no tools, and those that search the web never see the mail. The planning assistant can only run `atlas` commands.
- **Known limit:** the job search's web run does see your saved job profile, so keep private details out of it.

This is a personal project, not a hosted service. Don't expose it to the internet.

## Licence

[MIT](LICENSE). Atlas includes [htmx](https://htmx.org) (Zero-Clause BSD) and [xterm.js](https://xtermjs.org) (MIT, licence in `planner/web/static/vendor/xterm/`).

Atlas is not affiliated with INSA Lyon or Anthropic.
