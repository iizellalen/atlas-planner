"""A mail's readable text: HTML turned into text, quoted replies, signatures and tracking
footers removed, capped. Only stored locally (email_item.body); never logged or sent anywhere
except as Claude's input on the user's own plan, and never for a mail the user hid from Claude."""

from __future__ import annotations

import email
import re
from html import unescape

BODY_LIMIT = 50_000

# "On Sat, 28 Nov 2026 at 10:00, X <x@y> wrote:" / "Le sam. 28 nov. 2026 à 10:00, X <x@y> a écrit :"
_REPLY_HEADER = re.compile(r"(?i)^\s*(on\s.+\bwrote:|le\s.+\ba\s+écrit\s*:)\s*$")
_FORWARD_HEADER = re.compile(r"(?i)^-{2,}\s*(original message|message d'origine)\s*-{2,}$")
_FOOTER = re.compile(r"(?i)unsubscribe|se\s+d[ée]sinscrire|vous\s+d[ée]sinscrire|d[ée]sabonner|d[ée]sinscription|"
                     r"view\s+(it\s+)?in\s+(your\s+)?browser|voir\s+(la\s+version\s+)?en\s+ligne|"
                     r"afficher\s+dans\s+(le|votre)\s+navigateur")


def html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h[1-6]>", "\n", html)
    return unescape(re.sub(r"<[^>]+>", " ", html))


def _parts(msg: email.message.Message) -> tuple[str | None, str | None]:
    plain, html = None, None
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.is_multipart() or part.get_filename() or str(part.get("Content-Disposition", "")).startswith("attachment"):
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            txt = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except (LookupError, AttributeError):
            continue
        if ctype == "text/plain" and plain is None:
            plain = txt
        elif ctype == "text/html" and html is None:
            html = txt
    return plain, html


def clean_text(text: str, limit: int = BODY_LIMIT) -> str:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if _REPLY_HEADER.match(stripped) or _FORWARD_HEADER.match(stripped):
            break  # the rest is the quoted conversation
        if line.rstrip("\n") == "-- " or stripped == "--":
            break  # signature
        if stripped.startswith(">") or _FOOTER.search(stripped):
            continue
        out.append(re.sub(r"[ \t ]+", " ", line).strip())
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return text[:limit]


def clean_body(msg: email.message.Message, limit: int = BODY_LIMIT) -> str:
    """The cleaned plain text of a parsed mail (plain part first, else the HTML part as text)."""
    plain, html = _parts(msg)
    return clean_text(plain if plain is not None else html_to_text(html or ""), limit)


def attachment_names(msg: email.message.Message) -> list[str]:
    """File names only: attachment contents are never read or stored."""
    from planner.ingest.email_imap import _decode

    return [_decode(p.get_filename())[:120] for p in msg.walk() if p.get_filename()][:20]
