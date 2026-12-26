"""Every automatic action of the secretary goes through `act()`.

Autonomy levels (Settings → Notifications & secretary):
  0 = ask for everything: every action is only PROPOSED (you approve it on /secretary)
  1 = default: small stuff is done automatically — adding alarms to your reminders,
      moving a reminder to the right list, archiving the app's own old items, adding
      tasks from Moodle. Anything coming from email, or creating an exam, waits for your tap.
      (Time blocks are never created or moved by the secretary: that's always the
      Week page / re-plan diff, with your approval.)
  2 = level 1 + the rules YOU ticked in AUTO_RULES (e.g. "a GitHub commit marks the
      coding block done"). Exams stay your call at every level.

Every action is logged (action_log, actor="secretary"), listed in the night debrief,
and can be undone on /secretary.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.models import Block, Event, Exam, SecretaryAction, Task, Waiting
from planner.services.actionlog import log
from planner.timeutil import now

ALWAYS_ASK = 99
RULE_ONLY = 3  # automatic only at level 2, and only if you ticked it
REQUIRED_LEVEL = {
    "add_task": 1,  # e.g. a Moodle assignment -> a task (no time block yet)
    "reminder_alarms": 1,
    "reminder_move": 1,
    "archive_ours": 1,
    "add_exam": ALWAYS_ASK,  # an exam creates revision blocks -> always your call
    "mark_done": RULE_ONLY,  # GitHub commit / Codeforces submission during a block
    "move_block": ALWAYS_ASK,  # asked from the CLI (Claude Code): moves time -> always your tap
    "add_waiting": ALWAYS_ASK,  # a follow-up found in your Sent folder: follow-ups are always your call
    "close_waiting": ALWAYS_ASK,  # they replied: you close it
    "nextup_task": ALWAYS_ASK,  # a NextUp task -> an Atlas task: you pick which ones Atlas plans
    "resource_task": ALWAYS_ASK,  # a Resources item tagged watch / apply / practice… -> a task, if you say so
    "trip": ALWAYS_ASK,  # a booked flight-finder journey: travel mode + flight events with a leave-by alert
    "nextup_done": 1,  # you ticked it in NextUp -> the linked Atlas task is done too (undo on the Desk)
    # Decision 7: small things the user asked Claude for happen right away (record_done), with an Undo.
    "task_done": ALWAYS_ASK,
    "checkin": ALWAYS_ASK,
    "memory_add": ALWAYS_ASK,
}
# Rules you may make fully automatic at level 2 (Secretary page).
AUTO_RULES = {"mark_done": "A GitHub commit / Codeforces submission marks that block done"}


def level(s: Session) -> int:
    return int(settings.get(s, "autonomy_level"))


def allowed(s: Session, kind: str) -> bool:
    """May the secretary do this kind of action by itself right now?"""
    lv = level(s)
    if lv >= REQUIRED_LEVEL.get(kind, ALWAYS_ASK):
        return True
    return lv >= 2 and kind in AUTO_RULES and kind in (settings.get(s, "auto_rules") or [])


def act(s: Session, kind: str, title: str, payload: dict, key: str, store=None,
        now_dt: datetime | None = None, propose_only: bool = False) -> SecretaryAction | None:
    """Do (level allows it) or propose an action. Same `key` twice -> ignored (returns None).
    propose_only=True (e.g. APPLE_DRY_RUN): never do it, just propose."""
    if s.scalars(select(SecretaryAction.id).where(SecretaryAction.dedupe_key == key)).first():
        return None
    import os

    a = SecretaryAction(kind=kind, title=title, payload=dict(payload), dedupe_key=key, created_at=now_dt or now(),
                        origin=(os.environ.get("ATLAS_ORIGIN") or "")[:60])  # chat / thinking run: shown there
    s.add(a)
    s.flush()
    if not propose_only and allowed(s, kind):
        execute(s, a, store, now_dt)
    return a


def origin() -> str:
    """Who is calling: ATLAS_ORIGIN is set by Atlas for Claude's chat (chat:<turn>) and thinking runs (think:<id>)."""
    import os

    return (os.environ.get("ATLAS_ORIGIN") or "cli")[:60]


def record_done(s: Session, kind: str, title: str, payload: dict, origin_: str | None = None,
                now_dt: datetime | None = None) -> SecretaryAction:
    """Something already done for the user (decision 7: small writes the user asked for). Shown with an Undo
    in the chat and on the Desk, at every autonomy level."""
    import uuid

    payload = dict(payload)
    if "snapshot" in payload:  # the state right after the change: Undo refuses once anything changed since
        s.flush()
        payload["after"] = snapshot(s, [int(x) for x in payload["snapshot"].get("tasks", {})])
    a = SecretaryAction(kind=kind, title=title[:300], payload=payload, status="done",
                        dedupe_key=f"{kind}:{uuid.uuid4().hex}", created_at=now_dt or now(), done_at=now_dt or now(),
                        origin=origin_ if origin_ is not None else origin())
    s.add(a)
    s.flush()
    log(s, f"secretary_{kind}", {"action_id": a.id, "title": a.title}, actor=a.origin or "secretary")
    return a


# ---- exact undo of a task change: every column of the tasks and their blocks, before the change
def _enc(v):
    if isinstance(v, datetime):
        return {"__dt": v.isoformat()}
    if isinstance(v, date):
        return {"__d": v.isoformat()}
    return v


def _dec(v):
    if isinstance(v, dict) and "__dt" in v:
        return datetime.fromisoformat(v["__dt"])
    if isinstance(v, dict) and "__d" in v:
        return date.fromisoformat(v["__d"])
    return v


def _row(obj) -> dict:
    return {c.key: _enc(getattr(obj, c.key)) for c in obj.__table__.columns}


def snapshot(s: Session, task_ids: list[int]) -> dict:
    out = {"tasks": {}, "blocks": {}}
    for tid in task_ids:
        t = s.get(Task, tid)
        if t is None:
            continue
        out["tasks"][str(t.id)] = _row(t)
        for b in t.blocks:
            out["blocks"][str(b.id)] = _row(b)
    return out


def restore(s: Session, snap: dict) -> None:
    """Back to the snapshot (task + block columns; course / topic side effects are not rolled back)."""
    for tid, cols in snap.get("tasks", {}).items():
        t = s.get(Task, int(tid))
        if t is None:
            continue
        for k, v in cols.items():
            setattr(t, k, _dec(v))
        for b in list(t.blocks):
            if str(b.id) not in snap.get("blocks", {}):
                s.delete(b)  # created by the change
    for bid, cols in snap.get("blocks", {}).items():
        b = s.get(Block, int(bid))
        if b is not None:
            for k, v in cols.items():
                setattr(b, k, _dec(v))
    s.flush()


def execute(s: Session, a: SecretaryAction, store=None, now_dt: datetime | None = None) -> bool:
    try:
        _DO[a.kind](s, a, store)
    except Exception as exc:  # a store / data problem must not break the job
        a.status = "failed"
        a.payload = {**a.payload, "error": f"{type(exc).__name__}: {exc}"}
        return False
    a.status, a.done_at = "done", now_dt or now()
    log(s, f"secretary_{a.kind}", {"action_id": a.id, "title": a.title}, actor="secretary")
    return True


def undo(s: Session, action_id: int, store=None) -> bool:
    a = s.get(SecretaryAction, action_id)
    if a is None or a.status != "done":
        return False
    try:
        _UNDO[a.kind](s, a, store)
    except CannotUndo:
        return False
    a.status = "undone"
    log(s, "secretary_undo", {"action_id": a.id, "kind": a.kind})
    return True


def approve(s: Session, action_id: int, store=None) -> bool:
    a = s.get(SecretaryAction, action_id)
    return bool(a and a.status == "proposed" and execute(s, a, store))


def reject(s: Session, action_id: int) -> None:
    a = s.get(SecretaryAction, action_id)
    if a and a.status == "proposed":
        a.status = "rejected"


def since(s: Session, when: datetime) -> list[SecretaryAction]:
    q = select(SecretaryAction).where(SecretaryAction.created_at >= when).order_by(SecretaryAction.id)
    return list(s.scalars(q))


def pending(s: Session) -> list[SecretaryAction]:
    return list(s.scalars(select(SecretaryAction).where(SecretaryAction.status == "proposed").order_by(SecretaryAction.id)))


# ---------------------------------------------------------------- handlers
def _iso(v):
    return datetime.fromisoformat(v) if v else None


def _do_add_task(s, a, store):
    p = a.payload
    t = Task(title=p["title"], category=p.get("category", "homework"), subject=p.get("subject", ""),
             deadline=_iso(p.get("deadline")), base_priority=int(p.get("priority", 2)),
             est_minutes=int(p.get("est", 60)), remaining_minutes=int(p.get("est", 60)),
             source=p.get("source", "secretary"), source_ref=p.get("source_ref", ""), tiny_step=p.get("tiny", ""),
             goal_tag=p.get("goal_tag", ""))
    s.add(t)
    s.flush()
    a.payload = {**p, "task_id": t.id}


def _undo_add_task(s, a, store):
    t = s.get(Task, a.payload.get("task_id"))
    if t and not any(b.result for b in t.blocks):
        t.status = "dropped"
        for b in t.blocks:
            if b.state in ("proposed", "approved") and b.result is None:
                b.state = "dropped"


def _do_nextup_done(s, a, store):
    t = s.get(Task, a.payload["task_id"])
    if t is None or t.status != "open":
        raise ValueError("task is no longer open")
    t.status, t.done_at = "done", now()


def _undo_nextup_done(s, a, store):
    t = s.get(Task, a.payload["task_id"])
    if t and t.status == "done":
        t.status, t.done_at = "open", None


def _do_trip(s, a, store):
    p = a.payload
    have = set(settings.get(s, "travel_days"))
    added = [d for d in p["days"] if d not in have]
    settings.set_(s, "travel_days", sorted(have | set(added)))
    margin, ids = int(settings.get(s, "flight_airport_min")), []
    for n, f in enumerate(p["flights"]):
        start, end = _iso(f["start"]), _iso(f["end"])
        ev = Event(source="flight", uid=f"flight:{p['sid']}:{n}:{f['start']}", title=f["title"], kind="personal",
                   start=start, end=end if end > start else start + timedelta(hours=1), location=f"Airport {f['airport']}",
                   is_fixed=True, description=f"leave_min:{int(f['ground_min']) + margin}")
        s.add(ev)
        s.flush()
        ids.append(ev.id)
    a.payload = {**p, "added_days": added, "event_ids": ids}


def _undo_trip(s, a, store):
    added = set(a.payload.get("added_days", []))
    settings.set_(s, "travel_days", [d for d in settings.get(s, "travel_days") if d not in added])
    for i in a.payload.get("event_ids", []):
        ev = s.get(Event, i)
        if ev:
            s.delete(ev)


def _spec_with_alarms(item, alarms):
    from planner.sync.base import ItemSpec

    return ItemSpec(item.title, item.start, item.end, item.due, item.notes, list(alarms))


def _do_alarms(s, a, store):
    item = store.get(a.payload["external_id"])
    if item is None:
        raise ValueError("reminder not found")
    a.payload = {**a.payload, "before": [x.isoformat() for x in item.alarms]}
    new = sorted(set(item.alarms) | {_iso(x) for x in a.payload["alarms"]})
    store.update(item.id, _spec_with_alarms(item, new))


def _undo_alarms(s, a, store):
    item = store.get(a.payload["external_id"])
    if item is not None:
        store.update(item.id, _spec_with_alarms(item, [_iso(x) for x in a.payload.get("before", [])]))


def _do_move(s, a, store):
    store.ensure_list(a.payload.get("kind", "reminder"), a.payload["to"])
    store.move(a.payload["external_id"], a.payload["to"])


def _undo_move(s, a, store):
    store.move(a.payload["external_id"], a.payload["from"])


def _do_archive(s, a, store):
    store.ensure_list(a.payload.get("kind", "reminder"), a.payload["archive"])
    store.move(a.payload["external_id"], a.payload["archive"], completed=True if a.payload.get("kind", "reminder") == "reminder" else None)
    from planner.models import AppleLink

    lk = s.scalars(select(AppleLink).where(AppleLink.external_id == a.payload["external_id"])).first()
    if lk:
        lk.archived = True


def _undo_archive(s, a, store):
    store.move(a.payload["external_id"], a.payload["from"], completed=False if a.payload.get("kind", "reminder") == "reminder" else None)


def _do_add_exam(s, a, store):
    from planner.services import catalog

    p = a.payload
    start = _iso(p["start"])
    ex = catalog.add_manual_exam(s, p["title"], p.get("subject", ""), start, _iso(p.get("end")) or start, float(p.get("coef", 1)))
    a.payload = {**p, "exam_id": ex.id}


def _undo_add_exam(s, a, store):
    from planner.services import catalog

    ex = s.get(Exam, a.payload.get("exam_id"))
    if ex:
        catalog.set_exam_status(s, ex.id, "ignored")
        if ex.event_id:
            from planner.models import Event

            ev = s.get(Event, ex.event_id)
            if ev:
                ev.status = "cancelled"  # frees the time again (never deleted)


def _do_mark_done(s, a, store):
    from planner.services import checkin

    b = s.get(Block, a.payload["block_id"])
    if b is None or b.state != "approved" or b.result is not None:
        raise ValueError("block already checked in")
    t = b.task
    a.payload = {**a.payload, "before": {"status": t.status, "remaining": t.remaining_minutes, "carry": t.carry_count,
                                         "needs_decision": t.needs_decision}}
    others = [x for x in t.blocks if x.id != b.id and x.result is None and x.state == "approved"]
    checkin.submit_checkin(s, [checkin.CheckinEntry(b.id, "done", finished_task=not others, note=a.payload.get("why", ""))])


def _undo_mark_done(s, a, store):
    # Exact because mark_done is only proposed for blocks without a course module / exam topic.
    b = s.get(Block, a.payload["block_id"])
    if b is None:
        return
    before = a.payload["before"]
    b.result = b.actual_minutes = b.checked_in_at = None
    b.check_in_response = ""
    t = b.task
    t.status, t.remaining_minutes, t.carry_count = before["status"], before["remaining"], before["carry"]
    t.needs_decision = before["needs_decision"]
    if t.status != "done":
        t.done_at = None


def _do_move_block(s, a, store):
    from planner.services import planning

    b = s.get(Block, a.payload["block_id"])
    if b is None:
        raise ValueError("block not found")
    a.payload = {**a.payload, "old_start": b.start.isoformat(), "minutes": b.minutes}
    errors = planning.move_block(s, b.id, _iso(a.payload["start"]), b.minutes)
    if errors:
        raise ValueError("; ".join(errors))


def _undo_move_block(s, a, store):
    from planner.services import planning

    planning.move_block(s, a.payload["block_id"], _iso(a.payload["old_start"]), int(a.payload["minutes"]),
                        validate=False)  # undo: back where it was


def _do_add_waiting(s, a, store):
    from planner.services import pipeline

    p = a.payload
    w = pipeline.add_waiting(s, p["who"], p["what"], date.fromisoformat(p["since"]))
    w.account, w.message_id = p.get("account", ""), p.get("message_id", "")
    a.payload = {**p, "waiting_id": w.id}


def _undo_add_waiting(s, a, store):
    w = s.get(Waiting, a.payload.get("waiting_id"))
    if w:
        s.delete(w)  # the row was created by this action only


def _do_close_waiting(s, a, store):
    w = s.get(Waiting, a.payload["waiting_id"])
    if w is None:
        raise ValueError("follow-up not found")
    w.done = True


def _undo_close_waiting(s, a, store):
    w = s.get(Waiting, a.payload["waiting_id"])
    if w:
        w.done = False


class CannotUndo(ValueError):
    pass


def _undo_snapshot(s, a, store):
    after = a.payload.get("after")
    ids = [int(x) for x in (a.payload.get("snapshot") or {}).get("tasks", {})]
    if after is not None and json.loads(json.dumps(snapshot(s, ids), default=str)) != json.loads(json.dumps(after, default=str)):
        raise CannotUndo("Changed since (a re-plan or another check-in): undo it by hand.")
    restore(s, a.payload.get("snapshot") or {})


def _undo_memory_add(s, a, store):
    from planner.models import MemoryFact

    f = s.get(MemoryFact, a.payload.get("fact_id"))
    if f is not None:
        f.status = "forgotten"


def _not_proposable(s, a, store):
    raise ValueError("done directly (record_done), never proposed")


_DO: dict[str, Callable] = {"task_done": _not_proposable, "checkin": _not_proposable, "memory_add": _not_proposable,
                            "add_task": _do_add_task, "reminder_alarms": _do_alarms, "reminder_move": _do_move,
                            "archive_ours": _do_archive, "add_exam": _do_add_exam, "mark_done": _do_mark_done,
                            "move_block": _do_move_block, "add_waiting": _do_add_waiting, "close_waiting": _do_close_waiting,
                            "nextup_task": _do_add_task, "nextup_done": _do_nextup_done,
                            "resource_task": _do_add_task, "trip": _do_trip}
_UNDO: dict[str, Callable] = {"task_done": _undo_snapshot, "checkin": _undo_snapshot, "memory_add": _undo_memory_add,
                              "add_task": _undo_add_task, "reminder_alarms": _undo_alarms, "reminder_move": _undo_move,
                              "archive_ours": _undo_archive, "add_exam": _undo_add_exam, "mark_done": _undo_mark_done,
                              "move_block": _undo_move_block, "add_waiting": _undo_add_waiting,
                              "close_waiting": _undo_close_waiting, "nextup_task": _undo_add_task,
                              "nextup_done": _undo_nextup_done, "resource_task": _undo_add_task,
                              "trip": _undo_trip}
