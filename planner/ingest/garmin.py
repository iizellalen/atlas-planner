"""Garmin dashboard (the user's Streamlit app): read its garmin.db, READ-ONLY. Its own sync fills it.

Columns used (Garmin-dashboard db.py): daily_wellness(date 'YYYY-MM-DD', resting_hr, sleep_score, sleep_quality,
hrv_last_night_ms, body_battery_latest), activities(start_time local 'YYYY-MM-DD HH:MM:SS', sport, title,
duration_s). Never written to.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path


class GarminError(Exception):
    pass


def read(path: str | Path, today: date) -> dict:
    """{"wellness": [rows of the last 42 days], "activities": [rows of the last 14 days]} as plain dicts."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise GarminError("file not found")
    try:
        con = sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error as exc:
        raise GarminError(f"can't open: {exc}") from exc
    con.row_factory = sqlite3.Row
    try:
        rows = lambda q, a: [dict(r) for r in con.execute(q, a)]
        return {
            "wellness": rows("SELECT date, resting_hr, sleep_score, sleep_quality, hrv_last_night_ms, body_battery_latest "
                             "FROM daily_wellness WHERE date >= ? ORDER BY date", ((today - timedelta(days=42)).isoformat(),)),
            "activities": rows("SELECT start_time, sport, title, duration_s FROM activities WHERE start_time >= ? "
                               "ORDER BY start_time", ((today - timedelta(days=14)).isoformat(),)),
        }
    except sqlite3.Error as exc:  # locked, or the schema changed
        raise GarminError(f"can't read ({exc})") from exc
    finally:
        con.close()
