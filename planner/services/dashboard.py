"""Numbers for the one-screen dashboard (and the debt view / snowball meter).

Main metric: START LATENCY — minutes between a block's planned start and when you
pressed ✅ Started. Smaller = starting is getting easier.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.engine.habits import streak
from planner.models import Block, Course, Exam, RecurringSlot, Task
from planner.services import courses as course_svc
from planner.services.stats import open_debt, subject_ratios, week_stats
from planner.timeutil import day_start, now, to_local, week_start


@dataclass
class WeekPoint:
    week_start: date
    start_rate: float | None
    checked: int
    carried: int  # blocks marked 🟡 Half or ❌ Not done (= new carry-overs)
    latency_median: float | None
    started: int
    gym_done: int
    work_minutes: int


def _blocks_between(s: Session, lo: date, hi: date) -> list[Block]:
    q = select(Block).where(Block.state == "approved", Block.start >= day_start(lo), Block.start < day_start(hi))
    return list(s.scalars(q))


def weekly_series(s: Session, today: date, n_weeks: int = 6) -> list[WeekPoint]:
    """Oldest -> newest, ending with the current week."""
    out = []
    this = week_start(today)
    for i in range(n_weeks - 1, -1, -1):
        ws = this - timedelta(days=7 * i)
        st = week_stats(s, ws)
        blocks = _blocks_between(s, ws, ws + timedelta(days=7))
        lat = [b.start_latency_min for b in blocks if b.start_latency_min is not None]
        out.append(WeekPoint(
            ws, st.start_rate, st.checked, st.results["half"] + st.results["missed"],
            median(lat) if lat else None, len(lat),
            sum(1 for b in blocks if b.kind == "gym" and b.result in ("done", "half")), st.actual_minutes,
        ))
    return out


def best_start_hours(s: Session, today: date, weeks: int = 8, min_blocks: int = 3) -> list[tuple[int, float, int]]:
    """Hours of the day when you most often actually start: [(hour, start rate, blocks)] best first."""
    by_hour: dict[int, list[bool]] = defaultdict(list)
    for b in _blocks_between(s, today - timedelta(days=7 * weeks), today + timedelta(days=1)):
        if b.result and b.kind != "gym":
            by_hour[to_local(b.start).hour].append(b.result in ("done", "half"))
    rows = [(h, sum(v) / len(v), len(v)) for h, v in by_hour.items() if len(v) >= min_blocks]
    return sorted(rows, key=lambda r: (-r[1], -r[2]))[:3]


def revision_coverage(s: Session) -> list[tuple[Exam, int, int]]:
    """Upcoming exams: (exam, revision sessions done, sessions planned in total)."""
    out = []
    for ex in s.scalars(select(Exam).where(Exam.status == "confirmed", Exam.date > now()).order_by(Exam.date)):
        done = sum(t.sessions_done for t in ex.topics)
        total = sum(max(t.sessions_planned, t.sessions_done) for t in ex.topics)
        out.append((ex, done, total))
    return out


@dataclass
class Habit:
    name: str
    weeks_hit: list[bool]
    streak: int
    repaired: bool


def habits(s: Session, today: date, n_weeks: int = 8) -> list[Habit]:
    """Gym target + each backlog-killer slot, week by week ('never miss twice' streaks)."""
    this = week_start(today)
    weeks = [this - timedelta(days=7 * i) for i in range(n_weeks - 1, -1, -1)]
    out = []
    if settings.get(s, "gym_enabled"):
        target = int(settings.get(s, "gym_target_per_week"))
        hits = []
        for ws in weeks:
            n = sum(1 for b in _blocks_between(s, ws, ws + timedelta(days=7)) if b.kind == "gym" and b.result in ("done", "half"))
            hits.append(n >= target)
        if weeks[-1] == this and not hits[-1]:
            hits = hits[:-1]  # the current week isn't over yet
        k, rep = streak(hits)
        out.append(Habit(f"Gym {target}×/week", hits, k, rep))
    for slot in s.scalars(select(RecurringSlot).where(RecurringSlot.kind == "backlog", RecurringSlot.active.is_(True))):
        hits = []
        for ws in weeks:
            ref = f"backlog:{slot.id}:{ws.isoformat()}"
            t = s.scalars(select(Task).where(Task.source_ref == ref)).first()
            hits.append(bool(t and any(b.result in ("done", "half") for b in t.blocks)))
        if not hits[-1]:
            hits = hits[:-1]
        k, rep = streak(hits)
        out.append(Habit(slot.title, hits, k, rep))
    return out


def snowball(s: Session, today: date) -> tuple[int, int]:
    """New carry-overs (🟡 + ❌) this week vs last week."""
    this = week_start(today)
    a, b = week_stats(s, this), week_stats(s, this - timedelta(days=7))
    return a.results["half"] + a.results["missed"], b.results["half"] + b.results["missed"]


def screen_time(s: Session, ws: date) -> int | None:
    """Average daily phone screen time you typed in for that week (minutes)."""
    return settings.get_kv(s, f"screen_time:{ws.isoformat()}", None)


def set_screen_time(s: Session, ws: date, minutes: int) -> None:
    settings.set_kv(s, f"screen_time:{ws.isoformat()}", int(minutes))


@dataclass
class CourseLine:
    course: Course
    fraction: float
    ratio: float
    finish: date | None


def course_lines(s: Session, today: date) -> list[CourseLine]:
    out = []
    q = select(Course).where(Course.type == "self_paced", Course.open_ended.is_(False),
                             Course.status.in_(["active", "queued"]))  # open-ended: no length, no progress
    for c in s.scalars(q):
        total = sum(m.est_minutes for m in c.modules) or 1
        done = sum(m.est_minutes for m in c.modules if m.done)
        out.append(CourseLine(c, done / total, course_svc.course_ratio(c), course_svc.finish_estimate(c, today)))
    return out


@dataclass
class Dashboard:
    weeks: list[WeekPoint]
    best_hours: list[tuple[int, float, int]]
    ratios: dict[str, float]
    coverage: list[tuple[Exam, int, int]]
    habits: list[Habit]
    debt: list[Task]
    snowball: tuple[int, int]
    courses: list[CourseLine]
    screen: list[tuple[date, int | None]] = field(default_factory=list)


def build(s: Session, today: date) -> Dashboard:
    weeks = weekly_series(s, today)
    return Dashboard(
        weeks=weeks,
        best_hours=best_start_hours(s, today),
        ratios=subject_ratios(s),
        coverage=revision_coverage(s),
        habits=habits(s, today),
        debt=open_debt(s),
        snowball=snowball(s, today),
        courses=course_lines(s, today),
        screen=[(w.week_start, screen_time(s, w.week_start)) for w in weeks],
    )
