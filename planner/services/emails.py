"""Email: every mail is read (read-only) and stored with its cleaned text; the allow-list only
decides what is triaged into the Inbox (action / deadline / info / ignore -> summary -> convert).

Nothing is ever sent or changed in your mailbox. Each email is processed once (by Message-ID).
Mails from senders that aren't allow-listed are stored (Claude may read them, see
services/mailstore.py) but stay out of the Inbox, the optional LLM and the topic pass.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.ingest.email_imap import MailError, RawMail, fetch_recent, fetch_sent
from planner.llm import features as llm
from planner.models import EmailItem, Exam
from planner.quick_capture import parse_quick
from planner.secretary.classify import allowed_sender, mentions_exam, triage_email
from planner.services import catalog, planning
from planner.services.actionlog import log
from planner.subjects import load_rules
from planner.timeutil import local_date, local_dt, now, today


@dataclass
class EmailResult:
    ok: bool = True
    message: str = ""
    new: int = 0
    skipped: int = 0

    def summary(self) -> str:
        return f"email: {self.message}" if self.message else f"email: {self.new} new, {self.skipped} skipped"


PASSES = ("triage", "topics", "followups")
FIRST_READ_DAYS = 14
MAX_PER_RUN = 200  # per mailbox; the rest is read by the next ticks


def _since(s: Session, label: str):
    """Since the last complete read (one day of overlap: IMAP SINCE is by day), first time 14 days."""
    from datetime import date

    last = settings.get_kv(s, f"email_last_read:{label}")
    return date.fromisoformat(last) - timedelta(days=1) if last else today() - timedelta(days=FIRST_READ_DAYS)


def configured() -> bool:
    return bool(config.email_accounts())


def account_settings(s: Session, acct: dict) -> dict:
    """One mailbox's switches (Secretary page). Defaults: exam topics only on school accounts;
    triage and follow-ups (Sent folder) on all."""
    school = acct["role"] == "school"
    c = {"on": True, "allow": settings.get(s, "email_allow") if school else [], "keywords": [],
         "days": int(settings.get(s, "email_days")),
         "passes": list(PASSES) if school else ["triage", "followups"], "claude_reads": "all"}
    c.update(settings.get(s, "email_accounts").get(acct["label"], {}))
    return c


def _wanted(c: dict, sender: str, subject: str) -> bool:
    """Allow-listed sender, or a keyword in the subject. Anything else is never downloaded."""
    return allowed_sender(sender, c["allow"]) or any(k.lower() in (subject or "").lower() for k in c["keywords"] if k)


def known(s: Session, message_id: str) -> bool:
    return bool(s.scalars(select(EmailItem.id).where(EmailItem.message_id == message_id)).first())


def process(s: Session, mails: list[RawMail], now_dt: datetime | None = None,
            account: str = "", cfg: dict | None = None) -> int:
    """Store new mails of one account; triage the allow-listed ones. Returns how many were triaged."""
    from planner.ingest import newsletters
    from planner.services import mailstore

    now_dt = now_dt or now()
    rules = load_rules()
    c = cfg or {"allow": settings.get(s, "email_allow") or [], "keywords": [], "passes": list(PASSES)}
    n = 0
    for m in mails:
        # Message-IDs are unique across accounts: a copy in a second mailbox is skipped
        if known(s, m.message_id):
            continue
        wanted = _wanted(c, m.sender, m.subject)
        triage = triage_email(m.subject, m.text)
        cap = parse_quick(f"{m.subject} {m.text[:300]}", local_date(now_dt), rules)
        deadline = cap.deadline if "deadline" in " ".join(cap.found) else None
        item = EmailItem(message_id=m.message_id, account=account, received_at=m.received_at, sender=m.sender[:200],
                         subject=m.subject[:300], snippet=m.text[:1000], triage=triage, summary=m.subject[:200],
                         deadline=deadline, subject_tag=rules.subject(m.subject) if rules.subject(m.subject) != "Autre" else "",
                         body=m.body or m.text, attachments=list(m.attachments or []),
                         claude_can_read=mailstore.default_can_read(s, account, m.sender))
        cat = newsletters.classify(settings.get(s, "newsletter_senders") or {}, mailstore.address(m.sender),
                                   m.sender, m.subject, m.list_headers)
        if cat:  # kept 30 days for the tech brief; never in the Inbox / Desk / feed
            item.triage, item.category, item.status = "newsletter", cat, "ignored"
            s.add(item)
            continue
        if not wanted:  # stored for Claude, not in the Inbox, never sent to the optional LLM
            item.status = "ignored"
            s.add(item)
            continue
        if settings.get(s, "email_llm"):
            out = llm.summarize_email(m.subject, m.text)
            if out:
                item.summary = out["title"] or item.summary
                item.est_minutes = out["est_minutes"]
                item.subject_tag = out["subject"] or item.subject_tag
                if out["deadline"]:
                    item.deadline = local_dt(out["deadline"], time(23, 59))
                if out["is_actionable"] and triage == "info":
                    item.triage = "action"
        item.exam_hint = _exam_hint(s, m, item.deadline)
        if "triage" not in c["passes"]:
            item.status = "ignored"  # kept only for the topic pass, not shown in the inbox
        s.add(item)
        n += 1
        if "topics" in c["passes"]:
            # Exam topics listed in the mail -> proposals you verify and rate (Exams page, /topics)
            from planner.services import topics

            topics.from_text(s, item.subject_tag, m.subject, m.text[:1500], item.deadline, "email",
                             use_llm=bool(settings.get(s, "email_llm")))
    s.flush()
    return n


def _exam_hint(s: Session, m: RawMail, when: datetime | None) -> dict:
    """The email talks about a DS / exam on a date that isn't in your timetable -> suggest adding it."""
    if when is None or not mentions_exam(m.subject, m.text):
        return {}
    d = local_date(when)
    lo, hi = local_dt(d, time(0, 0)), local_dt(d, time(23, 59))
    if s.scalars(select(Exam.id).where(Exam.date >= lo, Exam.date <= hi, Exam.status != "ignored")).first():
        return {}
    return {"title": m.subject[:120], "date": d.isoformat()}


def refresh(s: Session, connect=None) -> EmailResult:
    """Read every account that is on, in parallel. One failing account never stops the others."""
    if not configured():
        return EmailResult(False, "no account in .env (EMAIL_1_USER / EMAIL_1_PASSWORD, docs/guide.md §4)")
    if not settings.get(s, "email_enabled"):
        return EmailResult(False, "email is turned off in Settings")
    todo = [(a, c) for a in config.email_accounts() if (c := account_settings(s, a))["on"]]
    if not todo:
        return EmailResult(False, "every account is turned off on the Secretary page")
    from planner.services import followups

    kw = {"connect": connect} if connect else {}
    watch = {a["label"]: followups.watched_ids(s, a["label"]) for a, _ in todo}

    ids = set(s.scalars(select(EmailItem.message_id)))  # read here: the fetch threads never touch the DB
    since = {a["label"]: _since(s, a["label"]) for a, _ in todo}

    def fetch(a: dict, c: dict):
        try:
            got = fetch_recent(a["host"], a["user"], a["password"], a["folder"], since[a["label"]],
                               ids.__contains__, cap=MAX_PER_RUN, **kw)
        except MailError as exc:
            return ([], 0), None, str(exc)
        sent = None
        if "followups" in c["passes"]:
            try:
                sent = fetch_sent(a["host"], a["user"], a["password"], followups.SENT_DAYS, watch[a["label"]], **kw)
            except Exception as exc:  # the inbox worked: a Sent-folder problem only skips follow-ups this time
                sent = str(exc)[:80] or type(exc).__name__
        return got, sent, ""

    with ThreadPoolExecutor(max_workers=len(todo)) as pool:  # network only; the DB work below stays on this thread
        got = list(pool.map(lambda ac: fetch(*ac), todo))
    res, parts, status = EmailResult(), [], {}
    for (a, c), ((mails, left), sent, err) in zip(todo, got):
        n = 0 if err else process(s, mails, account=a["label"], cfg=c)
        skipped = left  # not read yet: the next ticks catch up
        if not err and not left:
            settings.set_kv(s, f"email_last_read:{a['label']}", today().isoformat())
        f = followups.sync(s, a["label"], a["user"], *sent, today()) if isinstance(sent, tuple) else 0
        res.ok, res.new, res.skipped = res.ok and not err, res.new + n, res.skipped + skipped
        parts.append(f"{a['label']} ❌ {err}" if err else f"{a['label']} {n} new" + (f", {f} follow-up(s)" if f else ""))
        msg = err or f"{n} new, {len(mails)} read" + (f", {left} left for the next read" if left else "") + (f" · follow-ups skipped: {sent}" if isinstance(sent, str) else "")
        status[a["label"]] = {"at": now().isoformat(), "ok": not err, "msg": msg}
    res.message = " · ".join(parts)
    settings.set_kv(s, "email_status", status)
    return res


# Untouched mails leave the Inbox on their own (the row stays: All mail, `atlas mail list`, topics).
INBOX_DAYS = {"info": 7, "action": 14, "deadline": 14}


def in_inbox(e: EmailItem, now_dt: datetime) -> bool:
    if e.status != "new" or e.triage not in INBOX_DAYS:
        return False
    if e.triage == "deadline" and e.deadline is not None:
        return e.deadline >= now_dt - timedelta(days=1)  # stays until its deadline has passed
    got = e.received_at or e.created_at
    return got is None or got >= now_dt - timedelta(days=INBOX_DAYS[e.triage])


def inbox(s: Session, now_dt: datetime | None = None) -> list[EmailItem]:
    now_dt = now_dt or now()
    q = select(EmailItem).where(EmailItem.status == "new", EmailItem.triage.in_(list(INBOX_DAYS)))
    mails = [e for e in s.scalars(q) if in_inbox(e, now_dt)]
    old = datetime.min.replace(tzinfo=now_dt.tzinfo)
    return sorted(mails, key=lambda e: e.received_at or e.created_at or old, reverse=True)  # newest first


def important_since(s: Session, when: datetime) -> list[EmailItem]:
    q = select(EmailItem).where(EmailItem.created_at >= when, EmailItem.status == "new",
                                EmailItem.triage.in_(["action", "deadline"]))
    return list(s.scalars(q))


# ---------------------------------------------------------------- your taps
def to_task(s: Session, item_id: int, minutes: int | None = None) -> int | None:
    e = s.get(EmailItem, item_id)
    if e is None or e.status != "new":
        return None
    cat = "homework" if e.subject_tag else "admin"
    t = catalog.add_task(s, e.summary or e.subject, e.subject_tag, cat, e.deadline, minutes or e.est_minutes,
                         3 if e.deadline else 2)
    t.source, t.source_ref = "email", e.message_id[:120]
    e.status = "task"
    log(s, "email_to_task", {"email": e.id, "task_id": t.id})
    return t.id


def to_event(s: Session, item_id: int, start: datetime, minutes: int) -> None:
    e = s.get(EmailItem, item_id)
    if e and e.status == "new":
        planning.add_fixed_event(s, e.summary or e.subject, start, start + timedelta(minutes=minutes))
        e.status = "event"


def to_reminder(s: Session, item_id: int, store) -> str:
    """A reminder in your Atlas list (Apple), due at the email's deadline."""
    from planner.sync.base import REMINDER, ItemSpec

    e = s.get(EmailItem, item_id)
    if e is None or e.status != "new":
        return "Already handled."
    if store is None or not store.status()[0]:
        return "Apple isn't connected — make it a task instead."
    name = settings.get(s, "apple_list_name")
    store.ensure_list(REMINDER, name)
    store.create(REMINDER, name, ItemSpec(e.summary or e.subject, due=e.deadline, notes=f"From: {e.sender}"))
    e.status = "reminder"
    log(s, "email_to_reminder", {"email": e.id})
    return "Reminder added to your Atlas list."


def restore(s: Session, item_id: int) -> EmailItem | None:
    """"Put back in Inbox": undoes Ignore / → Task / a wrong newsletter guess (the sender is then remembered as
    not a newsletter). The task or event made from it stays: drop it yourself if you don't want it."""
    from planner.services import mailstore

    e = s.get(EmailItem, item_id)
    if e is None:
        return None
    if e.triage == "newsletter":
        mailstore.set_newsletter(s, item_id, "not")
    if e.triage not in INBOX_DAYS:
        e.triage = "info"
    e.status = "new"
    if not in_inbox(e, now()):  # put back on purpose: the age limit starts again from now
        e.created_at, e.received_at = now(), now()
    log(s, "email_restore", {"email": e.id})
    return e


def ignore(s: Session, item_id: int) -> None:
    e = s.get(EmailItem, item_id)
    if e and e.status == "new":
        e.status = "ignored"


def add_exam_from_hint(s: Session, item_id: int, start_time: time = time(8, 0), minutes: int = 120) -> int | None:
    e = s.get(EmailItem, item_id)
    if e is None or not e.exam_hint:
        return None
    start = local_dt(datetime.fromisoformat(e.exam_hint["date"]).date(), start_time)
    ex = catalog.add_manual_exam(s, e.exam_hint["title"], e.subject_tag, start, start + timedelta(minutes=minutes))
    e.exam_hint = {}
    return ex.id


# ---------------------------------------------------------------- reply drafts (never sent by the app)
FALLBACK_DRAFT = ("Bonjour,\n\nMerci pour votre message concernant « {subject} ». "
                  "C'est noté, je m'en occupe et je reviens vers vous si besoin.\n\nBien cordialement,\n")


def reply_draft(s: Session, item_id: int) -> tuple[str, bool]:
    """(draft text, from_llm). You copy it into your mail app yourself: nothing is ever sent from here."""
    from planner.llm.adapter import ask_text, enabled

    item = s.get(EmailItem, item_id)
    if item is None:
        return "", False
    if enabled() and settings.get(s, "email_llm"):
        text = ask_text("Write a short, polite reply in the email's language (max 6 lines, no subject line, "
                        "no promises of dates that are not in the email) to:\n"
                        f"Subject: {item.subject}\n\n{item.snippet[:1000]}", max_chars=800)
        if text:
            return text, True
    return FALLBACK_DRAFT.format(subject=item.subject), False
