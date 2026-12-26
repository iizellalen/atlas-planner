"""Monthly / yearly goals with #tags.

A goal = "10 h on #cs50 this month". Tasks with goal_tag "cs50" count toward it
(quick capture: write "#cs50"). Each week gets its share:

    weekly share = hours still to do ÷ weeks left in the month (or year)

While this week's share isn't reached, tasks with that tag get a ×1.2 score boost
(see planning.task_score), so the plan leans toward the goal without forcing it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.models import Block, Goal, Task
from planner.timeutil import day_start, week_start

GOAL_BOOST = 1.2


def period(g: Goal) -> tuple[date, date]:
    s0 = g.period_start
    if g.horizon == "year":
        return s0, date(s0.year + 1, s0.month, s0.day)
    nm = date(s0.year + (s0.month == 12), s0.month % 12 + 1, 1)
    return s0, nm


def minutes_done(s: Session, tag: str, lo: date, hi: date) -> int:
    q = (select(Block).join(Task).where(Task.goal_tag == tag, Block.result.in_(["done", "half"]),
                                        Block.start >= day_start(lo), Block.start < day_start(hi)))
    return sum(b.actual_minutes or 0 for b in s.scalars(q))


@dataclass
class GoalStatus:
    goal: Goal
    done_h: float
    target_h: float
    weekly_share_h: float  # what this week should contribute
    this_week_h: float

    @property
    def fraction(self) -> float:
        return min(self.done_h / self.target_h, 1.0) if self.target_h else 0.0

    @property
    def behind_this_week(self) -> bool:
        return self.this_week_h < self.weekly_share_h


def status(s: Session, g: Goal, today: date) -> GoalStatus:
    lo, hi = period(g)
    done = minutes_done(s, g.tag, lo, hi) / 60
    ws = week_start(today)
    this_week = minutes_done(s, g.tag, ws, ws + timedelta(days=7)) / 60
    done_before_week = done - this_week
    weeks_left = max(1, math.ceil((hi - ws).days / 7))
    share = max(g.target_hours - done_before_week, 0) / weeks_left
    return GoalStatus(g, round(done, 1), g.target_hours, round(share, 1), round(this_week, 1))


def current(s: Session, today: date) -> list[GoalStatus]:
    out = []
    for g in s.scalars(select(Goal).where(Goal.active.is_(True)).order_by(Goal.horizon, Goal.id)):
        lo, hi = period(g)
        if lo <= today < hi:
            out.append(status(s, g, today))
    return out


def boosted_tags(s: Session, today: date) -> set[str]:
    """Tags whose goal hasn't got its share this week -> their tasks get ×1.2."""
    return {st.goal.tag for st in current(s, today) if st.behind_this_week}


def add_goal(s: Session, title: str, tag: str, horizon: str, target_hours: float, today: date) -> Goal:
    start = date(today.year, 1, 1) if horizon == "year" else date(today.year, today.month, 1)
    g = Goal(title=title, tag=tag.strip().lstrip("#").lower(), horizon=horizon, period_start=start, target_hours=target_hours)
    s.add(g)
    s.flush()
    return g


def known_tags(s: Session) -> list[str]:
    return sorted({g.tag for g in s.scalars(select(Goal).where(Goal.active.is_(True)))})
