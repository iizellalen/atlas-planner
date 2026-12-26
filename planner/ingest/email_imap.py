"""Read recent emails over IMAP — READ-ONLY.

- The mailbox is opened read-only and messages are fetched with BODY.PEEK, so
  nothing is marked as read, moved or deleted. Nothing is ever sent from here.
- Every mail since the last read is fetched, seen or unseen (Step 1 of
  read everything): Message-IDs first, then the full mail only for ids not stored
  yet, at most `cap` per run (the next tick catches up).

Gmail: turn on 2-step verification, create an *app password*
(myaccount.google.com/apppasswords), and put in .env (one block per account, see .env.example):
    EMAIL_2_HOST=imap.gmail.com   EMAIL_2_USER=you@gmail.com   EMAIL_2_PASSWORD=xxxx xxxx xxxx xxxx
"""

from __future__ import annotations

import email
import imaplib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Callable

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass
class RawMail:
    message_id: str
    sender: str
    subject: str
    received_at: datetime | None
    text: str  # plain text, first ~1500 chars (triage)
    to: str = ""
    body: str = ""  # cleaned text, up to 50 KB (planner/ingest/mailtext.py)
    attachments: list[str] = field(default_factory=list)  # names only
    list_headers: int = 0  # 2 = list / platform, 1 = List-Unsubscribe only; List-Unsubscribe / List-Id / bulk / mailing-service marks (newsletters.py)


class MailError(Exception):
    pass


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except (UnicodeDecodeError, LookupError):
        return value


def _html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", html)
    return unescape(re.sub(r"<[^>]+>", " ", html))


def body_text(msg: email.message.Message, limit: int = 1500) -> str:
    """The plain-text body (or the HTML turned into text), squeezed, first `limit` chars."""
    plain, html = None, None
    for part in msg.walk() if msg.is_multipart() else [msg]:
        ctype = part.get_content_type()
        if part.get("Content-Disposition", "").startswith("attachment"):
            continue
        if ctype in ("text/plain", "text/html"):
            try:
                payload = part.get_payload(decode=True) or b""
                txt = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            except (LookupError, AttributeError):
                continue
            if ctype == "text/plain" and plain is None:
                plain = txt
            elif ctype == "text/html" and html is None:
                html = txt
    text = plain if plain is not None else _html_to_text(html or "")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()[:limit]


def parse_message(raw: bytes) -> RawMail:
    msg = email.message_from_bytes(raw)
    try:
        when = parsedate_to_datetime(msg.get("Date")) if msg.get("Date") else None
        if when and when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        when = None
    mid = (msg.get("Message-ID") or "").strip() or f"no-id:{_decode(msg.get('Subject'))}:{msg.get('Date')}"
    from planner.ingest import mailtext, newsletters

    return RawMail(mid, _decode(msg.get("From")), _decode(msg.get("Subject")), when, body_text(msg), _decode(msg.get("To")),
                   mailtext.clean_body(msg), mailtext.attachment_names(msg), newsletters.has_list_headers(msg))


def _imap_date(d: date) -> str:
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"  # IMAP needs English month names


def fetch_recent(host: str, user: str, password: str, folder: str, since: date, known: Callable[[str], bool],
                 cap: int = 200, connect: Callable = imaplib.IMAP4_SSL) -> tuple[list[RawMail], int]:
    """(new mails since `since`, read AND unread, how many new ones are left for the next run).
    `known(message_id)` = already stored: not downloaded again. Read-only: select(readonly) + BODY.PEEK."""
    if not (user and password):
        raise MailError("user / password missing in .env")
    if not host:
        raise MailError("IMAP host not set in .env")
    try:
        m = connect(host)
        m.login(user, password)
        typ, _ = m.select(folder, readonly=True)  # read-only: nothing is changed in your mailbox
        if typ != "OK":
            raise MailError(f"folder {folder!r} not found")
        typ, data = m.search(None, f"(SINCE {_imap_date(since)})")
        new = []
        for num in reversed((data[0] or b"").split()):  # newest first
            typ, hdr = m.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            h = email.message_from_bytes(hdr[0][1]) if hdr and hdr[0] and isinstance(hdr[0], tuple) else {}
            mid = (h.get("Message-ID") or "").strip()
            if mid and known(mid):
                continue
            new.append(num)
        out = []
        for num in new[:cap]:
            typ, full = m.fetch(num, "(BODY.PEEK[])")
            if full and full[0] and isinstance(full[0], tuple):
                out.append(parse_message(full[0][1]))
        m.logout()
        return out, max(0, len(new) - cap)
    except (imaplib.IMAP4.error, OSError) as exc:
        raise MailError(f"IMAP: {type(exc).__name__}: {exc}") from None


def _sent_folder(m) -> str | None:
    """The folder flagged \\Sent (RFC 6154): its name depends on the language ("[Gmail]/Messages envoyés")."""
    typ, rows = m.list()
    for row in rows or []:
        line = row.decode(errors="replace") if isinstance(row, bytes) else str(row)
        if "\\Sent" in line:
            return line.rsplit(' "', 1)[-1].rstrip('"') if line.endswith('"') else line.rsplit(" ", 1)[-1]
    return None


def fetch_sent(host: str, user: str, password: str, days: int, watch_ids: list[str], max_bodies: int = 40,
               connect: Callable = imaplib.IMAP4_SSL) -> tuple[list[RawMail], set[str]]:
    """(mails you sent in the last `days`, ids among those + `watch_ids` that got a reply in the inbox).
    Read-only like fetch_recent. A reply = an inbox mail whose In-Reply-To is that id."""
    if not (user and password and host):
        raise MailError("user / password / host missing in .env")
    try:
        m = connect(host)
        m.login(user, password)
        folder = _sent_folder(m)
        sent: list[RawMail] = []
        if folder:
            typ, _ = m.select(f'"{folder}"', readonly=True)
            if typ == "OK":
                typ, data = m.search(None, f"(SINCE {_imap_date(date.today() - timedelta(days=days))})")
                for num in reversed((data[0] or b"").split()[-max_bodies:]):
                    typ, full = m.fetch(num, "(BODY.PEEK[])")
                    if full and full[0]:
                        sent.append(parse_message(full[0][1]))
        replied: set[str] = set()
        if m.select("INBOX", readonly=True)[0] == "OK":
            # shortcut: only In-Reply-To in INBOX (an archived reply or a References-only client is missed)
            for mid in {x.message_id for x in sent} | set(watch_ids):
                typ, data = m.search(None, "HEADER", "In-Reply-To", f'"{mid}"')
                if typ == "OK" and (data[0] or b"").strip():
                    replied.add(mid)
        m.logout()
        return sent, replied
    except (imaplib.IMAP4.error, OSError) as exc:
        raise MailError(f"IMAP: {type(exc).__name__}: {exc}") from None
