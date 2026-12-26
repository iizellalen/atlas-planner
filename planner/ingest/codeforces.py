"""Codeforces public API (free, no key): upcoming contests and your submissions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import requests

API = "https://codeforces.com/api/"


@dataclass
class Contest:
    id: int
    name: str
    start: datetime  # aware UTC
    minutes: int


def _get(method: str, timeout: float, **params) -> list:
    r = requests.get(API + method, params=params, timeout=timeout)
    r.raise_for_status()
    body = r.json()
    if body.get("status") != "OK":
        raise ValueError(body.get("comment", "Codeforces error"))
    return body["result"]


def upcoming_contests(timeout: float = 15.0) -> list[Contest]:
    out = [Contest(c["id"], c["name"], datetime.fromtimestamp(c["startTimeSeconds"], timezone.utc), c["durationSeconds"] // 60)
           for c in _get("contest.list", timeout) if c.get("phase") == "BEFORE" and "startTimeSeconds" in c]
    return sorted(out, key=lambda c: c.start)


def submission_times(handle: str, since: datetime, timeout: float = 15.0) -> list[datetime]:
    """Times of your submissions since `since` (any verdict: trying counts as practice)."""
    rows = _get("user.status", timeout, handle=handle, **{"from": 1, "count": 100})
    times = [datetime.fromtimestamp(x["creationTimeSeconds"], timezone.utc) for x in rows]
    return [t for t in times if t >= since]
