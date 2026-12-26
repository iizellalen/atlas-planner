"""A plan that earns its size: daily caps follow what the user really finishes (rules in engine/earned.py).

Used by planning.scheduler_config, so the algorithm, `atlas week propose` and the capacity display agree.
It only matters when a week is planned or re-planned; approved blocks stay."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.engine import earned as engine
from planner.engine.earned import WEEK, Allowance, Evidence
from planner.engine.types import SchedulerConfig, WeeklySlot, WorkItem
from planner.models import Block, Task
from planner.services.actionlog import log
from planner.timeutil import (
    add_minutes,
    day_end,
    day_start,
    fmt_minutes,
    local_date,
    now,
    to_local,
    week_days,
    week_start,
)

SOFT = ("revision", "gym", "course", "backlog")  # everything else with a deadline is a hard deadline
PAUSED = "Paused: no room in this week's plan."  # task.notes of a revision budget cut to 0 (reopened when there's room)
WEEKLY_MIN_BLOCK = 60


# ---------------------------------------------------------------- the allowance
def history(s: Session) -> dict[date, Evidence]:
    """Checked-in study blocks per week. Blocks the user dropped on purpose or never checked in don't count."""
    from planner.services.planning import travel_days

    trips = travel_days(s)
    out: dict[date, Evidence] = {}
    q = select(Block.start, Block.end, Block.result, Block.actual_minutes).where(
        Block.result.in_(["done", "half", "missed"]), Block.kind != "gym")
    for start, end, result, actual in s.execute(q):
        d = local_date(start)
        if d not in trips:
            ev = engine.block_evidence(d, int((end - start).total_seconds() // 60), result, actual)
            out[week_start(d)] = out.get(week_start(d), Evidence()) + ev
    return out


def full_week(s: Session, ws: date) -> bool:
    return bool(settings.get_kv(s, f"earned_full:{ws.isoformat()}", False))


def set_full_week(s: Session, ws: date, on: bool) -> None:
    settings.set_kv(s, f"earned_full:{ws.isoformat()}", on)
    log(s, "earned_full_week", {"week": ws.isoformat(), "on": on})


def set_enabled(s: Session, on: bool) -> None:
    settings.set_(s, "earned_enabled", on)
    log(s, "earned_enabled", {"on": on})


MIN_RANGE = (30, 600)  # minutes a day the user can choose as the smallest day


def set_min(s: Session, minutes: int) -> None:
    """The smallest daily limit: days start there and never shrink below it."""
    if not MIN_RANGE[0] <= minutes <= MIN_RANGE[1]:
        raise ValueError(f"The minimum per day is {MIN_RANGE[0]} to {MIN_RANGE[1]} minutes.")
    settings.set_(s, "earned_start_min", minutes)
    log(s, "earned_min", {"minutes": minutes})


def allowance(s: Session, ws: date, now_dt: datetime) -> Allowance:
    caps = settings.get(s, "daily_cap_min").values()
    return engine.allowance(history(s), ws, week_start(local_date(now_dt)), int(settings.get(s, "earned_start_min")),
                            float(settings.get(s, "earned_grow_at")), max((int(c) for c in caps), default=0))


def limit(s: Session, cfg: SchedulerConfig, ws: date | None, now_dt: datetime | None = None) -> SchedulerConfig:
    """The week's config with its daily caps cut to the allowance."""
    now_dt = now_dt or now()
    ws = ws or week_start(local_date(now_dt))
    if not settings.get(s, "earned_enabled") or full_week(s, ws):
        return cfg
    level = allowance(s, ws, now_dt).level
    return cfg if level is None else engine.limit_caps(cfg, level)


# ---------------------------------------------------------------- planning under a small allowance
def is_hard(task: Task, deadline: datetime | None, week_end: datetime) -> bool:
    return (task.deadline is not None and task.category not in SOFT and task.source != "homework_time"
            and deadline is not None and deadline <= week_end)


def tune(s: Session, task: Task, item: WorkItem) -> WorkItem:
    """Order and block sizes under the allowance (s.info["earned"], set by planning.build_context):
    work due this week, then exam revision, then the rest, courses and backlog slots last."""
    if not s.info.get("earned"):
        return item
    level, week_end = s.info["earned"]
    if item.kind == "revision":
        item.rank = min(item.rank, 4)
    elif item.kind in ("course", "backlog"):
        item.rank = 6
        if item.exact_start is not None:  # its time is tried first, but it no longer goes before revision
            a, z = to_local(item.exact_start), to_local(add_minutes(item.exact_start, item.minutes))
            item.preferred_date, item.exact_start = a.date(), None
            item.preferred_slots = [WeeklySlot(a.weekday(), a.time(), z.time())]
    elif is_hard(task, item.deadline, week_end):
        item.rank = 1
    if item.kind == "revision" or task.source == "homework_time":  # their minimum block may be longer than the day
        item.max_block = min(item.max_block or level, level)
        item.min_chunk = min(item.min_chunk or level, level)
    return item


def due_this_week(s: Session, ws: date, now_dt: datetime) -> list[tuple[Task, int, datetime]]:
    """Hard deadlines of the week with minutes not planned yet: (task, minutes, plan it before)."""
    from planner.services import planning

    ratios, end = planning.estimate_ratios(s), day_end(ws + timedelta(days=6))
    out = []
    for t in planning.plannable_tasks(s, ws, now_dt):
        cut = planning.scheduling_deadline(t, s, now_dt)
        if is_hard(t, cut, end) and (m := planning.schedulable_minutes(t, ws, ratios)) > 0:
            out.append((t, m, cut))
    return sorted(out, key=lambda x: (x[2], x[0].id))


def fit_revision(s: Session, ws: date, wanted: dict[str, tuple], existing: dict[str, Task], now_dt: datetime
                 ) -> tuple[dict[str, tuple], set[str]]:
    """The weekly revision budgets cut to the room left after hard deadlines and blocks already kept.
    wanted: source_ref -> (exam, minutes, fields). Returns (what fits, refs with no room at all)."""
    from planner.services import planning

    cfg = planning.scheduler_config(s, ws, now_dt)
    level = cfg.earned_min
    if level is None:
        return wanted, set()
    today = local_date(now_dt)
    room = {d: cfg.cap_for(d) for d in week_days(ws) if d >= today}
    for b in planning.week_blocks(s, ws):
        d = local_date(b.start)
        if d in room and b.kind != "gym" and (b.state == "approved" or b.locked or b.result):
            room[d] -= b.minutes
    room = engine.room_after(room, [(m, cut) for _, m, cut in due_this_week(s, ws, now_dt)])

    size = min(max(int(settings.get(s, "revision_weekday_block_min")), WEEKLY_MIN_BLOCK), level)  # one weekday block
    smallest = min(WEEKLY_MIN_BLOCK, level)
    units = sum(m // size for d, m in room.items() if d.weekday() < 5)
    fits, none, weekdays = {}, set(), []
    for ref, (exam, minutes, f) in wanted.items():
        t = existing.get(ref)
        if t is not None and (planning.has_committed_blocks(t) or t.status == "done"):
            fits[ref] = (exam, minutes, f)  # the caller leaves it alone; its unplanned rest still needs room
            if ref.endswith(":wd") and t.status == "open":
                kept = sum(b.minutes for b in t.blocks if b.result is None and (b.state == "approved" or b.locked))
                units -= -(-max(t.remaining_minutes - kept, 0) // size)
        elif ref.endswith(":wd"):
            weekdays.append((ref, exam, minutes, f))
        else:  # weekend, in order: the first block, then the rest
            d = f["preferred_date"]
            m = min(minutes, room.get(d, 0))
            if m >= min(smallest, minutes):
                fits[ref] = (exam, m, f)
                room[d] -= m
            else:
                none.add(ref)
    asks = [-(-minutes // size) for _, _, minutes, _ in weekdays]
    got = engine.share_blocks(max(units, 0), *(asks + [0, 0])[:2])
    for (ref, exam, minutes, f), ask, n in zip(weekdays, asks, got):
        if n:
            fits[ref] = (exam, minutes if n >= ask else n * size, f)
        else:
            none.add(ref)
    return fits, none


def left_out_after_propose(s: Session, ws: date, now_dt: datetime) -> list[str]:
    """After Claude's week: the hard deadlines that still have minutes without a block (also the week's warnings)."""
    from planner.services import planning

    if planning.scheduler_config(s, ws, now_dt).earned_min is None:
        return []
    due = due_this_week(s, ws, now_dt)
    lines = [engine.due_line([(t.title, m, cut) for t, m, cut in due])] if due else []
    settings.set_kv(s, f"warnings:{ws.isoformat()}", lines)
    return lines


def prompt_line(s: Session, ws: date, now_dt: datetime) -> str:
    """For the weekly planning prompt: the real daily caps when they are smaller than the user's settings."""
    from planner.services import planning

    cfg = planning.scheduler_config(s, ws, now_dt)
    if cfg.earned_min is None:
        return ""
    caps = ", ".join(f"{d:%a} {cfg.cap_for(d)}" for d in week_days(ws))
    return (f"\n4. That week's real daily caps, in minutes: {caps}. They follow what the user really finished and replace "
            "the caps in `atlas settings show`; the planner refuses more. Under them: hard deadlines, then exam "
            "revision, courses only if room is left. Name in the summary every task due that week that you leave out.")


# ---------------------------------------------------------------- what the user sees
def _when(week: date | None, current: date) -> str:
    return {current: "this week", current - WEEK: "last week"}.get(week, "lately")


def status(s: Session, now_dt: datetime | None = None) -> dict:
    from planner.services import planning

    now_dt = now_dt or now()
    today = local_date(now_dt)
    ws = week_start(today)
    enabled = bool(settings.get(s, "earned_enabled"))
    a, after = allowance(s, ws, now_dt), allowance(s, ws + WEEK, now_dt)
    cfg = planning.scheduler_config(s, ws, now_dt)
    nxt = planning.scheduler_config(s, ws + WEEK, now_dt)
    top = max((int(c) for c in settings.get(s, "daily_cap_min").values()), default=0)
    level = cfg.earned_min
    if not enabled:
        why = "Switched off: weeks are planned with your normal daily limits."
    elif full_week(s, ws):
        why = "Your full plan this week, as you asked."
    elif level is not None:
        b = a.basis
        why = (f"You finished {b.finished} of {b.checked} {_when(a.basis_week, ws)}, so days are {fmt_minutes(level)}. "
               f"Finish most of a week and the next one grows to {fmt_minutes(engine.grown(level, top))}.")
    elif a.basis is not None:
        why = (f"You finished {a.basis.finished} of {a.basis.checked} {_when(a.basis_week, ws)}, "
               "so your normal daily limits apply.")
    else:
        why = "Not enough check-ins yet to size your days, so your normal daily limits apply."
    hist = history(s)
    weeks = [{"week": w, "ev": hist.get(w, Evidence())} for w in (ws - i * WEEK for i in range(4))]
    return {"enabled": enabled, "min": int(settings.get(s, "earned_start_min")), "week": ws, "level": level, "today_min": cfg.cap_for(today), "why": why,
            "weeks": weeks, "full_this_week": full_week(s, ws), "full_next_week": full_week(s, ws + WEEK),
            "next_level": nxt.earned_min,  # as things stand now
            "next_if_most": engine.grown(after.level, top) if after.level is not None else None}


def todays_blocks(s: Session, now_dt: datetime) -> list[Block]:
    """Approved blocks still open today: the started one first, then revision, the others, gym last."""
    d = local_date(now_dt)
    q = select(Block).where(Block.state == "approved", Block.result.is_(None), Block.start >= day_start(d),
                            Block.start < day_start(d + timedelta(days=1)), Block.end > now_dt, Block.skip_reason == "")
    order = {"revision": 0, "gym": 2}
    return sorted(s.scalars(q), key=lambda b: (b.started_at is None, order.get(b.kind, 1), b.start))
