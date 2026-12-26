"""Manual placement on the Week page: drag and drop, the tray, quick-add (and the assistant).

Every manual placement goes through ONE validator, `place_block` / `check_block`, which
uses `planning.check_placement` (5-minute grid, allowed hours, no overlap).
Rules:
- A new manual block is *proposed*, locked and pinned: nothing changes in the week
  until you press Approve (also in an already approved week).
- Moving an *approved* block needs `confirmed=True` (the UI asks you first).
- Invalid -> nothing is written, and the reason says why.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy.orm import Session

from planner import settings
from planner.engine.estimate import BY_CATEGORY, clamp_minutes, estimate_minutes
from planner.engine.templates import default_tiny_step
from planner.models import Block, Task
from planner.services import catalog, planning
from planner.services.actionlog import log
from planner.timeutil import fmt_minutes, local_dt, now, week_days

# Tray "+" buttons: which kind of task each section creates
SECTION_CATEGORY = {"reminders": "admin", "courses": "course", "tasks": "other"}
MAX_TRAY_PARTS = 3


@dataclass
class PlaceResult:
    ok: bool
    reason: str = ""
    block_id: int | None = None
    needs_confirm: bool = False
    state: str = ""  # state of the block after the change
    task_id: int | None = None
    minutes: int | None = None


def _parse_item(item: str) -> tuple[str, int] | None:
    kind, _, ref = (item or "").partition(":")
    if kind in ("block", "task") and ref.isdigit():
        return kind, int(ref)
    return None


def _validate(s: Session, ws: date, item: str, day: date, start: time, minutes: int, now_dt: datetime | None):
    """(error, kind, object, start datetime). error = '' when the placement is allowed."""
    parsed = _parse_item(item)
    if parsed is None:
        return "Unknown item.", None, None, None
    kind, ref = parsed
    if day not in week_days(ws):
        return "That day isn't in this week.", kind, None, None
    obj = s.get(Block if kind == "block" else Task, ref)
    if obj is None:
        return f"{kind.title()} not found.", kind, None, None
    if kind == "block" and (obj.result is not None or obj.state not in planning.WORK_STATES):
        return "This block is already checked in or removed.", kind, obj, None
    if kind == "task" and obj.status != "open":
        return "This task is closed.", kind, obj, None
    st = local_dt(day, start)
    if st < (now_dt or now()):
        return "That time has passed.", kind, obj, st
    errors = planning.check_placement(s, st, int(minutes), ignore_block_id=ref if kind == "block" else None)
    return ("; ".join(errors), kind, obj, st)


def check_block(s: Session, ws: date, item: str, day: date, start: time, minutes: int,
                now_dt: datetime | None = None) -> PlaceResult:
    """Would this placement be valid? Never writes (used for the green / red drop preview)."""
    err, kind, obj, _ = _validate(s, ws, item, day, start, minutes, now_dt)
    if err:
        return PlaceResult(False, err)
    approved = kind == "block" and obj.state == "approved"
    return PlaceResult(True, "", obj.id if kind == "block" else None, needs_confirm=approved)


def place_block(s: Session, ws: date, item: str, day: date, start: time, minutes: int,
                now_dt: datetime | None = None, confirmed: bool = False) -> PlaceResult:
    """item = 'block:<id>' (move it) or 'task:<id>' (a new block for that task)."""
    err, kind, obj, st = _validate(s, ws, item, day, start, minutes, now_dt)
    if err:
        return PlaceResult(False, err)
    if kind == "block":
        if obj.state == "approved" and not confirmed:
            return PlaceResult(False, "This block is approved: confirm the move.", obj.id, needs_confirm=True)
        errors = planning.move_block(s, obj.id, st, int(minutes))
        if errors:
            return PlaceResult(False, "; ".join(errors))
        return PlaceResult(True, "", obj.id, state=obj.state, task_id=obj.task_id, minutes=int(minutes))
    t: Task = obj
    b = Block(task_id=t.id, start=st, end=st + timedelta(minutes=int(minutes)), state="proposed", locked=True,
              pinned=True, kind=t.category, title=t.title, energy="pinned",
              tiny_step=t.tiny_step or default_tiny_step(t.category, t.title))
    t.blocks.append(b)  # keeps t.blocks in sync (the tray reads it right after)
    s.flush()
    log(s, "place_block", {"block_id": b.id, "task_id": t.id, "start": st.isoformat(), "minutes": int(minutes)})
    return PlaceResult(True, "", b.id, state=b.state, task_id=t.id, minutes=int(minutes))


def unplace(s: Session, block_id: int) -> list[str]:
    """Undo a manual add: delete a proposed block you placed by hand (nothing else)."""
    b = s.get(Block, block_id)
    if b is None:
        return ["Block not found."]
    if b.state != "proposed" or not b.pinned or b.result is not None:
        return ["Only a block you added by hand (not approved yet) can be taken back. Drop it instead."]
    s.delete(b)
    s.flush()
    log(s, "unplace_block", {"block_id": block_id})
    return []


# ---------------------------------------------------------------------------
# The tray: reminders, course sessions, tasks split into sessions
# ---------------------------------------------------------------------------
@dataclass
class TrayRow:
    task_id: int
    title: str
    part: int
    parts: int
    minutes: int
    placed: bool
    estimated: bool  # duration guessed (heuristic / AI), not typed by you
    deadline: datetime | None = None

    @property
    def name(self) -> str:
        """'DM physique 1/3' (no '1/1' for a one-session task)."""
        return f"{self.title} {self.part}/{self.parts}" if self.parts > 1 else self.title

    @property
    def label(self) -> str:
        return f"{self.name}, ~{fmt_minutes(self.minutes)}"


def split_sessions(minutes: int, max_block: int, gran: int = 5) -> list[int]:
    """The planner's balanced chunking (150 with max 60 -> 50, 50, 50), at most 3 sessions."""
    if minutes <= 0:
        return []
    n = min(max(1, math.ceil(minutes / max_block)), MAX_TRAY_PARTS)
    base = math.ceil(minutes / n / gran) * gran
    out, left = [], minutes
    for _ in range(n):
        m = min(base, left)
        out.append(m)
        left -= m
    return [m for m in out if m > 0]


def section_of(t: Task) -> str:
    if t.source == "nextup" or t.category == "admin":
        return "reminders"
    if t.course_id or t.category == "course":
        return "courses"
    return "tasks"


def tray(s: Session, ws: date, now_dt: datetime | None = None) -> dict[str, list[TrayRow]]:
    """Open work for week ws, each task split into sessions; sessions already in the plan are `placed`."""
    out: dict[str, list[TrayRow]] = {"reminders": [], "courses": [], "tasks": []}
    max_block = int(settings.get(s, "max_block_min"))
    ratios = planning.estimate_ratios(s)
    tasks = sorted(planning.plannable_tasks(s, ws, now_dt or now()),  # deadlines first, then priority, then id
                   key=lambda t: (t.deadline is None, t.deadline.timestamp() if t.deadline else 0, -t.base_priority, t.id))
    for t in tasks:
        total = planning.effective_remaining(t, ratios)
        if total <= 0:
            continue
        sessions = split_sessions(total, max_block)
        n_placed = sum(1 for b in t.blocks if b.result is None and b.state in planning.WORK_STATES)
        if n_placed >= len(sessions) and planning.scheduled_minutes(t) >= total:
            continue  # fully planned: hidden
        for i, m in enumerate(sessions):
            out[section_of(t)].append(TrayRow(t.id, t.title, i + 1, len(sessions), m, i < n_placed,
                                              bool(t.est_source), t.deadline))
    return out


# ---------------------------------------------------------------------------
# Adding by hand: tray "+" and quick-add on the week
# ---------------------------------------------------------------------------
def _new_task(s: Session, title: str, category: str, minutes: int | None, deadline: datetime | None,
              priority: int) -> Task:
    est_source = ""
    if not minutes:
        from planner.services import assistant  # AI estimate when on, heuristic otherwise

        minutes, est_source = assistant.estimate(s, title, category)
    t = catalog.add_task(s, title, category=category, deadline=deadline, est_minutes=clamp_minutes(minutes),
                         priority=max(1, min(int(priority or 2), 4)))
    t.est_source = est_source
    return t


def quick_add(s: Session, ws: date, title: str, category: str, minutes: int | None, day: date, start: time,
              now_dt: datetime | None = None, deadline: datetime | None = None, priority: int = 2) -> PlaceResult:
    """New task + its block at that time, or nothing at all if the slot is invalid."""
    title = (title or "").strip()[:300]
    if not title:
        return PlaceResult(False, "Give it a title.")
    category = category if category in BY_CATEGORY else "other"
    planned = clamp_minutes(minutes) if minutes else estimate_minutes(title, category)
    # validate BEFORE creating anything (the validator needs only the time)
    if day not in week_days(ws):
        return PlaceResult(False, "That day isn't in this week.")
    st = local_dt(day, start)
    if st < (now_dt or now()):
        return PlaceResult(False, "That time has passed.")
    errors = planning.check_placement(s, st, planned)
    if errors:
        return PlaceResult(False, "; ".join(errors))
    t = _new_task(s, title, category, minutes, deadline, priority)
    if not minutes:
        planned = t.est_minutes
        errors = planning.check_placement(s, st, planned)  # the AI estimate may be longer
        if errors:
            s.delete(t)
            s.flush()
            return PlaceResult(False, "; ".join(errors))
    t.remaining_minutes = t.est_minutes = max(t.est_minutes, planned)
    return place_block(s, ws, f"task:{t.id}", day, start, planned, now_dt=now_dt)


def add_item(s: Session, ws: date, section: str, title: str, minutes: int | None, deadline: datetime | None,
             priority: int, day: date | None, start: time | None, now_dt: datetime | None = None) -> PlaceResult:
    """Tray "+": a task (or reminder / course session); placed too if you gave a day and time."""
    category = SECTION_CATEGORY.get(section, "other")
    title = (title or "").strip()[:300]
    if not title:
        return PlaceResult(False, "Give it a title.")
    if day and start:
        return quick_add(s, ws, title, category, minutes, day, start, now_dt, deadline, priority)
    t = _new_task(s, title, category, minutes, deadline, priority)
    return PlaceResult(True, f"Added “{t.title}” ({fmt_minutes(t.est_minutes)}).")
