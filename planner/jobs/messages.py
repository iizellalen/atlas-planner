"""The texts of the briefs and nudges. Short on purpose: you read them on a lock screen.

Every message ends with a link to the page where you act (tap the buttons there):
    morning / catch-up -> Today            /
    nudge              -> the block        /blocks/<id>   (Start button)
    debrief            -> night check-in   /checkin?day=YYYY-MM-DD
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config
from planner.models import Block, Exam, Task
from planner.notify.base import Message
from planner.services import checkin, planning
from planner.timeutil import WEEKDAYS_FULL, day_end, day_start, fmt_hhmm, fmt_minutes, local_date, to_local, week_start


def link(path: str) -> str:
    return f"{config.public_url()}{path}"


def _day_label(d: date) -> str:
    return f"{WEEKDAYS_FULL[d.weekday()]} {d.day:02d}/{d.month:02d}"


def _todays_blocks(s: Session, d: date) -> list[Block]:
    return checkin.blocks_for_day(s, d)


MAX_LINES = 12  # one phone screen


def _cap(lines: list[str], more_path: str) -> list[str]:
    if len(lines) > MAX_LINES:
        lines = lines[: MAX_LINES - 1] + [f"… more: {link(more_path)}"]
    return lines


def morning_content(s: Session, now_dt: datetime) -> list[str]:
    """Everything for the morning brief (the full version is the /brief/morning page)."""
    from planner.services import emails as email_svc
    from planner.services.imports import describe_change, recent_changes

    from planner.secretary.actions import pending
    from planner.services.pipeline import overdue_waiting
    from planner.services.topics import waiting_count

    d = local_date(now_dt)
    lines = [f"☀️ {_day_label(d)}"]
    # 1. what needs you today
    mails = email_svc.important_since(s, now_dt - timedelta(days=1))
    if mails:
        tag = f"[{mails[0].account}] " if mails[0].account else ""
        lines.append(f"✉️ {len(mails)} email(s) to act on: {tag}{mails[0].summary[:60]}")
    soon = list(s.scalars(select(Task).where(Task.status == "open", Task.source.in_(["manual", "moodle", "email", "apple"]),
                                             Task.deadline.is_not(None), Task.deadline < now_dt + timedelta(hours=48))
                          .order_by(Task.deadline).limit(3)))
    for t in soon:
        lines.append(f"⏰ {t.title} — {WEEKDAYS_FULL[local_date(t.deadline).weekday()][:3]}")
    for e in [e for e in planning.fixed_events(s, day_start(d), day_end(d)) if planning.event_kind(e) == "personal"][:2]:
        lines.append(f"📍 {fmt_hhmm(e.start)} {e.title[:40]}")
    for w in overdue_waiting(s, d)[:2]:
        lines.append(f"⏳ No reply from {w.who} about “{w.what[:40]}” for {(d - w.since).days} d — follow up?")
    n_ask, n_topics = len(pending(s)), waiting_count(s)
    if n_ask:
        lines.append(f"❔ {n_ask} proposal(s) waiting for your yes/no: {link('/')}")
    if n_topics:
        lines.append(f"🧾 {n_topics} exam topic(s) waiting for your verification / rating: {link('/exams')}")
    from planner.services import garmin

    lighter = garmin.lighter_day(s)
    if lighter:
        lines.append(f"🔋 {lighter} {link('/overwhelmed')}")
    # 2. today's plan
    g = garmin.brief_line(s)
    if g:
        lines.append(g)
    classes = [e for e in planning.fixed_events(s, day_start(d), day_end(d)) if planning.event_kind(e) in ("class", "exam")]
    if classes:
        lines.append("🏫 " + " · ".join(f"{fmt_hhmm(e.start)} {e.title.split(':')[0][:22]}{' (' + e.location[:14] + ')' if e.location else ''}"
                                        for e in classes[:4]))
    blocks = [b for b in _todays_blocks(s, d) if b.result is None]
    for b in blocks[:3]:
        lines.append(f"▶ {fmt_hhmm(b.start)} {b.title} — 👉 {b.tiny_step or 'open what you need'}")
    # 3. heads-up for the week
    ex = s.scalars(select(Exam).where(Exam.status == "confirmed", Exam.date > now_dt).order_by(Exam.date)).first()
    if ex:
        lines.append(f"📝 {ex.title} in {(local_date(ex.date) - d).days} d")
    for c in recent_changes(s, days=1)[:2]:
        lines.append(f"🔄 ADE: {describe_change(c)}")
    moodle = list(s.scalars(select(Task).where(Task.source == "moodle", Task.created_at >= now_dt - timedelta(days=1))))
    if moodle:
        lines.append(f"🎓 New from Moodle: {', '.join(t.title for t in moodle[:2])}")
    ifs = planning.active_if_then(s, week_start(d))
    if ifs:
        lines.append(f"🔁 {ifs[0].text()}")
    from planner.terminal import crunch

    c = crunch.latest(s, "daily", d)
    if c and c.status == "ok" and crunch.teaser(c.markdown):
        lines.append(f"📈 Markets: {crunch.teaser(c.markdown)} · full crunch: {link('/crunch')}")
    from planner.terminal import jobs

    job_line = jobs.brief_line(s, now_dt)
    if job_line:
        lines.append(job_line)
    return lines


def morning_brief(s: Session, now_dt: datetime) -> Message | None:
    """None when there is nothing to say (no block, deadline, class or exam): no useless message."""
    lines = morning_content(s, now_dt)
    if len(lines) <= 1:
        return None
    d = local_date(now_dt)
    return Message("morning", "\n".join(_cap(lines, "/brief/morning")), link("/brief/morning"), f"morning:{d.isoformat()}")


def afternoon_content(s: Session, now_dt: datetime) -> list[str]:
    from planner.engine.campus import library_windows

    d = local_date(now_dt)
    blocks = _todays_blocks(s, d)
    past = [b for b in blocks if b.start < now_dt]
    started = [b for b in past if b.started_at or b.result in ("done", "half")]
    tonight = [b for b in blocks if b.start >= now_dt and b.result is None]
    lines = [f"🕓 Afternoon check — {_day_label(d)}"]
    if past:
        lines.append(f"So far: {len(started)}/{len(past)} block(s) started")
    if tonight:
        lines.append("Tonight: " + " · ".join(f"{fmt_hhmm(b.start)} {b.title[:28]}" for b in tonight[:3]))
        lines.append(f"👉 First: {tonight[0].tiny_step or 'open what you need'}")
    else:
        lines.append("Nothing planned tonight. 🌿")
    new = list(s.scalars(select(Task).where(Task.created_at >= day_start(d), Task.source.in_(["manual", "moodle", "email", "apple"]))))
    if new:
        lines.append(f"New today: {', '.join(t.title for t in new[:3])}")
    lib = [w for w in library_windows(planning.all_busy(s, [d])) if w.end > now_dt]
    if lib:
        lines.append(f"📚 Classes end early — stay 1 more hour at the library? {link('/now?minutes=60')}")
    return lines


def afternoon_check(s: Session, now_dt: datetime) -> Message | None:
    d = local_date(now_dt)
    if not _todays_blocks(s, d):
        return None
    return Message("afternoon", "\n".join(_cap(afternoon_content(s, now_dt), "/brief/afternoon")), link("/brief/afternoon"),
                   f"afternoon:{d.isoformat()}")


def ade_alert(changes: list, has_conflict: bool) -> Message:
    from planner.services.imports import describe_change

    lines = ["🔄 Your timetable changed:"] + [f"• {describe_change(c)}" for c in changes[:5]]
    if has_conflict:
        lines.append("A block now clashes — check the re-plan.")
    path = "/checkin/replan" if has_conflict else "/week"
    return Message("ade", "\n".join(lines), link(path), "ade:" + ",".join(str(c.id) for c in changes))


def catchup_brief(s: Session, now_dt: datetime) -> Message | None:
    """Short version when the morning brief is > 2 h late (the Mac was asleep).
    None if nothing is left today (no point in a message)."""
    d = local_date(now_dt)
    left = [b for b in _todays_blocks(s, d) if b.end > now_dt and b.result is None]
    if left:
        nxt = left[0]
        text = (
            f"☀️ Catch-up: {len(left)} block(s) left today · next {fmt_hhmm(nxt.start)} {nxt.title}\n"
            f"👉 {nxt.tiny_step or 'Open what you need.'}"
        )
    else:
        return None
    # Same dedupe key as the morning brief: you get one OR the other, never both.
    return Message("catchup", text, link("/"), f"morning:{d.isoformat()}")


def block_nudge(b: Block, now_dt: datetime, attempt: int = 1, never_miss_twice: bool = False,
                reward: str = "", body_double: str = "") -> Message:
    """Ping #1 before the block, ping #2 (shorter) if you haven't pressed Started."""
    local_start = to_local(b.start)
    if attempt >= 2:
        head = f"⏰ Still there? {b.title} — just the tiny step, 5 minutes."
    elif now_dt > b.start:
        left = int((b.end - now_dt).total_seconds() // 60)
        head = f"⏰ {b.title} started at {fmt_hhmm(b.start)} — {left} min left, even 10 count."
    else:
        head = f"⏰ {fmt_hhmm(b.start)} {b.title} ({fmt_minutes(b.minutes)})"
    lines = [head, f"👉 {b.tiny_step or 'Open what you need.'}"]
    if never_miss_twice and attempt == 1:
        lines.append("🔁 Last one was skipped — never miss twice. The tiny version counts.")
    if reward:
        lines.append(f"🎧 Unlocked: {reward}")
    if body_double:
        lines.append(f"👥 Body double: {body_double}")
    key = f"nudge:{b.id}:{local_start.strftime('%Y-%m-%dT%H:%M')}:{attempt}"  # a moved block gets new nudges
    return Message("nudge", "\n".join(lines), link(f"/blocks/{b.id}"), key)


def night_debrief(s: Session, d: date) -> Message:
    from planner.secretary import actions

    blocks = _todays_blocks(s, d)
    pending = [b for b in blocks if b.result is None]
    text = (
        f"🌙 Check-in for {_day_label(d)}: {len(pending)} block(s) to mark (✅ / 🟡 / ❌).\n"
        "2 minutes, then approve the re-plan."
    )
    done = [a for a in actions.since(s, day_start(d)) if a.status == "done"]
    waiting = actions.pending(s)
    if done:
        text += f"\n🤖 Secretary did {len(done)} thing(s) today (undo: {link('/secretary')})"
    if waiting:
        text += f"\n🙋 {len(waiting)} suggestion(s) wait for your tap"
    nxt = s.scalars(select(Block).where(Block.state == "approved", Block.start > day_end(d), Block.result.is_(None))
                    .order_by(Block.start)).first()
    if nxt:
        text += f"\nTomorrow: {fmt_hhmm(nxt.start)} {nxt.title} — leave it open on your desk."
    from planner.services import resources

    rod = resources.resource_of_the_day(s, d)
    if rod:
        text += f"\n{rod}"
    return Message("debrief", text, link(f"/checkin?day={d.isoformat()}"), f"debrief:{d.isoformat()}")


def daily_digest(s: Session, d: date) -> Message:
    """Evening email to yourself: today in numbers + what's waiting (backup of the phone messages)."""
    from planner.secretary import actions
    from planner.services import emails as email_svc

    blocks = _todays_blocks(s, d)
    done = [b for b in blocks if b.result in ("done", "half")]
    lines = [f"📬 Atlas digest — {_day_label(d)}", f"Blocks: {len(done)}/{len(blocks)} started or done"]
    lines += [f"• {b.title}: {b.result or 'not checked in'}" for b in blocks[:8]]
    acts = [a for a in actions.since(s, day_start(d)) if a.status == "done"]
    if acts:
        lines.append("Secretary: " + "; ".join(a.title for a in acts[:6]))
    waiting = actions.pending(s)
    if waiting:
        lines.append(f"Waiting for you: {len(waiting)} suggestion(s)")
    inbox = email_svc.inbox(s)
    if inbox:
        per = Counter(e.account or "mail" for e in inbox)
        lines.append(f"Email inbox: {len(inbox)} to look at ({', '.join(f'{k} {v}' for k, v in per.items())})")
    return Message("digest", "\n".join(lines), link("/inbox"), f"digest:{d.isoformat()}")


def weekly_summary(s: Session, ws: date) -> Message:
    from planner.services.stats import week_stats

    st = week_stats(s, ws)
    rate = f"{st.start_rate:.0%}" if st.start_rate is not None else "—"
    text = (f"📊 Week of {ws:%d/%m}: start rate {rate}, {st.results['done']} done, "
            f"{st.actual_minutes // 60} h {st.actual_minutes % 60:02d} of real work. Sunday review: {link('/review')}")
    return Message("weekly", text, link("/review"), f"weekly:{ws.isoformat()}")


def leave_by(title: str, location: str, start: datetime, leave_at: datetime, travel_min: int) -> Message:
    return Message("leave", f"🚶 Leave by {fmt_hhmm(leave_at)} for {title[:40]} at {fmt_hhmm(start)} ({location[:30]}, {travel_min} min)",
                   link("/"), f"leave:{title[:40]}:{start.isoformat()}")


def arrived_home(s: Session, now_dt: datetime) -> Message:
    """iOS Shortcut "arrive home" -> the tiny step of the next block (or a gentle nothing-planned)."""
    nxt = s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None), Block.end > now_dt,
                                        Block.start < day_end(local_date(now_dt))).order_by(Block.start)).first()
    if nxt:
        text = f"🏠 Home. Next: {fmt_hhmm(nxt.start)} {nxt.title}\n👉 {nxt.tiny_step or 'Open what you need.'} — just 2 minutes."
        where = link(f"/blocks/{nxt.id}")
    else:
        text, where = "🏠 Home. Nothing planned tonight — rest is part of the plan.", link("/")
    return Message("home", text, where, f"home:{to_local(now_dt):%Y-%m-%dT%H}")


def accountability(s: Session, ws: date) -> Message:
    """Weekly message to a friend: numbers only, no link into your app."""
    from planner.services.stats import week_stats

    st = week_stats(s, ws)
    rate = f"{st.start_rate:.0%}" if st.start_rate is not None else "—"
    text = (f"📣 Week of {ws:%d/%m}: started {st.results['done'] + st.results['half']} of {st.checked} blocks ({rate}), "
            f"{st.actual_minutes // 60} h {st.actual_minutes % 60:02d} of real work.")
    return Message("accountability", text, "", f"accountability:{ws.isoformat()}")
