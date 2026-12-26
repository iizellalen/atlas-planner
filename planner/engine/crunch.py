"""Exam crunch mode: the 5 days before an exam.

During crunch days:
- revision for that exam gets a ×2 score boost (it outranks everything else),
- backlog-killer slots on those days are not proposed (C++ can wait 5 days),
- low-priority personal courses (priority ≤ 2) are paused for the week.
Nothing is changed permanently: when the exam is over, everything comes back.
"""

from __future__ import annotations

from datetime import date

CRUNCH_DAYS = 5
REVISION_BOOST = 2.0
PAUSE_COURSES_AT_OR_BELOW = 2


def crunch_days(exam_days: list[date], days: list[date], window: int = CRUNCH_DAYS) -> dict[date, list[date]]:
    """For each day in `days` that is within `window` days BEFORE an exam (or the exam day itself):
    the exam days it is crunching for."""
    out: dict[date, list[date]] = {}
    for d in days:
        hits = [e for e in exam_days if 0 <= (e - d).days <= window]
        if hits:
            out[d] = sorted(hits)
    return out


def crunching_exams(exam_dates: dict[int, date], days: list[date], window: int = CRUNCH_DAYS) -> set[int]:
    """Ids of exams that put at least one of `days` into crunch."""
    return {eid for eid, e in exam_dates.items() if any(0 <= (e - d).days <= window for d in days)}


def revision_multiplier(task_exam_id: int | None, crunch_exam_ids: set[int]) -> float:
    return REVISION_BOOST if task_exam_id is not None and task_exam_id in crunch_exam_ids else 1.0


def pauses_course(priority: int, crunch_active: bool) -> bool:
    return crunch_active and priority <= PAUSE_COURSES_AT_OR_BELOW
