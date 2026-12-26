"""Applications (spring weeks, internships, orientation) and "waiting for a reply"."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.models import Application, Task, Waiting
from planner.services.actionlog import log
from planner.timeutil import now

STAGES = ["todo", "applied", "interview", "offer", "rejected", "dropped"]
STAGE_LABELS = {"todo": "📝 To apply", "applied": "📨 Applied", "interview": "🗣 Interview",
                "offer": "🎉 Offer", "rejected": "✖ Rejected", "dropped": "🗑 Dropped"}
APPLY_MINUTES = 120


# ---------------------------------------------------------------- applications
def add_application(s: Session, org: str, programme: str, deadline: datetime | None, link: str = "") -> Application:
    """New application. With a deadline, an "Apply: …" task joins the plan."""
    if not org.strip():
        raise ValueError("Organisation is required.")
    a = Application(org=org.strip(), programme=programme.strip(), deadline=deadline, link=link.strip())
    s.add(a)
    s.flush()
    if deadline:
        t = Task(title=f"Apply: {a.org}{' — ' + a.programme if a.programme else ''}", category="admin", deadline=deadline,
                 base_priority=3, est_minutes=APPLY_MINUTES, remaining_minutes=APPLY_MINUTES, source="application",
                 source_ref=f"app:{a.id}", tiny_step="Open the form and fill in just your name.")
        s.add(t)
        s.flush()
        a.task_id = t.id
    log(s, "add_application", {"id": a.id, "org": a.org})
    return a


def set_stage(s: Session, app_id: int, stage: str) -> None:
    """Moving past "to apply" closes the apply task (done if applied, dropped if you gave up)."""
    a = s.get(Application, app_id)
    if a is None or stage not in STAGES:
        return
    a.stage, a.updated_at = stage, now()
    t = s.get(Task, a.task_id) if a.task_id else None
    if t and t.status == "open" and stage != "todo":
        t.status = "dropped" if stage == "dropped" else "done"
        t.done_at = now() if t.status == "done" else None
        for b in t.blocks:
            if b.result is None and b.state in ("proposed", "approved") and b.end > now():
                b.state = "dropped"  # frees the time again
    log(s, "application_stage", {"id": a.id, "stage": stage})


def applications(s: Session) -> list[Application]:
    order = {k: i for i, k in enumerate(STAGES)}
    return sorted(s.scalars(select(Application)),
                  key=lambda a: (order.get(a.stage, 9), a.deadline.timestamp() if a.deadline else float("inf")))


# ---------------------------------------------------------------- waiting for a reply
def add_waiting(s: Session, who: str, what: str, since: date, nudge_days: int | None = None) -> Waiting:
    if not who.strip() or not what.strip():
        raise ValueError("Who and what are required.")
    w = Waiting(who=who.strip(), what=what.strip(), since=since,
                nudge_days=nudge_days or int(settings.get(s, "waiting_nudge_days")))
    s.add(w)
    s.flush()
    return w


def close_waiting(s: Session, waiting_id: int) -> None:
    w = s.get(Waiting, waiting_id)
    if w:
        w.done = True


def open_waiting(s: Session) -> list[Waiting]:
    return list(s.scalars(select(Waiting).where(Waiting.done.is_(False)).order_by(Waiting.since)))


def overdue_waiting(s: Session, today: date) -> list[Waiting]:
    """Still no reply after `nudge_days`: time to follow up."""
    return [w for w in open_waiting(s) if today - w.since >= timedelta(days=w.nudge_days)]
