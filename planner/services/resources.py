"""Resources (the user's library app) -> Atlas, read-only: nothing is ever written to its files.

Each read of resources-latest.json saves a snapshot (settings kv "resources_status"):
- items tagged as actions (watch / apply / practice / workout…) and not done -> Desk proposals
  "From Resources: … → make it a task?" (Yes = a task; done in Resources before you decide -> withdrawn);
- the evening check-in gets a "resource of the day" from the category you plan the most this week;
- the backup's own exportedAt says how old the data is (older than 3 days -> ⚠️ on the Desk).
A half-written / unparsable file keeps the last good snapshot and is read again next time.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.ingest.resources import NotReady, ResourcesError, read
from planner.models import Task
from planner.secretary import actions
from planner.services import planning
from planner.subjects import UNKNOWN_SUBJECT, load_rules
from planner.timeutil import now, week_start

STALE_DAYS = 3


def section_categories() -> dict[str, str]:
    try:
        data = yaml.safe_load((config.CONFIG_DIR / "resources_sections.yaml").read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        data = {}
    return {str(k).lower(): str(v) for k, v in (data.get("sections") or {}).items()}


def _place(sections: list[dict], sec_id: str) -> tuple[str, str, str]:
    """(section name, top section name, Atlas category): its own name if mapped, else its top section's."""
    by_id, cats = {x["id"]: x for x in sections}, section_categories()
    sec = by_id.get(sec_id) or {"name": "Inbox", "parent": None}
    name, top, seen = sec["name"], sec, set()
    while top.get("parent") in by_id and top["id"] not in seen:
        seen.add(top["id"])
        top = by_id[top["parent"]]
    return name, top["name"], cats.get(name.lower()) or cats.get(top["name"].lower(), "other")


def _save(s: Session, **kw) -> None:
    prev = settings.get_kv(s, "resources_status", None) or {}
    settings.set_kv(s, "resources_status", {**prev, "at": now().isoformat(), **kw})


def sync(s: Session) -> str:
    """One read. Never raises."""
    try:
        data = read(config.resources_backup_file())
    except ResourcesError as exc:
        _save(s, ok=False, msg=str(exc))
        return f"resources: ❌ {exc}"
    except NotReady as exc:  # being written: not an error, the last good data stays
        _save(s, ok=True, msg=f"file not ready ({exc}): kept the last good data, trying again next read")
        return "resources: not ready, kept the last good data"
    items = []
    for it in data["items"]:
        if it["example"] or not it["id"]:  # the app's starter examples
            continue
        name, top, cat = _place(data["sections"], it["section"])
        items.append({"id": str(it["id"]), "title": str(it["title"] or it["url"] or "")[:200], "url": str(it["url"] or "")[:500],
                      "status": it["status"] or "todo", "tags": [str(t) for t in it["tags"] or []],
                      "section": name, "top": top, "category": cat})
    new = _propose(s, items)
    msg = f"{len(items)} item(s), {new} new proposal(s)"
    _save(s, ok=True, msg=msg, exported_at=data["exported_at"].isoformat(), items=items)
    return f"resources: {msg}"


def _propose(s: Session, items: list[dict]) -> int:
    tags = {str(t).lower() for t in settings.get(s, "resources_action_tags")}
    waiting = {a.dedupe_key: a for a in actions.pending(s) if a.kind == "resource_task"}
    linked = set(s.scalars(select(Task.source_ref).where(Task.source == "resources")))
    rules, new = load_rules(), 0
    for it in items:
        key = f"resource:{it['id']}"
        if it["status"] == "done":
            if key in waiting:  # done in Resources before you decided
                waiting[key].status = "rejected"
            continue
        hit = [t for t in it["tags"] if t in tags]
        if not hit or it["id"] in linked:
            continue
        verb = hit[0].replace("-", " ").capitalize()
        subject = rules.subject(it["section"])
        subject = rules.subject(it["top"]) if subject == UNKNOWN_SUBJECT else subject
        payload = {"title": f"{verb}: {it['title']}"[:300], "category": it["category"],
                   "subject": "" if subject == UNKNOWN_SUBJECT else subject, "est": 30, "priority": 2,
                   "source": "resources", "source_ref": it["id"],
                   "tiny": (f"Open the link: {it['url']}" if it["url"] else "Open it in Resources")[:300]}
        if actions.act(s, "resource_task", f"From Resources ({it['section']}): {verb.lower()} “{it['title'][:120]}” "
                       "→ make it a task?", payload, key=key):
            new += 1
    return new


# ---------------------------------------------------------------- reading the snapshot
def snapshot(s: Session) -> dict:
    on = config.resources_backup_file() and settings.get(s, "resources_enabled")
    return (settings.get_kv(s, "resources_status", None) or {}) if on else {}


def age_days(s: Session) -> int | None:
    """How old the data is, from the backup's own exportedAt."""
    at = snapshot(s).get("exported_at")
    return (now() - datetime.fromisoformat(at)).days if at else None


def resource_of_the_day(s: Session, d: date) -> str | None:
    """From the category with the most approved minutes this week that has open resources (rotates daily)."""
    items = [i for i in snapshot(s).get("items", []) if i["status"] != "done"]
    if not items:
        return None
    minutes = Counter()
    for b in planning.week_blocks(s, week_start(d), ("approved",)):
        minutes[b.task.category] += int((b.end - b.start).total_seconds() // 60)
    for cat, _ in minutes.most_common():
        pool = sorted((i for i in items if i["category"] == cat), key=lambda i: i["id"])
        pool = [i for i in pool if i["status"] == "doing"] or pool  # what you already started comes first
        if pool:
            i = pool[d.toordinal() % len(pool)]
            return f"📚 Resource of the day ({i['section']}): {i['title']}" + (f" {i['url']}" if i["url"] else "")
    return None
