"""Plan history & undo: every approved week (and every re-plan) is saved as a snapshot.

- versions(): the snapshots of a week, newest first
- plan_vs_reality(): what you planned (first approval) vs what you really did
- restore(): put the plan back like a snapshot (blocks you already checked in are never touched)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.models import Block, PlanVersion
from planner.services import planning
from planner.services.actionlog import log
from planner.timeutil import local_date, week_days

REASON_LABELS = {
    "approve": "Week approved",
    "before_replan": "Before a re-plan",
    "before_overwhelm": "Before “I'm overwhelmed”",
    "before_restore": "Before a restore",
}
ALL_STATES = ("proposed", "approved", "dropped", "removed", "cleared")


def versions(s: Session, ws: date) -> list[PlanVersion]:
    return list(s.scalars(select(PlanVersion).where(PlanVersion.week_start == ws).order_by(PlanVersion.id.desc())))


@dataclass
class DayCompare:
    day: date
    planned: int  # minutes planned at the first approval
    done: int  # minutes really worked (✅ + 🟡)


def plan_vs_reality(s: Session, ws: date) -> tuple[list[DayCompare], list[dict]]:
    """Per day: planned (first approval of the week) vs real minutes; plus the planned blocks with their outcome."""
    first = s.scalars(
        select(PlanVersion).where(PlanVersion.week_start == ws, PlanVersion.reason == "approve").order_by(PlanVersion.id)
    ).first()
    planned_rows = first.snapshot_json if first else []
    planned = {d: 0 for d in week_days(ws)}
    rows = []
    for r in planned_rows:
        start, end = datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])
        d = local_date(start)
        if r.get("kind") != "gym" and d in planned:
            planned[d] += int((end - start).total_seconds() // 60)
        b = s.get(Block, r["block_id"])
        rows.append({"title": r["title"], "start": start, "outcome": b.result if b else None,
                     "moved": bool(b and b.start.isoformat() != r["start"]), "state": b.state if b else "gone"})
    done = {d: 0 for d in week_days(ws)}
    for b in planning.week_blocks(s, ws, ("approved",)):
        if b.result in ("done", "half") and b.kind != "gym" and local_date(b.start) in done:
            done[local_date(b.start)] += b.actual_minutes or 0
    return [DayCompare(d, planned[d], done[d]) for d in week_days(ws)], rows


def restore(s: Session, version_id: int) -> int:
    """Undo back to a snapshot. Returns the number of blocks changed.

    - blocks in the snapshot that you haven't checked in -> back to their saved time, approved
    - approved blocks that were NOT in the snapshot (added later) -> removed
    - anything you already checked in stays exactly as it is
    """
    v = s.get(PlanVersion, version_id)
    if v is None:
        return 0
    ws = v.week_start
    planning.snapshot_week(s, ws, "before_restore")  # the restore itself can be undone
    snap = {r["block_id"]: r for r in v.snapshot_json}
    n = 0
    for b in planning.week_blocks(s, ws, ALL_STATES):
        if b.result is not None:
            continue
        if b.id in snap:
            r = snap[b.id]
            start, end = datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])
            if b.state != "approved" or b.start != start or b.end != end:
                b.state, b.start, b.end = "approved", start, end
                n += 1
        elif b.state == "approved":
            b.state = "removed"
            n += 1
    log(s, "restore_plan", {"version_id": v.id, "week": ws.isoformat(), "changed": n})
    s.flush()
    return n


def week_options(s: Session, around: date, n: int = 8) -> list[date]:
    """Weeks that have history, newest first (plus the current one)."""
    weeks = {v.week_start for v in s.scalars(select(PlanVersion))}
    weeks.add(around)
    return sorted(weeks, reverse=True)[:n] if weeks else [around - timedelta(days=7 * i) for i in range(n)]
