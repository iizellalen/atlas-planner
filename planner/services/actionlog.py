"""Record every plan-changing action (needed for the night debrief and undo later)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.models import ActionLog


def log(s: Session, action: str, payload: dict | None = None, actor: str = "user") -> None:
    s.add(ActionLog(actor=actor, action=action, payload=payload or {}))


def recent(s: Session, limit: int = 50) -> list[ActionLog]:
    return list(s.scalars(select(ActionLog).order_by(ActionLog.ts.desc(), ActionLog.id.desc()).limit(limit)))
