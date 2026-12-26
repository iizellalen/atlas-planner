"""Avoidance interview: after 3 carries, one question, then a smaller task."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner.models import Avoidance, Task
from planner.services import avoid
from planner.web.deps import back, db, flash, fstr, redirect, render

router = APIRouter()


def _fragment(request: Request, item: dict | None):
    if item is None or item["task"] is None:
        return HTMLResponse("")
    return render(request, "avoid_item.html", it=item, REASONS=avoid.REASONS)


@router.get("/avoid/card", response_class=HTMLResponse)
def card(request: Request):
    """The Desk fragment (loaded by htmx): empty when there is nothing to show."""
    with db() as s:
        return _fragment(request, avoid.desk_item(s))


@router.get("/avoid/row/{row_id}", response_class=HTMLResponse)
def row(request: Request, row_id: int):
    """One suggestion: the page asks again every 3 s while it is being written."""
    with db() as s:
        r = s.get(Avoidance, row_id)
        return _fragment(request, {"task": s.get(Task, r.task_id), "row": avoid.settle(s, r)} if r else None)


@router.get("/avoid", response_class=HTMLResponse)
def page(request: Request):
    with db() as s:
        rows = avoid.open_rows(s)
        stuck = avoid.stuck_tasks(s)
        answered = avoid.answered_ids(s, stuck)
        ids = [t.id for t in stuck]
        tasks = [s.get(Task, i) for i in rows if i not in ids] + stuck  # + the ones the user asked about earlier
        items = [{"task": t, "row": avoid.settle(s, rows[t.id]) if t.id in rows else None} for t in tasks]
        past = [{"row": r, "task": s.get(Task, r.task_id), "can_undo": avoid.undo_problem(s, r) == ""}
                for r in s.scalars(select(Avoidance).where(Avoidance.status.in_(["accepted", "dismissed"]))
                                   .order_by(Avoidance.id.desc()).limit(20))]
        return render(request, "avoid.html", REASONS=avoid.REASONS, counts=avoid.reason_counts(s), past=past,
                      todo=[i for i in items if i["row"] or i["task"].id not in answered],
                      answered=[i for i in items if not i["row"] and i["task"].id in answered])


@router.post("/avoid/ask/{task_id}")
async def ask_why(request: Request, task_id: int):
    form = await request.form()
    writing = None
    try:
        with db() as s:
            r = avoid.ask_why(s, task_id, fstr(form, "reason"), fstr(form, "note"))
            writing = r.id if r.status == "writing" else None
    except ValueError as exc:
        flash(request, str(exc), "warn")
    if writing:  # after the commit: the job reads the row from its own process
        avoid.start(writing)
    return redirect(back(request, "/avoid"))


@router.post("/avoid/row/{row_id}/{action}")
def decide(request: Request, row_id: int, action: str):
    does = {"accept": avoid.accept, "dismiss": avoid.dismiss, "undo": avoid.undo}.get(action)
    if does is None:
        return HTMLResponse("Not found", status_code=404)
    try:
        with db() as s:
            does(s, row_id)
        if action == "undo":
            flash(request, "Undone: the task is back as it was.")
    except ValueError as exc:
        flash(request, str(exc), "warn")
    return redirect(back(request, "/avoid"))
