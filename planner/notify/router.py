"""Send a message through the first channel that works, and record it in the outbox.

Rules:
- A message whose `dedupe_key` is already in the outbox is NEVER sent again.
- Dry-run (NOTIFY_DRY_RUN=true, the default) records the message but sends nothing.
  You read it in Settings → Notifications.
- Channels are tried in the order of NOTIFY_CHANNELS (default "whatsapp,ntfy"):
  if WhatsApp fails, ntfy is the backup.
- If nothing is configured or everything fails, the app keeps working and the
  outbox says why.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config
from planner.models import Outbox
from planner.notify.base import Channel, Message, NotifyError
from planner.notify.callmebot import CallMeBotWhatsApp
from planner.notify.email_digest import EmailToSelf
from planner.notify.ntfy import Ntfy
from planner.timeutil import now

_FACTORIES = {"whatsapp": CallMeBotWhatsApp, "ntfy": Ntfy, "email": EmailToSelf}


def available_channels() -> list[Channel]:
    """Channels listed in NOTIFY_CHANNELS, in that order (unknown names are ignored)."""
    return [_FACTORIES[name]() for name in config.notify_channels() if name in _FACTORIES]


def already_sent(s: Session, dedupe_key: str) -> bool:
    return s.scalars(select(Outbox.id).where(Outbox.dedupe_key == dedupe_key)).first() is not None


def send(
    s: Session,
    message: Message,
    channels: list[Channel] | None = None,
    dry_run: bool | None = None,
    now_dt: datetime | None = None,
) -> Outbox | None:
    """Deliver (or dry-run) one message. Returns its outbox row, or None if it was a duplicate."""
    key = message.dedupe_key or f"{message.kind}:{(now_dt or now()).isoformat()}"
    if already_sent(s, key):
        return None
    row = Outbox(kind=message.kind, dedupe_key=key, text=message.text, link=message.link, created_at=now_dt or now())
    s.add(row)
    dry = config.notify_dry_run() if dry_run is None else dry_run
    if dry:
        row.status = "dry_run"
        s.flush()
        return row

    chans = [c for c in (channels if channels is not None else available_channels()) if c.configured()]
    if not chans:
        row.status = "no_channel"
        row.error = "No channel configured: add CALLMEBOT_* or NTFY_TOPIC to .env"
        s.flush()
        return row
    errors = []
    for ch in chans:
        try:
            ch.send(message)
        except NotifyError as exc:
            errors.append(f"{ch.name}: {exc}")
            continue
        row.status, row.channel, row.sent_at = "sent", ch.name, now_dt or now()
        row.error = "; ".join(errors)  # earlier channels that failed, if any
        s.flush()
        return row
    row.status = "failed"
    row.error = "; ".join(errors)
    s.flush()
    return row


def recent(s: Session, limit: int = 50) -> list[Outbox]:
    return list(s.scalars(select(Outbox).order_by(Outbox.id.desc()).limit(limit)))
