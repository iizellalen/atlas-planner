"""Exam topics from an email / Moodle text (pure functions, no database).

- extract_rules()  topics listed after "au programme", "portera sur", "chapitres"… (bullets or a
                   comma-separated sentence). Works with the LLM off.
- grounded()       an LLM topic is accepted only if its words really appear in the text.
- extract()        LLM first (if allowed), validated; otherwise the rules.
- match_exam()     which of your exams the text is about (same subject, same or nearest date).

Topics found here are only PROPOSALS: you keep / rename / reject and rate each one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from planner.llm.adapter import ask_json, enabled
from planner.llm.features import SYSTEM, _norm
from planner.timeutil import local_date

MAX_TOPICS = 12
KEYWORD = re.compile(
    r"(au programme|programme\s*(?:du|de l'|de la|:)|porter[a-z]*\s+sur|portant sur|chapitres?|notions?|"
    r"th[eè]mes?|[aà] r[ée]viser|r[ée]visez|sujets?\s*:)",
    re.I,
)
BULLET = re.compile(r"^\s*(?:[-•*·–]|\d+[.)]|[a-z][.)])\s+(.+)$")
SPLIT = re.compile(r"\s*(?:,|;|\bet\b|\bainsi que\b|/|\+)\s*", re.I)
STOP = {"le", "la", "les", "du", "de", "des", "sur", "et", "un", "une", "cours", "partie", "tout", "toutes"}


def _clean(t: str) -> str:
    t = re.sub(r"\s+", " ", t).strip(" .:;-–—•*·\"'«»")
    if t.count("(") != t.count(")"):  # keep "(optique)", drop a stray bracket
        t = t.strip("()").strip()
    t = re.sub(r"^(?:(?:les|le|la|des|du|de la|de)\s+|(?:de )?l['’]\s*)", "", t, flags=re.I)  # "les intégrales" = "Intégrales"
    return t[:1].upper() + t[1:] if t else t


def _ok(t: str) -> bool:
    from planner.secretary.classify import EXAM_RE

    if EXAM_RE.search(t) and len(t.split()) <= 3:  # "partiel", "le DS" is not a topic
        return False
    return 3 <= len(t) <= 80 and any(len(w) >= 4 for w in re.findall(r"\w+", t)) and _norm(t) not in STOP


def _bullets_after(lines: list[str], i: int) -> list[str]:
    """The bullet list directly below line i (blank lines allowed, stops at the first other line)."""
    out = []
    for nxt in lines[i + 1:i + 1 + 2 * MAX_TOPICS]:
        b = BULLET.match(nxt)
        if b:
            out.append(b.group(1))
        elif nxt.strip():
            break
    return out


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for t in items:
        k = _norm(t)
        if k not in seen and _ok(t):
            seen.add(k)
            out.append(t)
    return out[:MAX_TOPICS]


def extract_rules(text: str) -> list[str]:
    """Topics written after a keyword: a bullet list on the next lines, or the rest of the sentence."""
    lines = (text or "").splitlines()
    out: list[str] = []
    for i, line in enumerate(lines):
        m = KEYWORD.search(line)
        if not m:
            continue
        after = line[m.end():]
        after = re.split(r"[.!?](?:\s|$)", after, maxsplit=1)[0]  # this sentence only
        if ":" in after[:40]:  # "au programme (révisez bien) : ondes, optique" -> after the colon
            after = after.split(":", 1)[1]
        out += [_clean(x) for x in SPLIT.split(after) if x.strip()]
        out += [_clean(x) for x in _bullets_after(lines, i)]
    return _dedupe(out)


def grounded(topic: str, text: str) -> bool:
    """At least one real word (≥ 4 letters) of the topic appears in the text: no invented topics."""
    t = _norm(text)
    words = [w for w in re.findall(r"\w+", _norm(topic)) if len(w) >= 4 and w not in STOP]
    return bool(words) and any(w in t for w in words)


def extract(subject: str, text: str, use_llm: bool) -> tuple[list[str], bool]:
    """(topics, from_llm)."""
    if use_llm and enabled():
        out = ask_json(
            "List the exam topics (chapters / notions) this school message says the exam covers. "
            'Answer JSON only: {"topics": ["...", "..."]}. Use the words of the message, short names, '
            "no invented topics; [] if it lists none.\n\n"
            f"Subject: {subject}\n\n{text[:1500]}",
            SYSTEM,
        )
        raw = out.get("topics") if isinstance(out, dict) else None
        if isinstance(raw, list):
            topics = _dedupe([_clean(str(x)) for x in raw if isinstance(x, str) and grounded(x, f"{subject}\n{text}")])
            if topics:
                return topics, True
    return extract_rules(f"{subject}\n{text}"), False


@dataclass(frozen=True)
class ExamRef:
    id: int
    subject: str
    start: datetime


def match_exam(exams: list[ExamRef], subject: str, mentioned: date | None, now_dt: datetime,
               max_days: int = 45) -> int | None:
    """The exam a message is about: one on the date it mentions (same subject if known),
    else the nearest upcoming exam of that subject within `max_days`."""
    upcoming = [e for e in exams if e.start > now_dt]
    same = [e for e in upcoming if subject and e.subject == subject]
    if mentioned:
        on_day = [e for e in (same or upcoming) if local_date(e.start) == mentioned]
        if on_day:
            return on_day[0].id
    soon = sorted((e for e in same if e.start - now_dt <= timedelta(days=max_days)), key=lambda e: e.start)
    return soon[0].id if soon else None


def excerpt(text: str, max_chars: int = 500) -> str:
    """Only the lines about the exam / its topics (never the whole message): for `cli exam-emails`."""
    from planner.secretary.classify import EXAM_RE

    lines = (text or "").splitlines()
    keep: list[str] = []
    for i, line in enumerate(lines):
        if KEYWORD.search(line) or EXAM_RE.search(line):
            keep.append(line.strip())
            keep += [f"- {x.strip()}" for x in _bullets_after(lines, i)]
    out = " / ".join(dict.fromkeys(x for x in keep if x))
    return out[:max_chars]
