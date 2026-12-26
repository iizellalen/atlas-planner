"""Free RSS / Atom feeds (config/newsletters.yaml), read by the markets crunch. One GET per feed per run,
a timeout, and a bad feed never breaks the run: its error goes in the status instead."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import yaml

from planner import config

FEEDS_FILE = config.ROOT / "config" / "newsletters.yaml"
UA = "Atlas personal RSS reader (one fetch per feed per run)"
TAG = re.compile(r"<[^>]+>")


def load_feeds(topic: str = "markets") -> list[dict]:
    data = yaml.safe_load(FEEDS_FILE.read_text()) if FEEDS_FILE.exists() else {}
    return [f for f in (data or {}).get("feeds") or [] if f.get("topic", "markets") == topic and f.get("url")]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _date(text: str) -> datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        d = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def clean(text: str, cap: int = 600) -> str:
    return re.sub(r"\s+", " ", html.unescape(TAG.sub(" ", text or ""))).strip()[:cap]


def parse(xml_text: str | bytes, source: str) -> list[dict]:
    """RSS 2.0, RSS 1.0 (RDF) and Atom → [{source, title, link, summary, published}]."""
    root = ET.fromstring(xml_text)
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        f = {}
        for c in el:
            name = _local(c.tag)
            if name == "link" and c.get("href") and c.get("rel", "alternate") == "alternate":
                f.setdefault("link", c.get("href"))
            elif name in ("title", "link", "description", "summary", "pubDate", "published", "updated", "date"):
                f.setdefault(name, "".join(c.itertext()).strip())
        title, link = clean(f.get("title", ""), 300), (f.get("link") or "").strip()
        if not title or not link.startswith(("https://", "http://")):
            continue
        out.append({"source": source, "title": title, "link": link,
                    "summary": clean(f.get("description") or f.get("summary") or ""),
                    "published": _date(f.get("pubDate") or f.get("published") or f.get("updated") or f.get("date") or "")})
    return out


def dedupe(items: list[dict]) -> list[dict]:
    """Same link, or the same title once lower-cased and stripped of punctuation: keep the first."""
    seen_links, seen_titles, out = set(), set(), []
    for it in items:
        key = re.sub(r"[^a-z0-9]+", " ", it["title"].lower()).strip()
        if it["link"] in seen_links or key in seen_titles:
            continue
        seen_links.add(it["link"])
        seen_titles.add(key)
        out.append(it)
    return out


def fetch_all(feeds: list[dict], get=None, timeout: int = 15) -> tuple[list[dict], dict]:
    """(items, status by feed name). `get(url) -> bytes` is injectable for tests."""
    if get is None:
        import requests

        def get(url):
            r = requests.get(url, timeout=timeout, headers={"User-Agent": UA})
            r.raise_for_status()
            return r.content
    items, status = [], {}
    for f in feeds:
        try:
            got = parse(get(f["url"]), f["name"])
            items += got
            status[f["name"]] = {"ok": True, "n": len(got), "error": ""}
        except Exception as exc:  # noqa: BLE001 - one bad feed never breaks the run
            status[f["name"]] = {"ok": False, "n": 0, "error": f"{type(exc).__name__}: {exc}"[:200]}
    return dedupe(items), status
