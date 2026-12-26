"""Simple statistics used by the Sunday review (the full dashboard is Phase 2)."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.models import Block, Task
from planner.services.planning import estimate_ratios
from planner.timeutil import day_start


@dataclass
class WeekStats:
    week_start: date
    planned_blocks: int = 0
    checked: int = 0
    results: Counter = field(default_factory=Counter)
    planned_minutes: int = 0
    actual_minutes: int = 0
    minutes_by_category: dict[str, int] = field(default_factory=dict)
    carried_tasks: int = 0

    @property
    def start_rate(self) -> float | None:
        """Share of checked blocks you at least started (Half counts as a start)."""
        if not self.checked:
            return None
        return (self.results["done"] + self.results["half"]) / self.checked

    @property
    def done_rate(self) -> float | None:
        return self.results["done"] / self.checked if self.checked else None


def week_stats(s: Session, ws: date) -> WeekStats:
    lo, hi = day_start(ws), day_start(ws + timedelta(days=7))
    blocks = list(s.scalars(select(Block).where(Block.state == "approved", Block.start >= lo, Block.start < hi)))
    st = WeekStats(ws, planned_blocks=len(blocks))
    by_cat: dict[str, int] = defaultdict(int)
    carried: set[int] = set()
    for b in blocks:
        st.planned_minutes += b.minutes
        if b.result:
            st.checked += 1
            st.results[b.result] += 1
            st.actual_minutes += b.actual_minutes or 0
            by_cat[b.kind] += b.actual_minutes or 0
            if b.result in ("half", "missed"):
                carried.add(b.task_id)
    st.minutes_by_category = dict(by_cat)
    st.carried_tasks = len(carried)
    return st


def subject_ratios(s: Session) -> dict[str, float]:
    return {k: v for k, v in estimate_ratios(s).items() if v != 1.0}


def open_debt(s: Session, min_carry: int = 2) -> list[Task]:
    return list(
        s.scalars(select(Task).where(Task.status == "open", Task.carry_count >= min_carry).order_by(Task.carry_count.desc()))
    )


@dataclass
class Experiment:
    week_start: date
    change: str  # the "one thing to change" you wrote in the Sunday review for this week
    rate: float | None  # start rate that week
    before: float | None  # start rate the week before


def experiments(s, current_ws: date, n: int = 4) -> list[Experiment]:
    """Weekly experiment: the change you picked each week, and whether your start rate moved."""
    from planner.models import WeeklyReview

    rows = s.scalars(select(WeeklyReview).where(WeeklyReview.week_start <= current_ws, WeeklyReview.change != "")
                     .order_by(WeeklyReview.week_start.desc()).limit(n))
    return [Experiment(r.week_start, r.change, week_stats(s, r.week_start).start_rate,
                       week_stats(s, r.week_start - timedelta(days=7)).start_rate) for r in rows]
