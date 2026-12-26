"""What-if simulator: "add this course / a 4th gym day — what breaks?"

It plans the week twice INSIDE A SAVEPOINT and rolls everything back, so nothing
you see here is ever saved: same scheduler, same rules, zero risk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy.orm import Session

from planner import settings
from planner.models import Task
from planner.services import planning
from planner.timeutil import now


@dataclass
class Outcome:
    unplaced: dict[str, int] = field(default_factory=dict)  # title -> minutes that don't fit
    gym_missing: int = 0
    load_min: int = 0
    cap_min: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass
class WhatIf:
    before: Outcome
    after: Outcome

    @property
    def broken(self) -> dict[str, int]:
        """What fit before and no longer fits (or fits less) with the change."""
        return {t: m - self.before.unplaced.get(t, 0) for t, m in self.after.unplaced.items()
                if m > self.before.unplaced.get(t, 0)}


def _plan(s: Session, ws: date, now_dt: datetime, change) -> Outcome:
    sp = s.begin_nested()
    try:
        change()
        s.flush()
        p = planning.generate_proposal(s, ws, now_dt)
        out = Outcome({}, len(p.gym_unplaced), p.result.total_load, p.result.total_cap, list(p.warnings))
        for u in p.result.unplaced:
            out.unplaced[u.title] = out.unplaced.get(u.title, 0) + u.minutes
        return out
    finally:
        sp.rollback()
        s.expire_all()


def simulate(s: Session, ws: date, extra_minutes: int = 0, title: str = "", extra_gym: int = 0,
             now_dt: datetime | None = None) -> WhatIf:
    """Plan week `ws` as it is, then with `extra_minutes` of new work and/or `extra_gym` more sessions."""
    now_dt = now_dt or now()

    def change():
        if extra_minutes > 0:
            s.add(Task(title=title.strip() or "New course", category="course", base_priority=2, est_minutes=extra_minutes,
                       remaining_minutes=extra_minutes, week_start=ws, source="whatif"))
        gym_min = int(settings.get(s, "gym_minutes"))
        for k in range(extra_gym):
            s.add(Task(title=f"Gym (extra {k + 1})", category="gym", est_minutes=gym_min, remaining_minutes=gym_min,
                       week_start=ws, source="whatif"))

    return WhatIf(_plan(s, ws, now_dt, lambda: None), _plan(s, ws, now_dt, change))
