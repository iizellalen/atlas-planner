"""Anki due cards via the AnkiConnect add-on (free, local). Anki must be open on this Mac.

Setup: Anki → Tools → Add-ons → Get Add-ons → code 2055492159 (AnkiConnect), restart Anki.
"""

from __future__ import annotations

import requests

URL = "http://127.0.0.1:8765"  # AnkiConnect's default (the app itself runs on 8000)


def due_count(url: str = URL, timeout: float = 5.0) -> int:
    r = requests.post(url, json={"action": "findCards", "version": 6, "params": {"query": "is:due"}}, timeout=timeout)
    r.raise_for_status()
    body = r.json()
    if body.get("error"):
        raise ValueError(body["error"])
    return len(body["result"])
