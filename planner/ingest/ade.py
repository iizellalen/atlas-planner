"""INSA ADE timetable import (secret iCal URL in .env: ADE_ICS_URL)."""

from __future__ import annotations

from planner import config
from planner.ingest.ics_common import fetch


def fetch_ade() -> tuple[bytes, str]:
    """Raw ADE .ics bytes (cached fallback). Raises FetchError / ValueError."""
    url = config.ade_url()
    if not url:
        raise ValueError("ADE_ICS_URL is not set in .env")
    return fetch(url, config.CACHE_DIR / "ade.ics")
