"""What the (optional) LLM is used for — each one with a rule-based fallback, and
every LLM answer validated before use.

- explain_week()      5-line "why this plan"     (fallback: facts written by Python)
- parse_edit()        "move gym to Thursday"     (rules first; LLM only if the rules don't understand)
- suggest_tiny_step() a ≤ 5-minute first step    (fallback: default template)
- parse_syllabus()    pasted syllabus -> modules (fallback: one module per line, durations read from text)
- summarize_email()   subject + 1000 chars -> {is_actionable, title, deadline, est_minutes, subject}
- categorize()        unsure reminder -> errand / study / appointment / exam / other
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from planner.llm.adapter import ask_json, ask_text, enabled

CATEGORIES = ["errand", "study", "appointment", "exam", "other"]
SYSTEM = ("You help a French engineering student (INSA Lyon) plan the user's week. Be brief, concrete and kind. "
          "Never invent facts, times or numbers that are not in the input.")


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


# ---------------------------------------------------------------- explain the week
def explain_week(facts: list[str]) -> tuple[list[str], bool]:
    """(lines, from_llm). `facts` are true sentences built by Python. The LLM may only
    rephrase them into ≤ 5 short lines — any number it writes must be in the facts."""
    facts = [f for f in facts if f][:12]
    if enabled() and facts:
        text = ask_text("Rewrite these facts about my week plan as at most 5 short lines (one idea per line, "
                        "no bullets, no new facts):\n" + "\n".join(f"- {f}" for f in facts), SYSTEM)
        if text:
            lines = [ln.strip(" -•*") for ln in text.splitlines() if ln.strip(" -•*")][:5]
            allowed = set(re.findall(r"\d+(?:[.,:h]\d+)?", " ".join(facts)))
            used = set(re.findall(r"\d+(?:[.,:h]\d+)?", " ".join(lines)))
            if lines and used <= allowed and all(len(ln) <= 200 for ln in lines):
                return lines, True
    return facts[:5], False


# ---------------------------------------------------------------- edits in words
@dataclass
class EditProposal:
    op: str  # 'move' | 'drop' | 'resize'
    block_id: int
    new_start: datetime | None = None
    minutes: int | None = None
    understood: str = ""  # how we read your sentence
    from_llm: bool = False


DAYS = {
    0: ["monday", "mon", "lundi", "lun"], 1: ["tuesday", "tue", "mardi", "mar"], 2: ["wednesday", "wed", "mercredi", "mer"],
    3: ["thursday", "thu", "jeudi", "jeu"], 4: ["friday", "fri", "vendredi", "ven"], 5: ["saturday", "sat", "samedi", "sam"],
    6: ["sunday", "sun", "dimanche", "dim"],
}
MOVE_WORDS = ["move", "put", "deplace", "deplacer", "mets", "mettre", "decale", "decaler", "bouge"]
DROP_WORDS = ["drop", "remove", "delete", "cancel", "supprime", "supprimer", "enleve", "enlever", "annule", "retire"]
RESIZE_WORDS = ["shorten", "lengthen", "make", "raccourcis", "raccourcir", "reduis", "reduire", "allonge"]


def _find_day(t: str, week: list[date], tomorrow: date) -> date | None:
    if re.search(r"\b(tomorrow|demain)\b", t):
        return tomorrow
    if re.search(r"\b(today|aujourd'?hui|ce soir|tonight)\b", t):
        return tomorrow - timedelta(days=1)
    for wd, words in DAYS.items():
        if any(re.search(rf"\b{w}\b", t) for w in words):
            return next((d for d in week if d.weekday() == wd), None)
    return None


def _find_time(t: str) -> time | None:
    m = re.search(r"\b(\d{1,2})\s*(?:h|:)\s*(\d{2})?\b", t) or re.search(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", t)
    if not m:
        return None
    h, mm = int(m.group(1)), int(m.group(2) or 0)
    if len(m.groups()) >= 3 and m.group(3) == "pm" and h < 12:
        h += 12
    return time(h, mm) if 0 <= h < 24 and 0 <= mm < 60 else None


def _find_block(t: str, blocks: list[tuple[int, str, datetime]], day_hint: date | None) -> int | None:
    """The block whose title shares the most words with the sentence."""
    words = {w for w in re.findall(r"[a-z0-9]+", t) if len(w) >= 2}
    best, best_score = None, 0
    for bid, title, start in blocks:
        tw = {w for w in re.findall(r"[a-z0-9]+", _norm(title)) if len(w) >= 2}
        score = len(words & tw)
        if score and day_hint and start.date() == day_hint:
            score += 0.5
        if score > best_score:
            best, best_score = bid, score
    return best


def parse_edit_rules(text: str, blocks: list[tuple[int, str, datetime]], week: list[date], tomorrow: date,
                     tz) -> EditProposal | None:
    """blocks = [(id, title, start as LOCAL datetime)] of the week (not checked in yet)."""
    t = _norm(text)
    if any(re.search(rf"\b{w}\b", t) for w in DROP_WORDS):
        bid = _find_block(t, blocks, None)
        return EditProposal("drop", bid, understood="drop") if bid else None
    m = re.search(r"\b(\d{2,3})\s*(?:min|mn|minutes)\b", t)
    if any(re.search(rf"\b{w}\b", t) for w in RESIZE_WORDS) and m:
        bid = _find_block(t, blocks, None)
        return EditProposal("resize", bid, minutes=int(m.group(1)), understood="resize") if bid else None
    if any(re.search(rf"\b{w}\b", t) for w in MOVE_WORDS) or re.search(r"\b(to|a|au)\b", t):
        # the day/time are after the "to / à": search the block name in the part before it
        split = re.split(r"\b(?:to|a|au|vers)\b", t, maxsplit=1)
        what, where = (split[0], split[1]) if len(split) == 2 else (t, t)
        d = _find_day(where, week, tomorrow) or _find_day(t, week, tomorrow)
        tm = _find_time(where) or _find_time(t)
        bid = _find_block(what, blocks, None) or _find_block(t, blocks, None)
        if not bid or (d is None and tm is None):
            return None
        orig = next(st for b, _, st in blocks if b == bid)
        new_day = d or orig.date()
        new_time = tm or orig.time()
        return EditProposal("move", bid, datetime.combine(new_day, new_time, tzinfo=tz), understood="move")
    return None


def parse_edit_llm(text: str, blocks: list[tuple[int, str, datetime]], week: list[date], tz) -> EditProposal | None:
    if not enabled():
        return None
    listing = "\n".join(f"{bid} | {title} | {st:%A %Y-%m-%d %H:%M}" for bid, title, st in blocks[:60])
    out = ask_json(
        "Turn the request into ONE change of my plan. Blocks (id | title | start):\n" + listing +
        f"\n\nRequest: {text!r}\nAnswer JSON only: "
        '{"op": "move"|"drop"|"resize", "block_id": int, "date": "YYYY-MM-DD"|null, "time": "HH:MM"|null, "minutes": int|null}',
        SYSTEM,
    )
    if not isinstance(out, dict):
        return None
    ids = {b for b, _, _ in blocks}
    op, bid = out.get("op"), out.get("block_id")
    if op not in ("move", "drop", "resize") or not isinstance(bid, int) or bid not in ids:
        return None
    if op == "drop":
        return EditProposal("drop", bid, understood="drop", from_llm=True)
    if op == "resize":
        m = out.get("minutes")
        return EditProposal("resize", bid, minutes=m, understood="resize", from_llm=True) \
            if isinstance(m, int) and 10 <= m <= 240 else None
    orig = next(st for b, _, st in blocks if b == bid)
    try:
        d = date.fromisoformat(out["date"]) if out.get("date") else orig.date()
        tm = time.fromisoformat(out["time"]) if out.get("time") else orig.time()
    except (ValueError, TypeError):
        return None
    if d not in week:
        return None
    return EditProposal("move", bid, datetime.combine(d, tm, tzinfo=tz), understood="move", from_llm=True)


# ---------------------------------------------------------------- tiny step
def suggest_tiny_step(title: str, category: str, fallback: str) -> tuple[str, bool]:
    if enabled():
        out = ask_json(f"Task: {title!r} (category {category}). Give ONE first physical step that takes under "
                       "5 minutes and makes starting easy (e.g. 'Open the DM at question 1 and copy the data'). "
                       'JSON: {"tiny_step": "..."}', SYSTEM)
        step = out.get("tiny_step") if isinstance(out, dict) else None
        if isinstance(step, str) and 8 <= len(step.strip()) <= 140 and "\n" not in step.strip():
            return step.strip(), True
    return fallback, False


# ---------------------------------------------------------------- syllabus
DUR_RE = re.compile(r"(\d+)\s*h\s*(\d{2})?|(\d{2,3})\s*(?:min|mn)", re.I)


def parse_syllabus_rules(text: str, default_minutes: int = 45) -> list[tuple[str, int]]:
    out = []
    for line in text.splitlines():
        raw = line.strip()
        if len(raw) < 3:
            continue
        minutes = default_minutes
        m = DUR_RE.search(raw)
        if m:
            minutes = int(m.group(1)) * 60 + int(m.group(2) or 0) if m.group(1) else int(m.group(3))
            raw = (raw[: m.start()] + raw[m.end():]).strip()
        title = re.sub(r"^\s*(?:[-•*]|\d+[.)]|week\s*\d+\s*[:.-]|semaine\s*\d+\s*[:.-])\s*", "", raw, flags=re.I)
        title = title.strip(" -:;()[]") or raw
        out.append((title[:120], max(10, min(minutes, 240))))
    return out[:60]


def parse_syllabus(text: str, default_minutes: int = 45) -> tuple[list[tuple[str, int]], bool]:
    if enabled() and text.strip():
        out = ask_json("Split this course syllabus into study modules with a realistic duration in minutes each "
                       "(one module = one sitting, 20–120 min). JSON: "
                       '{"modules": [{"title": "...", "minutes": 45}]}\n\n' + text[:6000], SYSTEM)
        mods = out.get("modules") if isinstance(out, dict) else None
        if isinstance(mods, list) and 1 <= len(mods) <= 60:
            clean = []
            for m in mods:
                if isinstance(m, dict) and isinstance(m.get("title"), str) and isinstance(m.get("minutes"), int) \
                        and 10 <= m["minutes"] <= 240 and m["title"].strip():
                    clean.append((m["title"].strip()[:120], m["minutes"]))
            if len(clean) == len(mods):
                return clean, True
    return parse_syllabus_rules(text, default_minutes), False


# ---------------------------------------------------------------- emails
def summarize_email(subject: str, body: str) -> dict | None:
    """Validated {is_actionable, title, deadline (date|None), est_minutes, subject} or None."""
    if not enabled():
        return None
    out = ask_json(
        "Read this school email (subject + start of the body). JSON only: "
        '{"is_actionable": bool, "title": "short task title", "deadline": "YYYY-MM-DD" or null, '
        '"est_minutes": int, "subject": "Maths|Physique|Chimie|Informatique|Anglais|... or empty"}\n\n'
        f"Subject: {subject}\n\n{body[:1000]}", SYSTEM)
    if not isinstance(out, dict) or not isinstance(out.get("is_actionable"), bool):
        return None
    title = out.get("title") if isinstance(out.get("title"), str) and len(out["title"].strip()) >= 3 else ""
    est = out.get("est_minutes", 30)
    if not isinstance(est, int) or not 5 <= est <= 600:
        return None  # a made-up estimate -> don't trust the rest either
    try:
        dl = date.fromisoformat(out["deadline"]) if out.get("deadline") else None
    except (ValueError, TypeError):
        dl = None
    subj = out.get("subject") if isinstance(out.get("subject"), str) else ""
    return {"is_actionable": out["is_actionable"], "title": title.strip()[:200], "deadline": dl,
            "est_minutes": est, "subject": subj.strip()[:40]}


def categorize(title: str) -> str | None:
    if not enabled():
        return None
    out = ask_json(f"Reminder: {title!r}. Category? JSON: " + '{"category": "' + '|'.join(CATEGORIES) + '"}', SYSTEM)
    cat = out.get("category") if isinstance(out, dict) else None
    return cat if cat in CATEGORIES else None
