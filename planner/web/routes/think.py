"""The "What Atlas thinks" card on the Desk: Run now, answers to Claude's questions."""

from __future__ import annotations

from fastapi import APIRouter, Request

from planner.models import ChatMessage
from planner.terminal import chat, think
from planner.timeutil import now
from planner.web.deps import back, db, flash, redirect

router = APIRouter()


@router.post("/think/run")
def think_run(request: Request):
    from planner import config
    from planner.db import session_scope

    with session_scope(config.database_url("real")) as s:  # runs always use the real database
        ok = think.acquire_lock(s, now())
    if ok:
        think.spawn("manual")
        flash(request, "Atlas is thinking: reload the Desk in a minute or two.")
    else:
        flash(request, "A run is already going.", "warn")
    return redirect(back(request, "/"))


@router.post("/think/answer")
async def think_answer(request: Request):
    """The user's answers to Claude's questions (without JS), as one message for the next run's feed. Blank ones stay open."""
    form = await request.form()
    pairs = [(str(q).strip()[:300], str(a).strip()[:chat.MAX_ANSWER])
             for q, a in zip(form.getlist("question"), form.getlist("answer"), strict=False)]
    pairs = [(q, a) for q, a in pairs if a][:3]
    if pairs:
        with db() as s:
            s.add(ChatMessage(session_id="desk", role="me", text=chat.answers_text(pairs)))
        flash(request, "Thanks: your answers are saved for Atlas's next thinking run.")
    else:
        flash(request, "Write at least one answer first.", "warn")
    return redirect(back(request, "/"))
