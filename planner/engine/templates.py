"""Default "first tiny step" (≤ 5 min) per kind of block, used when a task has none.

The whole point: the notification and the block show ONLY this step, so starting
feels trivial. Write your own on any task to override.
"""

from __future__ import annotations

_DEFAULTS = {
    "homework": "Open the subject + your sheet at the first question and write the date (1 min).",
    "revision": "Blank page, title of the topic, write 1 thing you remember (2 min).",
    "course": "Open the course link at the next module and press play (1 min).",
    "gym": "Put your gym clothes on / pack the bag (3 min).",
    "backlog": "Open the file/book where you stopped last time (1 min).",
    "project": "Open the project and read your last note / TODO (2 min).",
    "admin": "Open the website/email you need and find the right page (3 min).",
    "personal": "Get set up for it (2 min).",
}


def default_tiny_step(category: str, title: str = "") -> str:
    return _DEFAULTS.get(category, f"Spend 2 minutes just opening what you need for “{title}”.")
