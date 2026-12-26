"""Apple sync: read first, then (if allowed) write. Platform-independent: the store
is passed in (EventKit on your Mac, FakeStore in tests / demo).

READ (always safe, never writes to Apple):
  1. a reminder WE wrote for a block was ticked on your phone -> the block is ✅ Done
     a reminder of yours that you turned into a task was ticked -> the task is done
  2. your Apple calendars marked "busy" -> fixed events (the planner avoids them)
  3. your other reminders -> the Inbox (you choose: make a task / ignore)

WRITE (only when Apple sync is on; dry-run by default):
  approved blocks (yesterday … +14 days) and deadlines -> Reminders and/or Calendar,
  in the "Atlas" list / calendar (Apple page; items in the old "Plannner" list keep being updated by ID). Changes = update. Gone from the plan = archive.
  Every write is in the action log with a batch id -> "Undo last sync".
"""

from __future__ import annotations

import secrets
import sys
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.ingest.ics_common import RawEvent
from planner.models import ActionLog, AppleLink, Block, Task
from planner.services import checkin
from planner.services.actionlog import log
from planner.subjects import load_rules
from planner.sync.base import EVENT, REMINDER, ItemSpec, Store, StoreError
from planner.sync.plan import Desired, LinkInfo, Op, fingerprint, plan_ops
from planner.timeutil import add_minutes, day_end, day_start, local_date, local_dt, now

HORIZON_DAYS = 14


# ---------------------------------------------------------------- which store
_demo_store = None


def get_store(mode: str | None = None):
    """FakeStore in demo mode; EventKit on a Mac (if pyobjc is installed); else None."""
    global _demo_store
    mode = mode or config.current_mode()
    if mode == "demo":
        if _demo_store is None:
            from planner.services.demo import demo_apple_store

            _demo_store = demo_apple_store()
        return _demo_store
    if sys.platform != "darwin":
        return None
    try:
        from planner.apple.eventkit import EventKitStore
    except ImportError:
        return None
    return EventKitStore()


def reset_demo_store() -> None:
    global _demo_store
    _demo_store = None


# ---------------------------------------------------------------- spec <-> json
def spec_to_json(sp: ItemSpec) -> dict:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"title": sp.title, "start": iso(sp.start), "end": iso(sp.end), "due": iso(sp.due), "notes": sp.notes,
            "alarms": [a.isoformat() for a in sp.alarms]}


def spec_from_json(d: dict) -> ItemSpec:
    dt = lambda v: datetime.fromisoformat(v) if v else None  # noqa: E731
    return ItemSpec(d.get("title", ""), dt(d.get("start")), dt(d.get("end")), dt(d.get("due")), d.get("notes", ""),
                    [datetime.fromisoformat(a) for a in d.get("alarms", [])])


# ---------------------------------------------------------------- what we want
def _kinds(s: Session) -> list[str]:
    mode = settings.get(s, "apple_mode")
    return {"reminders": [REMINDER], "calendar": [EVENT], "both": [REMINDER, EVENT]}.get(mode, [REMINDER])


def desired_items(s: Session, now_dt: datetime) -> list[Desired]:
    """Everything the approved plan says should be in Apple Reminders / Calendar."""
    today = local_date(now_dt)
    lo, hi = day_start(today - timedelta(days=1)), day_end(today + timedelta(days=HORIZON_DAYS))
    alarm_min = int(settings.get(s, "alarm_minutes_before"))
    kinds = _kinds(s)
    base = config.public_url()
    out: list[Desired] = []
    q = select(Block).where(Block.state == "approved", Block.start >= lo, Block.start <= hi).order_by(Block.start)
    for b in s.scalars(q):
        notes = [f"👉 {b.tiny_step}" if b.tiny_step else ""]
        if b.task and b.task.low_energy_version:
            notes.append(f"Low on energy: {b.task.low_energy_version}")
        notes.append(f"{base}/blocks/{b.id}")
        alarm = [add_minutes(b.start, -alarm_min)]
        text = "\n".join(n for n in notes if n)
        for k in kinds:
            if k == REMINDER:
                out.append(Desired(f"block:{b.id}", REMINDER, ItemSpec(b.title, due=b.start, notes=text, alarms=alarm)))
            else:
                out.append(Desired(f"block:{b.id}", EVENT, ItemSpec(b.title, b.start, b.end, notes=text, alarms=alarm)))
    # deadlines: 18:00 the evening before + 08:00 on the day
    dq = select(Task).where(Task.status == "open", Task.source == "manual", Task.deadline.is_not(None),
                            Task.deadline >= now_dt, Task.deadline <= hi)
    for t in s.scalars(dq):
        d = local_date(t.deadline)
        alarms = [a for a in (local_dt(d - timedelta(days=1), _t(18)), local_dt(d, _t(8))) if now_dt < a < t.deadline]
        k = REMINDER if REMINDER in kinds else EVENT
        sp = ItemSpec(f"⏰ Due: {t.title}", due=t.deadline, notes=f"{base}/tasks/{t.id}", alarms=alarms) if k == REMINDER \
            else ItemSpec(f"⏰ Due: {t.title}", add_minutes(t.deadline, -15), t.deadline, notes=f"{base}/tasks/{t.id}", alarms=alarms)
        out.append(Desired(f"deadline:{t.id}", k, sp))
    return out


def _t(h: int) -> time:
    return time(h, 0)


def _our_links(s: Session) -> list[AppleLink]:
    return list(s.scalars(select(AppleLink).where(AppleLink.created_by_app.is_(True))))


def _links_in_scope(s: Session, links: list[AppleLink], now_dt: datetime) -> dict[str, LinkInfo]:
    """Links the planner is allowed to reconsider: old blocks (before yesterday) are left alone."""
    lo = day_start(local_date(now_dt) - timedelta(days=1))
    out = {}
    for lk in links:
        what = lk.key.split("|", 1)[1]
        if what.startswith("block:"):
            b = s.get(Block, int(what.split(":")[1]))
            if b is not None and b.state == "approved" and b.start < lo:
                continue  # an old block: keep its reminder as it is
        out[lk.key] = LinkInfo(what, lk.kind, lk.external_id, lk.fingerprint, lk.archived, lk.status == "gone")
    return out


def preview(s: Session, now_dt: datetime | None = None) -> list[Op]:
    """The writes a sync would do right now (nothing is written)."""
    now_dt = now_dt or now()
    return plan_ops(desired_items(s, now_dt), _links_in_scope(s, _our_links(s), now_dt))


# ---------------------------------------------------------------- the sync
@dataclass
class SyncReport:
    ok: bool = True
    message: str = ""
    done_marked: list[str] = field(default_factory=list)
    busy_imported: int = 0
    inbox_new: int = 0
    planned: list[str] = field(default_factory=list)  # op descriptions
    applied: int = 0
    dry_run: bool = True
    errors: list[str] = field(default_factory=list)
    secretary: list[str] = field(default_factory=list)  # what the reminder watcher did

    def summary(self) -> str:
        if not self.ok:
            return f"Apple: {self.message}"
        parts = []
        if self.done_marked:
            parts.append(f"{len(self.done_marked)} ticked on your phone → done")
        if self.inbox_new:
            parts.append(f"{self.inbox_new} new reminder(s) in the Inbox")
        if self.secretary:
            parts.append(f"secretary: {len(self.secretary)} action(s)")
        if self.planned:
            parts.append(f"{len(self.planned)} change(s) " + ("previewed (dry-run)" if self.dry_run else f"written ({self.applied})"))
        if self.errors:
            parts.append(f"{len(self.errors)} error(s)")
        return "Apple: " + (", ".join(parts) or "nothing to do")


def _read_done(s: Session, store: Store, rep: SyncReport, now_dt: datetime) -> None:
    for lk in s.scalars(select(AppleLink).where(AppleLink.kind == REMINDER, AppleLink.archived.is_(False))):
        what = lk.key.split("|", 1)[1]
        if not (what.startswith("block:") or lk.status == "imported"):
            continue
        it = store.get(lk.external_id)
        if it is None or not it.completed:
            continue
        if what.startswith("block:"):
            b = s.get(Block, int(what.split(":")[1]))
            if b is None or b.state != "approved" or b.result is not None:
                continue
            others = [x for x in b.task.blocks if x.id != b.id and x.result is None and x.state == "approved"]
            checkin.submit_checkin(s, [checkin.CheckinEntry(b.id, "done", finished_task=not others,
                                                            note="ticked in Apple Reminders")], now_dt)
            log(s, "apple_done_sync", {"block_id": b.id, "reminder": lk.external_id}, actor="secretary")
            rep.done_marked.append(b.title)
        elif lk.status == "imported":
            task_id = (lk.spec_json or {}).get("task_id")
            t = s.get(Task, task_id) if task_id else None
            if t and t.status == "open":
                t.status, t.done_at = "done", now_dt
                log(s, "apple_done_sync", {"task_id": t.id, "reminder": lk.external_id}, actor="secretary")
                rep.done_marked.append(t.title)
            lk.archived = True


def _read_busy(s: Session, store: Store, rep: SyncReport, now_dt: datetime) -> None:
    from planner.services.imports import upsert_events

    names = settings.get(s, "apple_busy_calendars") or []
    if not names:
        return
    d0 = local_date(now_dt) - timedelta(days=7)
    d1 = local_date(now_dt) + timedelta(days=60)
    items = store.fetch(EVENT, names, day_start(d0), day_end(d1))
    raw = [RawEvent(uid=it.id, title=it.title, start=it.start, end=it.end, location="", description="", all_day=it.all_day)
           for it in items if it.start and it.end]
    res = upsert_events(s, "apple", raw, d0, d1, load_rules())
    rep.busy_imported = res.added + res.updated


def _read_inbox(s: Session, store: Store, rep: SyncReport) -> None:
    ours = {settings.get(s, "apple_list_name"), settings.get(s, "apple_archive_name"), *settings.get(s, "apple_old_list_names")}
    wanted = settings.get(s, "apple_inbox_lists") or [n for n in store.lists(REMINDER) if n not in ours]
    known = {lk.external_id for lk in s.scalars(select(AppleLink))}
    for it in store.fetch(REMINDER, wanted):
        if it.id in known:
            continue
        s.add(AppleLink(key=f"inbox|{it.id}", kind=REMINDER, external_id=it.id, list_name=it.list_name,
                        created_by_app=False, status="new", title=it.title,
                        spec_json={"due": it.due.isoformat() if it.due else None, "priority": it.priority, "notes": it.notes}))
        rep.inbox_new += 1


def _drop_vanished(s: Session, store: Store) -> None:
    """You deleted one of our items on your phone -> respect it (don't recreate it)."""
    for lk in _our_links(s):
        if lk.status != "gone" and store.get(lk.external_id) is None:
            lk.archived, lk.status = True, "gone"


def _execute(s: Session, store: Store, ops: list[Op], rep: SyncReport, batch: str) -> None:
    list_name, archive = settings.get(s, "apple_list_name"), settings.get(s, "apple_archive_name")
    for kind in {op.kind for op in ops}:
        store.ensure_list(kind, list_name)
        if any(o.action == "archive" and o.kind == kind for o in ops):
            store.ensure_list(kind, archive)
    for op in ops:
        key = f"{op.kind}|{op.key}"
        lk = s.scalars(select(AppleLink).where(AppleLink.key == key)).first()
        try:
            if op.action == "create":
                ext = store.create(op.kind, list_name, op.spec)
                if lk is None:
                    lk = AppleLink(key=key, kind=op.kind, external_id=ext, list_name=list_name)
                    s.add(lk)
                lk.external_id, lk.archived, lk.status = ext, False, ""
                lk.fingerprint, lk.spec_json, lk.title = fingerprint(op.spec), spec_to_json(op.spec), op.spec.title
                log(s, "apple_write", {"batch": batch, "action": "create", "key": key, "external_id": ext}, actor="secretary")
            elif op.action == "update":
                before = dict(lk.spec_json or {})
                store.update(op.external_id, op.spec)
                lk.fingerprint, lk.spec_json, lk.title = fingerprint(op.spec), spec_to_json(op.spec), op.spec.title
                log(s, "apple_write", {"batch": batch, "action": "update", "key": key, "external_id": op.external_id,
                                       "before": before}, actor="secretary")
            else:  # archive: never delete
                store.move(op.external_id, archive, completed=True if op.kind == REMINDER else None)
                lk.archived = True
                log(s, "apple_write", {"batch": batch, "action": "archive", "key": key, "external_id": op.external_id,
                                       "list": lk.list_name}, actor="secretary")
            rep.applied += 1
        except StoreError as exc:
            rep.errors.append(f"{op.describe()}: {exc}")
    s.flush()


def sync(s: Session, store: Store | None, now_dt: datetime | None = None, dry_run: bool | None = None) -> SyncReport:
    now_dt = now_dt or now()
    rep = SyncReport()
    if store is None:
        rep.ok, rep.message = False, "not available here (needs a Mac with pyobjc-framework-EventKit)"
        return rep
    ok, msg = store.status()
    if not ok:
        rep.ok, rep.message = False, msg
        return rep
    if dry_run is None:  # demo writes to the fake store for real (it's harmless)
        dry_run = config.apple_dry_run() and config.current_mode() != "demo"
    rep.dry_run = dry_run
    try:
        _read_done(s, store, rep, now_dt)
        _read_busy(s, store, rep, now_dt)
        _read_inbox(s, store, rep)
        from planner.secretary.watcher import watch  # categorize / alarms / lists / clean-up

        rep.secretary = watch(s, store, now_dt, dry_run=dry_run or settings.get_kv(s, "apple_paused", False))
        if settings.get(s, "apple_enabled") and not settings.get_kv(s, "apple_paused", False):
            _drop_vanished(s, store)
            ops = preview(s, now_dt)
            rep.planned = [o.describe() for o in ops]
            if ops and not rep.dry_run:
                batch = secrets.token_hex(4)
                _execute(s, store, ops, rep, batch)
                settings.set_kv(s, "apple_last_batch", batch)
    except StoreError as exc:
        rep.ok, rep.message = False, str(exc)
    settings.set_kv(s, "apple_last_sync", {"at": now_dt.isoformat(), "summary": rep.summary()})
    return rep


# ---------------------------------------------------------------- undo
def undo_last(s: Session, store: Store) -> int:
    """Undo the last sync that wrote something, then PAUSE syncing (otherwise the next
    sync would write it all again). Created items are archived, never deleted."""
    batch = settings.get_kv(s, "apple_last_batch", None)
    if not batch:
        return 0
    entries = [a for a in s.scalars(select(ActionLog).where(ActionLog.action == "apple_write").order_by(ActionLog.id.desc()))
               if (a.payload or {}).get("batch") == batch and not a.undone]
    archive = settings.get(s, "apple_archive_name")
    n = 0
    for a in entries:
        p = a.payload
        lk = s.scalars(select(AppleLink).where(AppleLink.key == p["key"])).first()
        try:
            if p["action"] == "create":
                store.move(p["external_id"], archive, completed=True if p["key"].startswith(REMINDER) else None)
                if lk:
                    lk.archived = True
            elif p["action"] == "update" and p.get("before"):
                spec = spec_from_json(p["before"])
                store.update(p["external_id"], spec)
                if lk:
                    lk.fingerprint, lk.spec_json = fingerprint(spec), p["before"]
            elif p["action"] == "archive":
                store.move(p["external_id"], p.get("list") or settings.get(s, "apple_list_name"),
                           completed=False if p["key"].startswith(REMINDER) else None)
                if lk:
                    lk.archived = False
        except StoreError:
            continue
        a.undone = True
        n += 1
    settings.set_kv(s, "apple_paused", True)
    settings.set_kv(s, "apple_last_batch", None)
    log(s, "apple_undo", {"batch": batch, "undone": n})
    return n


# ---------------------------------------------------------------- inbox
def inbox(s: Session) -> list[AppleLink]:
    return list(s.scalars(select(AppleLink).where(AppleLink.status == "new").order_by(AppleLink.id)))


APPLE_PRIORITY = {1: 4, 2: 4, 3: 4, 4: 3, 5: 3, 6: 2, 7: 2, 8: 1, 9: 1}  # Apple 1=high … 9=low -> app 4…1


def inbox_to_task(s: Session, link_id: int, category: str = "other", est_minutes: int = 30) -> Task | None:
    """Turn one of your reminders into a task: its due date -> deadline, its priority -> P1–P4."""
    lk = s.get(AppleLink, link_id)
    if lk is None or lk.status != "new":
        return None
    meta = lk.spec_json or {}
    due = datetime.fromisoformat(meta["due"]) if meta.get("due") else None
    t = Task(title=lk.title, category=category, deadline=due, base_priority=APPLE_PRIORITY.get(meta.get("priority") or 0, 2),
             est_minutes=est_minutes, remaining_minutes=est_minutes, source="apple", source_ref=f"apple:{lk.external_id}",
             notes=meta.get("notes") or "")
    s.add(t)
    s.flush()
    lk.status = "imported"
    lk.spec_json = {**meta, "task_id": t.id}  # new dict -> SQLAlchemy notices the change
    log(s, "inbox_to_task", {"task_id": t.id, "reminder": lk.external_id})
    return t


def inbox_ignore(s: Session, link_id: int) -> None:
    lk = s.get(AppleLink, link_id)
    if lk and lk.status == "new":
        lk.status = "ignored"

