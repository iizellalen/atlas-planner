"""Phase 4: extras. Pure engine helpers, travel mode, grades, applications / waiting,
what-if (nothing saved), GitHub / Codeforces "done" (fake APIs) + level 2 + undo, coach,
leave-by / accountability messages, reply drafts, the arrived-home hook. No internet."""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from planner import config, settings
from planner.engine import extras
from planner.engine.types import Busy, Window
from planner.jobs import runner
from planner.llm import adapter
from planner.models import Block, EmailItem, Event, Outbox, SecretaryAction, Task
from planner.secretary import actions
from planner.services import catalog, coach, coding, demo, emails, grades, pipeline, planning, whatif
from planner.timeutil import local_date, local_dt, week_start

from conftest import MON, at

NOW = local_dt(date(2026, 11, 28), time(15, 0))  # Saturday 28 Nov 2026
TODAY = local_date(NOW)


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


def _block(s, title="Code project", kind="project", start=None, minutes=60, subject="") -> Block:
    start = start or NOW - timedelta(hours=3)
    t = Task(title=title, category=kind, subject=subject, est_minutes=minutes, remaining_minutes=minutes)
    s.add(t)
    s.flush()
    b = Block(task_id=t.id, start=start, end=start + timedelta(minutes=minutes), state="approved", kind=kind, title=title)
    s.add(b)
    s.flush()
    return b


# ---------------------------------------------------------------- pure helpers
def test_grade_multiplier_only_adds_time():
    assert extras.grade_multiplier(14, 1, 10) == 1.0
    assert extras.grade_multiplier(8, 1, 10) == 1.25
    assert extras.grade_multiplier(14, 3, 10) == 1.1
    assert extras.grade_multiplier(8, 10, 10) == pytest.approx(1.25 * 1.25)


def test_leisure_rotate_and_leave_by():
    assert extras.leisure_earned([60, 30], 50) == 45
    assert extras.rotate([], 3) == "" and extras.rotate(["a", "b"], 3) == "b"
    assert extras.travel_minutes("Gymnase Doua — salle 2", {"gymnase": 15}) == 15
    assert extras.travel_minutes("Amphi", {"gymnase": 15}) is None
    assert extras.leave_by(at(MON, "14:00"), 15) == at(MON, "13:40")


def test_common_free_removes_both_calendars():
    w = [Window(at(MON, "18:00"), at(MON, "22:00"), "medium")]
    mine = [Busy(at(MON, "19:00"), at(MON, "19:30"), "meal")]
    theirs = [Busy(at(MON, "18:00"), at(MON, "18:30"), "class"), Busy(at(MON, "21:30"), at(MON, "22:00"), "class")]
    assert extras.common_free(w, mine, theirs) == [(at(MON, "19:30"), at(MON, "21:30"))]  # 18:30-19:00 is < 45 min


def test_activity_in_block_window():
    a, z = at(MON, "18:00"), at(MON, "19:00")
    assert extras.activity_in_block(a, z, [at(MON, "20:30")])
    assert not extras.activity_in_block(a, z, [at(MON, "17:59"), at(MON, "21:01")])


# ---------------------------------------------------------------- travel mode
def test_travel_day_gets_light_cap_and_no_gym(s):
    settings.set_(s, "travel_days", [MON.isoformat()])
    cfg = planning.scheduler_config(s, MON)
    assert cfg.cap_for(MON) == 30 and cfg.cap_for(MON + timedelta(days=1)) == 150
    assert planning.capacity(s, MON).per_day[MON][1] == 30
    assert all(local_date(w.start) != MON for w in planning.gym_windows(s, planning.week_days(MON)))


# ---------------------------------------------------------------- grades
def test_weak_subject_scores_higher(s):
    t_phys = Task(title="DM", subject="Physique")
    t_math = Task(title="DM", subject="Maths")
    s.add_all([t_phys, t_math])
    grades.add(s, "Physique", 7, 2, TODAY)
    grades.add(s, "Maths", 15, 1, TODAY)
    with pytest.raises(ValueError):
        grades.add(s, "Maths", 25, 1, TODAY)
    s.info["grade_mult"] = grades.subject_multipliers(s)
    assert planning.task_score(t_phys, s, NOW) > planning.task_score(t_math, s, NOW)


# ---------------------------------------------------------------- applications + waiting
def test_application_deadline_becomes_task_and_stage_closes_it(s):
    a = pipeline.add_application(s, "BNP", "Spring week", NOW + timedelta(days=10))
    t = s.get(Task, a.task_id)
    assert t.status == "open" and t.deadline == NOW + timedelta(days=10)
    pipeline.set_stage(s, a.id, "applied")
    assert t.status == "done"
    b = pipeline.add_application(s, "SG", "", None)
    assert b.task_id is None


def test_waiting_overdue_goes_into_morning_brief(s):
    from planner.jobs import messages

    pipeline.add_waiting(s, "Prof. Martin", "stage letter", TODAY - timedelta(days=5))
    pipeline.add_waiting(s, "Club", "keys", TODAY - timedelta(days=1))
    assert [w.who for w in pipeline.overdue_waiting(s, TODAY)] == ["Prof. Martin"]
    assert any("Prof. Martin" in ln for ln in messages.morning_content(s, NOW))


# ---------------------------------------------------------------- what-if
def test_whatif_shows_what_breaks_and_saves_nothing(s):
    demo.load_demo(s, NOW)
    s.flush()
    ws = week_start(TODAY) + timedelta(days=7)
    n_tasks = s.scalar(select(func.count(Task.id)))
    n_blocks = s.scalar(select(func.count(Block.id)))
    r = whatif.simulate(s, ws, extra_minutes=3000, title="Huge course", extra_gym=1, now_dt=NOW)
    assert r.after.load_min >= r.before.load_min
    assert r.broken  # 50 h of new work can't all fit
    assert s.scalar(select(func.count(Task.id))) == n_tasks
    assert s.scalar(select(func.count(Block.id))) == n_blocks


# ---------------------------------------------------------------- GitHub / Codeforces done + level 2
def _fake_commits(times):
    return lambda repo, since, until: times


def test_commit_proposes_done_then_level2_does_it_and_undo_restores(s):
    settings.set_(s, "github_repos", ["me/plannner"])
    b = _block(s)
    commit = [b.end + timedelta(minutes=10)]
    out = coding.detect_done(s, NOW, commits=_fake_commits(commit))
    a = s.scalars(select(SecretaryAction).where(SecretaryAction.kind == "mark_done")).one()
    assert a.status == "proposed" and b.result is None and out

    b2 = _block(s, title="Code more")
    settings.set_(s, "autonomy_level", 2)
    settings.set_(s, "auto_rules", ["mark_done"])
    coding.detect_done(s, NOW, commits=_fake_commits([b2.start + timedelta(minutes=5)]))
    a2 = s.scalars(select(SecretaryAction).where(SecretaryAction.dedupe_key == f"mark_done:{b2.id}")).one()
    assert a2.status == "done" and b2.result == "done" and b2.task.status == "done"
    assert actions.undo(s, a2.id)
    assert b2.result is None and b2.task.status == "open" and b2.task.remaining_minutes == 60


def test_level2_without_the_rule_still_asks_and_exams_always_ask(s):
    settings.set_(s, "autonomy_level", 2)
    assert not actions.allowed(s, "mark_done")
    settings.set_(s, "auto_rules", ["mark_done", "add_exam"])
    assert actions.allowed(s, "mark_done") and not actions.allowed(s, "add_exam")


def test_codeforces_submission_and_failing_api(s):
    settings.set_(s, "codeforces_handle", "tourist")
    settings.set_(s, "github_repos", ["me/x"])
    b = _block(s, title="Codeforces practice", kind="other")

    def boom(*a):
        raise ConnectionError

    out = coding.detect_done(s, NOW, commits=boom, subs=lambda h, since: [b.start + timedelta(minutes=20)])
    assert any("github me/x failed" in x for x in out)
    assert s.scalars(select(SecretaryAction).where(SecretaryAction.dedupe_key == f"mark_done:{b.id}")).one()


def test_add_contest_creates_event_and_upsolve_task(s):
    from planner.ingest.codeforces import Contest

    c = Contest(1999, "Div. 2 Round", NOW + timedelta(days=2), 120)
    t = coding.add_contest(s, c)
    assert t.not_before == c.start + timedelta(minutes=120) and t.category == "project"
    assert s.scalars(select(Event).where(Event.title == "Codeforces: Div. 2 Round")).one().is_fixed


# ---------------------------------------------------------------- coach
def test_coach_answers_from_facts(s):
    for i, res in enumerate(["missed", "missed", "done"]):
        b = _block(s, title="Physique DM", kind="homework", subject="Physique", start=NOW - timedelta(days=i + 1))
        b.result = res
        b.skip_reason = "too tired" if res == "missed" else ""
    lines, from_llm = coach.answer(s, "Why do I keep skipping physique?", NOW)
    assert not from_llm
    text = " ".join(lines)
    assert "Physique: 3 blocks" in text and "too tired" in text and "33% started" in text


def test_coach_rejects_llm_numbers_not_in_facts(s):
    class Liar:
        name = "fake"

        def complete(self, prompt, system="", want_json=False):
            return "You skipped 99 times."

    b = _block(s, subject="Physique")
    b.result = "missed"
    adapter.set_llm(Liar())
    lines, from_llm = coach.answer(s, "physique", NOW)
    assert not from_llm and "99" not in " ".join(lines)


# ---------------------------------------------------------------- notifications
def test_leave_by_and_accountability_messages(s):
    settings.set_(s, "place_travel_min", {"gymnase": 15})
    start = local_dt(TODAY + timedelta(days=1), time(14, 0))  # Sunday 29 Nov
    s.add(Event(source="manual", uid="g1", title="Sport", start=start, end=start + timedelta(hours=1), location="Gymnase C"))
    settings.set_(s, "accountability_enabled", True)
    s.flush()
    runner.run_notifications(s, start - timedelta(minutes=25), dry_run=True)
    assert s.scalars(select(Outbox).where(Outbox.kind == "leave")).one().text.startswith("🚶 Leave by 13:40")
    runner.run_notifications(s, local_dt(TODAY + timedelta(days=1), time(20, 30)), dry_run=True)
    acc = s.scalars(select(Outbox).where(Outbox.kind == "accountability")).one()
    assert acc.link == "" and "Week of" in acc.text


def test_gym_nudge_shows_reward(s):
    from planner.jobs import messages

    settings.set_(s, "rewards", ["Podcast"])
    b = _block(s, title="Gym", kind="gym")
    from planner.services import starting

    assert "🎧 Unlocked: Podcast" in messages.block_nudge(b, NOW, reward=starting.reward(s, b)).text


def test_reply_draft_fallback_never_sends(s):
    e = EmailItem(message_id="m1", sender="Prof <prof@insa-lyon.fr>", subject="TP noté")
    s.add(e)
    s.flush()
    text, from_llm = emails.reply_draft(s, e.id)
    assert "TP noté" in text and not from_llm


# ---------------------------------------------------------------- arrived-home hook
def test_hook_needs_the_token(db_path, monkeypatch):
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    from planner.web.app import create_app

    c = TestClient(create_app(), base_url="http://my-mac.ts.net", client=("100.64.0.7", 1))  # not local: no login
    monkeypatch.delenv("PLANNNER_HOOK_TOKEN", raising=False)
    assert c.post("/hook/home?token=x").status_code == 404
    monkeypatch.setenv("PLANNNER_HOOK_TOKEN", "s3cret-token")
    assert c.post("/hook/home?token=wrong").status_code == 404
    r = c.post("/hook/home?token=s3cret-token")
    assert r.status_code == 200 and r.text == "dry_run"
    assert c.get("/extras", follow_redirects=False).status_code == 303  # other pages still need the login
