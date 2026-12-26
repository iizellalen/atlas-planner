"""Watching your Apple Reminders (runs inside every Apple sync, every 5 min).

For each NEW reminder of yours (it's in the Inbox):
  1. category: errand / study / appointment / exam / other (rules; the LLM only if unsure)
  2. alarms by type (level 1, if it has a date and no alarm yet)
  3. move it to the list for that type, if you set one (level 1)
  4. an exam -> PROPOSE adding the exam (always your tap)
  5. no date -> the Inbox asks "today / tomorrow / this week?"
Clean-up: the app's own reminders of blocks that ended > 7 days ago -> archived (level 1).
With APPLE_DRY_RUN=true every write here is only proposed.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.llm import features as llm
from planner.models import AppleLink, Block
from planner.secretary import actions
from planner.secretary.classify import alarms_for, categorize_reminder
from planner.sync.base import REMINDER, ItemSpec
from planner.timeutil import add_minutes, day_end, local_date, local_dt, now, to_local, week_start

CLEANUP_AFTER = timedelta(days=7)


def _meta(lk: AppleLink) -> dict:
    return dict(lk.spec_json or {})


def watch(s: Session, store, now_dt: datetime | None = None, dry_run: bool = True) -> list[str]:
    """Process new Inbox reminders + clean-up. Returns short log lines."""
    now_dt = now_dt or now()
    out: list[str] = []
    po = dry_run  # never write to Apple in dry-run: everything becomes a proposal
    mapping = settings.get(s, "reminder_lists_by_type") or {}
    for lk in s.scalars(select(AppleLink).where(AppleLink.status == "new", AppleLink.kind == REMINDER)):
        meta = _meta(lk)
        if "category" in meta:
            continue
        cat, sure = categorize_reminder(lk.title, meta.get("notes", ""))
        if not sure:
            cat = llm.categorize(lk.title) or cat
        meta["category"] = cat
        lk.spec_json = meta
        item = store.get(lk.external_id)
        if item is None:
            continue
        if settings.get(s, "reminder_auto_alarms") and item.due and not item.alarms:
            al = alarms_for(cat, item.due, now_dt)
            if al:
                a = actions.act(s, "reminder_alarms", f"Added {len(al)} alarm(s) to “{item.title}” ({cat})",
                                {"external_id": item.id, "alarms": [x.isoformat() for x in al]},
                                f"alarms:{item.id}", store, now_dt, propose_only=po)
                if a:
                    out.append(a.title)
        target = mapping.get(cat)
        if target and target != item.list_name:
            a = actions.act(s, "reminder_move", f"Moved “{item.title}” to {target}",
                            {"external_id": item.id, "to": target, "from": item.list_name}, f"move:{item.id}:{target}",
                            store, now_dt, propose_only=po)
            if a:
                out.append(a.title)
        if cat == "exam" and item.due:
            start = item.due if to_local(item.due).time() != time(0, 0) else local_dt(local_date(item.due), time(8, 0))
            actions.act(s, "add_exam", f"Add exam “{item.title}” on {local_date(start):%d/%m}?",
                        {"title": item.title, "start": start.isoformat(), "end": add_minutes(start, 120).isoformat()},
                        f"exam:{item.id}", store, now_dt)
    out += cleanup(s, store, now_dt, po)
    return out


def cleanup(s: Session, store, now_dt: datetime, propose_only: bool = False) -> list[str]:
    """Archive the app's OWN reminders/events of blocks that ended more than a week ago."""
    out = []
    archive = settings.get(s, "apple_archive_name")
    for lk in s.scalars(select(AppleLink).where(AppleLink.created_by_app.is_(True), AppleLink.archived.is_(False))):
        what = lk.key.split("|", 1)[1]
        if not what.startswith("block:"):
            continue
        b = s.get(Block, int(what.split(":")[1]))
        if b is None or b.end > now_dt - CLEANUP_AFTER:
            continue
        a = actions.act(s, "archive_ours", f"Archived old “{lk.title}”",
                        {"external_id": lk.external_id, "archive": archive, "from": lk.list_name, "kind": lk.kind},
                        f"archive:{lk.external_id}", store, now_dt, propose_only=propose_only)
        if a:
            out.append(a.title)
    return out


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in t if not unicodedata.combining(c))).strip()


def duplicates(items: list[AppleLink]) -> set[int]:
    """Inbox reminders that look like the same thing twice (same words)."""
    seen: dict[str, int] = {}
    dup: set[int] = set()
    for lk in items:
        k = _norm(lk.title)
        if k in seen:
            dup |= {seen[k], lk.id}
        else:
            seen[k] = lk.id
    return dup


def set_due(s: Session, store, link_id: int, when: str, now_dt: datetime | None = None) -> str:
    """Missing-info prompt answered: 'today' / 'tomorrow' / 'week' -> due date on your reminder (you tapped = approved)."""
    now_dt = now_dt or now()
    lk = s.get(AppleLink, link_id)
    if lk is None:
        return "Not found."
    today = local_date(now_dt)
    d = {"today": today, "tomorrow": today + timedelta(days=1), "week": week_start(today) + timedelta(days=6)}.get(when)
    if d is None:
        return "?"
    due = local_dt(d, time(18, 0)) if when != "week" else day_end(d)
    item = store.get(lk.external_id) if store else None
    if item is not None:
        store.update(item.id, ItemSpec(item.title, due=due, notes=item.notes, alarms=item.alarms))
    meta = _meta(lk)
    meta["due"] = due.isoformat()
    meta.pop("category", None)  # re-run the watcher with the new date (alarms)
    lk.spec_json = meta
    return f"“{lk.title}” is due {d:%d/%m}."
