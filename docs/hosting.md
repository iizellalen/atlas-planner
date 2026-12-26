# Hosting and multi-user notes

Nothing here is deployed. The Raspberry Pi steps are untested, and multi-user is a design note only (the spec says not to build it).

## Hosting-ready

- **Config only through `.env`**: host, port, public URL, password hash, secret key,
  database URL, notification keys (see `.env.example`). Your preferences (caps, gym, times)
  stay in the database and are edited in Settings.
- **No Mac-only code outside `planner/apple/`.** The web app and jobs run on Linux as-is.
  On a server, replace launchd with systemd/cron running the same two commands.
- **Database**: SQLite by default; set `DATABASE_URL=postgresql+psycopg://…` and
  `pip install "psycopg[binary]"` to use Postgres. Only SQLite-specific settings are guarded
  in `planner/db.py`. (For real schema changes later: Alembic.)
- EventKit only works on the Mac, so a hosted version would keep the Mac as the
  "Apple bridge" or rely on the `.ics` export.

## Always-on: old laptop or Raspberry Pi (free)

So the briefs and nudges still go out when your Mac sleeps. Any Linux box at home works
(Raspberry Pi 4/5 or an old laptop running Ubuntu/Debian):

```bash
sudo apt install python3 python3-venv git
git clone <this repository's URL> plannner && cd plannner
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # on a Pi without an ortools wheel: remove that line
cp .env.example .env            # copy your real values from the Mac (never commit .env)
scp mac:~/…/data/plannner.db data/  # optional: move your data (stop the Mac's launchd job first)
```

Run the web app and the 5-minute job with systemd (`sudo nano /etc/systemd/system/plannner.service`):

```ini
[Unit]
Description=Plannner web
After=network-online.target
[Service]
User=pi
WorkingDirectory=/home/pi/plannner
ExecStart=/home/pi/plannner/.venv/bin/python -m planner.web
Restart=on-failure
[Install]
WantedBy=multi-user.target
```

and the job with cron (`crontab -e`): `*/5 * * * * cd /home/pi/plannner && .venv/bin/python -m planner.jobs tick`.
Then `sudo systemctl enable --now plannner` and install Tailscale on the Pi (docs/guide.md §5). Only **one** machine
should run the job: two machines have two databases, so each would send its own briefs and nudges
(you'd get everything twice). Stop the Mac's agent with `python -m planner.apple.launchd uninstall`. Apple sync stays
Mac-only; on the Pi it is simply off.

Free cloud hosts also work (e.g. an "always free" small VM), but your ADE link and data then live on
someone else's server, so the home box is the default advice.

## Multi-user (design only, not built)

What it would take for classmates to each use their own ADE link, without rewriting the planner:
- every table gets a `user_id` column (the auto-migration in `db.py` can add it with a default of 1 = you);
- `planner/web/auth.py` keeps a `user` table (password hash per user) instead of one `.env` hash;
- secrets that are per person today in `.env` (`ADE_ICS_URL`, notification keys) move to per-user settings,
  encrypted with `PLANNNER_SECRET_KEY`;
- `db()` in `web/deps.py` and `session_scope` in the job filter by the logged-in user; the engine is pure
  and needs no change.
Until then, the simplest way for a classmate is their own copy of the app on their own Mac.

