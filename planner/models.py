"""Database tables (SQLAlchemy 2.0 "declarative" style).

Why SQLAlchemy instead of raw sqlite3?
- Each table is a normal Python class with typed attributes -> autocompletion in VS Code.
- Queries are parameterised automatically (no SQL injection, no quoting bugs).
- New tables added in later phases are created automatically (`create_all`),
  and `db.py` adds new *columns* to existing tables, so you never lose data.

All datetimes are stored as UTC (see `UTCDateTime`) and come back timezone-aware.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

UTC = timezone.utc


def _utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator):
    """Stores aware datetimes as naive UTC in SQLite and returns aware UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(f"Refusing to store a naive datetime: {value!r}")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------
class Event(Base):
    """Anything already on a calendar: ADE classes, exams, personal events, manual fixed events."""

    __tablename__ = "event"
    __table_args__ = (UniqueConstraint("source", "uid", name="uq_event_source_uid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(20))  # 'ade'|'personal'|'manual'|'demo' (+'moodle','apple' later)
    uid: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(300))
    subject: Mapped[str] = mapped_column(String(80), default="")
    kind: Mapped[str] = mapped_column(String(20), default="class")  # 'CM'|'TD'|'TP'|'exam'|'class'|'personal'|'other'
    start: Mapped[datetime] = mapped_column(UTCDateTime)
    end: Mapped[datetime] = mapped_column(UTCDateTime)
    location: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    all_day: Mapped[bool] = mapped_column(Boolean, default=False)
    is_fixed: Mapped[bool] = mapped_column(Boolean, default=True)
    is_exam: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_hash: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(12), default="active")  # 'active'|'cancelled'
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


class EnergyWindow(Base):
    """A weekly window when you can do flexible work, tagged with your energy level."""

    __tablename__ = "energy_window"

    id: Mapped[int] = mapped_column(primary_key=True)
    weekday: Mapped[int] = mapped_column(Integer)  # 0=Mon … 6=Sun
    start_time: Mapped[str] = mapped_column(String(5))  # 'HH:MM'
    end_time: Mapped[str] = mapped_column(String(5))
    level: Mapped[str] = mapped_column(String(10), default="medium")  # 'high'|'medium'|'low'


class RecurringSlot(Base):
    """Weekly slots you set once.

    kind='protected' -> pinned personal time (date night, family call): FIXED, never moved.
    kind='backlog'   -> backlog-killer slot (C++, permis code, books…): a flexible
                        block proposed at exactly this time every week.
    """

    __tablename__ = "recurring_slot"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    title: Mapped[str] = mapped_column(String(200))
    weekday: Mapped[int] = mapped_column(Integer)
    start_time: Mapped[str] = mapped_column(String(5))
    duration_min: Mapped[int] = mapped_column(Integer, default=30)
    tiny_step: Mapped[str] = mapped_column(String(300), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# ---------------------------------------------------------------------------
# Work
# ---------------------------------------------------------------------------
class Task(Base):
    """A piece of flexible work. Revision sessions, course modules, gym sessions
    and backlog slots are also stored as tasks so they share the same
    check-in / carry-over rules."""

    __tablename__ = "task"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    subject: Mapped[str] = mapped_column(String(80), default="")
    # 'homework'|'revision'|'project'|'course'|'gym'|'backlog'|'admin'|'personal'|'other'
    category: Mapped[str] = mapped_column(String(20), default="other")
    deadline: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    base_priority: Mapped[int] = mapped_column(Integer, default=2)  # 1=low … 4=critical
    est_minutes: Mapped[int] = mapped_column(Integer, default=60)
    est_source: Mapped[str] = mapped_column(String(10), default="")  # '' = you typed it | 'heuristic' | 'ai'
    remaining_minutes: Mapped[int] = mapped_column(Integer, default=60)
    carry_count: Mapped[int] = mapped_column(Integer, default=0)
    decided_at_carry: Mapped[int] = mapped_column(Integer, default=0)  # anti-snowball bookkeeping
    needs_decision: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), default="open")  # 'open'|'done'|'dropped'|'missed'
    source: Mapped[str] = mapped_column(String(20), default="manual")  # 'manual'|'course'|'exam'|'gym'|'backlog'|…
    source_ref: Mapped[str] = mapped_column(String(120), default="")  # e.g. 'topic:3:2' (idempotency key)
    goal_tag: Mapped[str] = mapped_column(String(80), default="")
    tiny_step: Mapped[str] = mapped_column(String(300), default="")
    low_energy_version: Mapped[str] = mapped_column(String(300), default="")
    committed: Mapped[bool] = mapped_column(Boolean, default=False)  # "big rock" of the week
    preferred_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # revision target day
    exact_start: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # backlog slot time
    week_start: Mapped[date | None] = mapped_column(Date, nullable=True)  # set for week-bound tasks (gym, backlog)
    not_before: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # e.g. course follow-up after class
    course_id: Mapped[int | None] = mapped_column(ForeignKey("course.id"), nullable=True)
    module_id: Mapped[int | None] = mapped_column(ForeignKey("module.id"), nullable=True)
    exam_id: Mapped[int | None] = mapped_column(ForeignKey("exam.id"), nullable=True)
    topic_id: Mapped[int | None] = mapped_column(ForeignKey("topic.id"), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    blocks: Mapped[list["Block"]] = relationship(back_populates="task", cascade="all, delete-orphan")


class Block(Base):
    """A time block in the plan. Proposed first; only 'approved' blocks are real."""

    __tablename__ = "block"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("task.id"))
    start: Mapped[datetime] = mapped_column(UTCDateTime)
    end: Mapped[datetime] = mapped_column(UTCDateTime)
    # 'proposed' | 'approved' | 'dropped' (you dropped it) | 'removed' (a re-plan you approved removed it)
    state: Mapped[str] = mapped_column(String(10), default="proposed")
    locked: Mapped[bool] = mapped_column(Boolean, default=False)  # you accepted/moved it -> "Regenerate" keeps it
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)  # you chose this time -> re-plans never push it out
    kind: Mapped[str] = mapped_column(String(20), default="task")
    title: Mapped[str] = mapped_column(String(300), default="")
    tiny_step: Mapped[str] = mapped_column(String(300), default="")
    energy: Mapped[str] = mapped_column(String(10), default="")
    score: Mapped[float] = mapped_column(Float, default=0.0)
    result: Mapped[str | None] = mapped_column(String(10), nullable=True)  # 'done'|'half'|'missed'|'dropped'
    actual_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fraction_left: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # "✅ Started" pressed
    snoozed_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # "⏰ 10 min" pressed
    skip_reason: Mapped[str] = mapped_column(String(300), default="")  # "❌ Not today" + why
    nudges_sent: Mapped[int] = mapped_column(Integer, default=0)  # capped at 2 per block
    focus_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # focus timer running since
    focus_seconds: Mapped[int] = mapped_column(Integer, default=0)  # focus time already counted (pauses)
    check_in_response: Mapped[str] = mapped_column(String(300), default="")
    confidence_rating: Mapped[int | None] = mapped_column(Integer, nullable=True)  # revision: 1–5 after the session
    checked_in_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    why: Mapped[str] = mapped_column(String(300), default="")  # Claude's reason for a block it planned

    task: Mapped[Task] = relationship(back_populates="blocks")

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)

    def focus_total_seconds(self, now_dt: datetime) -> int:
        """Focus timer: seconds counted so far (+ the running part, if it's running)."""
        running = (now_dt - self.focus_started_at).total_seconds() if self.focus_started_at else 0
        return int((self.focus_seconds or 0) + max(running, 0))

    @property
    def start_latency_min(self) -> int | None:
        """Minutes between the planned start and when you pressed Started (0 if early)."""
        if self.started_at is None:
            return None
        return max(int((self.started_at - self.start).total_seconds() // 60), 0)


# ---------------------------------------------------------------------------
# Exams & revision
# ---------------------------------------------------------------------------
class Exam(Base):
    __tablename__ = "exam"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("event.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    subject: Mapped[str] = mapped_column(String(80), default="")
    date: Mapped[datetime] = mapped_column(UTCDateTime)  # exam start
    coefficient: Mapped[float] = mapped_column(Float, default=1.0)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # 'pending'|'confirmed'|'ignored'

    topics: Mapped[list["Topic"]] = relationship(back_populates="exam", cascade="all, delete-orphan")

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"


class Topic(Base):
    __tablename__ = "topic"

    id: Mapped[int] = mapped_column(primary_key=True)
    exam_id: Mapped[int] = mapped_column(ForeignKey("exam.id"))
    name: Mapped[str] = mapped_column(String(200))
    confidence: Mapped[int] = mapped_column(Integer, default=3)  # 1 (lost) … 5 (solid)
    sessions_planned: Mapped[int] = mapped_column(Integer, default=0)
    sessions_done: Mapped[int] = mapped_column(Integer, default=0)
    # Topics found in emails start as 'proposed' + unrated; typed by hand = 'kept' + rated.
    status: Mapped[str] = mapped_column(String(10), default="kept")  # 'proposed'|'kept'|'rejected'
    rated: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")  # 'manual'|'email'|'moodle'|'claude'

    exam: Mapped[Exam] = relationship(back_populates="topics")

    @property
    def ready(self) -> bool:
        """Only kept AND rated topics get revision sessions."""
        return self.status == "kept" and self.rated


# ---------------------------------------------------------------------------
# Courses you add yourself
# ---------------------------------------------------------------------------
class Course(Base):
    __tablename__ = "course"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(12), default="self_paced")  # 'self_paced'|'fixed'
    # self-paced with no length: no modules / target date, a weekly time budget, you mark it done yourself
    open_ended: Mapped[bool] = mapped_column(Boolean, default=False)
    link: Mapped[str] = mapped_column(String(500), default="")
    category: Mapped[str] = mapped_column(String(40), default="")
    priority: Mapped[int] = mapped_column(Integer, default=2)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    weekly_minutes: Mapped[int] = mapped_column(Integer, default=60)
    max_session_min: Mapped[int] = mapped_column(Integer, default=45)
    preferred_slots: Mapped[list] = mapped_column(JSON, default=list)  # [{"weekday":5,"start":"09:30","end":"12:30"}]
    forbidden_slots: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(10), default="active")  # 'active'|'paused'|'queued'|'done'|'archived'
    after_course_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # start only after this course is done
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # completion log
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)

    modules: Mapped[list["Module"]] = relationship(
        back_populates="course", cascade="all, delete-orphan", order_by="Module.order"
    )
    sessions: Mapped[list["CourseSession"]] = relationship(back_populates="course", cascade="all, delete-orphan")


class Module(Base):
    __tablename__ = "module"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("course.id"))
    order: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(200))
    est_minutes: Mapped[int] = mapped_column(Integer, default=45)
    actual_minutes: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    course: Mapped[Course] = relationship(back_populates="modules")


class CourseSession(Base):
    """A fixed weekly time for a fixed-time course (becomes a fixed block)."""

    __tablename__ = "course_session"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("course.id"))
    weekday: Mapped[int] = mapped_column(Integer)
    start_time: Mapped[str] = mapped_column(String(5))
    duration_min: Mapped[int] = mapped_column(Integer, default=60)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    prep_min: Mapped[int] = mapped_column(Integer, default=0)  # Phase 2
    after_min: Mapped[int] = mapped_column(Integer, default=0)  # Phase 2

    course: Mapped[Course] = relationship(back_populates="sessions")


# ---------------------------------------------------------------------------
# Weekly review, starting aids, bookkeeping
# ---------------------------------------------------------------------------
class IfThen(Base):
    """Implementation intention: 'When <cue>, I will <action>'."""

    __tablename__ = "if_then"

    id: Mapped[int] = mapped_column(primary_key=True)
    week_start: Mapped[date | None] = mapped_column(Date, nullable=True)  # None = always active
    cue: Mapped[str] = mapped_column(String(300))
    action: Mapped[str] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    def text(self) -> str:
        return f"When {self.cue}, I will {self.action}."


class WeeklyReview(Base):
    __tablename__ = "weekly_review"

    id: Mapped[int] = mapped_column(primary_key=True)
    week_start: Mapped[date] = mapped_column(Date, unique=True)  # the week being PLANNED
    worked: Mapped[str] = mapped_column(Text, default="")
    blocked: Mapped[str] = mapped_column(Text, default="")
    change: Mapped[str] = mapped_column(Text, default="")
    big_rocks: Mapped[list] = mapped_column(JSON, default=list)  # task ids
    month_goal: Mapped[str] = mapped_column(Text, default="")
    premortem: Mapped[str] = mapped_column(Text, default="")  # "what will most likely make this week fail?"
    stats_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


class Setting(Base):
    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[object] = mapped_column(JSON)


class ActionLog(Base):
    """Everything that changed your plan: who did it, what, and the data needed to undo."""

    __tablename__ = "action_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    actor: Mapped[str] = mapped_column(String(12), default="user")  # 'user'|'secretary'
    action: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    undone: Mapped[bool] = mapped_column(Boolean, default=False)


class PlanVersion(Base):
    """Snapshot of an approved week (for history, plan-vs-reality, undo in Phase 2)."""

    __tablename__ = "plan_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    week_start: Mapped[date] = mapped_column(Date)
    approved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    snapshot_json: Mapped[list] = mapped_column(JSON, default=list)
    reason: Mapped[str] = mapped_column(String(30), default="approve")  # 'approve'|'before_replan'|'before_restore'|…


class ImportRun(Base):
    """Result of each calendar import, so the UI can say what worked and what didn't."""

    __tablename__ = "import_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(20))
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    added: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    cancelled: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")


class Outbox(Base):
    """Every brief / nudge the app produced, sent or not (dry-run, skipped, failed).

    `dedupe_key` is unique, e.g. "morning:2026-11-30" or "nudge:42:2026-11-30T18:30":
    the same message can never be sent twice, even if the background job runs again.
    """

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    kind: Mapped[str] = mapped_column(String(20))  # 'morning'|'catchup'|'nudge'|'debrief'|'test'
    dedupe_key: Mapped[str] = mapped_column(String(120), unique=True)
    text: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(12), default="dry_run")  # 'dry_run'|'sent'|'failed'|'no_channel'
    channel: Mapped[str] = mapped_column(String(20), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class AppleLink(Base):
    """Which Apple Reminder / Calendar event belongs to which thing in the app.

    key = "<kind>|<what>", e.g. "reminder|block:42" (a block we wrote as a reminder),
    "event|block:42" (same block as a calendar event), "reminder|deadline:7",
    "inbox|<apple id>" (one of YOUR reminders, seen in the Inbox; becomes a task on a tap).
    `created_by_app` = only those may ever be changed/archived by the app.
    """

    __tablename__ = "apple_link"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(10))  # 'reminder' | 'event'
    external_id: Mapped[str] = mapped_column(String(200))
    list_name: Mapped[str] = mapped_column(String(120), default="")
    fingerprint: Mapped[str] = mapped_column(String(40), default="")
    spec_json: Mapped[dict] = mapped_column(JSON, default=dict)  # last version we wrote (for undo)
    created_by_app: Mapped[bool] = mapped_column(Boolean, default=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), default="")  # inbox: 'new'|'imported'|'ignored'
    title: Mapped[str] = mapped_column(String(300), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


# ---------------------------------------------------------------------------
# Phase 3: secretary
# ---------------------------------------------------------------------------
class EventChange(Base):
    """Something changed in your timetable (ADE): moved, cancelled, added, room changed."""

    __tablename__ = "event_change"

    id: Mapped[int] = mapped_column(primary_key=True)
    detected_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    source: Mapped[str] = mapped_column(String(20), default="ade")
    event_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    change: Mapped[str] = mapped_column(String(12))  # 'moved'|'cancelled'|'added'|'room'
    title: Mapped[str] = mapped_column(String(300), default="")
    old_start: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    new_start: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    old_location: Mapped[str] = mapped_column(String(200), default="")
    new_location: Mapped[str] = mapped_column(String(200), default="")
    conflicts: Mapped[list] = mapped_column(JSON, default=list)  # titles of your blocks it collides with
    notified: Mapped[bool] = mapped_column(Boolean, default=False)


class EmailItem(Base):
    """An email read from one of the user's mailboxes. Every mail is stored (read-only IMAP); only
    allow-listed senders show in the Inbox. Claude reads `body` only when claude_can_read."""

    __tablename__ = "email_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String(300), unique=True)  # unique across accounts: a copy shows once
    account: Mapped[str] = mapped_column(String(40), default="")  # label of the mailbox that saw it first (INSA, Perso…)
    received_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    sender: Mapped[str] = mapped_column(String(200), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    snippet: Mapped[str] = mapped_column(Text, default="")  # first ~1000 chars, plain text
    triage: Mapped[str] = mapped_column(String(10), default="info")  # 'action'|'deadline'|'info'|'ignore'
    summary: Mapped[str] = mapped_column(String(300), default="")
    deadline: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    est_minutes: Mapped[int] = mapped_column(Integer, default=30)
    subject_tag: Mapped[str] = mapped_column(String(80), default="")  # course subject (Maths…)
    exam_hint: Mapped[dict] = mapped_column(JSON, default=dict)  # {"title","date"} when it mentions an exam not in ADE
    status: Mapped[str] = mapped_column(String(10), default="new")  # 'new'|'task'|'event'|'reminder'|'ignored'
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    body: Mapped[str] = mapped_column(Text, default="")  # cleaned text, ≤ 50 KB; emptied once a thinking run read it (≤ 1 day)
    claude_can_read: Mapped[bool] = mapped_column(Boolean, default=True)
    attachments: Mapped[list] = mapped_column(JSON, default=list)  # file names only
    body_purged: Mapped[bool] = mapped_column(Boolean, default=False)
    category: Mapped[str] = mapped_column(String(10), default="")  # newsletters (triage="newsletter"): tech|trading|jobs|other


class SecretaryAction(Base):
    """Something the secretary did (or proposes to do). Level 0 = always proposed;
    level 1 = small stuff done automatically. Every done action can be undone."""

    __tablename__ = "secretary_action"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(300), default="")  # human text: "Added 2 alarms to “Dentiste”"
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(10), default="proposed")  # 'proposed'|'done'|'undone'|'rejected'|'failed'
    dedupe_key: Mapped[str] = mapped_column(String(160), unique=True)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    origin: Mapped[str] = mapped_column(String(60), default="")  # 'chat:<turn>' | 'think:<run id>' | 'cli' | '' (the app)


class Goal(Base):
    """A monthly (or yearly) goal. Tasks with the same #tag count toward it."""

    __tablename__ = "goal"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    tag: Mapped[str] = mapped_column(String(40))
    horizon: Mapped[str] = mapped_column(String(6), default="month")  # 'month' | 'year'
    period_start: Mapped[date] = mapped_column(Date)  # first day of the month / year
    target_hours: Mapped[float] = mapped_column(Float, default=10.0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# ---------------------------------------------------------------------------
# Phase 4: extras
# ---------------------------------------------------------------------------
class Grade(Base):
    """A mark you got (out of 20). Weak or high-coefficient subjects get a bit more time."""

    __tablename__ = "grade"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject: Mapped[str] = mapped_column(String(80))
    value: Mapped[float] = mapped_column(Float)  # /20
    coefficient: Mapped[float] = mapped_column(Float, default=1.0)
    day: Mapped[date] = mapped_column(Date)  # not "date": that would hide the date type in this class
    label: Mapped[str] = mapped_column(String(120), default="")  # "DS 2"


class Application(Base):
    """Spring weeks, internships, orientation… A deadline becomes a task."""

    __tablename__ = "application"

    id: Mapped[int] = mapped_column(primary_key=True)
    org: Mapped[str] = mapped_column(String(120))
    programme: Mapped[str] = mapped_column(String(160), default="")
    stage: Mapped[str] = mapped_column(String(12), default="todo")  # see services/pipeline.STAGES
    deadline: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    link: Mapped[str] = mapped_column(String(500), default="")
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the "apply" task
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


class Waiting(Base):
    """"Waiting for a reply": who, about what, since when. Nudges you after N days."""

    __tablename__ = "waiting"

    id: Mapped[int] = mapped_column(primary_key=True)
    who: Mapped[str] = mapped_column(String(120))
    what: Mapped[str] = mapped_column(String(300))
    since: Mapped[date] = mapped_column(Date)
    nudge_days: Mapped[int] = mapped_column(Integer, default=4)
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    account: Mapped[str] = mapped_column(String(40), default="")  # mailbox label, for follow-ups found in a Sent folder
    message_id: Mapped[str] = mapped_column(String(300), default="")  # the mail you sent ('' = added by hand)


# ---------------------------------------------------------------------------
# Atlas's Claude: chat, memory, thinking runs
# ---------------------------------------------------------------------------
class ChatMessage(Base):
    """One message of the corner chat (the user's or Claude's). The user's messages go into `atlas feed`."""

    __tablename__ = "chat_message"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(String(80), default="")
    role: Mapped[str] = mapped_column(String(10), default="me")  # 'me' | 'claude'
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


class MemoryFact(Base):
    """One thing Atlas knows about the user. Claude reads the kept ones every run (`atlas memory show`)."""

    __tablename__ = "memory_fact"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(Text, default="")
    topic: Mapped[str] = mapped_column(String(30), default="")  # gym | study | sleep | prefs | people | …
    # 'me' | 'chat' | 'check-in' | 'planning run' | 'import' | 'paste'
    source: Mapped[str] = mapped_column(String(20), default="me")
    status: Mapped[str] = mapped_column(String(10), default="kept")  # 'kept'|'proposed'|'rejected'|'forgotten'
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the thinking run that learned it
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


class ThinkRun(Base):
    """One thinking run of Atlas's Claude (twice a day, Sunday planning, Run now): what it cost and said."""

    __tablename__ = "think_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), default="manual")  # 'morning'|'evening'|'weekly'|'manual'
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    model: Mapped[str] = mapped_column(String(40), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), default="running")  # running|ok|failed|limited|bad_answer
    prompt_chars: Mapped[int] = mapped_column(Integer, default=0)
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)  # what the API would have cost (Pro plan: €0)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    answer: Mapped[dict] = mapped_column(JSON, default=dict)
    raw: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(String(400), default="")


class TechBrief(Base):
    """A daily (07:00) or weekly (Sunday 18:00) tech brief written by claude -p (planner/terminal/brief.py)."""

    __tablename__ = "tech_brief"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), default="daily")  # 'daily'|'weekly'
    for_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    status: Mapped[str] = mapped_column(String(10), default="running")  # running|ok|partial|failed
    json: Mapped[dict] = mapped_column(JSON, default=dict)  # {"sections": {name: [item…]}}
    raw: Mapped[str] = mapped_column(Text, default="")  # Claude's text when the JSON was broken (partial)
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(String(400), default="")


class Crunch(Base):
    """A daily (06:45) or weekly (Sunday 18:00) markets crunch written by claude -p (planner/terminal/crunch.py)."""

    __tablename__ = "crunch"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), default="daily")  # 'daily'|'weekly'
    topic: Mapped[str] = mapped_column(String(20), default="markets")
    for_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    status: Mapped[str] = mapped_column(String(10), default="running")  # running|ok|failed
    markdown: Mapped[str] = mapped_column(Text, default="")
    runner: Mapped[str] = mapped_column(String(20), default="")  # claude|llm|rules
    items: Mapped[dict] = mapped_column(JSON, default=dict)  # {"mail": [email ids], "rss": [links]}
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(String(400), default="")


class JobSearch(Base):
    """A Jobs-tab search: a job title + filters. Saved ones rerun every night (planner/terminal/jobs.py)."""

    __tablename__ = "job_search"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    filters: Mapped[dict] = mapped_column(JSON, default=dict)  # locations, type, start, min_weeks, languages, company, open_now, sources
    saved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    last_run: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_status: Mapped[str] = mapped_column(String(10), default="")  # running|ok|partial|failed
    last_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    last_error: Mapped[str] = mapped_column(String(400), default="")
    raw: Mapped[str] = mapped_column(Text, default="")  # Claude's text when the JSON was broken


class JobOffer(Base):
    """One offer found for a search, in the user's job mail and / or on the web."""

    __tablename__ = "job_offer"

    id: Mapped[int] = mapped_column(primary_key=True)
    search_id: Mapped[int] = mapped_column(ForeignKey("job_search.id"))
    company: Mapped[str] = mapped_column(String(160), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    location: Mapped[str] = mapped_column(String(160), default="")
    type: Mapped[str] = mapped_column(String(60), default="")
    start: Mapped[str] = mapped_column(String(60), default="")
    duration: Mapped[str] = mapped_column(String(60), default="")
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)  # None = rolling
    url: Mapped[str] = mapped_column(String(800), default="")
    source: Mapped[str] = mapped_column(String(160), default="")
    found_in: Mapped[str] = mapped_column(String(10), default="web")  # mail|web|both
    eligibility: Mapped[str] = mapped_column(String(10), default="unsure")  # ok|unsure|no
    eligibility_why: Mapped[str] = mapped_column(String(300), default="")
    score: Mapped[int] = mapped_column(Integer, default=0)
    score_json: Mapped[dict] = mapped_column(JSON, default=dict)
    why: Mapped[str] = mapped_column(String(400), default="")
    status: Mapped[str] = mapped_column(String(10), default="new")  # new|seen|starred|hidden|added
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    added_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


# ---------------------------------------------------------------------------
# Start aids (planner/features.py). Ids of tasks / blocks / topics are plain integers: old rows never block a delete.
# ---------------------------------------------------------------------------
class Proof(Base):
    """Prove-it block: one exam-style question for a revision block, the user's answer, the verdict (services/prove.py)."""

    __tablename__ = "proof"

    id: Mapped[int] = mapped_column(primary_key=True)
    block_id: Mapped[int] = mapped_column(Integer)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exam_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    topic_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="writing")  # writing|ready|checking|answered|failed
    question: Mapped[str] = mapped_column(Text, default="")
    solution: Mapped[str] = mapped_column(Text, default="")  # hidden until the user has answered
    source: Mapped[str] = mapped_column(String(10), default="")  # claude|rules
    answer: Mapped[str] = mapped_column(Text, default="")  # the user's result, or where the user got stuck
    verdict: Mapped[str] = mapped_column(String(10), default="")  # solid|partly|stuck
    feedback: Mapped[str] = mapped_column(Text, default="")
    confidence_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confidence_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(String(400), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Avoidance(Base):
    """Why a task keeps being carried, and the smaller version Atlas suggests (services/avoid.py)."""

    __tablename__ = "avoidance"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(Integer)
    carry_count: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(12), default="")  # unclear|too_big|scary|pointless
    note: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(10), default="writing")  # writing|ready|accepted|dismissed
    suggestion: Mapped[dict] = mapped_column(JSON, default=dict)  # {"title", "minutes", "tiny_step", "why", "drop"}
    source: Mapped[str] = mapped_column(String(10), default="")  # claude|rules
    before: Mapped[dict] = mapped_column(JSON, default=dict)  # the task's old values, for Undo
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


class PastPaper(Base):
    """A past paper for an exam (war room): link, done or not, the user's score (services/warroom.py)."""

    __tablename__ = "past_paper"

    id: Mapped[int] = mapped_column(primary_key=True)
    exam_id: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    link: Mapped[str] = mapped_column(String(800), default="")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)  # out of 20
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utcnow)


class ApplicationNote(Base):
    """What was sent and where it stopped, one row per application (services/debrief.py)."""

    __tablename__ = "application_note"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(Integer, unique=True)
    cv_version: Mapped[str] = mapped_column(String(80), default="")
    applied_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    rejected_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    stopped_at: Mapped[str] = mapped_column(String(12), default="")  # screening|test|interview|final
    referral: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(String(400), default="")


class QuantRep(Base):
    """One quant question; a miss comes back later (services/quant.py)."""

    __tablename__ = "quant_rep"

    id: Mapped[int] = mapped_column(primary_key=True)
    for_date: Mapped[date] = mapped_column(Date)  # the day it is asked
    key: Mapped[str] = mapped_column(String(120), default="")  # same question = same key
    topic: Mapped[str] = mapped_column(String(30), default="")
    question: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(String(200), default="")
    explanation: Mapped[str] = mapped_column(Text, default="")
    given: Mapped[str] = mapped_column(String(200), default="")
    correct: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # None = not answered yet
    box: Mapped[int] = mapped_column(Integer, default=0)  # spaced repetition step
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)  # when a miss comes back
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
