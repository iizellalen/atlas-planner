"""`atlas feed`: everything that arrived or changed since the last thinking run, compact and
grouped, each item with a source label and an id. Mails Claude can't read are never listed,
not even counted. Kept under ~15k tokens: long mail bodies and long lists are cut, and what
was cut is given as counts in `more`."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.models import Block, ChatMessage, EmailItem, Event, EventChange, Exam, SecretaryAction, Task
from planner.services import mailstore
from planner.timeutil import to_local

LIMIT_CHARS = 50_000
BODY_SHORT = 1200
MAX_MAILS = 40
MAX_LIST = 20


def _t(dt: datetime | None) -> str | None:
    return to_local(dt).strftime("%Y-%m-%d %H:%M") if dt else None


def since_marker(s: Session, spec: str, now_dt: datetime) -> datetime:
    if spec == "7d":
        return now_dt - timedelta(days=7)
    if spec == "last-think":
        last = settings.get_kv(s, "think_last_at")
        if last:
            return datetime.fromisoformat(last)
    return now_dt - timedelta(hours=24)


def _mails(s: Session, since: datetime, full: bool) -> list[dict]:
    q = (select(EmailItem).where(EmailItem.created_at >= since, EmailItem.subject != "", EmailItem.triage != "newsletter")
         .order_by(EmailItem.received_at.desc(), EmailItem.id.desc()))
    out = []
    for e in s.scalars(q):
        if not mailstore.can_read(s, e):
            continue
        body = e.body or e.snippet or ""
        out.append({"source": "mail", "id": e.id, "account": e.account, "from": e.sender, "subject": e.subject,
                    "date": _t(e.received_at), "triage": e.triage if e.status != "ignored" else "not in inbox",
                    "attachments": list(e.attachments or []),
                    "body": body if full else body[:BODY_SHORT] + (" …" if len(body) > BODY_SHORT else "")})
    return out


def _task_row(t: Task, source: str) -> dict:
    return {"source": source, "id": t.id, "title": t.title, "category": t.category, "deadline": _t(t.deadline),
            "status": t.status}


def build(s: Session, since: datetime, now_dt: datetime, full: bool = False, limit_chars: int = LIMIT_CHARS) -> dict:
    new_tasks = list(s.scalars(select(Task).where(Task.created_at >= since).order_by(Task.id)))
    by_src = {src: [_task_row(t, src) for t in new_tasks if t.source == src] for src in ("nextup", "resources", "moodle")}
    pending = list(s.scalars(select(SecretaryAction).where(SecretaryAction.status == "proposed").order_by(SecretaryAction.id)))
    for kind, src in (("nextup_task", "nextup"), ("resource_task", "resources")):
        by_src[src] += [{"source": src, "proposal_id": a.id, "title": a.title} for a in pending if a.kind == kind]
    changes = [{"source": "calendar", "id": c.id, "change": c.change, "title": c.title, "old_start": _t(c.old_start),
                "new_start": _t(c.new_start), "conflicts": list(c.conflicts or [])}
               for c in s.scalars(select(EventChange).where(EventChange.detected_at >= since).order_by(EventChange.id))]
    flights = [{"source": "flight", "id": e.id, "title": e.title, "start": _t(e.start)}
               for e in s.scalars(select(Event).where(Event.source == "flight", Event.start >= now_dt).order_by(Event.start))]
    garmin = settings.get_kv(s, "garmin_status", None)
    deadlines = [{"source": "task", "id": t.id, "title": t.title, "deadline": _t(t.deadline),
                  "remaining_minutes": t.remaining_minutes, "carry_count": t.carry_count}
                 for t in s.scalars(select(Task).where(Task.status == "open", Task.deadline.is_not(None),
                                                       Task.deadline <= now_dt + timedelta(days=14)).order_by(Task.deadline))]
    exams = [{"source": "exam", "id": e.id, "title": e.title, "date": _t(e.date), "status": e.status,
              "topics": [{"id": t.id, "name": t.name, "confidence": t.confidence if t.rated else None}
                         for t in e.topics if t.status != "rejected"]}
             for e in s.scalars(select(Exam).where(Exam.status != "ignored", Exam.date > now_dt).order_by(Exam.date))]
    checkins = [{"source": "checkin", "id": b.id, "task_id": b.task_id, "title": b.title, "start": _t(b.start),
                 "result": b.result, "left": b.fraction_left, "carry_count": b.task.carry_count if b.task else 0}
                for b in s.scalars(select(Block).where(Block.checked_in_at >= since, Block.result.is_not(None))
                                   .order_by(Block.start))]
    chat = [{"source": "chat", "id": m.id, "at": _t(m.created_at), "text": m.text}
            for m in s.scalars(select(ChatMessage).where(ChatMessage.role == "me", ChatMessage.created_at >= since)
                               .order_by(ChatMessage.id))]
    out = {"since": _t(since), "mail": _mails(s, since, full), **by_src, "calendar_changes": changes,
           "flights": flights, "garmin": garmin,
           "proposals": [{"source": "desk", "id": a.id, "kind": a.kind, "title": a.title} for a in pending],
           "deadlines_14d": deadlines, "exams": exams, "checkins": checkins, "chat": chat, "more": {}}
    return _fit(out, limit_chars)


def _size(out: dict) -> int:
    return len(json.dumps(out, ensure_ascii=False, default=str))


def _fit(out: dict, limit: int) -> dict:
    """Cut the long tail until it fits: mail bodies, then long chat messages (oldest first), then mail count,
    then the lists."""
    if _size(out) <= limit:
        return out
    for m in reversed(out["mail"]):
        if len(m["body"]) > 300:
            m["body"] = m["body"][:300] + " …"
        if _size(out) <= limit:
            return out
    for m in out["chat"]:
        if len(m["text"]) > 500:
            m["text"] = m["text"][:500] + " …"
        if _size(out) <= limit:
            return out
    if len(out["mail"]) > MAX_MAILS:
        out["more"]["mail"] = len(out["mail"]) - MAX_MAILS
        out["mail"] = out["mail"][:MAX_MAILS]
    for key, val in list(out.items()):
        if _size(out) <= limit:
            break
        if isinstance(val, list) and len(val) > MAX_LIST and key != "mail":
            out["more"][key] = len(val) - MAX_LIST
            out[key] = val[:MAX_LIST]
    while _size(out) > limit and out["mail"]:
        out["more"]["mail"] = out["more"].get("mail", 0) + 1
        out["mail"].pop()
    return out
