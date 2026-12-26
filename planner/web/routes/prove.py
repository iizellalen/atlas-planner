"""Prove-it blocks: a revision block opens with one exam-style question."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from planner.services import prove
from planner.web.deps import back, db, flash, fstr, redirect, render, templates

router = APIRouter()


@router.get("/prove/card", response_class=HTMLResponse)
def card():
    """The Desk fragment (loaded by htmx): empty, the question lives on the block page."""
    return HTMLResponse("")


@router.get("/prove", response_class=HTMLResponse)
def page(request: Request):
    with db() as s:
        return render(request, "prove.html", groups=prove.grouped(s))


@router.get("/prove/block/{block_id}", response_class=HTMLResponse)
def block_fragment(request: Request, block_id: int):
    """The question part of a block page, in its current state (polls itself while Claude works)."""
    with db() as s:
        b = prove.block_for(s, block_id)
        p = prove.latest(s, block_id) if b else None
        if b is None or (p is None and b.result):
            return HTMLResponse("")
        # not render(): a poll must not swallow the messages meant for the next page
        return templates.TemplateResponse(request, "prove_block.html", {
            "b": b, "p": p, "state": prove.state(p) if p else "", "solution": prove.solution(p) if p else None,
            "change": prove.suggestion(s, p) if p else None})


@router.post("/prove/block/{block_id}")
def ask_question(request: Request, block_id: int):
    with db() as s:
        p, new = prove.request_question(s, block_id)
        pid = p.id if p else None
    if pid is None:
        flash(request, "No question for this block.", "warn")
    elif new:
        prove.launch(pid)  # after the commit: the job reads the row from another process
    return redirect(back(request, f"/blocks/{block_id}"))


@router.post("/prove/{proof_id}/{action}")
async def act(request: Request, proof_id: int, action: str):
    """answer (do=check|stuck) | simple | verdict | confidence"""
    form = await request.form()
    check = False
    try:
        with db() as s:
            if action == "answer" and fstr(form, "do") == "stuck":
                prove.stuck(s, proof_id, fstr(form, "answer"))
            elif action == "answer":
                _, check = prove.answer(s, proof_id, fstr(form, "answer"))
            elif action == "simple":
                prove.simple_question(s, proof_id)
            elif action == "verdict":
                prove.self_check(s, proof_id, fstr(form, "verdict"))
            elif action == "confidence":
                p = prove.apply_confidence(s, proof_id)
                flash(request, f"Confidence is now {p.confidence_after}.")
            else:
                raise ValueError("Unknown action.")
    except ValueError as exc:
        flash(request, str(exc), "warn")
    if check:
        prove.launch(proof_id)
    return redirect(back(request, "/prove"))
