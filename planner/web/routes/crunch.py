"""Markets crunch page: today's (or the chosen) daily / weekly crunch, past ones, Re-run now, sources."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner import settings
from planner.models import Crunch, EmailItem
from planner.timeutil import now
from planner.web.deps import back, db, flash, fstr, redirect, render

router = APIRouter()


@router.get("/crunch", response_class=HTMLResponse)
def crunch_page(request: Request):
    from planner.ingest import rss
    from planner.terminal import brief, crunch

    qp = request.query_params
    kind = "weekly" if qp.get("kind") == "weekly" else "daily"
    with db() as s:
        past = list(s.scalars(select(Crunch).where(Crunch.kind == kind)
                              .order_by(Crunch.for_date.desc(), Crunch.id.desc()).limit(60)))
        c = s.get(Crunch, int(qp["id"])) if (qp.get("id") or "").isdigit() else (past[0] if past else None)
        nls = list(s.scalars(select(EmailItem).where(EmailItem.triage == "newsletter", EmailItem.category == "trading",
                                                     EmailItem.created_at >= now() - timedelta(days=30))
                             .order_by(EmailItem.received_at.desc())))
        senders = list({e.sender: e for e in nls}.values())  # one row per sender, its latest mail
        off = set(settings.get(s, "markets_feeds_off") or [])
        status = settings.get_kv(s, crunch.STATUS_KEY) or {}
        feeds = [{**f, "on": f.get("on", True) and f["name"] not in off, "status": status.get(f["name"])}
                 for f in rss.load_feeds("markets")]
        return render(request, "crunch.html", c=c, html=crunch.to_html(c.markdown) if c else "", kind=kind, past=past,
                      senders=senders, n_mails=len(nls), feeds=feeds, feeds_on=settings.get(s, "markets_feeds"),
                      running=bool(settings.get_kv(s, brief.LOCK_KEY)))


@router.post("/crunch/run")
async def crunch_run(request: Request):
    from planner.terminal import crunch

    kind = "weekly" if fstr(await request.form(), "kind") == "weekly" else "daily"
    why = crunch.start_now(kind)
    flash(request, why or f"Writing the {kind} crunch (a few minutes): reload this page.", "warn" if why else "ok")
    return redirect(f"/crunch?kind={kind}")


@router.post("/crunch/feed")
async def crunch_feed(request: Request):
    """Switch one RSS feed on / off (kept in the setting markets_feeds_off)."""
    form = await request.form()
    name, on = fstr(form, "name"), fstr(form, "on") == "1"
    with db() as s:
        off = set(settings.get(s, "markets_feeds_off") or [])
        off = off - {name} if on else off | {name}
        settings.set_(s, "markets_feeds_off", sorted(off))
    return redirect(back(request, "/crunch") + "#sources")
