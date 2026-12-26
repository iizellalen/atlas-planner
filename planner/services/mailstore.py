"""Which stored mails Claude may read, and how long bodies are kept.

A mail Claude can't read keeps only sender, subject and date for Claude (`atlas mail list`);
its body never reaches `atlas feed` or `atlas mail show`. Bodies are kept until a thinking run has read them (at most a day), then only
the metadata stays."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from planner import settings
from planner.models import EmailItem

NEWSLETTER_KEEP = timedelta(days=30)
BODY_MAX = timedelta(hours=24)  # safety net: a mail's text is wiped after Claude read it, at the latest after a day


def address(sender: str) -> str:
    m = re.search(r"<([^>]+)>", sender or "") or re.search(r"(\S+@\S+)", sender or "")
    return (m.group(1) if m else sender or "").strip().lower()


def mailbox_mode(s: Session, account: str) -> str:
    return (settings.get(s, "email_accounts").get(account, {}) or {}).get("claude_reads", "all")


def blocked(s: Session, sender: str) -> bool:
    return address(sender) in set(settings.get(s, "email_claude_blocked_senders") or [])


def default_can_read(s: Session, account: str, sender: str) -> bool:
    return mailbox_mode(s, account) != "picked" and not blocked(s, sender)


def can_read(s: Session, item: EmailItem) -> bool:
    """The rule every Claude-facing read goes through (the sender block wins over a per-mail yes)."""
    return bool(item.claude_can_read) and not blocked(s, item.sender)


def set_claude_read(s: Session, item_id: int, allowed: bool) -> EmailItem | None:
    e = s.get(EmailItem, item_id)
    if e is not None:
        e.claude_can_read = bool(allowed)
        if not allowed:
            forget_chat(s)
    return e


def block_sender(s: Session, item_id: int) -> str:
    """'Never for this sender': every stored mail from that address, and future ones."""
    e = s.get(EmailItem, item_id)
    if e is None:
        return ""
    addr = address(e.sender)
    lst = list(settings.get(s, "email_claude_blocked_senders") or [])
    if addr and addr not in lst:
        settings.set_(s, "email_claude_blocked_senders", lst + [addr])
    for x in s.scalars(select(EmailItem).where(EmailItem.claude_can_read.is_(True))):
        if address(x.sender) == addr:
            x.claude_can_read = False
    forget_chat(s)
    return addr


def forget_chat(s: Session) -> None:
    """Hiding mail from Claude also starts a new chat: the old conversation may hold its text."""
    settings.set_kv(s, "chat_session_id", None)


def set_mailbox_mode(s: Session, account: str, mode: str) -> None:
    """Switching a mailbox to 'only the mails I pick' hides the mail already stored from it too."""
    if mode == "picked" and mailbox_mode(s, account) != "picked":
        s.execute(update(EmailItem).where(EmailItem.account == account).values(claude_can_read=False))
        forget_chat(s)


def unblock_sender(s: Session, addr: str) -> None:
    lst = [a for a in settings.get(s, "email_claude_blocked_senders") or [] if a != addr.lower()]
    settings.set_(s, "email_claude_blocked_senders", lst)


def wipe_text(s: Session, before: datetime) -> int:
    """Mail text is only kept until Claude has read it: bodies of mails stored before `before` are emptied,
    and so is the short extract of mails that aren't in the Inbox. Sender / subject / date stay."""
    # newsletters keep their text NEWSLETTER_KEEP for the tech brief, then only sender / subject / date stay
    old = (EmailItem.created_at < before, EmailItem.body_purged.is_not(True),
           or_(EmailItem.triage != "newsletter", EmailItem.created_at < before - NEWSLETTER_KEEP))
    s.execute(update(EmailItem).where(*old, EmailItem.status == "ignored").values(snippet=""))
    res = s.execute(update(EmailItem).where(*old).values(body="", body_purged=True))
    return res.rowcount or 0


def purge_old_bodies(s: Session, now_dt: datetime) -> int:
    """Safety net from tick: no mail text stays more than a day, even if no thinking run read it."""
    return wipe_text(s, before=now_dt - BODY_MAX)


def set_newsletter(s: Session, item_id: int, value: str) -> EmailItem | None:
    """value = a category ("Is a newsletter", hidden from Mail) or "not" (back to the Inbox).
    The sender is remembered: the user's correction beats the automatic rule for its next mails."""
    from planner.ingest import newsletters
    from planner.secretary.classify import triage_email

    e = s.get(EmailItem, item_id)
    if e is None:
        return None
    if value != "not" and value not in newsletters.CATEGORIES:
        value = e.category or newsletters.guess_category(e.sender, e.subject)
    if value == "not":
        if e.triage == "newsletter":
            t = triage_email(e.subject, e.snippet)
            e.triage, e.category, e.status = ("info" if t in ("ignore", "newsletter") else t), "", "new"
    else:
        e.triage, e.category, e.status = "newsletter", value, "ignored"
    senders = dict(settings.get(s, "newsletter_senders") or {})
    senders[address(e.sender)] = value
    settings.set_(s, "newsletter_senders", senders)
    return e
