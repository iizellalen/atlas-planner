"""NextUp -> Atlas (read-only; nothing is ever written to NextUp).

Atlas is the one that plans; NextUp is where you capture. Each refresh:
- an open NextUp task -> a Desk proposal "New from NextUp: … → plan it?" (Yes = an Atlas task,
  linked by Task.source="nextup", source_ref=<NextUp id>; No = never proposed again);
- ticked in NextUp -> the linked Atlas task is marked done (autonomy level 1: logged, undo on the Desk);
- NextUp events -> busy time, like personal calendar events;
- NextUp's own planned blocks are not used, only compared: same task, different time -> a warning on the Desk.
"""

from __future__ import annotations

from datetime import date, datetime, time

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.ingest.ics_common import RawEvent
from planner.ingest.nextup import NextUpError, read
from planner.models import Task
from planner.secretary import actions
from planner.services import imports
from planner.subjects import load_rules
from planner.timeutil import day_end, day_start, fmt_dt, local_dt, now, parse_hhmm


def categories() -> dict[str, str]:
    """config/nextup_groups.yaml: NextUp group name (lower case) -> Atlas category."""
    try:
        data = yaml.safe_load((config.CONFIG_DIR / "nextup_groups.yaml").read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        data = {}
    return {str(k).lower(): str(v) for k, v in (data.get("groups") or {}).items()}


def _at(v: str) -> datetime:
    """NextUp's local 'YYYY-MM-DDTHH:MM' -> aware UTC."""
    d = datetime.fromisoformat(v)
    return local_dt(d.date(), d.time())


def _status(s: Session, ok: bool, msg: str, clashes: list[str] | None = None) -> None:
    settings.set_kv(s, "nextup_status", {"at": now().isoformat(), "ok": ok, "msg": msg, "clashes": clashes or []})


def sync(s: Session, data: dict | None = None) -> str:
    """One read of NextUp. Never raises: a missing / locked / changed file is saved as ❌ for the Desk."""
    try:
        data = data if data is not None else read(config.nextup_db_path())
        new, done = _tasks(s, data)
        n_events = _events(s, data)
        clashes = _clashes(s, data)
    except (NextUpError, ValueError, KeyError, TypeError) as exc:  # bad file, or rows in an unexpected format
        _status(s, False, str(exc)[:120] or type(exc).__name__)
        return f"nextup: ❌ {exc}"
    msg = f"{new} new, {done} done, {n_events} event(s)" + (f", {len(clashes)} planned twice" if clashes else "")
    _status(s, True, msg, clashes)
    return f"nextup: {msg}"


def _tasks(s: Session, data: dict) -> tuple[int, int]:
    cats = categories()
    linked = {t.source_ref: t for t in s.scalars(select(Task).where(Task.source == "nextup"))}
    waiting = {a.dedupe_key: a for a in actions.pending(s) if a.kind == "nextup_task"}
    new = done = 0
    for t in data["tasks"]:
        key, mine = f"nextup:{t['id']}", linked.get(t["id"])
        if t["completed_at"] or t["deleted_at"]:
            if key in waiting:  # finished / deleted in NextUp before you decided
                waiting[key].status = "rejected"
            if t["completed_at"] and mine and mine.status == "open" and actions.act(
                    s, "nextup_done", f"Ticked in NextUp: “{mine.title}” is done here too",
                    {"task_id": mine.id}, key=f"nextup_done:{t['id']}"):
                done += 1
            continue
        if mine:
            continue
        group = data["groups"].get(t["group_id"], "")
        due = (local_dt(date.fromisoformat(t["due_date"]), parse_hhmm(t["due_time"]) if t["due_time"] else time(23, 59))
               if t["due_date"] else None)
        payload = {"title": t["title"][:300], "category": cats.get(group.lower(), "other"),
                   "priority": min(max(int(t["priority"] or 2), 1), 4), "est": max(int(t["estimate_minutes"] or 30), 5),
                   "deadline": due.isoformat() if due else None, "source": "nextup", "source_ref": t["id"]}
        title = (f"New from NextUp{f' ({group})' if group else ''}: “{t['title'][:120]}”"
                 f"{f', due {fmt_dt(due)}' if due else ''} → plan it?")
        if actions.act(s, "nextup_task", title, payload, key=key):
            new += 1
    return new, done


def _events(s: Session, data: dict) -> int:
    lo, hi = imports.import_window(s)
    raw = [RawEvent(e["id"], e["title"], _at(e["start"]), _at(e["end"]), "", "", bool(e["all_day"]))
           for e in data["events"]]
    raw = [r for r in raw if day_start(lo) <= r.start < day_end(hi)]
    imports.upsert_events(s, "nextup", raw, lo, hi, load_rules())  # deleted in NextUp -> cancelled here
    return len(raw)


def _clashes(s: Session, data: dict) -> list[str]:
    """Both apps planned the same (linked, open) task, at times that don't overlap."""
    linked = {t.source_ref: t for t in s.scalars(select(Task).where(Task.source == "nextup", Task.status == "open"))}
    out: dict[int, str] = {}
    for b in data["blocks"]:
        t = linked.get(b["task_id"])
        start, end = _at(b["start"]), _at(b["end"])
        if t is None or end < now() or t.id in out:
            continue
        ours = sorted((x for x in t.blocks if x.state in ("proposed", "approved") and x.result is None and x.end > now()),
                      key=lambda x: x.start)
        if ours and not any(x.start < end and start < x.end for x in ours):
            out[t.id] = f"“{t.title}” is planned twice: NextUp {fmt_dt(start)}, Atlas {fmt_dt(ours[0].start)}"
    return list(out.values())


def clashes(s: Session) -> list[str]:
    if not (config.nextup_db_path() and settings.get(s, "nextup_enabled")):
        return []
    return settings.get_kv(s, "nextup_status", {}).get("clashes", [])
