"""Quick capture: turn a one-liner like "Physique DM due Fri ~2h" into a task.

Pure rules (regular expressions), French + English. No LLM needed; Phase 3 adds an
optional LLM fallback for messy sentences.

Understands:
  durations   2h, ~2h, 1h30, 1.5h, 45min, 45 mn
  deadlines   today/aujourd'hui/ce soir, tomorrow/demain, après-demain,
              full weekday names (lundi, friday…), short ones after a keyword
              ("due fri", "pour mar"), dates 12/12, 12/12/2026, 5 dec, 5 décembre,
              next week / semaine prochaine
  priority    !, !! (urgent)   or   p1 (highest) … p4 (lowest)
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from planner.subjects import UNKNOWN_SUBJECT, SubjectRules
from planner.timeutil import local_dt

DEFAULT_EST_MIN = 60

_FULL_DAYS = {
    0: ["lundi", "monday"],
    1: ["mardi", "tuesday"],
    2: ["mercredi", "wednesday"],
    3: ["jeudi", "thursday"],
    4: ["vendredi", "friday"],
    5: ["samedi", "saturday"],
    6: ["dimanche", "sunday"],
}
_SHORT_DAYS = {
    0: ["lun", "mon"],
    1: ["mar", "tue", "tues"],
    2: ["mer", "wed"],
    3: ["jeu", "thu", "thurs"],
    4: ["ven", "fri"],
    5: ["sam", "sat"],
    6: ["dim", "sun"],
}
_MONTHS = {
    1: ["janvier", "janv", "jan", "january"],
    2: ["fevrier", "fevr", "fev", "feb", "february"],
    3: ["mars", "march"],
    4: ["avril", "avr", "apr", "april"],
    5: ["mai", "may"],
    6: ["juin", "jun", "june"],
    7: ["juillet", "juil", "jul", "july"],
    8: ["aout", "aug", "august"],
    9: ["septembre", "sept", "sep", "september"],
    10: ["octobre", "oct", "october"],
    11: ["novembre", "nov", "november"],
    12: ["decembre", "dec", "december"],
}

_KEYWORD = r"(?:due|pour|avant|by|for|le|on|until|jusqu'au|d'ici|deadline)"

_CATEGORY_RULES: list[tuple[str, str]] = [
    ("revision", r"\b(r[ée]vis\w*|revise|revision|fiches?)\b"),
    ("homework", r"\b(DM|devoirs?|TD|exos?|exercices?|homework|CR|compte[- ]rendu|rapport|TP|probl[eè]mes?)\b"),
    ("admin", r"\b(appeler|call|banque|bank|e?mails?|papiers?|admin|dossier|inscription|caf|imp[oô]ts?|cv|lettre"
              r"|bourse|crous|permis|rdv|rendez[- ]vous|m[ée]decin|dentiste|acheter|achat|commander|payer"
              r"|candidature|postuler|assurance|mutuelle)\b"),  # admin & life
    ("gym", r"\b(gym|muscu|salle|workout)\b"),
    ("project", r"\b(projet|project|app)\b"),
]


@dataclass
class ParsedCapture:
    title: str
    subject: str
    category: str
    deadline: datetime | None  # aware UTC (23:59 Paris on the due day)
    est_minutes: int
    priority: int  # 1 low … 4 critical
    found: list[str]  # human-readable list of what was understood
    goal_tag: str = ""  # "#cs50" in the text -> counts toward the goal tagged cs50


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def _next_weekday(today: date, weekday: int) -> date:
    """Next occurrence of weekday, today included."""
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def _due(d: date) -> datetime:
    return local_dt(d, time(23, 59))


def parse_quick(text: str, today: date, rules: SubjectRules) -> ParsedCapture:
    """Parse a quick-capture line. `today` is a Paris date (pass it in -> testable)."""
    # NFC first: macOS sometimes types "é" as two characters, which would shift positions.
    original = unicodedata.normalize("NFC", text.strip())
    work = original  # we blank out the parts we understood
    plain = _strip_accents(original).lower()  # same length as `work` for simple Latin text
    found: list[str] = []
    spans: list[tuple[int, int]] = []

    def take(m: re.Match) -> None:
        spans.append(m.span())

    # ---- duration -------------------------------------------------------
    est = None
    m = re.search(r"~?\s*\b(\d+(?:[.,]\d+)?)\s*(?:hours?|heures?|hrs|hr|h)(\d{1,2})?(?![a-z])", plain)
    if m:
        hours = float(m.group(1).replace(",", "."))
        est = int(round(hours * 60)) + (int(m.group(2)) if m.group(2) else 0)
        take(m)
    else:
        m = re.search(r"~?\s*\b(\d+)\s*(?:min|mins|minutes|mn)\b", plain)
        if m:
            est = int(m.group(1))
            take(m)
    if est is not None:
        found.append(f"duration {est} min")

    # ---- deadline -------------------------------------------------------
    deadline_day: date | None = None
    rel = [
        (r"\b(apres[- ]demain|day after tomorrow)\b", 2),
        (r"\b(demain|tomorrow|tmrw)\b", 1),
        (r"\b(aujourd'hui|aujourdhui|ajd|today|ce soir|tonight)\b", 0),
    ]
    for pat, offset in rel:
        m = re.search(rf"(?:{_KEYWORD}\s+)?{pat}", plain)
        if m:
            deadline_day = today + timedelta(days=offset)
            take(m)
            break
    if deadline_day is None:
        m = re.search(rf"(?:{_KEYWORD}\s+)?\b(next week|semaine prochaine|sem pro)\b", plain)
        if m:
            deadline_day = today + timedelta(days=7 - today.weekday() + 6)  # Sunday of next week
            take(m)
    if deadline_day is None:  # dd/mm(/yyyy)
        m = re.search(rf"(?:{_KEYWORD}\s+)?\b(\d{{1,2}})/(\d{{1,2}})(?:/(\d{{2,4}}))?\b", plain)
        if m:
            day, month = int(m.group(1)), int(m.group(2))
            year = int(m.group(3)) if m.group(3) else today.year
            year = year + 2000 if year < 100 else year
            try:
                d = date(year, month, day)
                if not m.group(3) and d < today:
                    d = date(year + 1, month, day)
                deadline_day = d
                take(m)
            except ValueError:
                pass
    if deadline_day is None:  # 5 dec / 5 décembre
        month_alt = "|".join(sorted((n for names in _MONTHS.values() for n in names), key=len, reverse=True))
        m = re.search(rf"(?:{_KEYWORD}\s+)?\b(\d{{1,2}})\s*({month_alt})\.?\b", plain)
        if m:
            day = int(m.group(1))
            month = next(k for k, names in _MONTHS.items() if m.group(2) in names)
            try:
                d = date(today.year, month, day)
                if d < today:
                    d = date(today.year + 1, month, day)
                deadline_day = d
                take(m)
            except ValueError:
                pass
    if deadline_day is None:  # weekday names
        for wd, names in _FULL_DAYS.items():
            m = re.search(rf"(?:{_KEYWORD}\s+)?\b({'|'.join(names)})\b", plain)
            if m:
                deadline_day = _next_weekday(today, wd)
                take(m)
                break
    if deadline_day is None:  # short names only after a keyword ("mon DM" = my DM!)
        for wd, names in _SHORT_DAYS.items():
            m = re.search(rf"\b{_KEYWORD}\s+({'|'.join(names)})\.?\b", plain)
            if m:
                deadline_day = _next_weekday(today, wd)
                take(m)
                break
    if deadline_day is not None:
        found.append(f"deadline {deadline_day.isoformat()}")

    # ---- priority -------------------------------------------------------
    priority = 2
    m = re.search(r"(?<!\S)p([1-4])\b", plain)
    if m:
        priority = 5 - int(m.group(1))  # p1 -> 4 (highest)
        take(m)
        found.append(f"priority {priority}")
    else:
        m = re.search(r"!{1,3}", plain)
        if m:
            priority = 3 if len(m.group(0)) == 1 else 4
            take(m)
            found.append(f"priority {priority}")

    # ---- #goal tag --------------------------------------------------------
    goal_tag = ""
    m = re.search(r"(?<!\S)#([a-z0-9][a-z0-9_-]{0,30})", plain)
    if m:
        goal_tag = m.group(1)
        take(m)
        found.append(f"goal #{goal_tag}")

    # ---- title = what's left -------------------------------------------
    chars = list(work)
    for a, b in spans:
        for i in range(a, min(b, len(chars))):
            chars[i] = " "
    title = re.sub(r"\s+", " ", "".join(chars)).strip(" -–,;:~")
    title = title or original

    # ---- subject & category ---------------------------------------------
    subject = rules.subject(original)
    category = "other"
    for cat, pat in _CATEGORY_RULES:
        if re.search(pat, original, flags=re.IGNORECASE):
            category = cat
            break
    if category == "other" and subject != UNKNOWN_SUBJECT:
        category = "homework"

    return ParsedCapture(
        title=title,
        subject=subject,
        category=category,
        deadline=_due(deadline_day) if deadline_day else None,
        est_minutes=est or DEFAULT_EST_MIN,
        priority=priority,
        found=found,
        goal_tag=goal_tag,
    )
