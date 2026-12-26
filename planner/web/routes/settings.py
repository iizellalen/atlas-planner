"""Settings: calendars, energy windows, capacity, routines, gym, revision, slots,
notifications, data. Also the demo / real switch (/mode)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner import config, settings
from planner.db import reset_engines
from planner.models import EnergyWindow, RecurringSlot
from planner.notify import Message, router as notify_router
from planner.notify.callmebot import CallMeBotWhatsApp
from planner.notify.ntfy import Ntfy
from planner.services import actionlog, demo, imports
from planner.engine.week_templates import TEMPLATE_LABELS
from planner.timeutil import WEEKDAYS_EN, now
from planner.web.deps import back as page_back
from planner.web.deps import (
    CATEGORIES,
    db,
    fbool,
    ffloat,
    parse_time,
    fint,
    flash,
    forget_bootstrap,
    fstr,
    parse_rows,
    redirect,
    render,
    valid_hhmm,
)

router = APIRouter()
TABS = [
    ("calendars", "Calendars"), ("energy", "Energy windows"), ("capacity", "Capacity"), ("routines", "Routines"),
    ("gym", "Gym"), ("revision", "Revision"), ("slots", "Recurring slots"), ("plan", "Planning rules"),
    ("notify", "Notifications"), ("assistant", "Assistant"), ("claude", "Atlas's Claude"), ("data", "Data"),
]
DAY_OPTS = [(str(i), d) for i, d in enumerate(WEEKDAYS_EN)]


def _db_label() -> str:
    """Which database, without ever showing a password that may be inside DATABASE_URL."""
    url = config.database_url()
    if url.startswith("sqlite"):
        return url.removeprefix("sqlite:///")
    return url.split("://", 1)[0] + "://… (from DATABASE_URL)"


@router.post("/mode")
async def switch_mode(request: Request):
    form = await request.form()
    mode = fstr(form, "mode")
    if mode in ("demo", "real") and mode != config.current_mode():
        config.set_mode(mode)
        reset_engines()
        forget_bootstrap()
        flash(request, "Demo data: fake, try anything." if mode == "demo" else "Your data.")
    return redirect(page_back(request))


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, tab: str = "calendars"):
    tab = tab if tab in dict(TABS) else "calendars"
    with db() as s:
        ctx: dict = dict(tab=tab, tabs=TABS, day_opts=DAY_OPTS, get=lambda k: settings.get(s, k),
                         llm_provider=config.llm_provider())
        if tab == "calendars":
            ctx.update(runs=imports.last_runs(s), unknown=imports.unknown_ade_titles(s), n_personal=len(config.personal_ics_urls()))
        elif tab == "energy":
            ctx["rows"] = [{"day": w.weekday, "start": w.start_time, "end": w.end_time, "energy": w.level}
                           for w in s.scalars(select(EnergyWindow).order_by(EnergyWindow.weekday, EnergyWindow.start_time))]
            from planner.services.energy import suggestions

            ctx["learned"] = suggestions(s)
        elif tab == "routines":
            ctx["meals"] = [{"title": m["title"], "days": ",".join(WEEKDAYS_EN[d] for d in m["days"]), "start": m["start"],
                             "end": m["end"]} for m in settings.get(s, "meals")]
        elif tab == "gym":
            ctx["gym_rows"] = [{"day": w["weekday"], "start": w["start"], "end": w["end"]} for w in settings.get(s, "gym_windows")]
        elif tab == "slots":
            ctx["slots"] = [{"id": r.id, "kind": r.kind, "title": r.title, "day": r.weekday, "start": r.start_time,
                             "minutes": r.duration_min, "tiny": r.tiny_step, "active": r.active}
                            for r in s.scalars(select(RecurringSlot).order_by(RecurringSlot.kind, RecurringSlot.weekday))]
        elif tab == "plan":
            from planner.engine.scheduler_cpsat import available

            ctx.update(templates=settings.get(s, "week_templates"), template_labels=TEMPLATE_LABELS, cpsat_ok=available(),
                       goal_split=settings.get(s, "goal_split"), categories=[c for c in CATEGORIES if c != "gym"])
        elif tab == "notify":
            ctx.update(
                dry_run=config.notify_dry_run(), channels=config.notify_channels(),
                wa_ok=CallMeBotWhatsApp().configured(), ntfy_ok=Ntfy().configured(),
                public_url=config.public_url(), outbox=notify_router.recent(s, 40),
            )
        elif tab == "claude":
            from planner.models import ThinkRun

            ctx["think_runs"] = list(s.scalars(select(ThinkRun).order_by(ThinkRun.started_at.desc()).limit(20)))
        elif tab == "data":
            ctx.update(db_label=_db_label(), export_dir=config.EXPORT_DIR, log=actionlog.recent(s, 40))
        return render(request, "settings.html", **ctx)


@router.post("/settings/energy/learn/{window_id}")
async def energy_learn(request: Request, window_id: int):
    from planner.services.energy import apply

    form = await request.form()
    with db() as s:
        apply(s, window_id, fstr(form, "level"))
    flash(request, "Energy window updated — used from the next generated plan.")
    return redirect("/settings?tab=energy")


@router.post("/settings/{tab}")
async def settings_save(request: Request, tab: str):
    form = await request.form()
    back = f"/settings?tab={tab}"
    with db() as s:
        if tab == "calendars":
            action = fstr(form, "action")
            settings.set_(s, "ade_enabled", fbool(form, "ade_enabled"))
            settings.set_(s, "personal_cal_enabled", fbool(form, "personal_cal_enabled"))
            if action == "import_ade":
                res = imports.import_ade(s)
                flash(request, res.summary(), "ok" if res.ok else "err")
            elif action == "import_personal":
                for r in imports.import_personal(s):
                    flash(request, r.summary(), "ok" if r.ok else "err")
            elif action == "reclassify":
                flash(request, f"{imports.reclassify_all(s)} event(s) re-classified from config/subjects.yaml.")
            else:
                flash(request, "Saved.")

        elif tab == "energy":
            rows = parse_rows(form, "ew", ["day", "start", "end", "energy"])
            if not all(r["day"].isdigit() and valid_hhmm(r["start"]) and valid_hhmm(r["end"]) for r in rows):
                flash(request, "Each window needs a day and times like 19:30.", "err")
                return redirect(back)
            for w in s.scalars(select(EnergyWindow)):
                s.delete(w)
            for r in rows:
                s.add(EnergyWindow(weekday=int(r["day"]), start_time=r["start"], end_time=r["end"],
                                   level=r["energy"] if r["energy"] in ("high", "medium", "low") else "medium"))
            flash(request, "Energy windows saved.")

        elif tab == "capacity":
            settings.set_(s, "daily_cap_min", {str(i): fint(form, f"cap{i}", 0, 0, 720) for i in range(7)})
            for key, lo, hi in [("buffer_between_min", 0, 60), ("home_buffer_min", 0, 90), ("commute_min", 0, 120),
                                ("max_block_min", 15, 240), ("min_chunk_min", 5, 120),
                                ("homework_finish_days_before", 0, 7), ("homework_time_min", 0, 240), ("alarm_minutes_before", 0, 120),
                                ("replan_min_gain_min", 0, 240), ("lead_min", 0, 120)]:
                settings.set_(s, key, fint(form, key, settings.get(s, key), lo, hi))
            flash(request, "Saved. Regenerate the proposal to apply.")

        elif tab == "routines":
            bt = {str(i): fstr(form, f"bt{i}") for i in range(7)}
            if not all(valid_hhmm(v) for v in bt.values()):
                flash(request, "Bedtimes must look like 23:00.", "err")
                return redirect(back)
            settings.set_(s, "bedtime", bt)
            meals = []
            for r in parse_rows(form, "meal", ["title", "days", "start", "end"]):
                if r["title"] and valid_hhmm(r["start"]) and valid_hhmm(r["end"]):
                    days = [WEEKDAYS_EN.index(x.strip()) for x in r["days"].split(",") if x.strip() in WEEKDAYS_EN]
                    meals.append({"title": r["title"], "days": days, "start": r["start"], "end": r["end"]})
            settings.set_(s, "meals", meals)
            flash(request, "Routines saved.")

        elif tab == "gym":
            settings.set_(s, "gym_enabled", fbool(form, "gym_enabled"))
            settings.set_(s, "gym_target_per_week", fint(form, "target", 3, 0, 7))
            settings.set_(s, "gym_minutes", fint(form, "minutes", 90, 30, 240))
            settings.set_(s, "gym_min_days_between", fint(form, "rest", 1, 0, 3))
            settings.set_(s, "gym_bedtime_gap_h", ffloat(form, "gap", 2.0, 0, 6))
            settings.set_(s, "gym_windows", [
                {"weekday": int(r["day"]), "start": r["start"], "end": r["end"]}
                for r in parse_rows(form, "gw", ["day", "start", "end"])
                if r["day"].isdigit() and valid_hhmm(r["start"]) and valid_hhmm(r["end"])
            ])
            flash(request, "Gym settings saved.")

        elif tab == "assistant":
            settings.set_(s, "assistant_enabled", fbool(form, "assistant_enabled"))
            settings.set_(s, "assistant_ai_estimates", fbool(form, "assistant_ai_estimates"))
            settings.set_(s, "llm_ollama_fallback", fbool(form, "llm_ollama_fallback"))
            settings.set_(s, "assistant_max_actions", fint(form, "assistant_max_actions", 6, 1, 12))
            models = dict(settings.get(s, "llm_models"))
            for p in ("gemini", "groq", "ollama"):
                v = fstr(form, f"model_{p}")[:80]
                if v and all(c.isalnum() or c in "-._:/" for c in v):
                    models[p] = v
            settings.set_(s, "llm_models", models)
            flash(request, "Assistant settings saved.")

        elif tab == "claude":
            import re

            settings.set_(s, "think_enabled", fbool(form, "think_enabled"))
            times = [x.strip() for x in fstr(form, "think_times").split(",") if x.strip()]
            if times and all(parse_time(x) for x in times):
                settings.set_(s, "think_times", [parse_time(x).strftime("%H:%M") for x in times][:4])
            wk = fstr(form, "think_weekly").split()
            if len(wk) == 2 and wk[0][:3].capitalize() in WEEKDAYS_EN and parse_time(wk[1]):
                settings.set_(s, "think_weekly", f"{wk[0][:3].capitalize()} {parse_time(wk[1]):%H:%M}")
            model = fstr(form, "claude_model")
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-\[\]]{1,59}", model):  # never a --flag
                settings.set_(s, "claude_model", model)
            settings.set_(s, "think_timeout_s", fint(form, "think_timeout_s", 360, 60, 900))
            settings.set_(s, "brief_enabled", fbool(form, "brief_enabled"))
            settings.set_(s, "brief_notify", fbool(form, "brief_notify"))
            if parse_time(fstr(form, "brief_daily_time")):
                settings.set_(s, "brief_daily_time", f"{parse_time(fstr(form, 'brief_daily_time')):%H:%M}")
            bw = fstr(form, "brief_weekly").split()
            if len(bw) == 2 and bw[0][:3].capitalize() in WEEKDAYS_EN and parse_time(bw[1]):
                settings.set_(s, "brief_weekly_day", bw[0][:3].lower())
                settings.set_(s, "brief_weekly_time", f"{parse_time(bw[1]):%H:%M}")
            settings.set_(s, "markets_enabled", fbool(form, "markets_enabled"))
            settings.set_(s, "markets_feeds", fbool(form, "markets_feeds"))
            settings.set_(s, "markets_budget_kb", fint(form, "markets_budget_kb", 60, 10, 200))
            if parse_time(fstr(form, "markets_daily_time")):
                settings.set_(s, "markets_daily_time", f"{parse_time(fstr(form, 'markets_daily_time')):%H:%M}")
            cw = fstr(form, "markets_weekly").split()
            if len(cw) == 2 and cw[0][:3].capitalize() in WEEKDAYS_EN and parse_time(cw[1]):
                settings.set_(s, "markets_weekly_day", cw[0][:3].lower())
                settings.set_(s, "markets_weekly_time", f"{parse_time(cw[1]):%H:%M}")
            flash(request, "Atlas's Claude settings saved.")

        elif tab == "revision":
            settings.set_(s, "revision_session_min", fint(form, "session", 45, 15, 120))
            settings.set_(s, "revision_gap_fraction", ffloat(form, "gap", 0.15, 0.05, 0.5))
            settings.set_(s, "revision_last_days_before", fint(form, "last", 1, 1, 3))
            settings.set_(s, "revision_horizon_days", fint(form, "horizon", 21, 7, 60))
            settings.set_(s, "revision_mode", "spaced" if fstr(form, "mode") == "spaced" else "weekly")
            settings.set_(s, "revision_near_weekday_min", fint(form, "near_wd", 180, 0, 900))
            settings.set_(s, "revision_next_weekday_min", fint(form, "next_wd", 180, 0, 900))
            settings.set_(s, "revision_weekday_block_min", fint(form, "wd_block", 90, 60, 240))
            settings.set_(s, "revision_weekend_day_min", fint(form, "we_day", 360, 0, 600))
            settings.set_(s, "revision_weekend_first_min", fint(form, "we_first", 240, 60, 360))
            start = fstr(form, "we_start")
            if valid_hhmm(start):
                settings.set_(s, "revision_weekend_start", start)
            settings.set_(s, "revision_ie_horizon_days", fint(form, "ie_horizon", 21, 7, 60))
            flash(request, "Saved.")

        elif tab == "slots":
            keep = set()
            for r in parse_rows(form, "sl", ["id", "kind", "title", "day", "start", "minutes", "tiny", "active"]):
                if not (r["title"] and r["day"].isdigit() and valid_hhmm(r["start"])):
                    continue
                slot = s.get(RecurringSlot, int(r["id"])) if r["id"].isdigit() else None
                if slot is None:
                    slot = RecurringSlot(kind="protected", title=r["title"], weekday=0, start_time="00:00")
                    s.add(slot)
                slot.kind = r["kind"] if r["kind"] in ("protected", "backlog") else "protected"
                slot.title, slot.weekday, slot.start_time = r["title"], int(r["day"]), r["start"]
                slot.duration_min = int(r["minutes"]) if r["minutes"].isdigit() else 30
                slot.tiny_step = r["tiny"]
                slot.active = bool(r["active"]) or not r["id"]  # new rows start active
                s.flush()
                keep.add(slot.id)
            for slot in s.scalars(select(RecurringSlot)):
                if slot.id not in keep:
                    slot.active = False  # never delete: just switch off
            flash(request, "Slots saved. New backlog slots appear from the next generated proposal.")

        elif tab == "plan":
            for key in ("crunch_enabled", "gap_finder", "library_suggest", "study_after_gym", "sleep_backward",
                        "interleave", "commitment_reason_required"):
                settings.set_(s, key, fbool(form, key))
            for key, lo, hi in [("gap_min_min", 45, 240), ("wind_down_min", 0, 90), ("morning_routine_min", 0, 180),
                                ("max_active_courses", 1, 10)]:
                settings.set_(s, key, fint(form, key, settings.get(s, key), lo, hi))
            settings.set_(s, "sleep_hours", ffloat(form, "sleep_hours", 8.0, 5, 11))
            settings.set_(s, "solver", "cpsat" if fstr(form, "solver") == "cpsat" else "greedy")
            if valid_hhmm(fstr(form, "late_after")):
                settings.set_(s, "late_after", fstr(form, "late_after"))
            if valid_hhmm(fstr(form, "library_until")):
                settings.set_(s, "library_until", fstr(form, "library_until"))
            settings.set_(s, "gym_splits", [x.strip() for x in fstr(form, "gym_splits").split(",") if x.strip()])
            settings.set_(s, "goal_split", {c: fint(form, f"goal_{c}", 0, 0, 100) for c in CATEGORIES if c != "gym"})
            templates = settings.get(s, "week_templates")
            for name in ("exam", "holiday"):
                t = templates.get(name, {})
                t["daily_cap_min"] = {str(i): fint(form, f"{name}_cap{i}", 0, 0, 720) for i in range(7)}
                t["gym_target"] = fint(form, f"{name}_gym", 2, 0, 7)
                t["backlog"] = fbool(form, f"{name}_backlog")
                templates[name] = t
            settings.set_(s, "week_templates", templates)
            flash(request, "Planning rules saved. Regenerate the proposal to apply them.")

        elif tab == "notify":
            action = fstr(form, "action")
            if action == "test":
                msg = Message("test", "✅ Atlas test message — notifications work.", config.public_url() + "/",
                              f"test:{now().isoformat()}")
                row = notify_router.send(s, msg, dry_run=True if config.current_mode() == "demo" else None)
                flash(request, f"Test message: {row.status}" + (f" — {row.error}" if row.error else ""),
                      "ok" if row.status in ("sent", "dry_run") else "err")
            elif action == "run":
                from planner.jobs.runner import run_notifications

                # In demo mode nothing is ever really sent.
                lines = run_notifications(s, now(), dry_run=True if config.current_mode() == "demo" else None)
                flash(request, "Background check: " + ("; ".join(lines) or "nothing due right now"))
            else:
                for key in ("notify_morning", "notify_nudges", "notify_debrief"):
                    settings.set_(s, key, fbool(form, key))
                for key in ("morning_brief_time", "debrief_time"):
                    if valid_hhmm(fstr(form, key)):
                        settings.set_(s, key, fstr(form, key))
                settings.set_(s, "nudge_lead_min", fint(form, "nudge_lead_min", 5, 0, 60))
                flash(request, "Notification settings saved.")

        elif tab == "data" and fstr(form, "action") == "reset_demo" and config.current_mode() == "demo":
            demo.load_demo(s)
            settings.set_kv(s, "demo_loaded", True)
            flash(request, "Demo data reloaded.")
    return redirect(back)
