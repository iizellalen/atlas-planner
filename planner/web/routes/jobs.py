"""Jobs tab: search form, weekly overview, ranked offers, saved searches, job mail (no body), profile, settings."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner import settings
from planner.models import JobSearch
from planner.timeutil import now
from planner.web.deps import back, db, fint, flash, fstr, redirect, render

router = APIRouter()


def _url(s) -> str:
    return s.get_bind().url.render_as_string(hide_password=False)


@router.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request):
    from planner.terminal import brief, jobs

    qp = request.query_params
    with db() as s:
        searches = list(s.scalars(select(JobSearch).order_by(JobSearch.id.desc()).limit(40)))
        cur = s.get(JobSearch, int(qp["search"])) if (qp.get("search") or "").isdigit() else (searches[0] if searches else None)
        live = jobs.offers(s, cur.id) if cur else []
        return render(request, "jobs.html", searches=searches, cur=cur, describe=jobs.describe,
                      ok=[o for o in live if o.eligibility != "no"], no=[o for o in live if o.eligibility == "no"],
                      ov=jobs.overview(s, now()), mail=jobs.job_mail(s, now() - timedelta(days=7)),
                      profile=jobs.read_text(jobs.profile_path()), draft=jobs.read_text(jobs.draft_path()),
                      get=lambda k: settings.get(s, k), today=now().date(),
                      running=bool(settings.get_kv(s, brief.LOCK_KEY)))


@router.post("/jobs/search")
async def jobs_search(request: Request):
    from planner.terminal import jobs

    form = await request.form()
    title = fstr(form, "title")
    if not title:
        flash(request, "Type a job title first.", "warn")
        return redirect(back(request, "/jobs"))
    a, b = fstr(form, "start_from"), fstr(form, "start_to")
    filters = {"locations": form.getlist("locations") or ["Anywhere"], "type": fstr(form, "type") or "Any",
               "start": f"{a}..{b}" if a or b else "", "min_weeks": fint(form, "min_weeks", 0, 0, 52),
               "languages": form.getlist("languages"), "company": fstr(form, "company") or "any",
               "open_now": bool(form.get("open_now")), "sources": fstr(form, "sources") or "both"}
    with db() as s:
        x = JobSearch(title=title[:200], filters=filters, saved=fstr(form, "action") == "save")
        s.add(x)
        s.commit()
        why = jobs.start_now("run", str(x.id), url=_url(s))
        sid = x.id
    flash(request, why or "Searching your job mail and the web (a few minutes): reload this page.", "warn" if why else "ok")
    return redirect(f"/jobs?search={sid}")


@router.post("/jobs/{search_id}/{action}")
def jobs_search_action(request: Request, search_id: int, action: str):
    """run | save | unsave a search."""
    from planner.terminal import jobs

    with db() as s:
        x = s.get(JobSearch, search_id)
        if x is None:
            flash(request, "Not found.", "warn")
        elif action == "run":
            why = jobs.start_now("run", str(x.id), url=_url(s))
            flash(request, why or "Running (a few minutes): reload this page.", "warn" if why else "ok")
        elif action in ("save", "unsave"):
            x.saved = action == "save"
            flash(request, "Saved: it reruns every night." if x.saved else "No longer rerun at night.")
    return redirect(back(request, f"/jobs?search={search_id}"))


@router.post("/jobs/offer/{offer_id}/{action}")
def jobs_offer(request: Request, offer_id: int, action: str):
    """add | star | unstar | hide one offer."""
    from planner.terminal import jobs

    with db() as s:
        try:
            if action == "add":
                app = jobs.add_to_applications(s, offer_id)
                flash(request, "In your applications" + (": its Apply task joins the next week proposal." if app.task_id else "."))
            elif action in ("star", "unstar", "hide"):
                o = jobs.set_status(s, offer_id, {"hide": "hidden", "star": "starred", "unstar": "unstar"}[action])
                flash(request, {"hidden": "Hidden: it won't come back for this search.", "starred": "Starred."}.get(o.status, "Done."))
        except ValueError as exc:
            flash(request, str(exc), "warn")
    return redirect(back(request, "/jobs"))


@router.post("/jobs/profile")
async def jobs_profile(request: Request):
    """Save (the user's approval) or Import (Claude writes a draft)."""
    from planner.terminal import jobs

    form = await request.form()
    if fstr(form, "action") == "build":
        with db() as s:
            why = jobs.start_now("profile", url=_url(s))
        flash(request, why or "Claude is writing a draft (a minute or two): reload, read it, then Save.", "warn" if why else "ok")
    else:
        jobs.save_profile(str(form.get("text") or ""))
        flash(request, "Profile saved: searches use it from now on.")
    return redirect(back(request, "/jobs") + "#profile")


@router.post("/jobs/settings")
async def jobs_settings(request: Request):
    form = await request.form()
    with db() as s:
        settings.set_(s, "jobs_enabled", bool(form.get("jobs_enabled")))
        settings.set_(s, "jobs_max_per_night", fint(form, "jobs_max_per_night", 3, 0, 10))
        settings.set_(s, "jobs_weights", {k: fint(form, f"w_{k}", 0, 0, 100)
                                          for k in ("deadline", "fit", "prestige", "eligibility", "freshness")})
        for k in ("jobs_locations", "jobs_types"):
            items = [x.strip() for x in fstr(form, k).split(",") if x.strip()]
            if items:
                settings.set_(s, k, items)
        for k in ("jobs_cv_path", "jobs_linkedin_pdf_path"):
            settings.set_(s, k, fstr(form, k))
    flash(request, "Jobs settings saved.")
    return redirect(back(request, "/jobs") + "#settings")
