"""Personal courses: pace ↔ target date, progress, on-track, module picking."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta


@dataclass
class ModuleInfo:
    id: int
    order: int
    title: str
    est_minutes: int
    done: bool


def split_total(total_minutes: int, module_minutes: int = 45, title: str = "Part") -> list[tuple[str, int]]:
    """'10 hours, no module list' -> balanced modules of ~45 min each."""
    if total_minutes <= 0:
        return []
    n = max(1, math.ceil(total_minutes / module_minutes))
    base, extra = divmod(total_minutes, n)
    return [(f"{title} {i + 1}", base + (1 if i < extra else 0)) for i in range(n)]


def weekly_minutes_for_target(remaining_minutes: int, today: date, target: date) -> int:
    """Pace needed to finish by `target` (min 15 min/week)."""
    weeks = max((target - today).days / 7, 1 / 7)
    return max(15, math.ceil(remaining_minutes / weeks / 5) * 5)


def target_for_pace(remaining_minutes: int, today: date, weekly_minutes: int) -> date:
    """Finish date if you keep `weekly_minutes` per week."""
    if weekly_minutes <= 0:
        return today + timedelta(days=3650)
    weeks = math.ceil(remaining_minutes / weekly_minutes)
    return today + timedelta(weeks=weeks)


def progress(modules: list[ModuleInfo]) -> tuple[int, int, float]:
    """(done_minutes, total_minutes, fraction)."""
    total = sum(m.est_minutes for m in modules)
    done = sum(m.est_minutes for m in modules if m.done)
    return done, total, (done / total if total else 0.0)


def on_track(
    modules: list[ModuleInfo], start: date | None, target: date | None, today: date, tolerance: float = 0.05
) -> tuple[bool | None, float]:
    """Compare real progress with a straight line from start to target.

    Returns (on_track or None if no target, expected_fraction).
    """
    if not start or not target or target <= start:
        return None, 0.0
    expected = min(max((today - start).days / (target - start).days, 0.0), 1.0)
    _, _, frac = progress(modules)
    return frac + tolerance >= expected, expected


def modules_for_week(modules: list[ModuleInfo], weekly_minutes: int) -> list[ModuleInfo]:
    """Next undone modules, in order, up to the weekly budget (always at least one)."""
    out: list[ModuleInfo] = []
    used = 0
    for m in sorted(modules, key=lambda m: m.order):
        if m.done:
            continue
        if out and used + m.est_minutes > weekly_minutes:
            break
        out.append(m)
        used += m.est_minutes
    return out
