"""Personal calendars (read-only private ICS URLs in .env: PERSONAL_ICS_URLS).

Google Calendar: Settings -> your calendar -> "Secret address in iCal format".
Apple/iCloud Calendar: iCloud only offers a "Public Calendar" link (anyone with
the link can read it). If you'd rather not, wait for Phase 2: EventKit reads
your Apple calendars directly on the Mac, no link needed.
"""

from __future__ import annotations

import hashlib

from planner import config
from planner.ingest.ics_common import fetch


def fetch_personal() -> list[tuple[str, bytes, str]]:
    """[(feed_id, data, note)] for each configured URL. feed_id hides the URL."""
    out = []
    for url in config.personal_ics_urls():
        feed_id = hashlib.sha256(url.encode()).hexdigest()[:8]
        data, note = fetch(url, config.CACHE_DIR / f"personal_{feed_id}.ics")
        out.append((feed_id, data, note))
    return out
