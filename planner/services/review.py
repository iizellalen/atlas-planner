"""Sunday weekly review: look back, look ahead, big rocks, if-then triggers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.models import Event, Exam, IfThen, ImportRun, Task, WeeklyReview
from planner.services.actionlog import log
from planner.services.planning import fixed_events, next_week_queue
from planner.services.stats import week_stats
from planner.timeutil import day_end, day_start, now


def get_or_create(s: Session, ws: date) -> WeeklyReview:
    r = s.scalars(select(WeeklyReview).where(WeeklyReview.week_start == ws)).first()
    if r is None:
        r = WeeklyReview(week_start=ws)
        s.add(r)
        s.flush()
    return r


@dataclass
class LookAhead:
    classes: int
    class_hours: float
    exams_4w: list[Exam]
    pending_exams: list[Exam]
    deadlines: list[Task]
    queue: list[tuple[Task, int]]
    changes_note: str


def look_ahead(s: Session, ws: date) -> LookAhead:
    start, end = day_start(ws), day_end(ws + timedelta(days=6))
    evs = [e for e in fixed_events(s, start, end) if e.source in ("ade", "demo")]
    hours = sum((e.end - e.start).total_seconds() for e in evs) / 3600
    horizon = day_end(ws + timedelta(days=28))
    exams = list(
        s.scalars(select(Exam).where(Exam.status != "ignored", Exam.date >= now(), Exam.date < horizon).order_by(Exam.date))
    )
    deadlines = list(
        s.scalars(
            select(Task)
            .where(Task.status == "open", Task.deadline.is_not(None), Task.deadline < end, Task.category != "revision")
            .order_by(Task.deadline)
        )
    )
    runs = list(s.scalars(select(ImportRun).where(ImportRun.source == "ade").order_by(ImportRun.ts.desc()).limit(5)))
    if runs:
        upd = sum(r.updated for r in runs)
        canc = sum(r.cancelled for r in runs)
        note = f"Last ADE imports: {upd} changed, {canc} cancelled event(s)." if (upd or canc) else "No ADE changes detected."
    else:
        note = "ADE not imported yet (demo data or no URL)."
    return LookAhead(
        classes=len(evs),
        class_hours=round(hours, 1),
        exams_4w=[e for e in exams if e.status == "confirmed"],
        pending_exams=[e for e in exams if e.status == "pending"],
        deadlines=deadlines,
        queue=next_week_queue(s, ws - timedelta(days=7)),
        changes_note=note,
    )


def set_big_rocks(s: Session, ws: date, task_ids: list[int]) -> None:
    """Mark up to 3 'big rocks' as committed (they get a score boost)."""
    for t in s.scalars(select(Task).where(Task.committed.is_(True))):
        t.committed = False
    for tid in task_ids[:3]:
        t = s.get(Task, tid)
        if t:
            t.committed = True
    r = get_or_create(s, ws)
    r.big_rocks = task_ids[:3]
    log(s, "big_rocks", {"week": ws.isoformat(), "tasks": task_ids[:3]})


def save_reflection(s: Session, ws: date, worked: str, blocked: str, change: str, month_goal: str) -> None:
    r = get_or_create(s, ws)
    r.worked, r.blocked, r.change, r.month_goal = worked, blocked, change, month_goal
    st = week_stats(s, ws - timedelta(days=7))
    r.stats_json = {
        "checked": st.checked,
        "done": st.results["done"],
        "half": st.results["half"],
        "missed": st.results["missed"],
        "start_rate": st.start_rate,
        "actual_minutes": st.actual_minutes,
    }


def save_if_then(s: Session, ws: date | None, pairs: list[tuple[str, str]]) -> None:
    """Replace the if-then plans of week ws (None = 'always')."""
    same_week = IfThen.week_start == ws if ws else IfThen.week_start.is_(None)
    for it in s.scalars(select(IfThen).where(same_week)):
        s.delete(it)
    for cue, action in pairs:
        if cue.strip() and action.strip():
            s.add(IfThen(week_start=ws, cue=cue.strip(), action=action.strip()))
    log(s, "if_then", {"week": ws.isoformat() if ws else None, "count": len(pairs)})


def events_between(s: Session, ws: date) -> list[Event]:
    return fixed_events(s, day_start(ws), day_end(ws + timedelta(days=6)))


def save_premortem(s: Session, ws: date, risk: str, cue: str, action: str) -> None:
    """Pre-mortem: the most likely reason this week fails -> an if-then plan for that week."""
    rev = get_or_create(s, ws)
    rev.premortem = risk.strip()
    exists = s.scalars(select(IfThen).where(IfThen.week_start == ws, IfThen.cue == cue.strip(),
                                            IfThen.action == action.strip())).first()
    if cue.strip() and action.strip() and not exists:
        s.add(IfThen(week_start=ws, cue=cue.strip(), action=action.strip()))
    log(s, "premortem", {"week": ws.isoformat()})


def hours_vs_goals(minutes_by_category: dict[str, int], goal_split: dict[str, int]) -> list[tuple[str, float, float]]:
    """[(category, actual share %, target share %)] — what your hours really went to vs what you wanted."""
    total = sum(minutes_by_category.values()) or 0
    goal_total = sum(goal_split.values()) or 1
    cats = sorted(set(minutes_by_category) | set(goal_split), key=lambda c: -goal_split.get(c, 0))
    return [(c, (100 * minutes_by_category.get(c, 0) / total) if total else 0.0, 100 * goal_split.get(c, 0) / goal_total)
            for c in cats if c != "gym"]
