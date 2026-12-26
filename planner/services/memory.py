"""Atlas's memory about the user: facts Claude reads every run (`atlas memory show`) and may add to
after check-ins, planning runs and chats. Kept in the DB, never in a file Claude would open.
The user sees, edits and deletes them on the Memory page (More → Memory)."""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.models import MemoryFact
from planner.timeutil import now

SOURCES = ("me", "chat", "check-in", "planning run", "import", "paste")
TOPICS = ("study", "gym", "sleep", "prefs", "people", "career", "projects", "habits", "health", "admin")
SEED_FILE = config.ROOT / "memory.md"
PREFERENCES = [
    ("prefs", "Revision and important reminders come before courses; courses get only what's left."),
    ("prefs", "Protect the user's free time: don't fill every gap, keep at least one free evening and a buffer."),
    ("study", "Half done counts as not done: the rest is re-planned later in the week."),
    ("prefs", "Atlas recommends, the user approves: never approve a week, a re-plan or a proposal for the user."),
    ("prefs", "Avoid plans that fill every hour or give too much time to courses."),
]
_SECTION_TOPIC = {"identity": "people", "career": "career", "projects": "projects", "preferences": "prefs",
                  "instructions": "prefs"}


def source_from_origin(origin: str) -> str:
    if origin.startswith("chat:"):
        return "chat"
    if origin.startswith("think:"):
        return "planning run"
    return "me"


def add(s: Session, text: str, topic: str = "", source: str = "me", status: str = "kept",
        run_id: int | None = None) -> MemoryFact:
    text = (text or "").strip()
    if not text:
        raise ValueError("A memory needs some text.")
    f = MemoryFact(text=text[:2000], topic=(topic or "").strip().lower()[:30], source=source, status=status,
                   run_id=run_id, created_at=now(), updated_at=now())
    s.add(f)
    s.flush()
    return f


def _get(s: Session, fact_id: int) -> MemoryFact:
    f = s.get(MemoryFact, fact_id)
    if f is None or f.status == "forgotten":
        raise ValueError(f"No memory {fact_id}.")
    return f


def edit(s: Session, fact_id: int, text: str) -> MemoryFact:
    f = _get(s, fact_id)
    if not text.strip():
        raise ValueError("A memory needs some text.")
    f.text, f.updated_at = text.strip()[:2000], now()
    return f


def forget(s: Session, fact_id: int) -> MemoryFact:
    f = _get(s, fact_id)
    f.status, f.updated_at = "forgotten", now()
    return f


def set_status(s: Session, fact_id: int, status: str) -> MemoryFact:
    f = _get(s, fact_id)
    f.status, f.updated_at = status, now()
    return f


def kept(s: Session) -> list[MemoryFact]:
    return list(s.scalars(select(MemoryFact).where(MemoryFact.status == "kept").order_by(MemoryFact.topic, MemoryFact.id)))


def proposed(s: Session) -> list[MemoryFact]:
    return list(s.scalars(select(MemoryFact).where(MemoryFact.status == "proposed").order_by(MemoryFact.id)))


def as_dict(f: MemoryFact) -> dict:
    return {"id": f.id, "text": f.text, "topic": f.topic, "source": f.source, "status": f.status,
            "date": f.updated_at.date().isoformat() if f.updated_at else None}


def show(s: Session) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for f in kept(s):
        out.setdefault(f.topic or "other", []).append(as_dict(f))
    return out


def as_prompt(s: Session, limit_chars: int = 6000) -> str:
    """The kept facts as short lines grouped by topic, newest kept when it doesn't all fit."""
    lines: list[str] = []
    for topic, facts in show(s).items():
        lines.append(f"[{topic}]")
        lines += [f"- {f['text']}" for f in facts]
    text = "\n".join(lines)
    if len(text) <= limit_chars:
        return text
    return text[:limit_chars].rsplit("\n", 1)[0]


def seed(s: Session, path: Path | None = None) -> int:
    """Once: the user's exported memory (memory.md, when present) + the planning preferences."""
    if settings.get_kv(s, "memory_seeded"):
        return 0
    n = 0
    path = path or SEED_FILE
    if path.is_file():
        topic = "prefs"
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                topic = _SECTION_TOPIC.get(line[3:].strip().lower(), line[3:].strip().lower()[:30])
                continue
            m = re.match(r"\s*\[([0-9-]{10})\]\s*-\s*(.+)", line)
            if m:
                add(s, m.group(2), topic, source="import")
                n += 1
    for topic, text in PREFERENCES:
        add(s, text, topic, source="import")
        n += 1
    settings.set_kv(s, "memory_seeded", now().isoformat())
    return n


PASTE_PROMPT = ("Turn these notes about the user (from their claude.ai chats) into short standalone facts useful to their "
                "planner/secretary. Reply with ONLY a JSON array of objects {\"text\": str, \"topic\": one of "
                + ", ".join(TOPICS) + "}. At most 40 facts. Notes:\n\n")


def _lines(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        line = re.sub(r"^\s*([-*•]|\d+[.)])\s*", "", line).strip()
        if line:
            out.append({"text": line, "topic": ""})
    return out


def propose_from_paste(s: Session, text: str) -> list[MemoryFact]:
    """Claude turns the paste into facts the user keeps or rejects; without Claude, one proposal per line."""
    text = (text or "").strip()[:20_000]
    if not text:
        return []
    facts = None
    try:
        from planner.terminal import tools

        res = tools.run_json([], PASTE_PROMPT + text, timeout=180, origin="memory:paste", tools_kind="none")
        if res.get("ok"):
            facts = tools.extract_json(res["text"])
    except Exception:  # noqa: BLE001 — Claude missing / broken answer: the line fallback below
        facts = None
    if not isinstance(facts, list) or not all(isinstance(f, dict) and isinstance(f.get("text"), str) for f in facts):
        facts = _lines(text)
    return [add(s, f["text"], str(f.get("topic") or ""), source="paste", status="proposed") for f in facts[:40]]
