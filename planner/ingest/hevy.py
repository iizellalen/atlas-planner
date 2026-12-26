"""Hevy workouts (official API — needs Hevy Pro; key in .env as HEVY_API_KEY). Off by default."""

from __future__ import annotations

from datetime import datetime

import requests

from planner import config

API = "https://api.hevyapp.com/v1/workouts"


def workout_starts(since: datetime, timeout: float = 15.0) -> list[datetime]:
    """Start times (aware UTC) of your latest workouts since `since`."""
    r = requests.get(API, params={"page": 1, "pageSize": 10}, headers={"api-key": config.env("HEVY_API_KEY")}, timeout=timeout)
    r.raise_for_status()
    times = [datetime.fromisoformat(w["start_time"].replace("Z", "+00:00")) for w in r.json().get("workouts", [])]
    return [t for t in times if t >= since]
