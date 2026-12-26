"""Week templates: normal / exam / holiday weeks with different caps and rules.

A template is a small dict of *overrides* on top of your normal settings:

    daily_cap_min      {"0": 180, ...}   per-weekday study cap (minutes)
    gym_target         int               gym sessions this week
    backlog            bool              propose backlog-killer slots or not
    extra_windows      [{"weekday": 0, "start": "10:00", "end": "12:00", "level": "high"}]

Pick one per week on the Week page. With nothing picked, a week that contains
an exam suggests "exam".
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

DEFAULT_TEMPLATES: dict[str, dict[str, Any]] = {
    "normal": {},
    "exam": {
        "daily_cap_min": {"0": 180, "1": 180, "2": 180, "3": 180, "4": 150, "5": 300, "6": 240},
        "gym_target": 2,
        "backlog": False,
    },
    "holiday": {
        "daily_cap_min": {str(i): 150 for i in range(7)},
        "gym_target": 4,
        "backlog": True,
        "extra_windows": [{"weekday": i, "start": "10:00", "end": "12:30", "level": "high"} for i in range(7)],
    },
}
TEMPLATE_LABELS = {"normal": "Normal week", "exam": "Exam week", "holiday": "Holiday week"}


def resolve(name: str | None, templates: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """The overrides of template `name` ('normal' or unknown -> no overrides)."""
    templates = templates or DEFAULT_TEMPLATES
    return deepcopy(templates.get(name or "normal", {}))


def apply_caps(base_caps: dict[str, int], overrides: dict[str, Any]) -> dict[str, int]:
    """Daily caps after the template (weekdays the template doesn't mention keep your value)."""
    out = {str(k): int(v) for k, v in base_caps.items()}
    for k, v in (overrides.get("daily_cap_min") or {}).items():
        out[str(k)] = int(v)
    return out


def suggest(has_exam_this_week: bool, is_holiday: bool = False) -> str:
    if is_holiday:
        return "holiday"
    return "exam" if has_exam_this_week else "normal"
