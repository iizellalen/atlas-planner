"""The web app: every page renders, login rules, and the main flows (no browser, no internet)."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from planner import config, settings
from planner.db import session_scope
from planner.models import Block, Task
from planner.services import demo
from planner.timeutil import local_date, now, today, week_start
from planner.web import auth

LOCAL = ("127.0.0.1", 5000)


@pytest.fixture()
def demo_db(db_path, monkeypatch):
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    with session_scope(db_path) as s:
        demo.load_demo(s)
        settings.set_kv(s, "demo_loaded", True)
    return db_path


@pytest.fixture()
def client(demo_db):
    from planner.web.app import create_app

    return TestClient(create_app(), base_url="http://localhost", client=LOCAL)


PAGES = [
    "/", "/week", "/checkin", "/checkin/replan", "/tasks", "/tasks?show=all&auto=1", "/courses", "/exams", "/more",
    "/dashboard", "/history", "/apple", "/now", "/now?minutes=90", "/overwhelmed",
    "/inbox", "/secretary", "/goals", "/brief/morning", "/brief/afternoon", "/week/why",
    "/extras", "/whatif", "/whatif?minutes=600&gym=1&title=CS50", "/grades", "/pipeline", "/coach",
    "/coach?q=why+do+I+skip+physics", "/buddy", "/week/print",
    *[f"/review?step={i}" for i in range(1, 6)],
    *[f"/settings?tab={t}" for t in
      ["calendars", "energy", "capacity", "routines", "gym", "revision", "slots", "plan", "notify", "data"]],
]


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text[:500]
    assert "Traceback" not in r.text


def test_pwa_files_are_public(demo_db):
    from planner.web.app import create_app

    outside = TestClient(create_app(), base_url="http://my-mac.tail1234.ts.net", client=("100.64.0.7", 1))
    for path in ("/manifest.webmanifest", "/sw.js", "/static/app.css", "/static/icons/apple-touch-icon.png", "/health"):
        assert outside.get(path).status_code == 200, path


def test_no_password_means_this_mac_only(demo_db):
    from planner.web.app import create_app

    app = create_app()
    assert TestClient(app, base_url="http://localhost", client=LOCAL).get("/").status_code == 200
    # Through Tailscale (other host name / forwarded): refused -> login page explains how to set a password
    via_ts = TestClient(app, base_url="http://my-mac.tail1234.ts.net", client=LOCAL, follow_redirects=False)
    r = via_ts.get("/week")
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    fwd = TestClient(app, base_url="http://localhost", client=LOCAL, follow_redirects=False)
    assert fwd.get("/", headers={"X-Forwarded-For": "100.64.0.7"}).status_code == 303


def test_login_with_password(demo_db, monkeypatch):
    from planner.web.app import create_app

    monkeypatch.setenv("PLANNNER_PASSWORD_HASH", auth.hash_password("correct horse battery"))
    auth._failures.clear()
    c = TestClient(create_app(), base_url="http://my-mac.tail1234.ts.net", client=("100.64.0.7", 1), follow_redirects=False)
    assert c.get("/checkin?day=2026-11-30").headers["location"] == "/login?next=/checkin?day=2026-11-30"
    assert "Wrong password" in c.post("/login", data={"password": "nope", "next": "/"}).text
    r = c.post("/login", data={"password": "correct horse battery", "next": "/checkin"})
    assert r.status_code == 303 and r.headers["location"] == "/checkin"
    assert c.get("/checkin").status_code == 200
    c.post("/logout")
    assert c.get("/").status_code == 303


def test_login_lockout_and_safe_redirect(demo_db, monkeypatch):
    from planner.web.app import create_app

    monkeypatch.setenv("PLANNNER_PASSWORD_HASH", auth.hash_password("correct horse battery"))
    auth._failures.clear()
    c = TestClient(create_app(), base_url="http://localhost", client=LOCAL, follow_redirects=False)
    r = c.post("/login", data={"password": "correct horse battery", "next": "https://evil.example/x"})
    assert r.headers["location"] == "/"  # never redirects to another website
    for _ in range(auth.MAX_FAILURES):
        c.post("/login", data={"password": "bad"})
    assert "Too many tries" in c.post("/login", data={"password": "correct horse battery"}).text
    auth._failures.clear()


def test_password_hash_roundtrip():
    h = auth.hash_password("un mot de passe")
    assert h.startswith("scrypt:") and "$" not in h
    assert auth.verify_password("un mot de passe", h)
    assert not auth.verify_password("autre", h)
    assert not auth.verify_password("x", "garbage")


def test_cross_site_post_is_refused(client):
    r = client.post("/capture", data={"text": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_quick_capture_adds_a_task(client, demo_db):
    r = client.post("/capture", data={"text": "Physique DM due Fri ~2h", "back": "/tasks"})
    assert r.status_code == 200 and "Added" in r.text
    with session_scope(demo_db) as s:
        t = s.scalars(select(Task).where(Task.title.like("%DM%"), Task.est_minutes == 120)).first()
        assert t is not None and t.subject == "Physique"


def test_week_generate_approve_export(client, demo_db):
    nxt = (week_start(today()) + timedelta(days=7)).isoformat()
    assert "Proposal ready" in client.post("/week/generate", data={"ws": nxt}).text
    assert "Week approved" in client.post("/week/approve", data={"ws": nxt}).text
    r = client.get(f"/week/export.ics?ws={nxt}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert b"BEGIN:VALARM" in r.content


def test_block_start_move_and_drop(client, demo_db):
    with session_scope(demo_db) as s:
        b = s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None), Block.start > now())).first()
        bid = b.id
    assert client.get(f"/blocks/{bid}").status_code == 200
    client.post(f"/blocks/{bid}/start")
    with session_scope(demo_db) as s:
        assert s.get(Block, bid).started_at is not None
    assert "Move" in client.get(f"/blocks/{bid}/move").text
    bad = client.post(f"/blocks/{bid}/move", data={"day": "2026-01-01", "start": "nope", "minutes": "30"})
    assert "19:30" in bad.text  # error shown, nothing moved
    client.post(f"/blocks/{bid}/drop", data={"back": "/week"})
    with session_scope(demo_db) as s:
        assert s.get(Block, bid).state == "dropped"


def test_checkin_then_replan_diff_then_approve(client, demo_db):
    with session_scope(demo_db) as s:
        open_blocks = list(s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None)).order_by(Block.start)))
        b = open_blocks[0]
        day, bid = local_date(b.start), b.id
    r = client.post("/checkin", data={"day": day.isoformat(), f"r{bid}": "half", f"f{bid}": "½ left"})
    assert r.status_code == 200 and "Re-plan the rest of the week" in r.text
    with session_scope(demo_db) as s:
        assert s.get(Block, bid).result == "half"
    m = re.search(r'name="fp" value="([0-9a-f]+)"', r.text)
    if m:  # there is something to approve
        assert client.post("/checkin/replan", data={"fp": "stale"}).text.count("plan changed") == 1
        done = client.post("/checkin/replan", data={"fp": m.group(1)})
        assert "Re-plan applied" in done.text


def test_mode_switch_and_settings_save(client, monkeypatch):
    r = client.post("/settings/notify", data={"notify_morning": "1", "morning_brief_time": "07:30", "nudge_lead_min": "10"})
    assert r.status_code == 200 and 'value="07:30"' in r.text
    r = client.post("/settings/notify", data={"action": "test"})
    assert "Test message: dry_run" in r.text
    r = client.post("/settings/energy", data={"ew-0-day": "0", "ew-0-start": "bad", "ew-0-end": "22:00", "ew-0-energy": "low"})
    assert "times like 19:30" in r.text


def test_404_page(client):
    assert client.get("/no-such-page").status_code == 404


# ---------------------------------------------------------------- Phase 2 pages
def _next_open_block(demo_db):
    with session_scope(demo_db) as s:
        b = s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None), Block.start > now())
                      .order_by(Block.start)).first()
        return b.id if b else None


def test_block_buttons_snooze_not_today_focus(client, demo_db):
    bid = _next_open_block(demo_db)
    assert "⏰ 10 min" in client.get(f"/blocks/{bid}").text
    assert "one last ping" in client.post(f"/blocks/{bid}/snooze").text
    client.post(f"/blocks/{bid}/start")
    page = client.get(f"/blocks/{bid}").text
    assert "focus time" in page and "Pause" in page
    client.post(f"/blocks/{bid}/focus/pause")
    assert "Resume" in client.get(f"/blocks/{bid}").text
    with session_scope(demo_db) as s:
        later = s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None), Block.id != bid,
                                              Block.start > now()).order_by(Block.start)).first()
        if later is None:  # e.g. Sunday evening: the demo week has no block left -> make one
            b0 = s.get(Block, bid)
            later = Block(task_id=b0.task_id, start=now() + timedelta(hours=1), end=now() + timedelta(hours=2),
                          state="approved", kind=b0.kind, title=b0.title)
            s.add(later)
            s.flush()
        lid = later.id
    client.post(f"/blocks/{lid}/not-today", data={"reason": "too tired"})
    with session_scope(demo_db) as s:
        assert s.get(Block, lid).skip_reason == "too tired"


def test_motivated_now_start(client):
    page = client.get("/now?minutes=60").text
    m = re.search(r'name="task_id" value="(\d+)"><input type="hidden" name="minutes" value="(\d+)"', page)
    assert m
    r = client.post("/now/start", data={"task_id": m.group(1), "minutes": m.group(2)})
    assert "Block created and started" in r.text


def test_week_template_and_history_restore(client, demo_db):
    nxt = (week_start(today()) + timedelta(days=7)).isoformat()
    assert "Exam week" in client.post("/week/template", data={"ws": nxt, "template": "exam"}).text
    client.post("/week/generate", data={"ws": nxt})
    client.post("/week/approve", data={"ws": nxt})
    page = client.get(f"/history?ws={nxt}").text
    m = re.search(r'action="/history/restore/(\d+)"', page)
    assert m and "Plan vs reality" in page
    assert "Plan restored" in client.post(f"/history/restore/{m.group(1)}", headers={"referer": f"http://localhost/history?ws={nxt}"}).text


def test_apple_demo_sync_inbox_and_tick(client):
    r = client.post("/apple/sync")
    assert "Apple:" in r.text and "Inbox" in r.text
    page = client.get("/inbox").text
    m = re.search(r'action="/inbox/reminder/(\d+)"', page)
    assert m
    assert "is now a task" in client.post(f"/inbox/reminder/{m.group(1)}", data={"action": "task", "category": "admin"}).text
    t = re.search(r'action="/apple/demo-tick/(\d+)"', client.get("/apple").text)
    assert t and "Ticked on the (fake) phone" in client.post(f"/apple/demo-tick/{t.group(1)}").text


def test_checkin_big_rock_needs_reason(client, demo_db):
    with session_scope(demo_db) as s:
        b = s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None)).order_by(Block.start)).first()
        b.task.committed = True
        day, bid = local_date(b.start), b.id
    r = client.post("/checkin", data={"day": day.isoformat(), f"r{bid}": "missed"})
    assert "big rock" in r.text
    with session_scope(demo_db) as s:
        assert s.get(Block, bid).result is None
    r = client.post("/checkin", data={"day": day.isoformat(), f"r{bid}": "missed", f"n{bid}": "ill"})
    assert "Re-plan the rest of the week" in r.text


def test_dashboard_screen_time(client):
    assert "Screen time saved" in client.post("/dashboard/screen-time", data={"minutes": "180"}).text
    assert "Start latency" in client.get("/dashboard").text


# ---------------------------------------------------------------- Phase 3 pages
def test_inbox_email_to_task_and_secretary_undo(client, demo_db):
    page = client.get("/inbox").text
    assert "✉️ Emails" in page and "Dossier de bourse" in page and "-50%" not in page and 'class="mailbox"' in page
    m = re.search(r'action="/inbox/email/(\d+)"', page)
    assert "it will be planned" in client.post(f"/inbox/email/{m.group(1)}", data={"action": "task", "minutes": "30"}).text
    sec = client.get("/secretary").text
    m = re.search(r'action="/secretary/(\d+)/undo"', sec)
    assert m and "Moodle" in sec
    assert "Undone." in client.post(f"/secretary/{m.group(1)}/undo", headers={"referer": "http://localhost/secretary"}).text
    r = client.post("/secretary/settings", data={"level": "0", "afternoon_time": "17:00"})
    assert "saved" in r.text
    with session_scope(demo_db) as s:
        assert settings.get(s, "autonomy_level") == 0


def test_goals_page_add_and_archive(client):
    r = client.post("/goals/add", data={"title": "Read 2 books", "tag": "#Lecture", "hours": "6"})
    assert "#lecture" in r.text
    m = re.search(r'action="/goals/(\d+)/archive"', r.text)
    assert m and "Archived" in client.post(f"/goals/{m.group(1)}/archive").text
    assert "needs a title" in client.post("/goals/add", data={"title": "", "tag": ""}).text


def test_week_edit_preview_then_apply(client, demo_db):
    page = client.get("/week").text
    assert "Why this plan?" in page
    ws = week_start(today()).isoformat()
    r = client.post("/week/edit", data={"ws": ws, "text": "qwerty blah"})
    assert "understand which block" in r.text
    with session_scope(demo_db) as s:
        b = s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None), Block.start > now())
                      .order_by(Block.start)).first()
        title = b.title if b else None
    if title:
        r = client.post("/week/edit", data={"ws": ws, "text": f"drop {title}"})
        assert "Do it" in r.text
        op = re.search(r'name="block_id" value="(\d+)"', r.text).group(1)
        r = client.post("/week/edit/apply", data={"ws": ws, "op": "drop", "block_id": op})
        assert "Plan changed." in r.text


def test_task_tiny_step_suggestion_and_goal_tag(client, demo_db):
    with session_scope(demo_db) as s:
        t = s.scalars(select(Task).where(Task.status == "open")).first()
        tid = t.id
    r = client.post(f"/tasks/{tid}/tiny")
    assert "Suggestion" in r.text
    client.post(f"/tasks/{tid}", data={"title": "X task", "category": "homework", "goal_tag": "#Projet", "est": "60", "remaining": "60"})
    with session_scope(demo_db) as s:
        assert s.get(Task, tid).goal_tag == "projet"


def test_course_from_syllabus(client):
    r = client.post("/courses/add/self_paced", data={"name": "Algo", "how": "syllabus", "pace_mode": "pace", "pace": "60",
                                                     "syllabus": "Week 1: Sorting (1h)\nWeek 2: Graphs 45 min"})
    assert "2 modules" in r.text
    assert "no modules" in client.post("/courses/add/self_paced", data={"name": "B", "how": "syllabus", "syllabus": ""}).text


def test_course_archive_restore_delete_buttons(client, demo_db):
    from planner.models import Course

    client.post("/courses/add/self_paced", data={"name": "Zed", "how": "total", "total_h": "2", "mod_size": "30",
                                                 "pace_mode": "pace", "pace": "60"})
    with session_scope(demo_db) as s:
        cid = s.scalars(select(Course).where(Course.name == "Zed")).one().id
        s.get(Course, cid).status = "archived"
    page = client.get("/courses").text
    assert "Archived (" in page and "Restore" in page
    client.post(f"/courses/{cid}/restore")
    with session_scope(demo_db) as s:
        assert s.get(Course, cid).status == "queued"
    assert "Deleted “Zed”" in client.post(f"/courses/{cid}/delete").text
    with session_scope(demo_db) as s:
        assert s.get(Course, cid) is None


def test_revision_settings_form_and_exams_page_weekly_roles(client, demo_db):
    r = client.post("/settings/revision", data={
        "mode": "weekly", "near_wd": "240", "next_wd": "120", "wd_block": "90", "we_day": "360", "we_first": "240",
        "we_start": "09:30", "ie_horizon": "21", "session": "45", "gap": "0.15", "last": "1", "horizon": "21"})
    assert r.status_code == 200
    with session_scope(demo_db) as s:
        assert settings.get(s, "revision_near_weekday_min") == 240
        assert settings.get(s, "revision_weekend_start") == "09:30"
        assert settings.get(s, "revision_mode") == "weekly"
    page = client.get("/exams").text
    assert "Weekly mode" in page and "IE #1" in page


def test_stray_post_never_hides_a_mail_and_put_back(client, demo_db):
    page = client.get("/inbox").text
    mid = re.search(r'action="/inbox/email/(\d+)"', page).group(1)
    assert "Nothing done" in client.post(f"/inbox/email/{mid}", data={}).text
    assert f'action="/inbox/email/{mid}"' in client.get("/inbox").text  # still there
    client.post(f"/inbox/email/{mid}", data={"action": "ignore"})
    assert f'action="/inbox/email/{mid}"' not in client.get("/inbox").text
    assert f"/inbox/email/{mid}/restore" in client.get("/inbox?all=1").text
    assert "Back in your Inbox" in client.post(f"/inbox/email/{mid}/restore").text
    assert f'action="/inbox/email/{mid}"' in client.get("/inbox").text


def test_ignore_in_place(client, demo_db):
    page = client.get("/inbox").text
    mid = re.search(r'hx-post="/inbox/email/(\d+)/ignore"', page).group(1)
    r = client.post(f"/inbox/email/{mid}/ignore", headers={"HX-Request": "true"})
    assert r.status_code == 200 and r.text == ""
    assert f'action="/inbox/email/{mid}"' not in client.get("/inbox").text


def test_posts_from_other_sites_are_refused(client):
    """Also `Origin: null` (what a sandboxed iframe on another website sends)."""
    for origin in ("https://evil.example", "null"):
        r = client.post("/theme", data={"theme": "light"}, headers={"origin": origin}, follow_redirects=False)
        assert r.status_code == 403, origin
    host = client.base_url.netloc.decode()
    for headers in ({"origin": f"http://{host}"}, {}):  # the app's own pages; curl / Shortcuts send no Origin
        assert client.post("/theme", data={"theme": "light"}, headers=headers, follow_redirects=False).status_code == 303
