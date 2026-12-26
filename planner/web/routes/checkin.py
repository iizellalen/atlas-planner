"""Night check-in -> re-plan diff -> approve. Plus anti-snowball decisions.

The re-plan is computed fresh each time you open /checkin/replan (nothing is
stored). The page sends back a *fingerprint* of the diff you saw; when you press
Approve, the diff is computed again and only applied if it is still the same.
That way you never approve something different from what was on your screen.
"""

from __future__ import annotations

import hashlib
from datetime import time, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner.engine.replan import FRACTION_CHOICES
from planner.models import Block
from planner.services import checkin, planning
from planner.timeutil import local_dt, now, today
from planner.web.deps import back, db, fbool, fint, flash, fstr, parse_date, parse_time, redirect, render

router = APIRouter()
CHECKIN_RESULTS = {"done": "✅ Done", "half": "🟡 Half", "low": "🔋 Low-energy", "missed": "❌ Not done", "dropped": "🗑 Drop"}


def fingerprint(proposal: checkin.ReplanProposal) -> str:
    text = "\n".join(proposal.lines() + proposal.result.day_lines())
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@router.get("/checkin", response_class=HTMLResponse)
def checkin_page(request: Request, day: str | None = None):
    d = min(parse_date(day, checkin.default_checkin_day()), today())
    with db() as s:
        blocks = checkin.blocks_for_day(s, d)
        pending = [b for b in blocks if b.result is None]
        # "Whole task finished" is pre-ticked when no other open block of the task remains
        finish_default = {
            b.id: not [x for x in b.task.blocks if x.id != b.id and x.result is None and x.state == "approved"]
            for b in pending
        }
        nxt = s.scalars(
            select(Block).where(Block.state == "approved", Block.start > now(), Block.result.is_(None)).order_by(Block.start)
        ).first()
        return render(
            request,
            "checkin.html",
            day=d,
            prev_day=d - timedelta(days=1),
            next_day=d + timedelta(days=1) if d < today() else None,
            pending=pending,
            done=[b for b in blocks if b.result],
            finish_default=finish_default,
            fractions=list(FRACTION_CHOICES),
            results=CHECKIN_RESULTS,
            focus={b.id: checkin.focus_minutes(b) for b in pending},
            stuck=checkin.tasks_needing_decision(s),
            nxt=nxt,
            bedtime=planning.bedtimes(s, [today()])[today()],
            tomorrow=today() + timedelta(days=1),
        )


@router.post("/checkin")
async def checkin_submit(request: Request):
    form = await request.form()
    d = parse_date(fstr(form, "day"), today())
    entries = []
    with db() as s:
        for b in checkin.blocks_for_day(s, d):
            res = fstr(form, f"r{b.id}")
            if b.result is not None or res not in CHECKIN_RESULTS:
                continue
            frac = FRACTION_CHOICES.get(fstr(form, f"f{b.id}"), 0.5) if res in ("half", "low") else None
            actual = None
            if res in ("done", "half", "low") and fstr(form, f"a{b.id}") != "":
                actual = fint(form, f"a{b.id}", b.minutes, 0, 600)
            conf = fint(form, f"c{b.id}", 0, 0, 5) or None
            entries.append(checkin.CheckinEntry(
                b.id, res, actual, frac, res == "done" and fbool(form, f"fin{b.id}"), fstr(form, f"n{b.id}"), conf,
            ))
        if not entries:
            flash(request, "Pick a result for at least one block.", "warn")
            return redirect(f"/checkin?day={d.isoformat()}")
        errors = checkin.validate_entries(s, entries)
        if errors:
            for e in errors:
                flash(request, e, "err")
            return redirect(f"/checkin?day={d.isoformat()}")
        summary = checkin.submit_checkin(s, entries)
    for line in summary:
        flash(request, line)
    return redirect(f"/checkin/replan?day={d.isoformat()}")


@router.get("/checkin/replan", response_class=HTMLResponse)
def replan_page(request: Request, day: str | None = None):
    with db() as s:
        proposal = checkin.propose_replan(s)
        return render(
            request, "replan.html", proposal=proposal, fp=fingerprint(proposal), day=day or "",
            stuck=len(checkin.tasks_needing_decision(s)),
        )


@router.post("/checkin/replan")
async def replan_approve(request: Request):
    form = await request.form()
    d = parse_date(fstr(form, "day"))
    day = f"?day={d.isoformat()}" if d else ""
    with db() as s:
        proposal = checkin.propose_replan(s)
        if fingerprint(proposal) != fstr(form, "fp"):
            flash(request, "The plan changed since you opened this page — here's the new diff. Review it again.", "warn")
            return redirect(f"/checkin/replan{day}")
        n = checkin.apply_replan(s, proposal)
    flash(request, f"Re-plan applied ({n} change(s)). Re-export the .ics on the Week page.")
    return redirect(f"/checkin{day}")


@router.post("/checkin/snowball/{task_id}")
async def snowball(request: Request, task_id: int):
    form = await request.form()
    choice = fstr(form, "choice")
    new_min, pin_at = None, None
    if choice == "shrink":
        new_min = fint(form, "shrink_min", 30, 5, 600)
    if choice == "pin":
        d, tm = parse_date(fstr(form, "pin_day")), parse_time(fstr(form, "pin_time"), time(19, 30))
        new_min = fint(form, "pin_min", 60, 5, 240)
        pin_at = local_dt(d, tm) if d else None
    with db() as s:
        msg = checkin.resolve_snowball(s, task_id, choice, new_min, pin_at)
    flash(request, msg, "err" if msg.startswith(("Can't", "Give", "Choose", "Unknown")) else "ok")
    return redirect(back(request, "/checkin"))
