"""Apple Reminders & Calendar: status, settings, dry-run preview, sync, undo, Inbox."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner import config, settings
from planner.models import AppleLink
from planner.sync import runner
from planner.sync.base import EVENT, REMINDER
from planner.web.deps import CATEGORIES, db, fbool, fint, flash, fstr, redirect, render

router = APIRouter()


@router.get("/apple", response_class=HTMLResponse)
def apple_page(request: Request):
    store = runner.get_store()
    ok, msg = store.status() if store else (False, "Not available here (needs macOS + pyobjc-framework-EventKit, see docs/guide.md).")
    with db() as s:
        ours = [lk for lk in s.scalars(select(AppleLink).where(AppleLink.created_by_app.is_(True), AppleLink.archived.is_(False)))]
        return render(
            request, "apple.html", ok=ok, status_msg=msg, store_name=store.name if store else "—",
            get=lambda k: settings.get(s, k), dry_run=config.apple_dry_run() and config.current_mode() != "demo",
            paused=settings.get_kv(s, "apple_paused", False), last=settings.get_kv(s, "apple_last_sync", None),
            has_batch=bool(settings.get_kv(s, "apple_last_batch", None)),
            ops=runner.preview(s) if ok else [], inbox=runner.inbox(s),
            calendars=store.lists(EVENT) if ok else [], reminder_lists=store.lists(REMINDER) if ok else [],
            ours=ours, demo=config.current_mode() == "demo",
        )


@router.post("/apple/settings")
async def apple_settings(request: Request):
    form = await request.form()
    with db() as s:
        settings.set_(s, "apple_enabled", fbool(form, "apple_enabled"))
        mode = fstr(form, "apple_mode")
        if mode in ("reminders", "calendar", "both"):
            settings.set_(s, "apple_mode", mode)
        settings.set_(s, "apple_busy_calendars", [str(x) for x in form.getlist("busy")])
        settings.set_(s, "apple_inbox_lists", [str(x) for x in form.getlist("inbox")])
        for key in ("apple_list_name", "apple_archive_name"):
            name = fstr(form, key)[:60]
            if name:  # empty = keep the current one
                settings.set_(s, key, name)
    flash(request, "Apple settings saved.")
    return redirect("/apple")


@router.post("/apple/sync")
def apple_sync(request: Request):
    with db() as s:
        settings.set_kv(s, "apple_paused", False)  # pressing Sync = you want it on again
        rep = runner.sync(s, runner.get_store())
    flash(request, rep.summary() + (" — dry-run: nothing written, see the preview." if rep.ok and rep.dry_run and rep.planned else ""),
          "ok" if rep.ok and not rep.errors else "err")
    for e in rep.errors[:5]:
        flash(request, e, "err")
    return redirect("/apple")


@router.post("/apple/undo")
def apple_undo(request: Request):
    store = runner.get_store()
    with db() as s:
        n = runner.undo_last(s, store) if store else 0
    flash(request, f"Undid {n} write(s). Syncing is paused until you press Sync again.")
    return redirect("/apple")


@router.post("/apple/inbox/{link_id}")
async def apple_inbox(request: Request, link_id: int):
    form = await request.form()
    with db() as s:
        if fstr(form, "action") == "task":
            cat = fstr(form, "category") if fstr(form, "category") in CATEGORIES else "other"
            t = runner.inbox_to_task(s, link_id, cat, fint(form, "minutes", 30, 5, 600))
            flash(request, f"“{t.title}” is now a task — it will be planned." if t else "Already handled.")
        else:
            runner.inbox_ignore(s, link_id)
    return redirect("/apple")


@router.post("/apple/demo-tick/{link_id}")
def apple_demo_tick(request: Request, link_id: int):
    """Demo only: pretend you ticked this reminder on your iPhone."""
    if config.current_mode() != "demo":
        return redirect("/apple")
    from planner.timeutil import now

    store = runner.get_store()
    with db() as s:
        lk = s.get(AppleLink, link_id)
        if lk and store.get(lk.external_id):
            store.tick(lk.external_id, now())
            rep = runner.sync(s, store)
            flash(request, "Ticked on the (fake) phone → " + rep.summary())
    return redirect("/apple")
