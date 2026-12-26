"""More → Memory: what Atlas knows about the user. The user edits / deletes facts, keeps or rejects proposals,
and pastes notes from the user's claude.ai chats (Claude turns them into proposed facts)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from planner.services import memory
from planner.web.deps import back, db, flash, fstr, redirect, render

router = APIRouter()


@router.get("/memory", response_class=HTMLResponse)
def memory_page(request: Request):
    with db() as s:
        return render(request, "memory.html", facts=memory.show(s), proposed=memory.proposed(s), topics=memory.TOPICS)


@router.post("/memory/add")
async def memory_add(request: Request):
    form = await request.form()
    with db() as s:
        try:
            memory.add(s, fstr(form, "text"), fstr(form, "topic"), source="me")
            flash(request, "Remembered.")
        except ValueError as exc:
            flash(request, str(exc), "warn")
    return redirect("/memory")


@router.post("/memory/paste")
async def memory_paste(request: Request):
    form = await request.form()
    with db() as s:
        got = memory.propose_from_paste(s, fstr(form, "text"))
    flash(request, f"{len(got)} fact(s) to keep or reject below." if got else "Nothing to add.")
    return redirect("/memory")


@router.post("/memory/{fact_id}/{action}")
async def memory_action(request: Request, fact_id: int, action: str):
    form = await request.form()
    with db() as s:
        try:
            if action == "keep":
                memory.set_status(s, fact_id, "kept")
            elif action == "reject":
                memory.set_status(s, fact_id, "rejected")
            elif action == "edit":
                memory.edit(s, fact_id, fstr(form, "text"))
            elif action == "forget":
                memory.forget(s, fact_id)
        except ValueError as exc:
            flash(request, str(exc), "warn")
    return redirect(back(request, "/memory"))
