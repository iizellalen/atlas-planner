"""Notifications: one interface (base.py), several channels, one router.

    from planner.notify import Message, send
    send(session, Message("nudge", "19:30 Révision…", link=".../blocks/12"))
"""

from planner.notify.base import Message, NotifyError
from planner.notify.router import send

__all__ = ["Message", "NotifyError", "send"]
