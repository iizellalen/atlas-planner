"""Inbox (everything that waits for a tap), Secretary (what it did + undo + autonomy),
Goals, and the full brief pages linked from WhatsApp."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select

from planner import config, settings
from planner.jobs import messages
from planner.llm.adapter import enabled as llm_enabled
from planner.models import EmailItem, EventChange, Goal, SecretaryAction
from planner.secretary import actions, watcher
from planner.services import emails, goals
from planner.services.imports import describe_change
from planner.sync import runner
from planner.timeutil import local_dt, now, today
from planner.web.deps import CATEGORIES, back, db, fbool, ffloat, fint, flash, fstr, parse_date, parse_time, redirect, render

router = APIRouter()


def _apple_ok() -> bool:
    store = runner.get_store()
    return bool(store) and store.status()[0]


@router.get("/inbox", response_class=HTMLResponse)
def inbox_page(request: Request):
    with db() as s:
        rem = runner.inbox(s)
        changes = list(s.scalars(select(EventChange).where(EventChange.detected_at >= now() - timedelta(days=7))
                                 .order_by(EventChange.id.desc()).limit(15)))
        return render(
            request, "inbox.html", proposals=actions.pending(s), mails=emails.inbox(s), reminders=rem,
            dups=watcher.duplicates(rem), changes=[(c, describe_change(c)) for c in changes],
            email_on=emails.configured(), email_status=settings.get_kv(s, "email_status", {}),
            apple_ok=_apple_ok(), all_mail=_all_mail(s) if request.query_params.get("all") else None,
            n_newsletters=s.scalar(select(func.count()).select_from(EmailItem).where(
                EmailItem.triage == "newsletter", EmailItem.created_at >= now() - timedelta(days=7))),
        )


def _all_mail(s) -> list[EmailItem]:
    q = (select(EmailItem).where(EmailItem.created_at >= now() - timedelta(days=14), EmailItem.subject != "")
         .order_by(EmailItem.received_at.desc()).limit(200))
    return list(s.scalars(q))


@router.post("/inbox/{item_id}/claude")
async def email_claude(request: Request, item_id: int):
    """'Claude can't read this' / 'Let Claude read this' on one mail."""
    from planner.services import mailstore

    form = await request.form()
    with db() as s:
        e = mailstore.set_claude_read(s, item_id, fstr(form, "allow") == "1")
        if e is not None and e.claude_can_read and mailstore.blocked(s, e.sender):
            flash(request, "That sender is on the never-list (Settings → Secretary).", "warn")
    return redirect(back(request, "/inbox"))


@router.post("/inbox/{item_id}/block-sender")
def email_block_sender(request: Request, item_id: int):
    from planner.services import mailstore

    with db() as s:
        addr = mailstore.block_sender(s, item_id)
    flash(request, f"Claude will never read mail from {addr}." if addr else "Mail not found.")
    return redirect(back(request, "/inbox"))


@router.post("/inbox/{item_id}/newsletter")
async def email_newsletter(request: Request, item_id: int):
    """'Is a newsletter' (Mail) / 'Not a newsletter' (Brief): moves it and remembers the sender."""
    from planner.services import mailstore

    form = await request.form()
    with db() as s:
        e = mailstore.set_newsletter(s, item_id, fstr(form, "value") or "auto")
    flash(request, "Not found." if e is None else ("Back in your Inbox." if e.triage != "newsletter"
                                                   else "Moved to Brief → Newsletters."))
    return redirect(back(request, "/inbox"))


@router.post("/inbox/email/refresh")
def email_refresh(request: Request):
    with db() as s:
        res = emails.refresh(s)
    flash(request, res.summary(), "ok" if res.ok else "err")
    return redirect(back(request, "/inbox"))


@router.post("/inbox/email/{item_id}")
async def email_action(request: Request, item_id: int):
    form = await request.form()
    action = fstr(form, "action")
    with db() as s:
        if action == "task":
            tid = emails.to_task(s, item_id, fint(form, "minutes", 30, 5, 600))
            flash(request, "Now a task — it will be planned." if tid else "Already handled.")
        elif action == "event":
            d, t = parse_date(fstr(form, "day"), today()), parse_time(fstr(form, "time"))
            if t is None:
                flash(request, "Give a time like 14:00.", "warn")
            else:
                emails.to_event(s, item_id, local_dt(d, t), fint(form, "minutes", 60, 15, 600))
                flash(request, "Added to your calendar as fixed time.")
        elif action == "reminder":
            flash(request, emails.to_reminder(s, item_id, runner.get_store()))
        elif action == "exam":
            ex = emails.add_exam_from_hint(s, item_id, parse_time(fstr(form, "time")) or parse_time("08:00"),
                                           fint(form, "minutes", 120, 30, 300))
            flash(request, "Exam added — add its topics on the Exams page." if ex else "Nothing to add.")
        elif action == "ignore":
            emails.ignore(s, item_id)
        else:  # a post without a known button (Enter in a field, a stray submit) never hides a mail
            flash(request, "Nothing done: pick a button on the mail.", "warn")
    return redirect(back(request, "/inbox"))


@router.post("/inbox/email/{item_id}/ignore")
def email_ignore(request: Request, item_id: int):
    """Ignore from the card itself: the card disappears in place (no reload, you stay where you were)."""
    with db() as s:
        emails.ignore(s, item_id)
    if request.headers.get("hx-request"):
        return HTMLResponse("")
    return redirect(back(request, "/inbox"))


@router.post("/inbox/email/{item_id}/restore")
def email_restore(request: Request, item_id: int):
    with db() as s:
        e = emails.restore(s, item_id)
    flash(request, "Back in your Inbox." if e else "Mail not found.")
    return redirect(back(request, "/inbox"))


@router.get("/inbox/email/{item_id}/draft", response_class=HTMLResponse)
def email_draft(request: Request, item_id: int):
    from email.utils import parseaddr
    from urllib.parse import quote

    with db() as s:
        item = s.get(EmailItem, item_id)
        if item is None:
            return redirect("/inbox")
        text, from_llm = emails.reply_draft(s, item_id)
        to = parseaddr(item.sender)[1]
        mailto = f"mailto:{quote(to)}?subject={quote('Re: ' + item.subject)}&body={quote(text)}"
        return render(request, "reply_draft.html", e=item, text=text, from_llm=from_llm, mailto=mailto)


@router.post("/inbox/reminder/{link_id}")
async def reminder_action(request: Request, link_id: int):
    form = await request.form()
    action = fstr(form, "action")
    store = runner.get_store()
    with db() as s:
        if action == "task":
            cat = fstr(form, "category") if fstr(form, "category") in CATEGORIES else "other"
            t = runner.inbox_to_task(s, link_id, cat, fint(form, "minutes", 30, 5, 600))
            flash(request, f"“{t.title}” is now a task." if t else "Already handled.")
        elif action in ("today", "tomorrow", "week"):
            flash(request, watcher.set_due(s, store, link_id, action))
        else:
            runner.inbox_ignore(s, link_id)
    return redirect(back(request, "/inbox"))


@router.post("/secretary/{action_id}/{what}")
def secretary_action(request: Request, action_id: int, what: str):
    store = runner.get_store()
    with db() as s:
        if what == "approve":
            ok = actions.approve(s, action_id, store)
            flash(request, "Done." if ok else "Couldn't do it (see the list).", "ok" if ok else "err")
        elif what == "reject":
            actions.reject(s, action_id)
        elif what == "undo":
            flash(request, "Undone." if actions.undo(s, action_id, store) else "Nothing to undo.")
    return redirect(back(request, "/secretary"))


@router.get("/secretary", response_class=HTMLResponse)
def secretary_page(request: Request):
    with db() as s:
        recent = list(s.scalars(select(SecretaryAction).order_by(SecretaryAction.id.desc()).limit(60)))
        return render(request, "secretary.html", recent=recent, level=settings.get(s, "autonomy_level"),
                      get=lambda k: settings.get(s, k), llm=llm_enabled(), llm_provider=config.llm_provider(),
                      email_on=emails.configured(), moodle_on=bool(config.moodle_url()),
                      mailboxes=[(a, emails.account_settings(s, a)) for a in config.email_accounts()],
                      email_status=settings.get_kv(s, "email_status", {}),
                      blocked_senders=settings.get(s, "email_claude_blocked_senders") or [],
                      types=["errand", "study", "appointment", "exam", "other"], auto_rules=actions.AUTO_RULES)


@router.post("/mailbox/{n}")
async def mailbox_settings(request: Request, n: int):
    form = await request.form()
    acct = next((a for a in config.email_accounts() if a["n"] == n), None)
    if acct is None:
        return redirect("/secretary")

    def items(name: str) -> list[str]:
        return [x.strip().lower() for x in fstr(form, name).replace("\n", ",").split(",") if x.strip()]

    with db() as s:
        from planner.services import mailstore

        mailstore.set_mailbox_mode(s, acct["label"], "picked" if fstr(form, "claude_reads") == "picked" else "all")
        all_ = settings.get(s, "email_accounts")
        all_[acct["label"]] = {"on": fbool(form, "on"), "allow": items("allow"), "keywords": items("keywords"),
                               "passes": [p for p in emails.PASSES if fbool(form, f"pass_{p}")],
                               "claude_reads": "picked" if fstr(form, "claude_reads") == "picked" else "all"}
        settings.set_(s, "email_accounts", all_)
    flash(request, f"{acct['label']} saved.")
    return redirect("/secretary")


@router.post("/secretary/unblock")
async def secretary_unblock(request: Request):
    from planner.services import mailstore

    form = await request.form()
    with db() as s:
        mailstore.unblock_sender(s, fstr(form, "addr"))
    flash(request, "Removed from the never-list (hidden mails stay hidden until you let Claude read them).")
    return redirect("/secretary")


@router.post("/secretary/settings")
async def secretary_settings(request: Request):
    form = await request.form()
    with db() as s:
        settings.set_(s, "autonomy_level", {"1": 1, "2": 2}.get(fstr(form, "level"), 0))
        settings.set_(s, "auto_rules", [k for k in actions.AUTO_RULES if fbool(form, f"rule_{k}")])
        settings.set_(s, "email_llm", fbool(form, "email_llm"))
        settings.set_(s, "reminder_auto_alarms", fbool(form, "reminder_auto_alarms"))
        settings.set_(s, "llm_explain_week", fbool(form, "llm_explain_week"))
        settings.set_(s, "reminder_lists_by_type", {t: fstr(form, f"list_{t}") for t in
                                                     ["errand", "study", "appointment", "exam", "other"] if fstr(form, f"list_{t}")})
        settings.set_(s, "notify_afternoon", fbool(form, "notify_afternoon"))
        if parse_time(fstr(form, "afternoon_time")):
            settings.set_(s, "afternoon_time", fstr(form, "afternoon_time"))
        settings.set_(s, "morning_mode", "auto" if fbool(form, "morning_auto") else "fixed")
    flash(request, "Secretary settings saved.")
    return redirect("/secretary")


# ---------------------------------------------------------------- goals
@router.get("/goals", response_class=HTMLResponse)
def goals_page(request: Request):
    with db() as s:
        return render(request, "goals.html", goals=goals.current(s, today()),
                      inactive=list(s.scalars(select(Goal).where(Goal.active.is_(False)).limit(20))))


@router.post("/goals/add")
async def goals_add(request: Request):
    form = await request.form()
    tag = fstr(form, "tag").lstrip("#").lower()
    if not fstr(form, "title") or not tag:
        flash(request, "A goal needs a title and a #tag.", "warn")
        return redirect("/goals")
    with db() as s:
        goals.add_goal(s, fstr(form, "title"), tag, "year" if fstr(form, "horizon") == "year" else "month",
                       ffloat(form, "hours", 10, 0.5, 2000), today())
    flash(request, f"Goal added. Write #{tag} in quick capture (or set it on a task) to count toward it.")
    return redirect("/goals")


@router.post("/goals/{goal_id}/archive")
def goals_archive(request: Request, goal_id: int):
    with db() as s:
        g = s.get(Goal, goal_id)
        if g:
            g.active = False
    return redirect("/goals")


# ---------------------------------------------------------------- tech brief (before /brief/{which})
@router.get("/brief/tech", response_class=HTMLResponse)
def tech_brief_page(request: Request):
    """Today's (or the chosen) tech brief, the archive with prev / next and a title search, the user's newsletters."""
    from planner.models import TechBrief
    from planner.terminal import brief

    qp = request.query_params
    kind, q = ("weekly" if qp.get("kind") == "weekly" else "daily"), (qp.get("q") or "").strip().lower()
    with db() as s:
        all_ = list(s.scalars(select(TechBrief).where(TechBrief.kind == kind)
                              .order_by(TechBrief.for_date.desc(), TechBrief.id.desc())))
        latest = {}
        for b in all_:  # a Run now on the same day replaces the older one
            latest.setdefault(b.for_date, b)
        archive = list(latest.values())
        b = s.get(TechBrief, int(qp["id"])) if (qp.get("id") or "").isdigit() else (archive[0] if archive else None)
        i = next((n for n, x in enumerate(archive) if b and x.for_date == b.for_date), None)
        hits = [(x, it) for x in archive for its in x.json.get("sections", {}).values() for it in its
                if q and q in it["title"].lower()] if q else []
        words = sum(len(f"{it['title']} {it['summary']} {it['why_it_matters']}".split())
                    for its in (b.json.get("sections", {}).values() if b else []) for it in its)
        nls = list(s.scalars(select(EmailItem).where(EmailItem.triage == "newsletter",
                                                     EmailItem.created_at >= now() - timedelta(days=7))
                             .order_by(EmailItem.received_at.desc()).limit(100)))
        return render(request, "tech_brief.html", b=b, kind=kind, archive=archive[:60], q=q, hits=hits[:50],
                      newer=archive[i - 1] if i else None, older=archive[i + 1] if i is not None and i + 1 < len(archive) else None,
                      minutes=max(1, round(words / 220)), newsletters=nls, running=bool(settings.get_kv(s, brief.LOCK_KEY)),
                      titles={"top": "Top stories", "launches": "New innovations & launches", "trends": "Trends & concepts worth a look",
                              "newsletters": "From your newsletters", "worth_time": "Worth your time this week"})


@router.post("/brief/tech/run")
async def tech_brief_run(request: Request):
    from planner.terminal import brief

    kind = "weekly" if fstr(await request.form(), "kind") == "weekly" else "daily"
    flash(request, f"Writing the {kind} brief (a few minutes): reload this page." if brief.start_now(kind)
          else "A brief is already being written.", "ok")
    return redirect(f"/brief/tech?kind={kind}")


# ---------------------------------------------------------------- full briefs
@router.get("/brief/{which}", response_class=HTMLResponse)
def brief_page(request: Request, which: str):
    with db() as s:
        n = now()
        if which == "afternoon":
            lines, title = messages.afternoon_content(s, n), "Afternoon check"
        else:
            lines, title = messages.morning_content(s, n), "Morning brief"
        return render(request, "brief.html", lines=lines, title=title)

