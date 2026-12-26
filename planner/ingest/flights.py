"""Flight finder (the user's Streamlit app, repo flight-app): read its saved journeys, READ-ONLY.

Where (flight-finder data/storage.py): local_data/flightfinder.sqlite, table saved_itineraries(id, name,
payload JSON, created, updated). Payload (ranking/saved.py snapshot): offers[].slices[] {origin, destination,
dep_local, arr_local (local time at that airport)}, legs[] {side "a" = getting to the departure airport,
at = slice dep_local, option.minutes}, segments {key: {status: purchased|cancelled|unused}}. Never written to.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path


class FlightsError(Exception):
    pass


def read(path: str | Path) -> list[dict]:
    """[{"id", "name", "updated", "payload"}] for every saved journey."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FlightsError("file not found")
    try:
        con = sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error as exc:
        raise FlightsError(f"can't open: {exc}") from exc
    try:
        rows = con.execute("SELECT id, name, updated, payload FROM saved_itineraries").fetchall()
    except sqlite3.Error as exc:  # locked, or the schema changed
        raise FlightsError(f"can't read ({exc})") from exc
    finally:
        con.close()
    out = []
    for sid, name, updated, payload in rows:
        try:
            out.append({"id": sid, "name": name or "", "updated": updated or "", "payload": json.loads(payload or "{}")})
        except ValueError:
            continue  # one broken journey never hides the others
    return out
