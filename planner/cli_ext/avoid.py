"""`atlas avoid`: Avoidance interview: after 3 carries, one question, then a smaller task."""

from __future__ import annotations

from planner.models import Task
from planner.services import avoid


def register(sub) -> None:
    p = sub.add_parser("avoid", help="Avoidance interview: after 3 carries, one question, then a smaller task.")
    act = p.add_subparsers(dest="action")
    act.add_parser("list", help="stuck tasks, what the user answered before")
    q = act.add_parser("ask", help="the user's reason -> a smaller version (nothing changes yet)")
    q.add_argument("id", type=int, help="task id")
    q.add_argument("reason", choices=list(avoid.REASONS))
    q.add_argument("--note", default="")
    for name, text in (("accept", "use the smaller version (undo possible)"), ("undo", "put the task back as it was")):
        act.add_parser(name, help=text).add_argument("id", type=int, help="row id, from ask or list")


def _row(s, r) -> dict:
    t = s.get(Task, r.task_id)
    return {"row_id": r.id, "status": r.status, "reason": r.reason, "note": r.note, "suggestion": r.suggestion,
            "source": r.source, "rest_task_id": (r.before or {}).get("rest_id"),
            "task": {"id": t.id, "title": t.title, "status": t.status, "remaining_minutes": t.remaining_minutes,
                     "tiny_step": t.tiny_step} if t else None}


def run(s, a) -> dict:
    if a.action == "ask":
        r = avoid.ask_why(s, a.id, a.reason, a.note, claude=False)
        return {"ok": True, **_row(s, r), "next": f"atlas avoid accept {r.id} (only when the user says so)"}
    if a.action in ("accept", "undo"):
        return {"ok": True, **_row(s, getattr(avoid, a.action)(s, a.id))}
    tasks, rows = avoid.stuck_tasks(s), avoid.open_rows(s)
    answered = avoid.answered_ids(s, tasks)
    return {"stuck": [{"task_id": t.id, "title": t.title, "carried": t.carry_count, "minutes_left": t.remaining_minutes,
                       "answered": t.id in answered} for t in tasks],
            "waiting_for_his_choice": [_row(s, r) for r in rows.values()],
            "answers_so_far": dict(avoid.reason_counts(s))}
