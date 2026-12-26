"""Starting a block: ✅ Started / ⏰ 10 min / ❌ Not today, the focus timer,
"I'm motivated NOW" and "I'm overwhelmed"."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.engine.now_mode import Candidate, best_for_now, essentials
from planner.engine.extras import leisure_earned, rotate
from planner.models import Block, Task
from planner.services import checkin, planning
from planner.services.actionlog import log
from planner import settings
from planner.engine.templates import default_tiny_step
from planner.timeutil import add_minutes, day_end, day_start, fmt_hhmm, local_date, now, round_up, week_start

SNOOZE_MIN = 10
# Block state for "taken off today because I'm overwhelmed": unlike 'removed', its
# minutes are NOT excluded from this week, so the re-plan can put them back later.
CLEARED = "cleared"


# ---------------------------------------------------------------- start buttons
def start(s: Session, block_id: int, now_dt: datetime | None = None) -> Block | None:
    """✅ Started: records the start time (-> start latency) and starts the focus timer."""
    now_dt = now_dt or now()
    b = s.get(Block, block_id)
    if b is None or b.result is not None:
        return b
    if b.started_at is None:
        b.started_at = now_dt
        b.skip_reason = ""
        log(s, "start_block", {"block_id": b.id, "latency_min": b.start_latency_min})
    if b.focus_started_at is None:
        b.focus_started_at = now_dt
    return b


def snooze(s: Session, block_id: int, now_dt: datetime | None = None) -> Block | None:
    """⏰ 10 min: one more (and last) ping in 10 minutes."""
    now_dt = now_dt or now()
    b = s.get(Block, block_id)
    if b and b.started_at is None and b.result is None:
        b.snoozed_until = add_minutes(now_dt, SNOOZE_MIN)
        b.nudges_sent = max(b.nudges_sent or 0, 1)  # the next ping is the 2nd (and last)
        log(s, "snooze_block", {"block_id": b.id, "until": b.snoozed_until.isoformat()})
    return b


def not_today(s: Session, block_id: int, reason: str) -> Block | None:
    """❌ Not today (why?): no more pings; the check-in will show it pre-filled as Not done."""
    b = s.get(Block, block_id)
    if b and b.result is None:
        b.skip_reason = (reason or "no reason given").strip()[:300]
        log(s, "not_today", {"block_id": b.id, "reason": b.skip_reason})
    return b


# ---------------------------------------------------------------- focus timer
def focus_pause(s: Session, block_id: int, now_dt: datetime | None = None) -> None:
    now_dt = now_dt or now()
    b = s.get(Block, block_id)
    if b and b.focus_started_at:
        b.focus_seconds = b.focus_total_seconds(now_dt)
        b.focus_started_at = None


def focus_resume(s: Session, block_id: int, now_dt: datetime | None = None) -> None:
    b = s.get(Block, block_id)
    if b and b.focus_started_at is None and b.result is None:
        b.focus_started_at = now_dt or now()


# ---------------------------------------------------------------- motivated now
@dataclass
class NowSuggestion:
    task: Task
    minutes: int


def motivated(s: Session, minutes_free: int, now_dt: datetime | None = None) -> list[NowSuggestion]:
    """The best tasks you could really move forward in the next `minutes_free` minutes."""
    now_dt = now_dt or now()
    ws = week_start(local_date(now_dt))
    ratios = planning.estimate_ratios(s)
    cands = []
    for t in planning.plannable_tasks(s, ws):
        if t.category == "backlog":
            continue
        rem = planning.effective_remaining(t, ratios)
        if rem <= 0:
            continue
        min_chunk = int(settings.get(s, "revision_session_min")) if t.category == "revision" else 15
        cands.append(Candidate(t.id, t.title, rem, planning.task_score(t, s, now_dt), min_chunk))
    return [NowSuggestion(s.get(Task, c.task_id), m) for c, m in best_for_now(cands, minutes_free)]


def start_now(s: Session, task_id: int, minutes: int, now_dt: datetime | None = None) -> tuple[Block | None, list[str]]:
    """Create an approved block starting now for that task and press Started.
    Blocks of the same task later this week shrink accordingly at the next re-plan."""
    now_dt = now_dt or now()
    t = s.get(Task, task_id)
    if t is None:
        return None, ["Task not found."]
    start_at = round_up(now_dt, 5)
    end_at = add_minutes(start_at, minutes)
    errors = [e for e in planning.validate_slot(s, start_at, end_at) if "fixed event" in e]
    if errors:
        return None, errors
    b = Block(task_id=t.id, start=start_at, end=end_at, state="approved", locked=True, pinned=True, kind=t.category,
              title=t.title, tiny_step=t.tiny_step or default_tiny_step(t.category, t.title), energy="now")
    s.add(b)
    s.flush()
    log(s, "motivated_now", {"task_id": t.id, "block_id": b.id, "minutes": minutes})
    start(s, b.id, now_dt)
    return b, []


# ---------------------------------------------------------------- overwhelmed
def todays_open_blocks(s: Session, now_dt: datetime) -> list[Block]:
    d = local_date(now_dt)
    q = select(Block).where(
        Block.state == "approved", Block.result.is_(None), Block.start >= now_dt - timedelta(minutes=5),
        Block.start < day_end(d), Block.start >= day_start(d),
    )
    return list(s.scalars(q.order_by(Block.start)))


def default_keep(s: Session, now_dt: datetime) -> list[int]:
    blocks = todays_open_blocks(s, now_dt)
    return essentials([(b.id, planning.task_score(b.task, s, now_dt), b.pinned) for b in blocks], keep=2)


@dataclass
class OverwhelmPlan:
    keep: list[Block]
    move: list[Block]
    lines: list[str]  # the re-plan diff for the moved work
    warnings: list[str]


def _tomorrow_morning(now_dt: datetime) -> datetime:
    return day_start(local_date(now_dt) + timedelta(days=1))


def overwhelm_preview(s: Session, keep_ids: list[int], now_dt: datetime | None = None) -> OverwhelmPlan:
    """What would happen (NOTHING is saved: everything runs inside a savepoint that is rolled back)."""
    now_dt = now_dt or now()
    blocks = todays_open_blocks(s, now_dt)
    keep = [b for b in blocks if b.id in keep_ids]
    move = [b for b in blocks if b.id not in keep_ids]
    nested = s.begin_nested()
    try:
        for b in move:
            b.state = CLEARED
        s.flush()
        proposal = checkin.propose_replan(s, now_dt, from_dt=_tomorrow_morning(now_dt))
        lines = [f"Today: take off {b.title} ({fmt_hhmm(b.start)})" for b in move]
        lines += proposal.lines()
        warnings = list(proposal.result.warnings)
    finally:
        nested.rollback()
    s.expire_all()
    return OverwhelmPlan(keep, move, lines, warnings)


def overwhelm_apply(s: Session, keep_ids: list[int], now_dt: datetime | None = None) -> int:
    """Keep only `keep_ids` today; move the rest to tomorrow or later (the re-plan you saw)."""
    now_dt = now_dt or now()
    blocks = todays_open_blocks(s, now_dt)
    planning.snapshot_week(s, week_start(local_date(now_dt)), "before_overwhelm")
    moved = [b for b in blocks if b.id not in keep_ids]
    for b in moved:
        b.state = CLEARED
    s.flush()
    proposal = checkin.propose_replan(s, now_dt, from_dt=_tomorrow_morning(now_dt))
    n = checkin.apply_replan(s, proposal)
    log(s, "overwhelmed", {"kept": keep_ids, "moved": [b.id for b in moved]})
    return n + len(moved)


# ---------------------------------------------------------------- Phase 4 start aids
def is_hard(b: Block) -> bool:
    """Blocks you tend to avoid: high priority, already carried over, or high-energy work."""
    return b.task.base_priority >= 3 or b.task.carry_count >= 1 or b.energy == "high"


def reward(s: Session, b: Block) -> str:
    """Temptation bundle: a reward that is "unlocked" only during gym blocks (rotates)."""
    return rotate(settings.get(s, "rewards"), b.id) if b.kind == "gym" else ""


def body_double(s: Session, b: Block) -> str:
    """Link to a study stream / call, shown on hard blocks only."""
    url = str(settings.get(s, "body_double_url")).strip()
    return url if url and is_hard(b) else ""


def leisure_today(s: Session, d) -> int:
    """Guilt-free leisure minutes earned today by the blocks you started."""
    started = [b.minutes for b in checkin.blocks_for_day(s, d) if b.started_at or b.result in ("done", "half")]
    return leisure_earned(started, int(settings.get(s, "leisure_earn_pct")))


def commute_today(s: Session, d) -> tuple[datetime, datetime, str] | None:
    """(start, end, idea) for the ride home after the last class, or None without classes."""
    classes = [e for e in planning.fixed_events(s, day_start(d), day_end(d)) if planning.event_kind(e) in ("class", "exam")]
    if not classes:
        return None
    end = max(e.end for e in classes)
    return end, add_minutes(end, int(settings.get(s, "commute_min"))), rotate(settings.get(s, "commute_ideas"), d.toordinal())
