"""Grade tracker: your marks (/20) with coefficients -> weak / heavy subjects get a bit more time."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.engine.extras import grade_multiplier
from planner.models import Grade


@dataclass
class SubjectGrades:
    subject: str
    average: float  # weighted by coefficient, /20
    coefficient: float  # mean coefficient
    count: int
    multiplier: float  # applied to that subject's task scores


def add(s: Session, subject: str, value: float, coefficient: float, day: date, label: str = "") -> Grade:
    if not subject.strip() or not 0 <= value <= 20 or coefficient <= 0:
        raise ValueError("A grade needs a subject, a value between 0 and 20 and a positive coefficient.")
    g = Grade(subject=subject.strip(), value=value, coefficient=coefficient, day=day, label=label.strip())
    s.add(g)
    s.flush()
    return g


def by_subject(s: Session) -> list[SubjectGrades]:
    rows: dict[str, list[Grade]] = defaultdict(list)
    for g in s.scalars(select(Grade)):
        rows[g.subject].append(g)
    weak = float(settings.get(s, "grade_weak_below"))
    out = []
    for subj, gs in rows.items():
        total_coef = sum(g.coefficient for g in gs)
        avg = sum(g.value * g.coefficient for g in gs) / total_coef
        coef = total_coef / len(gs)
        out.append(SubjectGrades(subj, round(avg, 2), round(coef, 2), len(gs), grade_multiplier(avg, coef, weak)))
    return sorted(out, key=lambda x: x.average)


def subject_multipliers(s: Session) -> dict[str, float]:
    """{subject: score multiplier}, read by planning.task_score()."""
    return {x.subject: x.multiplier for x in by_subject(s)}
