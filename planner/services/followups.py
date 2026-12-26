"""Follow-ups from your Sent folders: a mail you sent that asks something ("?") and got no
reply after `waiting_nudge_days` -> a PROPOSAL to track it (never created by itself, never
sent: you write the follow-up yourself). A reply to a tracked one -> a proposal to close it.
Only the recipient, the subject and the date are kept; the text is only read for the "?".
"""

from __future__ import annotations

from datetime import date
from email.utils import getaddresses

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.ingest.email_imap import RawMail
from planner.models import SecretaryAction, Waiting
from planner.secretary import actions
from planner.timeutil import local_date

SENT_DAYS = 14  # shortcut: sent mails older than this are never looked at; make it a setting if that bites


def asks(m: RawMail) -> bool:
    return "?" in f"{m.subject} {m.text}"


def watched_ids(s: Session, account: str) -> list[str]:
    """Tracked follow-ups of this mailbox (to look for replies, however old)."""
    q = select(Waiting.message_id).where(Waiting.done.is_(False), Waiting.account == account, Waiting.message_id != "")
    return list(s.scalars(q))


def sync(s: Session, account: str, user: str, sent: list[RawMail], replied: set[str], today: date) -> int:
    """Make the proposals for one mailbox. Returns how many are new."""
    n = 0
    for w in s.scalars(select(Waiting).where(Waiting.done.is_(False), Waiting.account == account,
                                             Waiting.message_id.in_(replied))):
        n += bool(actions.act(s, "close_waiting", f"{w.who} replied about “{w.what[:60]}”: close this follow-up?",
                              {"waiting_id": w.id}, key=f"close_waiting:{w.id}"))
    for a in actions.pending(s):  # a reply came before you decided: the proposal is moot
        if a.kind == "add_waiting" and a.payload.get("message_id") in replied:
            a.status = "rejected"
    nudge = int(settings.get(s, "waiting_nudge_days"))
    tracked = set(s.scalars(select(Waiting.message_id).where(Waiting.message_id != "")))
    for m in sent:
        if not asks(m) or m.message_id in replied or m.message_id in tracked or m.received_at is None:
            continue
        sent_on = local_date(m.received_at)
        to = [(name, addr) for name, addr in getaddresses([m.to]) if addr and addr.lower() != user.lower()]
        if not to or (today - sent_on).days < nudge:
            continue
        who = (to[0][0] or to[0][1])[:120]
        a = actions.act(s, "add_waiting",
                        f"[{account}] No reply from {who} to “{m.subject[:60]}” for {(today - sent_on).days} d: track it as a follow-up?",
                        {"who": who, "what": m.subject[:300] or "(no subject)", "since": sent_on.isoformat(),
                         "account": account, "message_id": m.message_id}, key=f"add_waiting:{account}:{m.message_id}"[:160])
        n += bool(a)
    return n


def pending(s: Session) -> list[SecretaryAction]:
    return [a for a in actions.pending(s) if a.kind in ("add_waiting", "close_waiting")]
