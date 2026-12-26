"""Moodle calendar feed (Moodle → Calendar → Export calendar → copy the URL into .env: MOODLE_ICS_URL)."""

from __future__ import annotations

from planner import config
from planner.ingest.ics_common import fetch


def fetch_moodle() -> tuple[bytes, str]:
    url = config.moodle_url()
    if not url:
        raise ValueError("MOODLE_ICS_URL is not set in .env")
    return fetch(url, config.CACHE_DIR / "moodle.ics")
