"""Exam war room: every coming exam on one page."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from planner.services import warroom
from planner.web.deps import db, fint, flash, fstr, redirect, render, templates

router = APIRouter()


@router.get("/warroom", response_class=HTMLResponse)
def page(request: Request):
    with db() as s:
        return render(request, "warroom.html", v=warroom.overview(s), max_topics=warroom.MAX_TOPICS,
                      start_min=warroom.START_MIN, open_id=request.query_params.get("open", ""))


@router.get("/warroom/card", response_class=HTMLResponse)
def card(request: Request):
    """The Desk fragment (loaded by htmx): empty when there is nothing to show."""
    with db() as s:
        v = warroom.desk_card(s)
        if v is None:
            return HTMLResponse("")
        # not render(): it would use up the flash messages of the page
        return templates.TemplateResponse(request, "warroom_card.html", {"v": v, "c": v["start"]})


def _do(request: Request, section: str, fn: Callable[[Session], tuple[int, str]]):
    """Run one change (it returns the exam id and a message), then back to that exam's card with
    its section (topics | papers) open."""
    exam_id = None
    try:
        with db() as s:
            exam_id, msg = fn(s)
        if msg:
            flash(request, msg)
    except ValueError as exc:  # nothing was saved
        flash(request, str(exc), "err")
    return redirect(f"/warroom?open={section}-{exam_id}#exam-{exam_id}" if exam_id else "/warroom")


@router.post("/warroom/exam/{exam_id}/topics")
async def topics_add(request: Request, exam_id: int):
    form = await request.form()

    def go(s):
        added, left = warroom.add_topics(s, exam_id, fstr(form, "topics"), fint(form, "confidence", 0))
        msg = f"{added} topic(s) added." if added else "Nothing new: those topics are already there."
        return exam_id, msg + (f" {left} left out (max {warroom.MAX_TOPICS} per exam)." if left else "")

    return _do(request, "topics", go)


@router.post("/warroom/topic/{topic_id}")
async def topic_rate(request: Request, topic_id: int):
    form = await request.form()
    return _do(request, "topics", lambda s: (warroom.rate(s, topic_id, fint(form, "confidence", 0)).exam_id, ""))


@router.post("/warroom/exam/{exam_id}/papers")
async def paper_add(request: Request, exam_id: int):
    form = await request.form()
    return _do(request, "papers", lambda s: (
        exam_id, f"Added “{warroom.add_paper(s, exam_id, fstr(form, 'title'), fstr(form, 'link')).title}”."))


@router.post("/warroom/paper/{paper_id}/{action}")
async def paper_action(request: Request, paper_id: int, action: str):
    form = await request.form()

    def go(s):
        p = warroom._paper(s, paper_id)
        exam_id = p.exam_id
        if action == "done":
            warroom.paper_done(s, paper_id, warroom.parse_score(fstr(form, "score")))
            return exam_id, "One paper done. 👏"
        if action == "undo":
            warroom.paper_undo(s, paper_id)
            return exam_id, "Back to not done."
        if action == "remove":
            return exam_id, f"Removed “{warroom.remove_paper(s, paper_id)}”."
        if action == "plan":
            t, new = warroom.plan_paper(s, paper_id)
            return exam_id, (f"“{t.title}” is in your tasks (2h, due the day before). The planner proposes a time."
                             if new else f"“{t.title}” is already in your tasks.")
        raise ValueError("Unknown action.")

    return _do(request, "papers", go)
