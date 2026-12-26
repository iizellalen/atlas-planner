"""Catch-up rules: what to do with a message whose time has come (or passed).

The background job runs every 5 minutes, but if the Mac was asleep it may run
hours late. These PURE functions (no DB, no network) decide, for each message:

    "send"     -> send the normal version now
    "catchup"  -> it's too late for the normal version: send the short catch-up one
    "wait"     -> not time yet
    "skip"     -> too late / already handled: never send it

Rules (your spec):
- Morning brief: up to 2 h late -> normal. More than 2 h late -> short catch-up,
  until 20:00 that day (after that the night debrief takes over) -> then skip.
- Block nudge: from `lead` minutes before the start until the block ENDS. A block
  that already ended is skipped. Also skipped once you've started or checked it in.
- Night debrief: from its time until NOON the next day, as long as the check-in
  isn't done yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from planner.timeutil import local_dt, to_local

MORNING_FULL_WINDOW = timedelta(hours=2)
MORNING_CATCHUP_UNTIL = time(20, 0)
DEBRIEF_DEADLINE = time(12, 0)  # noon the next day


@dataclass(frozen=True)
class Decision:
    action: str  # 'send' | 'catchup' | 'wait' | 'skip'
    reason: str = ""

    @property
    def sends(self) -> bool:
        return self.action in ("send", "catchup")


def morning(now_dt: datetime, due: datetime, already_sent: bool) -> Decision:
    """Morning brief planned at `due` (aware)."""
    if already_sent:
        return Decision("skip", "already sent")
    if now_dt < due:
        return Decision("wait")
    if now_dt - due <= MORNING_FULL_WINDOW:
        return Decision("send")
    due_day = to_local(due).date()
    if to_local(now_dt).date() == due_day and now_dt < local_dt(due_day, MORNING_CATCHUP_UNTIL):
        return Decision("catchup", f"{(now_dt - due).seconds // 3600} h late")
    return Decision("skip", "stale (too late for a morning brief)")


def nudge(
    now_dt: datetime,
    start: datetime,
    end: datetime,
    lead_min: int,
    already_sent: bool,
    handled: bool = False,
) -> Decision:
    """Nudge for a block [start, end). `handled` = started or checked in already."""
    if already_sent:
        return Decision("skip", "already sent")
    if handled:
        return Decision("skip", "already started / checked in")
    if now_dt >= end:
        return Decision("skip", "block already ended")
    if now_dt < start - timedelta(minutes=lead_min):
        return Decision("wait")
    return Decision("send", "late start" if now_dt > start else "")


def debrief(now_dt: datetime, day: date, at: time, already_sent: bool, checkin_done: bool) -> Decision:
    """Night debrief for `day`, planned at local time `at`."""
    if already_sent:
        return Decision("skip", "already sent")
    if checkin_done:
        return Decision("skip", "check-in already done")
    if now_dt < local_dt(day, at):
        return Decision("wait")
    if now_dt < local_dt(day + timedelta(days=1), DEBRIEF_DEADLINE):
        return Decision("send")
    return Decision("skip", "stale (after noon the next day)")


# ---------------------------------------------------------------------------
# Phase 2: capped escalation (max 2 pings per block, none at night)
# ---------------------------------------------------------------------------
MAX_PINGS = 2
SECOND_PING_AFTER_MIN = 10
QUIET_FROM, QUIET_UNTIL = time(23, 0), time(7, 0)


def quiet_hours(now_dt: datetime) -> bool:
    t = to_local(now_dt).time()
    return t >= QUIET_FROM or t < QUIET_UNTIL


def nudge_attempt(
    now_dt: datetime,
    start: datetime,
    end: datetime,
    lead_min: int,
    sent: int,
    started: bool,
    handled: bool = False,
    snoozed_until: datetime | None = None,
) -> Decision:
    """Ping #1 `lead` min before the start; ping #2 at your ⏰ snooze time, or 10 min after
    the start if you still haven't pressed Started. Never more than 2, never 23:00–07:00,
    never for a block that ended."""
    if handled or started:
        return Decision("skip", "already started / answered")
    if now_dt >= end:
        return Decision("skip", "block already ended")
    if sent >= MAX_PINGS:
        return Decision("skip", "2 pings already")
    if quiet_hours(now_dt):
        return Decision("skip", "quiet hours (23:00–07:00)")
    if sent == 0:
        if now_dt < start - timedelta(minutes=lead_min):
            return Decision("wait")
        return Decision("send", "late start" if now_dt > start else "")
    due2 = snoozed_until or start + timedelta(minutes=SECOND_PING_AFTER_MIN)
    if now_dt < due2:
        return Decision("wait")
    return Decision("send", "snoozed" if snoozed_until else "not started yet")


AFTERNOON_LATE = timedelta(minutes=90)


def afternoon(now_dt: datetime, due: datetime, already_sent: bool) -> Decision:
    """Afternoon check: only useful around its time — up to 90 min late, then skipped."""
    if already_sent:
        return Decision("skip", "already sent")
    if now_dt < due:
        return Decision("wait")
    if now_dt - due <= AFTERNOON_LATE:
        return Decision("send")
    return Decision("skip", "stale (afternoon check > 90 min late)")


def morning_time(first_class: datetime | None, before_min: int, fallback: datetime) -> datetime:
    """'auto' morning brief: 45 min before the first class, or the fallback time (07:30) on days without class.
    Never later than the fallback + 2 h, never before 06:00."""
    if first_class is None:
        return fallback
    t = first_class - timedelta(minutes=before_min)
    floor = local_dt(to_local(first_class).date(), time(6, 0))
    return max(t, floor)
