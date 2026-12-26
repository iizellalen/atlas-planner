"""Rules that sort things (PURE: no database, no network). The LLM is only asked when
these rules aren't sure — and the app works fine without it.

- reminders: errand / study / appointment / exam / other
- emails:    action / deadline / info / ignore
- Moodle:    is this calendar item something due?
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _has(text: str, words: list[str]) -> bool:
    return any(re.search(rf"\b{w}\b", text) for w in words)


# ---------------------------------------------------------------- reminders
REMINDER_RULES = [
    ("exam", ["ds", "examen", "exam", "partiel", "interro", "controle", "colle"]),
    ("appointment", ["rdv", "rendez-vous", "rendez vous", "dentiste", "medecin", "docteur", "kine", "coiffeur",
                     "entretien", "reunion", "meeting", "appointment"]),
    ("study", ["dm", "td", "tp", "revision", "reviser", "lire", "chapitre", "exercice", "exercices", "projet", "rendu",
               "rapport", "cours", "homework", "devoir"]),
    ("errand", ["acheter", "achat", "courses", "rendre", "poster", "envoyer", "payer", "appeler", "imprimer",
                "recuperer", "banque", "pharmacie", "buy", "call", "pay"]),
]


def categorize_reminder(title: str, notes: str = "") -> tuple[str, bool]:
    """(category, sure?). 'other' + not sure -> the LLM may be asked (if enabled)."""
    t = _norm(f"{title} {notes}")
    for cat, words in REMINDER_RULES:
        if _has(t, words):
            return cat, True
    return "other", False


def alarms_for(category: str, due: datetime | None, now_dt: datetime) -> list[datetime]:
    """Default alarms by type (only the ones still in the future).

    study / other with a due date -> 2 days + 1 day before · appointment -> 1 h before
    exam -> 1 week + 2 days before · errand -> none (location alarms aren't supported here).
    """
    if due is None:
        return []
    offsets = {"study": [timedelta(days=2), timedelta(days=1)], "other": [timedelta(days=1)],
               "appointment": [timedelta(hours=1)], "exam": [timedelta(days=7), timedelta(days=2)]}.get(category, [])
    return [due - o for o in offsets if due - o > now_dt]


# ---------------------------------------------------------------- emails
DEADLINE_WORDS = ["date limite", "deadline", "avant le", "a rendre", "rendre", "rendu", "echeance", "au plus tard",
                  "due", "remise", "ds", "examen", "partiel", "interrogation"]
ACTION_WORDS = ["merci de", "veuillez", "action requise", "a completer", "inscription", "inscrivez", "repondre",
                "signer", "valider", "confirmer", "formulaire", "please", "required", "obligatoire"]
IGNORE_WORDS = ["newsletter", "unsubscribe", "se desinscrire", "desabonner", "no-reply promo", "offre speciale"]


def triage_email(subject: str, body: str) -> str:
    """'deadline' | 'action' | 'info' | 'ignore' (rules, no LLM)."""
    t = _norm(f"{subject}\n{body[:1500]}")
    if any(w in t for w in IGNORE_WORDS):
        return "ignore"
    if any(w in t for w in DEADLINE_WORDS) and re.search(r"\d{1,2}[/.]\d{1,2}|\b\d{1,2}\s+(janv|fevr|mars|avr|mai|juin|juil|aout|sept|oct|nov|dec)", t):
        return "deadline"
    if any(w in t for w in ACTION_WORDS):
        return "action"
    if any(w in t for w in DEADLINE_WORDS):
        return "deadline"
    return "info"


EXAM_RE = re.compile(r"\b(DS|partiel|examen|interro(?:gation)?|contr[ôo]le|[ée]valuation)\b", re.IGNORECASE)


def mentions_exam(subject: str, body: str) -> bool:
    return bool(EXAM_RE.search(f"{subject} {body[:1500]}"))


def allowed_sender(sender: str, allow: list[str]) -> bool:
    """Allow-list: 'insa-lyon.fr' matches any address at that domain (and its subdomains); '*' = everyone."""
    addr = (re.search(r"<([^>]+)>", sender or "") or re.search(r"(\S+@\S+)", sender or ""))
    email = (addr.group(1) if addr else sender or "").lower().strip()
    for a in allow:
        a = a.lower().strip()
        if a == "*":
            return True
        if not a:
            continue
        if "@" in a and email == a:
            return True
        domain = email.rsplit("@", 1)[-1]
        if "@" not in a and (domain == a or domain.endswith("." + a)):
            return True
    return False


# ---------------------------------------------------------------- Moodle
DUE_WORDS = ["due", "a rendre", "à rendre", "remise", "date limite", "echeance", "deadline", "closes", "ferme",
             "se termine", "devoir", "assignment", "quiz"]
NOT_DUE_WORDS = ["opens", "ouvre", "s'ouvre", "debut", "start"]


def moodle_is_due(title: str) -> bool:
    t = _norm(title)
    if any(_norm(w) in t for w in NOT_DUE_WORDS):
        return False
    return any(_norm(w) in t for w in DUE_WORDS)


def moodle_clean_title(title: str) -> str:
    """'TD 4 est à rendre' / 'Assignment X is due' -> 'TD 4' / 'Assignment X'."""
    t = re.sub(r"\s*(est à rendre|est a rendre|is due|doit être rendu|closes|ferme|se termine)\s*$", "", title, flags=re.I)
    return t.strip(" -:") or title
