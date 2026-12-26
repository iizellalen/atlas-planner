"""Spaced, retrieval-first revision.

For each exam topic we plan 2–4 retrieval sessions (fewer if you feel confident):

    confidence 1–2 -> 4 sessions · 3 -> 3 sessions · 4–5 -> 2 sessions

Spacing: work BACKWARDS from the exam. The last session is 1 day before the
exam; the gap between sessions is ≈15 % (10–20 %) of the days remaining until
the exam. Example: exam in 20 days -> gap 3 days -> sessions 7, 4 and 1 days
before. If that would start in the past, the sessions are squeezed into the
days that are left (never two on the same day, never on/after exam day).
Revision never starts more than `horizon_days` (21) before the exam.
"""

from __future__ import annotations

from datetime import date, timedelta


def sessions_for_confidence(confidence: int) -> int:
    if confidence <= 2:
        return 4
    if confidence == 3:
        return 3
    return 2


def revision_dates(
    today: date,
    exam_day: date,
    n_sessions: int,
    gap_fraction: float = 0.15,
    last_days_before: int = 1,
    horizon_days: int = 21,
) -> list[date]:
    """Target days for the remaining `n_sessions` sessions of one topic (sorted, may be fewer)."""
    days_left = (exam_day - today).days
    if n_sessions <= 0 or days_left <= 0:
        return []
    last = exam_day - timedelta(days=last_days_before)
    if last < today:
        last = today if today < exam_day else None
    if last is None:
        return []
    first_allowed = max(today, exam_day - timedelta(days=horizon_days))
    usable = (last - first_allowed).days + 1  # days we can put sessions on
    n = min(n_sessions, max(usable, 0))
    if n <= 0:
        return []

    gap = max(1, round(gap_fraction * days_left))
    if n > 1 and (n - 1) * gap > (last - first_allowed).days:
        gap = max(1, (last - first_allowed).days // (n - 1))
    dates = [last - timedelta(days=k * gap) for k in range(n)]
    return sorted(d for d in dates if first_allowed <= d < exam_day)


# --- retrieval-first templates (what to actually do in the session) ----------
_TEMPLATES = [
    "Closed book: write everything you remember about {topic} on a blank page, then check your notes and fix gaps in red.",
    "Redo a TD exercise on {topic} WITHOUT notes. Only open the correction after a real attempt.",
    "Timed: one past-exam / DS question on {topic} in exam conditions, then mark it honestly.",
    "Final check: list the key formulas & methods of {topic} from memory, redo the exercise you got wrong last time.",
]


def session_plan(topic: str, k: int, n: int) -> tuple[str, str]:
    """(description, tiny first step) for session k (1-based) of n."""
    idx = 3 if k == n and n > 1 else min(k - 1, 2)
    desc = _TEMPLATES[idx].format(topic=topic)
    tiny = f"Open a blank sheet and write the title “{topic}” + 1 thing you remember (2 min)."
    if idx == 1:
        tiny = f"Open the TD on {topic} at the first exercise, notes closed (1 min)."
    elif idx == 2:
        tiny = f"Find one past-exam question on {topic} and set a timer (3 min)."
    return desc, tiny
