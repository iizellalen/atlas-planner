"""The background job: `python -m planner.jobs tick` (launchd runs it every 5 min).

Each tick:
  1. re-imports ADE and personal calendars every `ade_refresh_hours` (default 2 h)
  2. morning brief (or its catch-up version)
  3. nudges for blocks starting soon (skipped once the block ended)
  4. night debrief for today or yesterday (until noon the next day)
  Phase 4: GitHub / Codeforces "done" detection (30 min), leave-by alerts, the
  Sunday accountability message, and a "no reply yet" line in the morning brief.
  Phase 5: Hevy workouts in the "done" detection, Anki due cards (every 2 h).

It always works on YOUR REAL database (never the demo one), and every message
goes through notify.router: dry-run by default, never twice, recorded in the outbox.
If the network is down, the tick logs it and the next tick tries again.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.db import session_scope
from planner.engine import extras
from planner.jobs import catchup, messages
from planner.models import Block, EventChange
from planner.notify import router
from planner.services import catalog, checkin, imports, planning, starting
from planner.timeutil import local_date, local_dt, now, parse_hhmm, to_local, week_start

MOODLE_EVERY = timedelta(hours=2)
EMAIL_EVERY = timedelta(minutes=15)
CODING_EVERY = timedelta(minutes=30)
ANKI_EVERY = timedelta(hours=2)
NEXTUP_EVERY = timedelta(minutes=15)
GARMIN_EVERY = timedelta(minutes=30)
RESOURCES_EVERY = timedelta(minutes=30)
FLIGHTS_EVERY = timedelta(hours=2)


def _due(s: Session, key: str, every: timedelta, now_dt: datetime) -> bool:
    last = settings.get_kv(s, key, None)
    if last and datetime.fromisoformat(last) > now_dt - every:
        return False
    settings.set_kv(s, key, now_dt.isoformat())
    return True


def maybe_import(s: Session, now_dt: datetime) -> list[str]:
    """The collector: ADE (every N h, for change alerts), personal calendars, Moodle (2 h), email (15 min).
    Each source fails on its own without stopping the others."""
    out = []
    every = timedelta(hours=float(settings.get(s, "ade_refresh_hours")))
    if config.ade_url() and settings.get(s, "ade_enabled"):
        runs = [r for r in imports.last_runs(s, 10) if r.source == "ade" and r.ok]
        if not runs or runs[0].ts <= now_dt - every:
            out.append(imports.import_ade(s).summary())
    # Personal calendars have their own timer: they refresh even without ADE.
    if config.personal_ics_urls() and settings.get(s, "personal_cal_enabled") and _due(s, "personal_last", every, now_dt):
        out += [r.summary() for r in imports.import_personal(s)]
    if config.moodle_url() and settings.get(s, "moodle_enabled") and _due(s, "moodle_last", MOODLE_EVERY, now_dt):
        out.append(imports.import_moodle(s).summary())
    from planner.services import emails

    if emails.configured() and settings.get(s, "email_enabled") and _due(s, "email_last_try", EMAIL_EVERY, now_dt):
        s.commit()  # no write lock held during the (slow) IMAP fetch: the web app and Claude's atlas can write
        res = emails.refresh(s)
        if res.new or not res.ok:
            out.append(res.summary())
    if config.nextup_db_path() and settings.get(s, "nextup_enabled") and _due(s, "nextup_last_try", NEXTUP_EVERY, now_dt):
        from planner.services import nextup

        out.append(nextup.sync(s))
    if config.garmin_db_path() and settings.get(s, "garmin_enabled") and _due(s, "garmin_last_try", GARMIN_EVERY, now_dt):
        from planner.services import garmin

        out.append(garmin.sync(s))
    if config.resources_backup_file() and settings.get(s, "resources_enabled") and \
            _due(s, "resources_last_try", RESOURCES_EVERY, now_dt):
        from planner.services import resources

        out.append(resources.sync(s))
    if config.flights_db_path() and settings.get(s, "flights_enabled") and _due(s, "flights_last_try", FLIGHTS_EVERY, now_dt):
        from planner.services import flights

        out.append(flights.sync(s))
    return out


def run_notifications(s: Session, now_dt: datetime, dry_run: bool | None = None) -> list[str]:
    """Decide + send every message that is due. Returns one log line per decision taken."""
    log: list[str] = []
    today = local_date(now_dt)

    def deliver(msg, why: str = "") -> None:
        if msg is None:  # nothing worth saying
            return
        row = router.send(s, msg, dry_run=dry_run, now_dt=now_dt)
        if row is not None:
            log.append(f"{msg.kind}: {row.status}{' (' + why + ')' if why else ''}{' — ' + row.error if row.error else ''}")

    # --- morning brief (auto: 45 min before the first class, or 07:30) -----
    if settings.get(s, "notify_morning"):
        fixed = local_dt(today, parse_hhmm(settings.get(s, "morning_brief_time")))
        if settings.get(s, "morning_mode") == "auto":
            due = catchup.morning_time(planning.first_class_start(s, today), int(settings.get(s, "morning_before_class_min")),
                                       local_dt(today, parse_hhmm("07:30")))
        else:
            due = fixed
        d = catchup.morning(now_dt, due, router.already_sent(s, f"morning:{today.isoformat()}"))
        if d.action == "send":
            deliver(messages.morning_brief(s, now_dt))
        elif d.action == "catchup":
            deliver(messages.catchup_brief(s, now_dt), d.reason)

    # --- afternoon check ---------------------------------------------------
    if settings.get(s, "notify_afternoon"):
        due = local_dt(today, parse_hhmm(settings.get(s, "afternoon_time")))
        d = catchup.afternoon(now_dt, due, router.already_sent(s, f"afternoon:{today.isoformat()}"))
        if d.sends:
            deliver(messages.afternoon_check(s, now_dt))

    # --- ADE changes (right away, only about things still to come) ----------
    fresh = [c for c in s.scalars(select(EventChange).where(EventChange.notified.is_(False)))
             if max([t for t in (c.old_start, c.new_start) if t] or [now_dt]) > now_dt]
    for c in s.scalars(select(EventChange).where(EventChange.notified.is_(False))):
        c.notified = True
    if fresh:
        deliver(messages.ade_alert(fresh, any(c.conflicts for c in fresh)))

    # --- block nudges (max 2 per block, none 23:00–07:00) ------------------
    if settings.get(s, "notify_nudges"):
        lead = int(settings.get(s, "nudge_lead_min"))
        q = select(Block).where(
            Block.state == "approved",
            Block.start <= now_dt + timedelta(minutes=lead),
            Block.end > now_dt,
        )
        for b in s.scalars(q.order_by(Block.start)):
            sent = b.nudges_sent or 0
            handled = b.result is not None or bool(b.skip_reason)
            d = catchup.nudge_attempt(now_dt, b.start, b.end, lead, sent, b.started_at is not None, handled, b.snoozed_until)
            if not d.sends:
                continue
            msg = messages.block_nudge(b, now_dt, attempt=sent + 1, never_miss_twice=planning.never_miss_twice_for(s, b),
                                       reward=starting.reward(s, b), body_double=starting.body_double(s, b))
            if router.already_sent(s, msg.dedupe_key):
                b.nudges_sent = sent + 1  # bookkeeping got out of sync: just count it
                continue
            deliver(msg, d.reason)
            b.nudges_sent = sent + 1

    # --- leave-by alerts (events with a known place, 15 min before leaving) ---
    from planner.services.flights import leave_minutes

    places = settings.get(s, "place_travel_min") or {}
    for e in planning.fixed_events(s, now_dt, now_dt + timedelta(hours=6)):  # 6 h: an early flight's leave time
        mins = leave_minutes(e)  # flights alert even in quiet hours (a 06:00 flight)
        if mins is None and (not places or catchup.quiet_hours(now_dt)):
            continue
        if mins is None:
            mins = extras.travel_minutes(e.location, places)
        if mins is None:
            continue
        at = extras.leave_by(e.start, mins)
        if at - timedelta(minutes=15) <= now_dt < e.start:
            deliver(messages.leave_by(e.title, e.location, e.start, at, mins))

    # --- weekly accountability message to a friend (Sunday from 20:00) -----
    if settings.get(s, "accountability_enabled") and today.weekday() == 6 and to_local(now_dt).time() >= time(20, 0):
        from planner.notify.discord import DiscordWebhook

        row = router.send(s, messages.accountability(s, week_start(today)), channels=[DiscordWebhook()],
                          dry_run=dry_run, now_dt=now_dt)
        if row:
            log.append(f"accountability: {row.status}{' — ' + row.error if row.error else ''}")

    # --- night debrief (today, or yesterday's until noon) ----------------
    if settings.get(s, "notify_debrief"):
        at = parse_hhmm(settings.get(s, "debrief_time"))
        for day in (today - timedelta(days=1), today):
            blocks = checkin.blocks_for_day(s, day)
            if not blocks:
                continue  # nothing was planned: nothing to check in
            done = all(b.result is not None for b in blocks)
            d = catchup.debrief(now_dt, day, at, router.already_sent(s, f"debrief:{day.isoformat()}"), done)
            if d.sends:
                deliver(messages.night_debrief(s, day))
    # --- email digest to yourself (optional: EMAIL_DIGEST=true) -------------
    if config.env_bool("EMAIL_DIGEST", False):
        from planner.notify.email_digest import EmailToSelf

        ch = [EmailToSelf()]
        if to_local(now_dt).time() >= time(21, 30):
            row = router.send(s, messages.daily_digest(s, today), channels=ch, dry_run=dry_run, now_dt=now_dt)
            if row:
                log.append(f"digest: {row.status}")
            if today.weekday() == 6:
                row = router.send(s, messages.weekly_summary(s, week_start(today)), channels=ch, dry_run=dry_run, now_dt=now_dt)
                if row:
                    log.append(f"weekly: {row.status}")
    return log


def tick(now_dt: datetime | None = None, target: str | None = None, dry_run: bool | None = None) -> list[str]:
    """One run of the background job. `target` = DB URL/path (tests); default = real DB."""
    now_dt = now_dt or now()
    out: list[str] = []
    with session_scope(target or config.database_url("real")) as s:
        catalog.ensure_defaults(s)
        try:
            out += maybe_import(s, now_dt)
        except Exception as exc:  # never let a calendar problem stop the reminders
            out.append(f"import failed: {type(exc).__name__}: {exc}")
        if _due(s, "mail_purge_last", timedelta(hours=1), now_dt):
            from planner.services import mailstore

            n = mailstore.purge_old_bodies(s, now_dt)
            if n:
                out.append(f"mail: text of {n} mails removed (never kept more than a day)")
        if _due(s, "coding_last", CODING_EVERY, now_dt):
            from planner.services.coding import detect_done

            out += detect_done(s, now_dt)  # each source catches its own network errors
        if settings.get(s, "anki_enabled") and _due(s, "anki_last", ANKI_EVERY, now_dt):
            from planner.services.coding import anki_review

            out += anki_review(s, now_dt)
        out += run_notifications(s, now_dt, dry_run)
        out += maybe_apple_sync(s, now_dt)
        think_kind = brief_kind = crunch_kind = jobs_search = None
        if target is None:  # thinking runs only on the real tick (tests pass a target)
            from planner.terminal import think

            think_kind = think.maybe_think(s, now_dt)
            from planner.terminal import brief, crunch

            crunch_kind = crunch.maybe_crunch(s, now_dt)  # shares the brief's lock: one claude run at a time
            brief_kind = None if crunch_kind else brief.maybe_brief(s, now_dt)
            if not (crunch_kind or brief_kind):
                from planner.terminal import jobs

                jobs_search = jobs.maybe_jobs(s, now_dt)  # same lock: saved searches one by one, one per tick
    if target is None and crunch_kind:
        from planner.terminal import crunch

        crunch.spawn(crunch_kind)
        out.append(f"crunch: {crunch_kind} started")
    if target is None and brief_kind:
        from planner.terminal import brief

        brief.spawn(brief_kind)
        out.append(f"brief: {brief_kind} started")
    if target is None and jobs_search:
        from planner.terminal import jobs

        jobs.spawn("run", str(jobs_search))
        out.append(f"jobs: search {jobs_search} started")
    if think_kind:  # after the commit: the run (its own process) uses the lock just saved
        from planner.terminal import think

        think.spawn(think_kind)
        out.append(f"think: {think_kind} run started")
    return out


def maybe_apple_sync(s: Session, now_dt: datetime) -> list[str]:
    """Every tick: read ticks / busy calendars / inbox, write the plan (dry-run unless APPLE_DRY_RUN=false).
    Always the REAL Apple store (never the demo one)."""
    from planner.sync import runner as apple

    if not (settings.get(s, "apple_enabled") or settings.get(s, "apple_busy_calendars")):
        return []
    try:
        rep = apple.sync(s, apple.get_store("real"), now_dt, dry_run=config.apple_dry_run())
    except Exception as exc:  # Apple trouble must never stop briefs / nudges
        return [f"apple sync failed: {type(exc).__name__}: {exc}"]
    return [rep.summary()] if (rep.done_marked or rep.applied or rep.inbox_new or not rep.ok or rep.errors) else []
