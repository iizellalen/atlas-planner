"""Resources (the user's HTML library app): read its automatic backup resources-latest.json, READ-ONLY.

Format (Resources index.html exportJSON): {"app": "resources", "version": 1, "exportedAt": ISO UTC,
"sections": [{id, name, icon, parent}], "items": [{id, title, url, section, type, status todo|doing|done,
tags, notes, created, example?}], "files": [base64 uploads]}. The uploads are dropped, never decoded.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


class ResourcesError(Exception):
    """The file can't be found or opened: ❌ on the Desk."""


class NotReady(Exception):
    """Half-written or unparsable (the app may be writing it): keep the last good data, try again next read."""


ITEM_KEYS = ("id", "title", "url", "section", "type", "status", "tags", "example")


def read(path: str | Path) -> dict:
    """{"exported_at": aware datetime, "sections": [...], "items": [...]} (items keep only ITEM_KEYS)."""
    p = Path(path).expanduser()
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ResourcesError("file not found") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ResourcesError(f"can't open: {type(exc).__name__}") from exc
    try:
        # shortcut: json.loads keeps the base64 uploads in memory as plain strings (not decoded) until we drop them;
        # fine for a few MB, stream-parse if backups with big PDFs make reads slow
        data = json.loads(text)
        if data.get("app") != "resources":
            raise ValueError("not a Resources backup")
        at = datetime.fromisoformat(data["exportedAt"])  # 3.11 reads the "Z"
        sections = [{"id": str(x["id"]), "name": str(x.get("name") or ""), "parent": x.get("parent")}
                    for x in data["sections"]]
        items = [{k: i.get(k) for k in ITEM_KEYS} for i in data["items"]]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise NotReady(f"{type(exc).__name__}") from exc
    return {"exported_at": at, "sections": sections, "items": items}
