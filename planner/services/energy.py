"""Learned energy windows: your start rate in each energy window (last 8 weeks)
-> a suggested level. Nothing changes until you press Apply (Settings → Energy)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.engine.extras import learned_level
from planner.models import Block, EnergyWindow
from planner.services.actionlog import log
from planner.timeutil import now, to_local

WEEKS = 8


@dataclass
class Suggestion:
    window: EnergyWindow
    started: int
    total: int
    level: str  # suggested

    @property
    def rate(self) -> float:
        return self.started / self.total


def suggestions(s: Session, now_dt: datetime | None = None) -> list[Suggestion]:
    now_dt = now_dt or now()
    q = select(Block).where(Block.result.is_not(None), Block.start >= now_dt - timedelta(weeks=WEEKS), Block.kind != "gym")
    blocks = [(to_local(b.start), b.result in ("done", "half") or b.started_at is not None) for b in s.scalars(q)]
    out = []
    for w in s.scalars(select(EnergyWindow).order_by(EnergyWindow.weekday, EnergyWindow.start_time)):
        hits = [ok for t, ok in blocks if t.weekday() == w.weekday and w.start_time <= t.strftime("%H:%M") < w.end_time]
        level = learned_level(sum(hits), len(hits))
        if level and level != w.level:
            out.append(Suggestion(w, sum(hits), len(hits), level))
    return out


def apply(s: Session, window_id: int, level: str) -> None:
    w = s.get(EnergyWindow, window_id)
    if w and level in ("high", "medium", "low"):
        log(s, "energy_learned", {"window": w.id, "from": w.level, "to": level})
        w.level = level
