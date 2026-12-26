"""NextUp (the user's reminders app): read its tasks.db, READ-ONLY.

Schema (NextUp database.py, user_version 5): groups(id, name, deleted_at), tasks(id, title, group_id,
priority 1-4, energy 1-3, estimate_minutes, due_date 'YYYY-MM-DD', due_time 'HH:MM', completed_at,
deleted_at), events(id, title, start, end 'YYYY-MM-DDTHH:MM' local, all_day, deleted_at),
planned_blocks(task_id, start, end). Never written to.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path


class NextUpError(Exception):
    pass


def read(path: str | Path) -> dict:
    """{"groups": {id: name}, "tasks": [...], "events": [...], "blocks": [...]} as plain dicts."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise NextUpError("file not found")
    try:
        con = sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=2)  # as_uri: "Application Support" has a space
    except sqlite3.Error as exc:
        raise NextUpError(f"can't open: {exc}") from exc
    con.row_factory = sqlite3.Row
    try:
        rows = lambda q: [dict(r) for r in con.execute(q)]
        return {
            "groups": {g["id"]: g["name"] for g in rows("SELECT id, name FROM groups WHERE deleted_at IS NULL")},
            "tasks": rows("SELECT id, title, group_id, priority, estimate_minutes, due_date, due_time, completed_at, "
                          "deleted_at FROM tasks"),
            "events": rows("SELECT id, title, start, end, all_day FROM events WHERE deleted_at IS NULL"),
            "blocks": rows("SELECT task_id, start, end FROM planned_blocks"),
        }
    except sqlite3.Error as exc:  # locked, or the schema changed
        raise NextUpError(f"can't read ({exc})") from exc
    finally:
        con.close()
