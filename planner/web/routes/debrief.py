"""Rejection debrief: patterns in the applications that said no."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from planner.services import debrief, pipeline
from planner.timeutil import now
from planner.web.deps import db, fbool, flash, fstr, parse_date, redirect, render

router = APIRouter()


@router.get("/debrief/card", response_class=HTMLResponse)
def card():
    """The Desk fragment (loaded by htmx): empty when there is nothing to show."""
    return HTMLResponse("")


def _read_ctx(s) -> dict:
    read = debrief.read_state(s)
    fix = (read or {}).get("fix", "")
    return {"read": read, "read_at": datetime.fromisoformat(read["at"]) if read else None,
            "read_task": debrief.open_task(s, fix) if fix else None}


@router.get("/debrief", response_class=HTMLResponse)
def debrief_page(request: Request):
    qp = request.query_params
    mail, open_id = qp.get("mail") or "", qp.get("open") or ""
    with db() as s:
        data = debrief.rows(s)
        pats = debrief.patterns(data)
        fix = debrief.next_fix(data, pats, now())
        return render(request, "debrief.html", rows=data, pats=pats, fix=fix, stops=debrief.STOPS,
                      stages=pipeline.STAGE_LABELS, cvs=sorted({r["cv"] for r in data if r["cv"]}),
                      fix_task=debrief.open_task(s, fix["title"]) if fix else None,
                      mails=debrief.maybe_mails(s, data),
                      pre=debrief.prefill(s, int(mail)) if mail.isdecimal() else None,
                      open_id=int(open_id) if open_id.isdecimal() else 0, **_read_ctx(s))


@router.get("/debrief/read", response_class=HTMLResponse)
def read_fragment(request: Request):
    with db() as s:
        pats = debrief.patterns(debrief.rows(s))
        return render(request, "debrief_read.html", pats=pats, **_read_ctx(s))


@router.post("/debrief/log")
async def log_rejection(request: Request):
    form = await request.form()
    try:
        with db() as s:
            a, created = debrief.log_rejection(s, fstr(form, "org"), fstr(form, "programme"),
                                               parse_date(fstr(form, "on")), fstr(form, "stopped_at"))
            app_id, org, stage = a.id, a.org, a.stage
    except ValueError as exc:
        flash(request, str(exc), "err")
        return redirect("/debrief#log")
    more = "" if created or stage == "rejected" else " Its stage hasn't changed: use the button on its row."
    flash(request, f"Logged: {org}.{more}")
    return redirect(f"/debrief?open={app_id}#app-{app_id}")


@router.post("/debrief/apps/{app_id}")
async def save_note(request: Request, app_id: int):
    form = await request.form()
    try:
        with db() as s:
            debrief.save_note(s, app_id, fstr(form, "cv"), parse_date(fstr(form, "applied_on")),
                              parse_date(fstr(form, "rejected_on")), fstr(form, "stopped_at"), fbool(form, "referral"),
                              fstr(form, "note"))
        flash(request, "Saved.")
    except ValueError as exc:
        flash(request, str(exc), "err")
    return redirect(f"/debrief?open={app_id}#app-{app_id}")


@router.post("/debrief/apps/{app_id}/rejected")
def set_rejected(request: Request, app_id: int):
    with db() as s:
        pipeline.set_stage(s, app_id, "rejected")
    return redirect(f"/debrief?open={app_id}#app-{app_id}")


@router.post("/debrief/fix")
async def add_fix(request: Request):
    which = "claude" if fstr(await request.form(), "which") == "claude" else "rules"
    try:
        with db() as s:
            t, created = debrief.add_fix(s, which)
            msg = f"Added “{t.title}” to your tasks." if created else f"“{t.title}” is already in your tasks."
        flash(request, msg)
    except ValueError as exc:
        flash(request, str(exc), "err")
    return redirect("/debrief")


@router.post("/debrief/ask")
def ask_claude(request: Request):
    from planner.terminal import ask

    with db() as s:
        go = debrief.request_read(s)
    if go:  # committed above: the job reads it from its own process
        ask.start("debrief", 0)
    return redirect("/debrief#debrief-read")
