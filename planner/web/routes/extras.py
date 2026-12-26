"""Phase 4 pages: Extras hub (+ its settings), what-if, grades, applications & waiting,
AI coach, Codeforces, study buddy, printable week, and the iOS "arrived home" hook."""

from __future__ import annotations

import hmac
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy import select

from planner import config, settings
from planner.jobs import messages
from planner.models import Grade
from planner.notify import router as notify
from planner.services import buddy, coach, grades, pipeline, planning, stats, whatif
from planner.timeutil import day_end, day_start, local_date, now, today, week_days, week_start
from planner.web.deps import back, db, fbool, ffloat, fint, flash, fstr, parse_date, redirect, render

router = APIRouter()


def _lines(text: str) -> list[str]:
    return [x.strip() for x in text.replace(",", "\n").splitlines() if x.strip()]


# ---------------------------------------------------------------- hub + settings
@router.get("/extras", response_class=HTMLResponse)
def extras_page(request: Request):
    with db() as s:
        return render(request, "extras.html", get=lambda k: settings.get(s, k),
                      experiments=stats.experiments(s, week_start(today())),
                      hook_on=bool(config.env("PLANNNER_HOOK_TOKEN")), buddy_on=bool(config.env("BUDDY_ICS_URL")),
                      discord_on=bool(config.env("DISCORD_WEBHOOK_URL")), public_url=config.public_url(),
                      hevy_on=bool(config.env("HEVY_API_KEY")))


@router.post("/extras/settings")
async def extras_settings(request: Request):
    form = await request.form()
    with db() as s:
        settings.set_(s, "rewards", _lines(fstr(form, "rewards")))
        settings.set_(s, "commute_ideas", _lines(fstr(form, "commute_ideas")))
        url = fstr(form, "body_double_url")
        settings.set_(s, "body_double_url", url if url.startswith(("https://", "http://")) or not url else "")
        settings.set_(s, "leisure_earn_pct", fint(form, "leisure_earn_pct", 50, 0, 100))
        days = [d for d in (parse_date(x) for x in _lines(fstr(form, "travel_days"))) if d]
        settings.set_(s, "travel_days", sorted({d.isoformat() for d in days}))
        settings.set_(s, "travel_cap_min", fint(form, "travel_cap_min", 30, 0, 600))
        places = {}
        for line in fstr(form, "places").splitlines():  # "Gymnase = 15"
            name, _, mins = line.partition("=")
            if name.strip() and mins.strip().isdigit():
                places[name.strip()] = int(mins.strip())
        settings.set_(s, "place_travel_min", places)
        settings.set_(s, "codeforces_handle", fstr(form, "codeforces_handle"))
        settings.set_(s, "github_repos", [r for r in _lines(fstr(form, "github_repos")) if r.count("/") == 1])
        settings.set_(s, "accountability_enabled", fbool(form, "accountability_enabled"))
        settings.set_(s, "anki_enabled", fbool(form, "anki_enabled"))
        settings.set_(s, "anki_due_threshold", fint(form, "anki_due_threshold", 50, 1, 5000))
        settings.set_(s, "hevy_enabled", fbool(form, "hevy_enabled"))
        amber = ffloat(form, "readiness_z_amber", 0.75, 0.1, 5)
        settings.set_(s, "readiness_z_amber", amber)
        settings.set_(s, "readiness_z_red", max(ffloat(form, "readiness_z_red", 1.5, 0.1, 5), amber))
        lighter = fstr(form, "readiness_lighter_at")
        settings.set_(s, "readiness_lighter_at", lighter if lighter in ("red", "amber", "never") else "red")
        settings.set_(s, "waiting_nudge_days", fint(form, "waiting_nudge_days", 4, 1, 60))
        settings.set_(s, "grade_weak_below", ffloat(form, "grade_weak_below", 10.0, 0, 20))
    flash(request, "Extras saved.")
    return redirect("/extras")


# ---------------------------------------------------------------- what-if
@router.get("/whatif", response_class=HTMLResponse)
def whatif_page(request: Request, ws: str | None = None, minutes: int = 0, gym: int = 0, title: str = ""):
    w = week_start(parse_date(ws, today()))
    result = None
    with db() as s:
        if minutes > 0 or gym > 0:
            result = whatif.simulate(s, w, min(minutes, 1200), title, min(gym, 4))
        return render(request, "whatif.html", ws=w, this_ws=week_start(today()), minutes=minutes, gym=gym, title=title, r=result)


# ---------------------------------------------------------------- grades
@router.get("/grades", response_class=HTMLResponse)
def grades_page(request: Request):
    with db() as s:
        rows = list(s.scalars(select(Grade).order_by(Grade.day.desc())))
        return render(request, "grades.html", subjects=grades.by_subject(s), rows=rows,
                      weak=settings.get(s, "grade_weak_below"))


@router.post("/grades/add")
async def grades_add(request: Request):
    form = await request.form()
    with db() as s:
        try:
            grades.add(s, fstr(form, "subject"), ffloat(form, "value", -1), ffloat(form, "coefficient", 1.0),
                       parse_date(fstr(form, "day"), today()), fstr(form, "label"))
            flash(request, "Grade saved — the next plan takes it into account.")
        except ValueError as exc:
            flash(request, str(exc), "err")
    return redirect("/grades")


@router.post("/grades/{grade_id}/delete")
def grades_delete(request: Request, grade_id: int):
    with db() as s:
        g = s.get(Grade, grade_id)
        if g:
            s.delete(g)
    return redirect("/grades")


# ---------------------------------------------------------------- applications + waiting
@router.get("/pipeline", response_class=HTMLResponse)
def pipeline_page(request: Request):
    with db() as s:
        return render(request, "pipeline.html", apps=pipeline.applications(s), stages=pipeline.STAGE_LABELS,
                      waiting=pipeline.open_waiting(s), overdue={w.id for w in pipeline.overdue_waiting(s, today())})


@router.post("/pipeline/apps/add")
async def apps_add(request: Request):
    form = await request.form()
    d = parse_date(fstr(form, "deadline"))
    with db() as s:
        try:
            pipeline.add_application(s, fstr(form, "org"), fstr(form, "programme"),
                                     day_end(d) - timedelta(minutes=1) if d else None, fstr(form, "link"))
            flash(request, "Added." + (" An “Apply” task is now in the plan." if d else ""))
        except ValueError as exc:
            flash(request, str(exc), "err")
    return redirect("/pipeline")


@router.post("/pipeline/apps/{app_id}/stage")
async def apps_stage(request: Request, app_id: int):
    form = await request.form()
    with db() as s:
        pipeline.set_stage(s, app_id, fstr(form, "stage"))
    return redirect("/pipeline")


@router.post("/pipeline/waiting/add")
async def waiting_add(request: Request):
    form = await request.form()
    with db() as s:
        try:
            pipeline.add_waiting(s, fstr(form, "who"), fstr(form, "what"), parse_date(fstr(form, "since"), today()),
                                 fint(form, "nudge_days", 0, 0, 60) or None)
            flash(request, "Tracked — the morning brief reminds you if there's no reply.")
        except ValueError as exc:
            flash(request, str(exc), "err")
    return redirect(back(request, "/pipeline"))


@router.post("/pipeline/waiting/{waiting_id}/done")
def waiting_done(request: Request, waiting_id: int):
    with db() as s:
        pipeline.close_waiting(s, waiting_id)
    return redirect(back(request, "/pipeline"))


# ---------------------------------------------------------------- coach
@router.get("/coach", response_class=HTMLResponse)
def coach_page(request: Request, q: str = ""):
    lines, from_llm = [], False
    with db() as s:
        if q.strip():
            lines, from_llm = coach.answer(s, q[:300])
        return render(request, "coach.html", q=q, lines=lines, from_llm=from_llm)


# ---------------------------------------------------------------- codeforces
@router.get("/codeforces", response_class=HTMLResponse)
def codeforces_page(request: Request):
    from planner.ingest import codeforces

    try:
        contests, error = codeforces.upcoming_contests()[:12], ""
    except Exception as exc:  # offline / API down: the page still works
        contests, error = [], f"Codeforces unreachable ({type(exc).__name__})."
    return render(request, "codeforces.html", contests=contests, error=error)


@router.post("/codeforces/add")
async def codeforces_add(request: Request):
    from datetime import datetime, timezone

    from planner.ingest.codeforces import Contest
    from planner.services.coding import add_contest

    form = await request.form()
    try:
        c = Contest(fint(form, "id"), fstr(form, "name")[:150], datetime.fromtimestamp(fint(form, "start"), timezone.utc),
                    fint(form, "minutes", 120, 30, 600))
    except (ValueError, OSError):
        flash(request, "Bad contest data.", "err")
        return redirect("/codeforces")
    with db() as s:
        add_contest(s, c)
    flash(request, f"{c.name}: on your calendar + an upsolve task within 3 days.")
    return redirect("/codeforces")


# ---------------------------------------------------------------- study buddy
@router.get("/buddy", response_class=HTMLResponse)
def buddy_page(request: Request, ws: str | None = None):
    w = week_start(parse_date(ws, today()))
    slots, error = [], ""
    with db() as s:
        if not config.env("BUDDY_ICS_URL"):
            error = "Add your classmate's ADE iCal link to .env as BUDDY_ICS_URL."
        else:
            try:
                slots = buddy.shared_slots(s, w)
            except Exception as exc:
                error = f"Couldn't read their calendar ({type(exc).__name__})."
        return render(request, "buddy.html", ws=w, this_ws=week_start(today()), slots=slots, error=error)


# ---------------------------------------------------------------- printable week
@router.get("/week/print", response_class=HTMLResponse)
def week_print(request: Request, ws: str | None = None):
    w = week_start(parse_date(ws, today()))
    with db() as s:
        days = []
        for d in week_days(w):
            items = [(e.start, e.end, e.title, "class") for e in planning.fixed_events(s, day_start(d), day_end(d))]
            items += [(b.start, b.end, b.title, b.kind) for b in planning.week_blocks(s, w, ("approved",))
                      if local_date(b.start) == d]
            days.append((d, sorted(items)))
        return render(request, "print_week.html", ws=w, days=days, cap=planning.capacity(s, w))


# ---------------------------------------------------------------- iOS Shortcut: arrived home
@router.post("/hook/home")
def hook_home(request: Request, token: str = ""):
    """Public (no login): an iOS Shortcut "When I arrive home" calls this with ?token=…"""
    expected = config.env("PLANNNER_HOOK_TOKEN")
    if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
        return PlainTextResponse("not found", status_code=404)
    with db() as s:
        row = notify.send(s, messages.arrived_home(s, now()))
    return PlainTextResponse(row.status if row else "already sent")
