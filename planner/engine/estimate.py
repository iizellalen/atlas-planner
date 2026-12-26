"""How long will something take? A deterministic guess from its type and a few keywords.

Used when you add a task or reminder without a duration, and as the fallback when the
AI assistant is off or fails. Always on the 5-minute grid, 5–240 min.
"""

from __future__ import annotations

import unicodedata

# (keywords, minutes): the first group whose keyword is in the title wins.
KEYWORDS: list[tuple[tuple[str, ...], int]] = [
    (("email", "mail", "reply", "repondre", "message", "text "), 15),
    (("call", "appel", "phone", "telephone", "rdv", "book "), 15),
    (("pay", "payer", "virement", "print", "imprimer", "sign", "signer"), 15),
    (("buy", "acheter", "shopping", "courses", "pharmacie"), 30),
    (("form", "formulaire", "dossier", "caf", "bourse", "crous", "administratif", "paperwork"), 45),
    (("rapport", "report", "compte rendu", "cr de tp"), 120),
    (("dm", "devoir maison", "homework", "problem set", "pset"), 90),
    (("projet", "project"), 60),
    (("revision", "reviser", "revise", "fiche", "flashcard", "anki"), 45),
    (("exercice", "exercise", "td", "serie"), 45),
    (("read", "lire", "lecture", "chapitre", "chapter"), 30),
    (("video", "watch", "cours en ligne", "mooc", "lecture video"), 45),
]

BY_CATEGORY = {"admin": 20, "personal": 30, "homework": 60, "revision": 45, "course": 45, "project": 60,
               "backlog": 45, "gym": 90, "other": 30, "task": 30}


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return " " + "".join(c for c in t if not unicodedata.combining(c)) + " "


def estimate_minutes(title: str, category: str = "other") -> int:
    """A session length in minutes (multiple of 5) for `title` of type `category`."""
    t = _norm(title)
    for words, minutes in KEYWORDS:
        if any((f" {w} " in t) if len(w) <= 3 else (w in t) for w in words):
            return minutes
    return BY_CATEGORY.get(category, 30)


def clamp_minutes(minutes: float | int | None, default: int = 30) -> int:
    """Any number -> 5..240 on the 5-minute grid (used to sanitise AI estimates too)."""
    try:
        m = int(round(float(minutes) / 5) * 5)
    except (TypeError, ValueError):
        return default
    return max(5, min(m, 240))
