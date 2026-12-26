"""Demo data: a realistic INSA-prépa-like week so you can try everything with no accounts.

It generates an ADE-style .ics (current week + 3 weeks), imports it through the
SAME importer as the real ADE feed, then adds exams, tasks, a course, gym,
backlog-killer slots, protected time, if-then plans, and a fake history (last
week's check-ins) so the stats and estimate correction have data.

Only ever used on the separate demo database (data/demo.db).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import icalendar
from sqlalchemy.orm import Session

from planner.config import TZ
from planner import settings
from planner.models import ActionLog, Base, Block, Course, Exam, IfThen, RecurringSlot, Task
from planner.services import catalog
from planner.services.checkin import CheckinEntry, submit_checkin
from planner.services.imports import import_ics_bytes
from planner.services.planning import approve_week, generate_proposal
from planner.timeutil import UTC, add_minutes, day_start, local_dt, now, week_start

# weekday -> list of (start, end, title, room)
_TIMETABLE: dict[int, list[tuple[str, str, str, str]]] = {
    0: [
        ("08:00", "10:00", "MA-CM Analyse : intégrales", "Darwin — Amphi B"),
        ("10:15", "12:15", "PH-TD Mécanique du point", "Jacquard — 112"),
        ("13:30", "15:30", "IF-TP Python : listes et fonctions", "Ada — salle machine 3"),
        ("15:45", "17:45", "CH-CM Thermochimie", "Darwin — Amphi A"),
    ],
    1: [
        ("08:00", "10:00", "PH-CM Électromagnétisme", "Darwin — Amphi B"),
        ("10:15", "12:15", "MA-TD Algèbre linéaire", "Jacquard — 108"),
        ("14:00", "16:00", "EPS Volley", "Gymnase C"),
        ("16:15", "17:15", "ANG Anglais — oral", "Humanités — 204"),
    ],
    2: [
        ("08:00", "10:00", "MA-CM Algèbre : espaces vectoriels", "Darwin — Amphi B"),
        ("10:15", "12:15", "CH-TD Thermochimie", "Jacquard — 110"),
    ],
    3: [
        ("08:00", "12:00", "PH-TP Optique géométrique", "Bât. Sadi Carnot — TP4"),
        ("13:30", "15:30", "MA-TD Analyse", "Jacquard — 108"),
        ("15:45", "17:45", "SHS Communication", "Humanités — 101"),
    ],
    4: [
        ("08:00", "10:00", "IF-CM Algorithmique", "Darwin — Amphi A"),
        ("10:15", "12:15", "MA-TD Séries", "Jacquard — 108"),
        ("13:30", "15:30", "PH-TD Ondes", "Jacquard — 112"),
    ],
}


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def demo_ade_ics(monday: date, weeks: int, exams: list[tuple[date, str, str, str, str]]) -> bytes:
    """ADE-like calendar: classes every week + exam events (date, start, end, title, room)."""
    cal = icalendar.Calendar()
    cal.add("prodid", "-//ADE demo//FR")
    cal.add("version", "2.0")
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    exam_days = {d for d, *_ in exams}
    for w in range(-1, weeks):
        for wd, classes in _TIMETABLE.items():
            d = monday + timedelta(days=7 * w + wd)
            for a, b, title, room in classes:
                if d in exam_days and a >= "13:00":
                    continue  # the exam replaces the afternoon
                ev = icalendar.Event()
                ev.add("uid", f"ade-demo-{d.isoformat()}-{a}@insa")
                ev.add("dtstamp", stamp)
                ev.add("dtstart", local_dt(d, _hm(a)))
                ev.add("dtend", local_dt(d, _hm(b)))
                ev.add("summary", title)
                ev.add("location", room)
                cal.add_component(ev)
    for d, a, b, title, room in exams:
        ev = icalendar.Event()
        ev.add("uid", f"ade-demo-exam-{d.isoformat()}@insa")
        ev.add("dtstamp", stamp)
        ev.add("dtstart", local_dt(d, _hm(a)))
        ev.add("dtend", local_dt(d, _hm(b)))
        ev.add("summary", title)
        ev.add("location", room)
        cal.add_component(ev)
    return cal.to_ical()


def wipe(s: Session) -> None:
    """Delete every row of every table (demo database only!)."""
    for table in reversed(Base.metadata.sorted_tables):
        s.execute(table.delete())
    s.flush()


def demo_apple_store():
    """A fake Apple store with a few of 'your' reminders and a calendar event (demo mode)."""
    from planner.sync.base import EVENT, REMINDER, ExternalItem
    from planner.sync.fake import FakeStore

    st = FakeStore()
    today = now().astimezone(TZ).date()
    st.add_foreign(ExternalItem("demo-r1", REMINDER, "Acheter des cahiers", "Reminders",
                                due=local_dt(today + timedelta(days=1), time(18, 0)), priority=5))
    st.add_foreign(ExternalItem("demo-r2", REMINDER, "Rendre le livre à la BU", "Reminders",
                                due=local_dt(today + timedelta(days=3), time(12, 0)), priority=1))
    st.add_foreign(ExternalItem("demo-r3", REMINDER, "Appeler la banque", "Reminders"))
    thu = week_start(today) + timedelta(days=3 if today.weekday() < 3 else 10)
    st.add_foreign(ExternalItem("demo-e1", EVENT, "Dentiste", "Home",
                                start=local_dt(thu, time(17, 0)), end=local_dt(thu, time(17, 45))))
    return st


def _synthetic_weeks(s: Session, monday: date) -> None:
    """3 older weeks of fake check-ins: start latency goes down week after week (dashboard demo)."""
    plan = [  # (weeks ago, latency in min, results of 8 study blocks)
        (4, 28, ["done", "missed", "half", "missed", "done", "half", "missed", "done"]),
        (3, 20, ["done", "half", "done", "missed", "done", "done", "half", "done"]),
        (2, 12, ["done", "done", "half", "done", "done", "missed", "done", "done"]),
    ]
    slots = [(0, "19:30"), (0, "20:30"), (1, "19:30"), (2, "20:00"), (3, "19:30"), (3, "20:30"), (5, "10:00"), (6, "10:30")]
    subjects = ["Maths", "Physique", "Chimie", "Maths", "Physique", "Informatique", "Maths", "Physique"]
    for weeks_ago, latency, results in plan:
        ws = monday - timedelta(days=7 * weeks_ago)
        for i, ((wd, hhmm), res, subj) in enumerate(zip(slots, results, subjects)):
            t = catalog.add_task(s, f"Exos {subj} (S-{weeks_ago} #{i + 1})", subj, "homework", None, 45, 2)
            t.status, t.remaining_minutes = ("done", 0) if res == "done" else ("missed", 0)
            st = local_dt(ws + timedelta(days=wd), _hm(hhmm))
            real = {"Physique": 60, "Maths": 50}.get(subj, 45)  # Physique takes you longer than planned
            actual = {"done": real, "half": 20, "missed": 0}[res]
            s.add(Block(task_id=t.id, start=st, end=add_minutes(st, 45), state="approved", kind="homework",
                        title=t.title, result=res, actual_minutes=actual, checked_in_at=add_minutes(st, 120),
                        started_at=add_minutes(st, latency + (i % 3) * 4) if res != "missed" else None))
        for k, wd in enumerate((1, 3, 5)[: 3 if weeks_ago != 3 else 2]):  # gym: 3, 2, 3 sessions
            g = Task(title=f"Gym ({k + 1}/3)", category="gym", est_minutes=90, remaining_minutes=0, status="done",
                     week_start=ws, source="gym", source_ref=f"gym:{ws.isoformat()}:{k + 1}")
            s.add(g)
            s.flush()
            st = local_dt(ws + timedelta(days=wd), _hm("17:00"))
            s.add(Block(task_id=g.id, start=st, end=add_minutes(st, 90), state="approved", kind="gym", title=g.title,
                        result="done", actual_minutes=90, started_at=add_minutes(st, 5)))
        settings.set_kv(s, f"screen_time:{ws.isoformat()}", {4: 290, 3: 255, 2: 210}[weeks_ago])


def _history_block(s: Session, task, d: date, start: str, minutes: int, result: str, actual: int, frac=None) -> None:
    st = local_dt(d, _hm(start))
    s.add(
        Block(
            task_id=task.id,
            start=st,
            end=add_minutes(st, minutes),
            state="approved",
            kind=task.category,
            title=task.title,
            tiny_step=task.tiny_step,
            result=result,
            actual_minutes=actual,
            fraction_left=frac,
            checked_in_at=add_minutes(st, minutes + 90),
            started_at=add_minutes(st, 7) if result in ("done", "half") else None,
        )
    )


def _demo_secretary(s: Session, today: date, now_dt: datetime) -> None:
    """Phase 3 demo: a Moodle deadline, school emails, a timetable change, a goal."""
    from planner.ingest.email_imap import RawMail
    from planner.models import Event, EventChange
    from planner.services import emails, goals
    from planner.services.imports import import_moodle

    # Moodle calendar export (same importer as the real feed). Level 1 -> the task is added
    # automatically and shows in Secretary with an Undo button.
    due = local_dt(today + timedelta(days=4), time(23, 59)).astimezone(UTC)
    opens = local_dt(today + timedelta(days=1), time(8, 0)).astimezone(UTC)
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//demo moodle//\r\n"
        f"BEGIN:VEVENT\r\nUID:demo-moodle-1\r\nDTSTART:{due:%Y%m%dT%H%M%SZ}\r\nDTEND:{due:%Y%m%dT%H%M%SZ}\r\n"
        "SUMMARY:TP 3 Informatique — listes chaînées est à rendre\r\nEND:VEVENT\r\n"
        f"BEGIN:VEVENT\r\nUID:demo-moodle-2\r\nDTSTART:{opens:%Y%m%dT%H%M%SZ}\r\nDTEND:{opens:%Y%m%dT%H%M%SZ}\r\n"
        "SUMMARY:Quiz Chimie opens\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()
    import_moodle(s, ics)

    # School emails (only allow-listed senders are triaged; the 3rd is not on the list).
    ds_day = week_start(today + timedelta(days=9)) + timedelta(days=2)  # same DS as in load_demo()
    d3 = today + timedelta(days=3)
    q = local_dt(today + timedelta(days=8), time(10, 0))
    emails.process(s, [
        RawMail("<demo-1@insa-lyon.fr>", "Scolarité (démo) <demo.scolarite@insa-lyon.fr>", f"Dossier de bourse à rendre avant le {d3:%d/%m}",
                add_minutes(now_dt, -180), "Merci de déposer votre dossier complet au bureau de la scolarité."),
        RawMail("<demo-2@insa-lyon.fr>", "Prof. Démo Physique <demo.physique@insa-lyon.fr>", "Physique : interrogation écrite",
                add_minutes(now_dt, -60), f"Interrogation écrite de 30 minutes le {q:%d/%m} en début de TD, sur le chapitre 5."),
        RawMail("<demo-4@insa-lyon.fr>", "Prof. Démo Maths <demo.maths@insa-lyon.fr>", "DS de mathématiques",
                add_minutes(now_dt, -30), f"Bonjour, le DS du {ds_day:%d/%m} portera sur les intégrales, les équations "
                "différentielles et les développements limités. Bon courage."),
        RawMail("<demo-3@example.com>", "Promo <news@example.com>", "-50% sur tout", now_dt, "Pub"),
    ], now_dt, account="INSA")

    # ADE changed: the next class (from tomorrow) changed room.
    tom = s.query(Event).filter(Event.source == "ade", Event.is_exam.is_(False),
                                Event.start >= day_start(today + timedelta(days=1))).order_by(Event.start).first()
    if tom:
        old = tom.location
        tom.location = "Darwin — Salle 012"
        s.add(EventChange(detected_at=add_minutes(now_dt, -90), event_id=tom.id, change="room", title=tom.title,
                          old_start=tom.start, new_start=tom.start, old_location=old, new_location=tom.location, notified=True))

    # A monthly goal; the Python project counts toward it.
    goals.add_goal(s, "Projet Info — mini-jeu", "projet", "month", 6, today)
    t = s.query(Task).filter(Task.title.like("Projet Info%")).first()
    if t:
        t.goal_tag = "projet"
    s.flush()


def _demo_extras(s: Session, today: date, now_dt: datetime) -> None:
    """Phase 4 demo: grades, an application, a reply you're waiting for, start aids."""
    from planner.services import grades, pipeline

    grades.add(s, "Physique", 8.5, 2, today - timedelta(days=20), "DS 1")
    grades.add(s, "Mathématiques", 14, 3, today - timedelta(days=15), "DS 1")
    pipeline.add_application(s, "Airbus", "Stage découverte", local_dt(today + timedelta(days=12), time(23, 0)))
    pipeline.add_waiting(s, "Scolarité", "attestation de stage", today - timedelta(days=6))
    settings.set_(s, "rewards", ["Next podcast episode", "New manga chapter"])
    settings.set_(s, "place_travel_min", {"Gymnase": 10})
    s.flush()


def load_demo(s: Session, now_dt: datetime | None = None) -> str:
    """Reset the (demo) database and fill it. Returns a short message."""
    now_dt = now_dt or now()
    today = now_dt.astimezone(TZ).date()
    monday = week_start(today)
    wipe(s)
    catalog.ensure_defaults(s)
    from planner.sync.runner import reset_demo_store

    reset_demo_store()  # fresh fake Apple store too
    settings.set_(s, "apple_enabled", True)  # demo: try the Apple flow with the fake store
    settings.set_(s, "apple_busy_calendars", ["Home"])

    # ---- exams (relative to today) ------------------------------------------
    ds_day = week_start(today + timedelta(days=9)) + timedelta(days=2)  # a Wednesday ~9–15 days away
    partiel_day = week_start(today + timedelta(days=18)) + timedelta(days=3)  # a Thursday ~2.5–3.5 weeks away
    exams = [
        (ds_day, "13:30", "17:30", "DS Mathématiques — Analyse & Algèbre", "Darwin — Amphi C"),
        (partiel_day, "13:30", "16:30", "Partiel Physique — Électromagnétisme", "Darwin — Amphi B"),
    ]
    data = demo_ade_ics(monday, 4, exams)
    import_ics_bytes(s, "ade", data, note="demo timetable", day=today)
    s.flush()

    ds = s.query(Exam).filter(Exam.title.like("DS Math%")).first()
    if ds:
        catalog.set_exam_status(s, ds.id, "confirmed")
        ds.coefficient = 2.0
        catalog.set_topics(s, ds.id, [("Intégrales", 2), ("Séries", 3), ("Espaces vectoriels", 4)])
    # the Physique partiel stays 'pending' so you can try the confirm flow

    # ---- tasks ----------------------------------------------------------------
    def due(days: int) -> datetime:
        return local_dt(today + timedelta(days=days), time(23, 59))

    catalog.add_task(s, "DM Physique — Mécanique", "Physique", "homework", due(6), 120, 3,
                     tiny_step="Open the DM at question 1 and copy the data into your sheet (2 min).",
                     low_energy_version="Just do question 1 and write what's blocking on question 2.")
    catalog.add_task(s, "TD Maths — exercices 1 à 5", "Maths", "homework", due(3), 90, 3,
                     tiny_step="Write the statement of exercise 1 at the top of a blank page (1 min).")
    catalog.add_task(s, "Compte-rendu TP Chimie", "Chimie", "homework", due(9), 60, 2,
                     tiny_step="Open the TP sheet and paste the measurement table (2 min).")
    catalog.add_task(s, "Lire chapitre 4 — Thermochimie", "Chimie", "homework", None, 45, 2)
    catalog.add_task(s, "DM Maths 2 — Séries", "Maths", "homework", due(11), 150, 3,
                     tiny_step="Read exercise 1 and underline what is asked (2 min).")
    catalog.add_task(s, "Projet Info — mini-jeu Python", "Informatique", "project", None, 120, 2,
                     tiny_step="Open the project folder and run the game once (2 min).")
    cv = catalog.add_task(s, "Dossier stage été : CV + lettre", "", "admin", due(12), 60, 2,
                          tiny_step="Open your CV file and update the date + one line (2 min).", carry_count=2)

    # ---- courses ---------------------------------------------------------------
    catalog.add_course(
        s,
        "Probabilités (MIT OCW 6.041)",
        link="https://ocw.mit.edu/courses/6-041-probabilistic-systems-analysis-and-applied-probability-fall-2010/",
        category="Maths",
        priority=2,
        modules=[(f"Lecture {i}: {t}", 40) for i, t in enumerate(
            ["Probability models", "Conditioning & Bayes", "Independence", "Counting",
             "Discrete random variables", "Expectation", "Continuous RVs", "Joint distributions"], start=1)],
        weekly_minutes=80,
        start_date=today - timedelta(days=14),
        target_date=today + timedelta(days=42),
        max_session_min=45,
        preferred_slots=[{"weekday": 5, "start": "09:30", "end": "12:30"}, {"weekday": 6, "start": "10:00", "end": "12:00"}],
    )
    course = s.query(Course).first()
    for m in course.modules[:2]:
        m.done, m.actual_minutes = True, 45
    catalog.add_course(
        s,
        "Atelier Python (asso)",
        type_="fixed",
        category="Informatique",
        priority=2,
        sessions=[{"weekday": 2, "start_time": "18:00", "duration_min": 60}],
    )
    from planner.models import CourseSession

    for cs in s.query(CourseSession).all():
        cs.prep_min, cs.after_min = 15, 20  # prep + follow-up blocks around the workshop
    catalog.add_course(
        s, "CS50x (Harvard)", link="https://cs50.harvard.edu/x/", category="Informatique", priority=2,
        modules=[(f"Week {i}", 60) for i in range(0, 6)], weekly_minutes=60, start_date=today,
        target_date=today + timedelta(days=70), max_session_min=60,
    )
    cs50 = s.query(Course).filter(Course.name.like("CS50%")).first()
    cs50.after_course_id = course.id  # starts after Probabilités -> waits in the queue
    cs50.status = "queued"
    # open-ended: no length, a weekly budget, marked done by hand (don't count toward max active courses)
    catalog.add_course(s, "LeetCode", "self_paced", link="https://leetcode.com/", category="Informatique", priority=2,
                       weekly_minutes=60, start_date=today - timedelta(days=21), max_session_min=30, open_ended=True)
    catalog.add_course(s, "Practical Deep Learning (fast.ai)", "self_paced", link="https://course.fast.ai/",
                       category="Informatique", priority=2, weekly_minutes=45, start_date=today - timedelta(days=7),
                       max_session_min=45, open_ended=True)

    # ---- recurring slots ----------------------------------------------------------
    s.add_all(
        [
            RecurringSlot(kind="backlog", title="C++ (backlog killer)", weekday=1, start_time="21:45", duration_min=30,
                          tiny_step="Open the C++ book at the bookmark (1 min)."),
            RecurringSlot(kind="backlog", title="Code de la route", weekday=5, start_time="12:00", duration_min=30,
                          tiny_step="Open the code app and start one series (1 min)."),
            RecurringSlot(kind="backlog", title="Atlas app", weekday=6, start_time="16:45", duration_min=45,
                          tiny_step="Open VS Code and read README TODO (2 min)."),
            RecurringSlot(kind="protected", title="Appel famille", weekday=6, start_time="19:30", duration_min=45),
        ]
    )

    # ---- if-then plans ----------------------------------------------------------------
    s.add_all(
        [
            IfThen(cue="I finish eating (~19:30)", action="put my phone on the charger in the other room and open the first block's tiny step"),
            IfThen(cue="I catch myself scrolling", action="put the phone in the drawer and do the tiny step for just 5 minutes"),
        ]
    )

    # ---- fake history: last week ----------------------------------------------------------
    last = monday - timedelta(days=7)
    hist = [
        ("DM Physique — Statique", "Physique", 60, [(0, "19:30", 60, "done", 85)]),
        ("TD Physique 3", "Physique", 45, [(1, "19:30", 45, "done", 60)]),
        ("Exos Physique — Ondes", "Physique", 60, [(3, "19:30", 60, "done", 75)]),
        ("TD Maths 2", "Maths", 60, [(2, "19:30", 60, "done", 65)]),
        ("TD Maths 3", "Maths", 45, [(4, "19:30", 45, "done", 40)]),
        ("DM Maths 1", "Maths", 90, [(5, "09:30", 50, "done", 55), (6, "10:00", 40, "done", 45)]),
    ]
    for title, subj, est, blocks in hist:
        t = catalog.add_task(s, title, subj, "homework", None, est, 2)
        t.status, t.remaining_minutes, t.done_at = "done", 0, day_start(last + timedelta(days=6))
        for wd, st, mins, res, act in blocks:
            _history_block(s, t, last + timedelta(days=wd), st, mins, res, act)
    _synthetic_weeks(s, monday)
    _history_block(s, cv, last + timedelta(days=1), "20:40", 45, "missed", 0)
    _history_block(s, cv, last + timedelta(days=3), "20:40", 45, "half", 20, 0.5)
    s.flush()

    _demo_secretary(s, today, now_dt)
    _demo_extras(s, today, now_dt)

    # ---- this week: plan from Monday, approve, and fake check-ins for past days -----------
    generate_proposal(s, monday, now_dt=now_dt, from_dt=day_start(monday))
    approve_week(s, monday)
    s.flush()
    past = (
        s.query(Block)
        .filter(Block.state == "approved", Block.start < day_start(today), Block.start >= day_start(monday))
        .order_by(Block.start)
        .all()
    )
    pattern = ["done", "done", "half", "missed", "done", "half", "done"]
    last_block_of_task = {b.task_id: b.id for b in past}  # ordered by start -> last one wins
    by_day: dict[date, list[CheckinEntry]] = {}
    for i, b in enumerate(past):
        r = pattern[i % len(pattern)]
        finished = r == "done" and last_block_of_task[b.task_id] == b.id
        entry = CheckinEntry(b.id, r, fraction_left=0.5 if r == "half" else None, finished_task=finished)
        by_day.setdefault(b.start.astimezone(TZ).date(), []).append(entry)
    for i, b in enumerate(past):  # you pressed Started a few minutes late (start latency)
        if pattern[i % len(pattern)] in ("done", "half"):
            b.started_at = add_minutes(b.start, 3 + (i % 4) * 3)
    for d in sorted(by_day):  # one check-in per evening, like in real life
        submit_checkin(s, by_day[d], now_dt=local_dt(d, time(22, 30)))
    s.query(ActionLog).delete()
    s.flush()
    return f"Demo loaded: week of {monday.isoformat()}, DS Maths on {ds_day.isoformat()}, Partiel Physique (to confirm) on {partiel_day.isoformat()}."
