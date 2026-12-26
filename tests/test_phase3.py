"""Phase 3: secretary (actions + undo + autonomy), reminder watching, Moodle, ADE change
alerts, email (fake IMAP), LLM validation (fake LLM), goals, briefs. No internet."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from email.message import EmailMessage

import pytest

from planner import settings
from planner.ingest.email_imap import RawMail, fetch_recent, parse_message
from planner.ingest.ics_common import RawEvent
from planner.jobs import catchup, messages
from planner.llm import adapter
from planner.llm import features as llm
from planner.models import AppleLink, Block, EmailItem, Event, EventChange, Exam, SecretaryAction, Task
from planner.secretary import actions, classify, watcher
from planner.services import catalog, emails, explain, goals, imports
from planner.sync import runner
from planner.sync.base import REMINDER, ExternalItem, ItemSpec
from planner.sync.fake import FakeStore
from planner.timeutil import UTC, add_minutes, local_date, local_dt, week_start

NOW = local_dt(datetime(2026, 11, 28).date(), time(15, 0))  # Saturday 28 Nov 2026, 15:00 Paris
TODAY = local_date(NOW)


class FakeLLM:
    """Returns canned answers in order; records the prompts it got."""

    name = "fake"

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def complete(self, prompt, system="", want_json=False):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else None


@pytest.fixture(autouse=True)
def _no_llm():
    adapter.set_llm(adapter.Off())
    yield
    adapter.set_llm(None)


@pytest.fixture()
def s(session):
    catalog.ensure_defaults(session)
    session.flush()
    return session


# ---------------------------------------------------------------- classify (pure)
def test_categorize_and_alarms():
    assert classify.categorize_reminder("Dentiste 17h")[0] == "appointment"
    assert classify.categorize_reminder("Réviser séries")[0] == "study"
    assert classify.categorize_reminder("blabla") == ("other", False)
    due = NOW + timedelta(days=5)
    assert classify.alarms_for("study", due, NOW) == [due - timedelta(days=2), due - timedelta(days=1)]
    assert classify.alarms_for("appointment", due, NOW) == [due - timedelta(hours=1)]
    assert classify.alarms_for("exam", NOW + timedelta(days=3), NOW) == [NOW + timedelta(days=1)]  # -7d is past
    assert classify.alarms_for("errand", due, NOW) == []


def test_email_triage_and_allow_list():
    assert classify.triage_email("Dossier à rendre avant le 02/12", "") == "deadline"
    assert classify.triage_email("Newsletter", "se désinscrire") == "ignore"
    allow = ["insa-lyon.fr"]
    assert classify.allowed_sender("Scol <scolarite@insa-lyon.fr>", allow)
    assert classify.allowed_sender("x@etu.insa-lyon.fr", allow)
    assert not classify.allowed_sender("x@insa-lyon.fr.evil.com", allow)
    assert not classify.allowed_sender("promo@example.com", allow)
    assert classify.allowed_sender("promo@example.com", ["insa-lyon.fr", " * "])  # * = everyone
    assert not classify.allowed_sender("promo@example.com", ["*.com"])  # no other wildcards
    assert classify.mentions_exam("Interrogation écrite", "")


def test_moodle_title_rules():
    assert classify.moodle_is_due("TD 4 est à rendre")
    assert not classify.moodle_is_due("Quiz Chimie opens")
    assert classify.moodle_clean_title("TD 4 est à rendre") == "TD 4"


# ---------------------------------------------------------------- actions: autonomy + undo
def test_level1_does_level0_proposes_and_undo(s):
    p = {"title": "TP 3", "category": "homework", "deadline": (NOW + timedelta(days=3)).isoformat(), "est": 60}
    a = actions.act(s, "add_task", "Moodle: TP 3", p, "k1", now_dt=NOW)
    assert a.status == "done" and s.query(Task).filter_by(title="TP 3").count() == 1
    assert actions.act(s, "add_task", "again", p, "k1", now_dt=NOW) is None  # dedupe
    assert actions.undo(s, a.id)
    assert a.status == "undone" and s.query(Task).filter_by(title="TP 3").one().status == "dropped"

    settings.set_(s, "autonomy_level", 0)
    b = actions.act(s, "add_task", "Moodle: TP 4", {**p, "title": "TP 4"}, "k2", now_dt=NOW)
    assert b.status == "proposed" and s.query(Task).filter_by(title="TP 4").count() == 0
    assert b in actions.pending(s)
    assert actions.approve(s, b.id) and s.query(Task).filter_by(title="TP 4").count() == 1


def test_exam_is_never_automatic(s):
    a = actions.act(s, "add_exam", "Add exam?", {"title": "Interro", "start": NOW.isoformat(),
                                                 "end": add_minutes(NOW, 60).isoformat()}, "e1", now_dt=NOW)
    assert a.status == "proposed" and s.query(Exam).count() == 0
    assert actions.approve(s, a.id) and s.query(Exam).count() == 1


# ---------------------------------------------------------------- reminder watching
def _store_with(*items):
    st = FakeStore()
    for it in items:
        st.add_foreign(it)
    return st


def test_watcher_alarms_move_exam_then_undo(s):
    due = NOW + timedelta(days=5)
    st = _store_with(ExternalItem("r1", REMINDER, "Réviser intégrales", "Reminders", due=due),
                     ExternalItem("r2", REMINDER, "DS de maths", "Reminders", due=NOW + timedelta(days=10)))
    settings.set_(s, "reminder_lists_by_type", {"study": "École"})
    runner.sync(s, st, NOW, dry_run=False)
    assert st.get("r1").alarms == [due - timedelta(days=2), due - timedelta(days=1)]
    assert st.get("r1").list_name == "École"
    exam = s.query(SecretaryAction).filter_by(kind="add_exam").one()
    assert exam.status == "proposed"  # an exam always waits for your tap
    al = s.query(SecretaryAction).filter_by(kind="reminder_alarms", dedupe_key="alarms:r1").one()
    assert actions.undo(s, al.id, st) and st.get("r1").alarms == []
    mv = s.query(SecretaryAction).filter_by(kind="reminder_move").one()
    assert actions.undo(s, mv.id, st) and st.get("r1").list_name == "Reminders"
    runner.sync(s, st, NOW + timedelta(minutes=5), dry_run=False)  # not redone (same key)
    assert st.get("r1").alarms == []


def test_watcher_dry_run_only_proposes(s):
    st = _store_with(ExternalItem("r1", REMINDER, "Réviser intégrales", "Reminders", due=NOW + timedelta(days=5)))
    runner.sync(s, st, NOW, dry_run=True)
    assert st.get("r1").alarms == []
    assert all(a.status == "proposed" for a in s.query(SecretaryAction))


def test_missing_date_prompt_and_duplicates(s):
    st = _store_with(ExternalItem("r1", REMINDER, "Appeler la banque", "Reminders"),
                     ExternalItem("r2", REMINDER, "appeler la BANQUE !", "Reminders"))
    runner.sync(s, st, NOW, dry_run=False)
    links = runner.inbox(s)
    assert watcher.duplicates(links) == {lk.id for lk in links}
    lk = links[0]
    assert "due 29/11" in watcher.set_due(s, st, lk.id, "tomorrow", now_dt=NOW)
    assert local_date(st.get(lk.external_id).due) == TODAY + timedelta(days=1)


def test_cleanup_archives_only_our_old_blocks(s):
    st = FakeStore()
    task = catalog.add_task(s, "old task", "", "homework", None, 60, 2)
    old = Block(task_id=task.id, start=NOW - timedelta(days=10), end=NOW - timedelta(days=10) + timedelta(hours=1), state="approved",
                kind="homework", title="old")
    s.add(old)
    s.flush()
    st.ensure_list(REMINDER, "Atlas")
    item = st.get(st.create(REMINDER, "Atlas", ItemSpec("old")))
    s.add(AppleLink(key=f"{REMINDER}|block:{old.id}", kind=REMINDER, external_id=item.id, title="old",
                    list_name="Atlas", created_by_app=True))
    s.add(AppleLink(key=f"{REMINDER}|inbox:x", kind=REMINDER, external_id="mine", title="mine",
                    list_name="Reminders", created_by_app=False))
    s.flush()
    out = watcher.cleanup(s, st, NOW)
    assert len(out) == 1 and st.get(item.id).list_name == settings.get(s, "apple_archive_name")
    assert st.get(item.id).completed


# ---------------------------------------------------------------- Moodle
MOODLE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//\r\n"
    "BEGIN:VEVENT\r\nUID:m1\r\nDTSTART:{d}\r\nDTEND:{d}\r\nSUMMARY:TP 3 Informatique est à rendre\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:m2\r\nDTSTART:{d}\r\nDTEND:{d}\r\nSUMMARY:Quiz opens\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def test_moodle_import_adds_then_updates(s, monkeypatch):
    monkeypatch.setattr("planner.services.imports.today", lambda: TODAY)
    d1 = (NOW + timedelta(days=4)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    r = imports.import_moodle(s, MOODLE.format(d=d1).encode())
    assert r.added == 1
    t = s.query(Task).filter_by(source="moodle").one()
    assert t.title == "TP 3 Informatique" and t.subject == "Informatique"
    d2 = (NOW + timedelta(days=6)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    r = imports.import_moodle(s, MOODLE.format(d=d2).encode())
    assert r.added == 0 and r.updated == 1
    assert local_date(t.deadline) == TODAY + timedelta(days=6)


# ---------------------------------------------------------------- ADE changes
def _ev(uid, start, loc="A1", title="TD Maths"):
    return RawEvent(uid, title, start, add_minutes(start, 90), loc, "", False)


def test_ade_change_detection_and_alert(s, rules, monkeypatch):
    monkeypatch.setattr("planner.services.imports.now", lambda: NOW)
    lo, hi = TODAY, TODAY + timedelta(days=30)
    mon = local_dt(TODAY + timedelta(days=2), time(10, 0))
    imports.upsert_events(s, "ade", [_ev("a", mon), _ev("b", add_minutes(mon, 120)), _ev("c", add_minutes(mon, 1440))], lo, hi, rules)
    assert s.query(EventChange).count() == 0  # first import: no alerts
    task = catalog.add_task(s, "DM Physique", "Physique", "homework", None, 60, 2)
    blk = Block(task_id=task.id, start=local_dt(TODAY + timedelta(days=2), time(14, 0)), end=local_dt(TODAY + timedelta(days=2), time(15, 0)),
                state="approved", kind="homework", title="DM Physique")
    s.add(blk)
    s.flush()
    moved = local_dt(TODAY + timedelta(days=2), time(14, 0))
    imports.upsert_events(s, "ade", [_ev("a", moved), _ev("b", add_minutes(mon, 120), loc="B2")], lo, hi, rules)
    ch = {c.change: c for c in s.query(EventChange)}
    assert set(ch) == {"moved", "room", "cancelled"}
    assert ch["moved"].conflicts == ["DM Physique"]
    assert "→ 14:00" in imports.describe_change(ch["moved"]) and "clashes" in imports.describe_change(ch["moved"])
    msg = messages.ade_alert(list(ch.values()), True)
    assert "/checkin/replan" in msg.link and msg.dedupe_key.startswith("ade:")



def test_reimport_applies_new_rules_and_ignored_titles_dont_alert(s, rules, monkeypatch):
    import re

    monkeypatch.setattr("planner.services.imports.now", lambda: NOW)
    lo, hi = TODAY, TODAY + timedelta(days=30)
    mon = local_dt(TODAY + timedelta(days=2), time(10, 0))
    lv = RawEvent("lv", "FIMI:2:S0::LV:EDT::N #008", mon, add_minutes(mon, 120), "", "", False)
    sou = RawEvent("sou", "FIMI:2:S0::SOU:EDT::N #019", add_minutes(mon, 180), add_minutes(mon, 240), "", "", False)
    rules.subjects, rules.ignore = [], []  # first import: no rules for LV / SOU yet
    imports.upsert_events(s, "ade", [lv, sou], lo, hi, rules)
    rules.subjects = [("LV2", [re.compile("::LV:")])]
    rules.ignore = [re.compile("::SOU:")]
    imports.upsert_events(s, "ade", [lv, sou], lo, hi, rules)  # same ADE data, new rules
    evs = {e.uid: e for e in s.query(Event)}
    assert evs["lv"].subject == "LV2"
    assert evs["sou"].status == "cancelled" and s.query(EventChange).count() == 0

# ---------------------------------------------------------------- email (fake IMAP)
def _raw(sender, subject, body, mid):
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"], m["Date"] = sender, subject, mid, "Sat, 28 Nov 2026 10:00:00 +0100"
    m.set_content(body)
    return m.as_bytes()


class FakeIMAP:
    def __init__(self, mails):
        self.mails, self.calls = mails, []

    def __call__(self, host):
        return self

    def login(self, u, p):
        self.calls.append("login")

    def select(self, folder, readonly=False):
        assert readonly  # never changes the mailbox
        return "OK", [b"2"]

    def search(self, charset, crit):
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.mails)))]

    def fetch(self, num, what):
        assert "PEEK" in what  # never marks as read
        raw = self.mails[int(num) - 1]
        if "HEADER.FIELDS" in what:
            return "OK", [(b"", raw.split(b"\n\n", 1)[0])]
        self.calls.append(f"body{int(num)}")
        return "OK", [(b"", raw)]

    def logout(self):
        pass


def test_imap_reads_every_mail_read_only():
    imap = FakeIMAP([_raw("scol@insa-lyon.fr", "Dossier à rendre avant le 02/12", "Merci", "<1@x>"),
                     _raw("promo@example.com", "-50%", "Pub", "<2@x>")])
    mails, left = fetch_recent("h", "u", "p", "INBOX", date.today(), lambda mid: False, connect=imap)
    assert sorted(m.subject for m in mails) == ["-50%", "Dossier à rendre avant le 02/12"] and left == 0
    assert parse_message(_raw("a@b.c", "=?utf-8?q?R=C3=A9union?=", "x", "<3@x>")).subject == "Réunion"


def test_email_process_convert_and_exam_hint(s):
    n = emails.process(s, [
        RawMail("<1>", "scol@insa-lyon.fr", "Dossier à rendre avant le 02/12", NOW, "Merci"),
        RawMail("<2>", "prof@insa-lyon.fr", "Interrogation écrite", NOW, "Interrogation le 07/12 en TD."),
        RawMail("<3>", "promo@example.com", "Pub", NOW, "secret text"),
    ], NOW)
    assert n == 2
    promo = s.query(EmailItem).filter_by(message_id="<3>").one()
    assert promo.status == "ignored" and promo not in emails.inbox(s)  # not on the allow-list: stored, not in the Inbox
    d = s.query(EmailItem).filter_by(message_id="<1>").one()
    assert d.triage == "deadline" and local_date(d.deadline) == datetime(2026, 12, 2).date()
    tid = emails.to_task(s, d.id)
    assert s.get(Task, tid).deadline == d.deadline and d.status == "task"
    assert emails.to_task(s, d.id) is None  # already handled
    ex = s.query(EmailItem).filter_by(message_id="<2>").one()
    assert ex.exam_hint.get("date") == "2026-12-07"
    assert emails.add_exam_from_hint(s, ex.id) and s.query(Exam).count() == 1


def test_email_llm_summary_is_validated(s):
    settings.set_(s, "email_llm", True)
    adapter.set_llm(FakeLLM('{"title": "x", "est_minutes": 99999, "deadline": "bad", "subject": "", "is_actionable": true}'))
    emails.process(s, [RawMail("<9>", "a@insa-lyon.fr", "Info", NOW, "Bonjour")], NOW)
    it = s.query(EmailItem).filter_by(message_id="<9>").one()
    assert it.est_minutes == 30 and it.summary == "Info"  # bad answer rejected -> rules kept


def test_email_not_configured_fails_gracefully(s, monkeypatch):
    for k in ("IMAP_USER", "IMAP_APP_PASSWORD", "EMAIL_1_USER"):
        monkeypatch.delenv(k, raising=False)
    r = emails.refresh(s)
    assert not r.ok and "EMAIL_1_USER" in r.summary()


# ---------------------------------------------------------------- LLM validation
def test_llm_off_and_bad_answers():
    facts = ["12 blocks, 9.5 of 14.0 study hours used.", "Busiest day: Tue with 2h."]
    assert llm.explain_week(facts) == (facts, False)
    adapter.set_llm(FakeLLM("You have 40 blocks this week!"))  # invented number
    assert llm.explain_week(facts) == (facts, False)
    adapter.set_llm(FakeLLM("Twelve blocks, 9.5 of 14.0 hours.\nTuesday is the big day (2h)."))
    lines, ok = llm.explain_week(facts)
    assert ok and len(lines) == 2
    adapter.set_llm(FakeLLM("not json at all"))
    assert llm.suggest_tiny_step("DM", "homework", "fallback") == ("fallback", False)
    adapter.set_llm(FakeLLM('{"tiny_step": "Open the DM at question 1"}'))
    assert llm.suggest_tiny_step("DM", "homework", "fallback") == ("Open the DM at question 1", True)


def test_syllabus_rules_and_llm_validation():
    mods = llm.parse_syllabus_rules("Week 1: Variables (1h30)\n- Loops 40 min\n\nx")
    assert mods == [("Variables", 90), ("Loops", 40)]
    adapter.set_llm(FakeLLM('{"modules": [{"title": "A", "minutes": 5000}]}'))  # invalid -> rules
    assert llm.parse_syllabus("Intro 30 min")[0] == [("Intro", 30)]


def test_edit_parser_rules():
    tz = local_dt(TODAY, time(0)).tzinfo
    ws = week_start(TODAY + timedelta(days=2))
    days = [ws + timedelta(days=i) for i in range(7)]
    blocks = [(1, "Gym — push", local_dt(days[1], time(18, 0)).astimezone(tz)),
              (2, "Révision séries", local_dt(days[2], time(20, 0)).astimezone(tz)),
              (3, "DM Physique — Mécanique", local_dt(days[3], time(19, 0)).astimezone(tz))]
    from planner.config import TZ

    p = llm.parse_edit_rules("move gym to Thursday 18:00", blocks, days, TODAY + timedelta(days=1), TZ)
    assert p.op == "move" and p.block_id == 1 and local_date(p.new_start) == days[3]
    p = llm.parse_edit_rules("déplace le gym à jeudi 19h", blocks, days, TODAY + timedelta(days=1), TZ)
    assert p and p.block_id == 1 and p.new_start.astimezone(TZ).hour == 19
    assert llm.parse_edit_rules("drop révision séries", blocks, days, TODAY, TZ).op == "drop"
    p = llm.parse_edit_rules("shorten DM to 30 min", blocks, days, TODAY, TZ)
    assert p.op == "resize" and p.minutes == 30
    assert llm.parse_edit_rules("hello there", blocks, days, TODAY, TZ) is None


def test_edit_llm_must_name_a_real_block():
    from planner.config import TZ

    adapter.set_llm(FakeLLM('{"op": "drop", "block_id": 999}'))
    assert llm.parse_edit_llm("bin it", [(1, "Gym", NOW)], [TODAY], TZ) is None


# ---------------------------------------------------------------- goals
def test_goal_share_and_boost(s):
    g = goals.add_goal(s, "CS50", "#CS50", "month", 8, TODAY)
    assert g.tag == "cs50" and goals.period(g)[1] == datetime(2026, 12, 1).date()
    t = catalog.add_task(s, "CS50 week 1", "", "project", None, 120, 2)
    t.goal_tag = "cs50"
    st = goals.status(s, g, TODAY)
    assert st.done_h == 0 and st.behind_this_week and "cs50" in goals.boosted_tags(s, TODAY)
    s.add(Block(task_id=t.id, start=NOW - timedelta(hours=3), end=NOW - timedelta(hours=1), state="approved",
                kind="project", title="CS50", result="done", actual_minutes=480))
    s.flush()
    assert goals.status(s, g, TODAY).fraction == 1.0 and "cs50" not in goals.boosted_tags(s, TODAY)


def test_quick_capture_tag(rules):
    from planner.quick_capture import parse_quick

    assert parse_quick("CS50 problem set #cs50 1h", TODAY, rules).goal_tag == "cs50"


# ---------------------------------------------------------------- brief timing rules
def test_afternoon_and_morning_time():
    due = local_dt(TODAY, time(16, 45))
    assert catchup.afternoon(add_minutes(due, -5), due, False).action == "wait"
    assert catchup.afternoon(add_minutes(due, 30), due, False).action == "send"
    assert catchup.afternoon(add_minutes(due, 120), due, False).action == "skip"
    assert catchup.afternoon(add_minutes(due, 1), due, True).action == "skip"
    fb = local_dt(TODAY, time(7, 30))
    assert catchup.morning_time(local_dt(TODAY, time(8, 0)), 45, fb) == local_dt(TODAY, time(7, 15))
    assert catchup.morning_time(local_dt(TODAY, time(6, 15)), 45, fb) == local_dt(TODAY, time(6, 0))
    assert catchup.morning_time(None, 45, fb) == fb


# ---------------------------------------------------------------- demo + week explain/edit
@pytest.fixture()
def demo_s(session, monkeypatch):
    from planner.services import demo

    monkeypatch.setattr("planner.services.demo.now", lambda: NOW)
    monkeypatch.setattr("planner.services.imports.today", lambda: TODAY)
    demo.load_demo(session, now_dt=NOW)
    session.flush()
    return session


def test_demo_has_secretary_data(demo_s):
    assert demo_s.query(EmailItem).filter(EmailItem.status == "new").count() == 3  # scolarité, interro, DS topics
    assert demo_s.query(Task).filter_by(source="moodle").count() == 1
    assert demo_s.query(EventChange).count() == 1
    assert actions.since(demo_s, NOW - timedelta(days=1))


def test_week_facts_and_edit_flow(demo_s, monkeypatch):
    monkeypatch.setattr("planner.services.explain.now", lambda: NOW)
    ws = week_start(TODAY)
    facts = explain.week_facts(demo_s, ws)
    assert facts and "blocks" in facts[0]
    lines, from_llm = explain.explain(demo_s, ws)
    assert lines and not from_llm
    b = demo_s.query(Block).filter(Block.state == "approved", Block.result.is_(None), Block.start > NOW,
                                   Block.kind == "gym").first()
    assert b is not None
    prev = explain.understand(demo_s, ws, "drop gym")
    assert prev.ok and prev.proposal.op == "drop"
    assert explain.apply(demo_s, "drop", prev.proposal.block_id, None, None) == []
    assert demo_s.get(Block, prev.proposal.block_id).state != "approved"
    assert not explain.understand(demo_s, ws, "qwerty").ok


def test_morning_and_night_briefs_fit_a_screen(demo_s):
    lines = messages.morning_content(demo_s, NOW)
    assert len(lines) <= messages.MAX_LINES
    night = messages.night_debrief(demo_s, NOW.replace(hour=21))
    assert night is None or "/secretary" in night.text or night.link


def test_event_model_untouched_by_room_change_helper(demo_s):
    c = demo_s.query(EventChange).one()
    ev = demo_s.get(Event, c.event_id)
    assert ev.location == c.new_location and "room" in imports.describe_change(c)
