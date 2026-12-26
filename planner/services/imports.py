"""Import calendar feeds into the `event` table (+ detect exams).

Upsert rules (per source):
- new UID              -> added
- same UID, changed    -> updated (time, room, title…)
- UID missing from the feed (inside the import window) -> marked 'cancelled'
  (never deleted — Phase 3 uses this history for "ADE changed" alerts)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.ingest.ics_common import FetchError, RawEvent, parse_ics
from planner.models import Block, Event, EventChange, Exam, ImportRun
from planner.services.actionlog import log
from planner.subjects import UNKNOWN_SUBJECT, SubjectRules, load_rules
from planner.timeutil import day_end, day_start, local_date, now, today


@dataclass
class ImportResult:
    source: str
    ok: bool = True
    added: int = 0
    updated: int = 0
    cancelled: int = 0
    exams_detected: int = 0
    message: str = ""
    unknown_titles: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if not self.ok:
            return f"{self.source}: ❌ {self.message}"
        extra = f", {self.exams_detected} possible exam(s)" if self.exams_detected else ""
        note = f" — {self.message}" if self.message else ""
        return f"{self.source}: +{self.added} new, {self.updated} changed, {self.cancelled} cancelled{extra}{note}"


def upsert_events(
    s: Session,
    source: str,
    raw: list[RawEvent],
    window_start: date,
    window_end: date,
    rules: SubjectRules,
    uid_prefix: str = "",
) -> ImportResult:
    res = ImportResult(source=source)
    existing = {
        e.uid: e
        for e in s.scalars(select(Event).where(Event.source == source, Event.uid.like(f"{uid_prefix}%")))
    }
    seen: set[str] = set()
    unknown: set[str] = set()
    track = source == "ade" and bool(existing)  # first import: everything is "new", no alerts
    alert_until = now() + timedelta(days=int(settings.get(s, "ade_alert_days")))

    for r in raw:
        if rules.ignored(r.title):
            continue
        uid = f"{uid_prefix}{r.uid}"
        if uid in seen:
            continue
        seen.add(uid)
        subject = rules.subject(r.title)
        if subject == UNKNOWN_SUBJECT and source == "ade":
            unknown.add(r.title)
        is_exam = rules.is_exam(r.title)
        kind = rules.kind(r.title) if source == "ade" else ("exam" if is_exam else "personal")
        ev = existing.get(uid)
        if ev is None:
            ev = Event(source=source, uid=uid)
            s.add(ev)
            res.added += 1
            if track and now() < r.start < alert_until:
                _record_change(s, "added", ev, r.title, None, r.start, "", r.location)
        elif ev.raw_hash == r.raw_hash and ev.status in ("active", "skipped") and (ev.subject, ev.kind, ev.is_exam) == (subject, kind, is_exam):
            continue  # nothing changed (a new subjects.yaml rule still updates the subject)
        else:
            res.updated += 1
            if track and (now() < r.start < alert_until or now() < ev.start < alert_until):
                if ev.status == "cancelled":
                    _record_change(s, "added", ev, r.title, None, r.start, "", r.location)
                elif ev.start != r.start or ev.end != r.end:
                    _record_change(s, "moved", ev, r.title, ev.start, r.start, ev.location, r.location, r.end)
                elif (ev.location or "") != (r.location or ""):
                    _record_change(s, "room", ev, r.title, ev.start, r.start, ev.location, r.location)
        status = "skipped" if ev.status == "skipped" and ev.start == r.start else "active"  # a moved class is back
        ev.title, ev.subject, ev.kind = r.title, subject, kind
        ev.start, ev.end, ev.location, ev.description = r.start, r.end, r.location, r.description
        ev.all_day, ev.is_fixed, ev.is_exam = r.all_day, not r.all_day, is_exam
        ev.raw_hash, ev.status, ev.updated_at = r.raw_hash, status, now()
        if is_exam:
            s.flush()  # get ev.id
            exam = s.scalars(select(Exam).where(Exam.event_id == ev.id)).first()
            if exam is None:
                s.add(Exam(event_id=ev.id, title=r.title, subject=subject, date=r.start, status="pending"))
                res.exams_detected += 1
            else:
                exam.date, exam.title = r.start, r.title

    lo, hi = day_start(window_start), day_end(window_end)
    for uid, ev in existing.items():
        if uid not in seen and ev.status == "active" and lo <= ev.start < hi:
            ev.status = "cancelled"
            res.cancelled += 1
            if track and now() < ev.start < alert_until and not rules.ignored(ev.title):  # you chose to ignore it: no alert
                _record_change(s, "cancelled", ev, ev.title, ev.start, None, ev.location, "")

    res.unknown_titles = sorted(unknown)
    return res


def _record_change(s: Session, change: str, ev: Event, title: str, old_start, new_start, old_loc: str, new_loc: str,
                   new_end=None) -> None:
    """Remember a timetable change (-> ADE alert). For a moved/added class: which of your
    approved blocks now collide with it."""
    conflicts = []
    if new_start is not None:
        end = new_end or (new_start + (ev.end - ev.start if ev.end and ev.start else timedelta(hours=1)))
        q = select(Block).where(Block.state == "approved", Block.result.is_(None), Block.start < end, Block.end > new_start)
        conflicts = [b.title for b in s.scalars(q)]
    s.flush()
    s.add(EventChange(source="ade", event_id=ev.id, change=change, title=title, old_start=old_start, new_start=new_start,
                      old_location=old_loc or "", new_location=new_loc or "", conflicts=conflicts))


def recent_changes(s: Session, days: int = 2) -> list[EventChange]:
    since = now() - timedelta(days=days)
    return list(s.scalars(select(EventChange).where(EventChange.detected_at >= since).order_by(EventChange.id)))


def describe_change(c: EventChange) -> str:
    from planner.timeutil import fmt_dt, fmt_hhmm, local_date

    if c.change == "moved":
        same_day = c.old_start and c.new_start and local_date(c.old_start) == local_date(c.new_start)
        txt = f"{c.title}: {fmt_dt(c.old_start)} → {fmt_hhmm(c.new_start) if same_day else fmt_dt(c.new_start)}"
    elif c.change == "cancelled":
        txt = f"{c.title} {fmt_dt(c.old_start)}: cancelled (free time!)"
    elif c.change == "room":
        txt = f"{c.title} {fmt_dt(c.new_start)}: room {c.old_location or '?'} → {c.new_location}"
    else:
        txt = f"New: {c.title} {fmt_dt(c.new_start)}"
    if c.conflicts:
        txt += f" ⚠️ clashes with {', '.join(c.conflicts[:2])}"
    return txt


def import_window(s: Session, day: date | None = None) -> tuple[date, date]:
    t = day or today()
    return t - timedelta(days=settings.get(s, "import_days_back")), t + timedelta(days=settings.get(s, "import_days_ahead"))


def import_ics_bytes(s: Session, source: str, data: bytes, uid_prefix: str = "", note: str = "",
                     day: date | None = None) -> ImportResult:
    """Parse + upsert + record the run. Never raises on bad data: returns ok=False. `day` = the import window
    is around this day instead of today (demo data)."""
    start, end = import_window(s, day)
    try:
        raw = parse_ics(data, start, end)
        res = upsert_events(s, source, raw, start, end, load_rules(), uid_prefix)
        res.message = note
    except FetchError as exc:
        res = ImportResult(source=source, ok=False, message=str(exc))
    s.add(
        ImportRun(
            source=source, ok=res.ok, added=res.added, updated=res.updated, cancelled=res.cancelled, message=res.message
        )
    )
    if res.ok and (res.added or res.updated or res.cancelled):
        log(s, f"import_{source}", {"added": res.added, "updated": res.updated, "cancelled": res.cancelled}, "secretary")
    return res


def import_ade(s: Session) -> ImportResult:
    from planner.ingest.ade import fetch_ade

    if not settings.get(s, "ade_enabled"):
        return ImportResult("ade", ok=False, message="ADE import is turned off in Settings")
    try:
        data, note = fetch_ade()
    except (ValueError, FetchError) as exc:
        res = ImportResult("ade", ok=False, message=str(exc))
        s.add(ImportRun(source="ade", ok=False, message=res.message))
        return res
    return import_ics_bytes(s, "ade", data, note="" if note == "downloaded" else note)


def import_personal(s: Session) -> list[ImportResult]:
    from planner.ingest.personal_cal import fetch_personal

    if not settings.get(s, "personal_cal_enabled"):
        return [ImportResult("personal", ok=False, message="personal calendars are turned off in Settings")]
    try:
        feeds = fetch_personal()
    except FetchError as exc:
        return [ImportResult("personal", ok=False, message=str(exc))]
    return [
        import_ics_bytes(s, "personal", data, uid_prefix=f"{fid}:", note="" if note == "downloaded" else note)
        for fid, data, note in feeds
    ]


def unknown_ade_titles(s: Session, limit: int = 30) -> list[str]:
    """Distinct ADE titles that matched no subject rule (to improve config/subjects.yaml)."""
    rows = s.scalars(
        select(Event.title).where(Event.source == "ade", Event.subject == UNKNOWN_SUBJECT, Event.status == "active").distinct()
    )
    return sorted(rows)[:limit]


def reclassify_all(s: Session) -> int:
    """Re-apply subject/exam rules to all stored events (after editing subjects.yaml)."""
    rules = load_rules()
    n = 0
    for ev in s.scalars(select(Event).where(Event.source.in_(["ade", "personal", "demo"]))):
        subj = rules.subject(ev.title)
        kind = rules.kind(ev.title) if ev.source == "ade" else ev.kind
        if subj != ev.subject or kind != ev.kind:
            ev.subject, ev.kind = subj, kind
            n += 1
    return n


def last_runs(s: Session, limit: int = 10) -> list[ImportRun]:
    return list(s.scalars(select(ImportRun).order_by(ImportRun.ts.desc(), ImportRun.id.desc()).limit(limit)))


# ---------------------------------------------------------------------------
# Moodle (Phase 3): "due" items -> homework tasks (through the secretary)
# ---------------------------------------------------------------------------
def import_moodle(s: Session, data: bytes | None = None) -> ImportResult:
    """Moodle calendar export -> one homework task per thing that is due.

    At autonomy level 1 the tasks are created automatically (they're only TASKS: the
    blocks still come through your approved plan); at level 0 they're proposed.
    A deadline that changes in Moodle updates the open task."""
    from datetime import time as _time

    from planner.config import moodle_url
    from planner.models import Task
    from planner.secretary import actions
    from planner.secretary.classify import moodle_clean_title, moodle_is_due

    res = ImportResult("moodle")
    if data is None:
        if not moodle_url():
            return ImportResult("moodle", ok=False, message="MOODLE_ICS_URL is not set in .env")
        if not settings.get(s, "moodle_enabled"):
            return ImportResult("moodle", ok=False, message="Moodle import is turned off in Settings")
        from planner.ingest.moodle import fetch_moodle

        try:
            data, note = fetch_moodle()
            res.message = note
        except (ValueError, FetchError) as exc:
            res = ImportResult("moodle", ok=False, message=str(exc))
            s.add(ImportRun(source="moodle", ok=False, message=res.message))
            return res
    start, end = today(), today() + timedelta(days=60)
    rules = load_rules()
    try:
        raw = parse_ics(data, start, end)
    except FetchError as exc:
        return ImportResult("moodle", ok=False, message=str(exc))
    from planner.services import topics

    for r in raw:
        subj = rules.subject(r.title)
        # an exam announced on Moodle with its topics in the description -> topic proposals
        topics.from_text(s, "" if subj == UNKNOWN_SUBJECT else subj, r.title, r.description or "", r.start, "moodle",
                         use_llm=bool(settings.get(s, "email_llm")))
        if not moodle_is_due(r.title):
            continue
        ref = f"moodle:{r.uid}"[:120]
        due = r.start
        if r.all_day:  # an all-day "due" item = due at the end of that day
            from planner.timeutil import local_dt

            due = local_dt(r.start.date(), _time(23, 59))
        task = s.scalars(select(Task).where(Task.source_ref == ref)).first()
        if task:
            if task.status == "open" and task.deadline != due:
                task.deadline = due
                res.updated += 1
            continue
        title = moodle_clean_title(r.title)
        a = actions.act(s, "add_task", f"Moodle: “{title}” due {local_date(due):%d/%m}",
                        {"title": title, "category": "homework", "subject": "" if subj == UNKNOWN_SUBJECT else subj,
                         "deadline": due.isoformat(), "est": 60, "priority": 3, "source": "moodle", "source_ref": ref},
                        f"moodle:{r.uid}")
        if a:
            res.added += 1
    s.add(ImportRun(source="moodle", ok=True, added=res.added, updated=res.updated, message=res.message))
    return res
