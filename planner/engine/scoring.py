"""How important is a task right now?

    score = base_priority × urgency(deadline) × compound(carry_count) × exam_weight × big_rock_boost

and how long will it really take (estimate correction)?
"""

from __future__ import annotations

from datetime import datetime
from statistics import median

COMPOUND_BASE = 1.3
COMPOUND_CAP = 3.0
ANTI_SNOWBALL_AT = 3


def urgency(deadline: datetime | None, now: datetime) -> float:
    """1.0 with no deadline; grows as the deadline gets close (max 4.0 when due/overdue).

    days left:  0 -> 4.0 | 1 -> 2.5 | 3 -> 1.75 | 7 -> 1.375 | 14 -> 1.2
    """
    if deadline is None:
        return 1.0
    days_left = max((deadline - now).total_seconds() / 86400, 0.0)
    return 1.0 + 3.0 / (1.0 + days_left)


def compound(carry_count: int) -> float:
    """Each Half / Not done makes the task more urgent: min(1.3^carry, 3.0)."""
    return min(COMPOUND_BASE ** max(carry_count, 0), COMPOUND_CAP)


def exam_weight(coefficient: float | None) -> float:
    """Revision for an exam gets a boost that grows with the coefficient (1.0 … 2.0)."""
    if coefficient is None:
        return 1.0
    return 1.0 + 0.25 * min(max(coefficient, 0.0), 4.0)


def score(
    base_priority: int,
    deadline: datetime | None,
    carry_count: int,
    now: datetime,
    coefficient: float | None = None,
    committed: bool = False,
    committed_boost: float = 1.5,
) -> float:
    s = max(base_priority, 1) * urgency(deadline, now) * compound(carry_count) * exam_weight(coefficient)
    if committed:
        s *= committed_boost
    return round(s, 4)


def needs_anti_snowball(carry_count: int, decided_at_carry: int = 0) -> bool:
    """After 3 carry-overs (since your last decision) the app stops auto-rescheduling and asks you."""
    return carry_count - decided_at_carry >= ANTI_SNOWBALL_AT


# --- estimate correction -----------------------------------------------------
MIN_SAMPLES = 3


def correction_ratio(samples: list[tuple[int, int]], lo: float = 0.5, hi: float = 2.0) -> float:
    """Median of actual/estimated minutes for finished tasks of one subject.

    samples = [(estimated_minutes, actual_minutes), ...]. Needs ≥3 samples, else 1.0.
    Clamped to [0.5, 2.0] so one weird week can't wreck your plan.
    """
    ratios = [a / e for e, a in samples if e and e > 0 and a and a > 0]
    if len(ratios) < MIN_SAMPLES:
        return 1.0
    return round(min(max(median(ratios), lo), hi), 2)


def round5(minutes: float) -> int:
    """Round to the nearest 5 minutes (min 5)."""
    return max(5, int(5 * round(minutes / 5)))


def corrected_minutes(minutes: int, ratio: float) -> int:
    return round5(minutes * ratio) if ratio != 1.0 else minutes
