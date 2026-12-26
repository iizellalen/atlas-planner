"""Daily quant rep: one 5-minute question a day, misses come back."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from planner import settings
from planner.engine import quant_bank as bank
from planner.services import quant
from planner.timeutil import today
from planner.web.deps import back, db, fbool, fint, flash, fstr, redirect, render, templates

router = APIRouter()
templates.env.filters["quant_answer"] = bank.pretty


@router.get("/quant/card", response_class=HTMLResponse)
def card(request: Request):
    """The Desk fragment (loaded by htmx): today's question, or one line when it is done."""
    with db() as s:
        if not settings.get(s, "quant_enabled"):
            return HTMLResponse("")
        day = today()
        rep = (quant.reps_of(s, day) or [quant.current(s, day)])[0]  # an open "one more" stays on its page
        return templates.TemplateResponse(request, "quant_card.html", {
            "rep": rep, "week": quant.days_this_week(s, day), "topic": bank.TOPICS.get(rep.topic, "")})


@router.get("/quant", response_class=HTMLResponse)
def page(request: Request):
    with db() as s:
        on, day = settings.get(s, "quant_enabled"), today()
        rep = quant.current(s, day) if on else None
        return render(request, "quant.html", on=on, rep=rep, left=quant.extras_left(rep) if rep else 0,
                      comes_back=quant.back_text(rep, day) if rep else "", recent=quant.recent(s, day),
                      stats=quant.stats(s, day), topics=bank.TOPICS)


@router.post("/quant/answer")
async def answer(request: Request):
    form = await request.form()
    try:
        with db() as s:
            quant.answer(s, fint(form, "id"), fstr(form, "answer"), show=fbool(form, "show"))
    except ValueError as exc:
        flash(request, str(exc), "warn")
        return redirect(back(request, "/quant"))
    return redirect("/quant")  # the explanation is there


@router.post("/quant/more")
def more(request: Request):
    try:
        with db() as s:
            quant.one_more(s)
    except ValueError as exc:
        flash(request, str(exc), "warn")
    return redirect("/quant")


@router.post("/quant/switch")
async def switch(request: Request):
    form = await request.form()
    with db() as s:
        quant.switch(s, fbool(form, "on"))
    return redirect("/quant")
