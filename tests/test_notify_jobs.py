"""Notifications + background job: catch-up rules, router (dedupe / dry-run / fallback), the tick.

No real message is ever sent: channels are fakes and `requests` is patched.
"""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest
from conftest import at

from planner.jobs import catchup
from planner.jobs.runner import run_notifications, tick
from planner.models import Block, Outbox
from planner.notify import Message, NotifyError, router
from planner.notify.callmebot import CallMeBotWhatsApp
from planner.notify.ntfy import Ntfy
from planner.services import demo
from planner.timeutil import local_dt

D = date(2026, 11, 30)  # Monday


# ---------------------------------------------------------------- catch-up rules (pure)
def test_morning_brief_on_time_late_and_stale():
    due = at(D, "07:15")
    assert catchup.morning(at(D, "07:00"), due, False).action == "wait"
    assert catchup.morning(at(D, "07:20"), due, False).action == "send"
    assert catchup.morning(at(D, "09:15"), due, False).action == "send"  # exactly 2 h late is still OK
    assert catchup.morning(at(D, "09:20"), due, False).action == "catchup"  # > 2 h -> short version
    assert catchup.morning(at(D, "21:00"), due, False).action == "skip"  # evening: too late
    assert catchup.morning(at(D + timedelta(days=1), "06:00"), due, False).action == "skip"
    assert catchup.morning(at(D, "07:20"), due, True).action == "skip"  # never twice


def test_nudge_skips_blocks_that_already_ended():
    s, e = at(D, "19:30"), at(D, "20:15")
    assert catchup.nudge(at(D, "19:00"), s, e, 5, False).action == "wait"
    assert catchup.nudge(at(D, "19:26"), s, e, 5, False).action == "send"
    late = catchup.nudge(at(D, "19:50"), s, e, 5, False)
    assert late.action == "send" and late.reason == "late start"
    assert catchup.nudge(at(D, "20:15"), s, e, 5, False).action == "skip"  # ended
    assert catchup.nudge(at(D, "19:28"), s, e, 5, False, handled=True).action == "skip"  # already started


def test_debrief_until_noon_next_day():
    t = time(22, 15)
    assert catchup.debrief(at(D, "21:00"), D, t, False, False).action == "wait"
    assert catchup.debrief(at(D, "22:20"), D, t, False, False).action == "send"
    assert catchup.debrief(at(D + timedelta(days=1), "07:00"), D, t, False, False).action == "send"  # Mac woke up
    assert catchup.debrief(at(D + timedelta(days=1), "12:00"), D, t, False, False).action == "skip"
    assert catchup.debrief(at(D, "22:20"), D, t, False, True).action == "skip"  # check-in already done


def test_catchup_across_dst_change():
    """Sunday 29 Mar 2026: clocks jump 02:00 -> 03:00. Wall-clock rules still hold."""
    dd = date(2026, 3, 29)
    due = local_dt(dd, time(7, 15))
    assert catchup.morning(local_dt(dd, time(9, 0)), due, False).action == "send"
    assert catchup.morning(local_dt(dd, time(9, 30)), due, False).action == "catchup"


# ---------------------------------------------------------------- router
class FakeChannel:
    def __init__(self, name, ok=True, configured=True):
        self.name, self.ok, self._conf, self.sent = name, ok, configured, []

    def configured(self):
        return self._conf

    def send(self, message):
        if not self.ok:
            raise NotifyError("down")
        self.sent.append(message.full_text())


def test_router_dry_run_dedupe_and_fallback(session):
    wa, nt = FakeChannel("whatsapp", ok=False), FakeChannel("ntfy")
    msg = Message("nudge", "hello", "http://x/blocks/1", "nudge:1")
    row = router.send(session, msg, channels=[wa, nt], dry_run=True)
    assert row.status == "dry_run" and not nt.sent
    assert router.send(session, msg, channels=[wa, nt], dry_run=False) is None  # same key: never again

    row = router.send(session, Message("nudge", "hi", "http://x/b", "nudge:2"), channels=[wa, nt], dry_run=False)
    assert row.status == "sent" and row.channel == "ntfy" and "whatsapp: down" in row.error
    assert nt.sent == ["hi\nhttp://x/b"]  # link at the end

    row = router.send(session, Message("nudge", "x", dedupe_key="nudge:3"), channels=[FakeChannel("w", configured=False)], dry_run=False)
    assert row.status == "no_channel"
    row = router.send(session, Message("nudge", "x", dedupe_key="nudge:4"), channels=[FakeChannel("w", ok=False)], dry_run=False)
    assert row.status == "failed"


class FakeResp:
    def __init__(self, status, text):
        self.status_code, self.text = status, text


def test_callmebot_and_ntfy_requests(monkeypatch):
    calls = {}

    def fake_get(url, params, timeout):
        calls["get"] = (url, params)
        return FakeResp(200, "Message queued. You will receive it in a few seconds.")

    def fake_post(url, data, headers, timeout):
        calls["post"] = (url, data, headers)
        return FakeResp(200, "{}")

    monkeypatch.setattr("planner.notify.callmebot.requests.get", fake_get)
    monkeypatch.setattr("planner.notify.ntfy.requests.post", fake_post)
    CallMeBotWhatsApp("+33600000000", "123").send(Message("test", "Salut", "https://mac.ts.net/"))
    assert calls["get"][1] == {"phone": "+33600000000", "text": "Salut\nhttps://mac.ts.net/", "apikey": "123"}
    Ntfy("topic-x", "https://ntfy.sh").send(Message("test", "Salut", "https://mac.ts.net/checkin"))
    assert calls["post"][0] == "https://ntfy.sh/topic-x" and calls["post"][2]["Click"] == "https://mac.ts.net/checkin"

    monkeypatch.setattr("planner.notify.callmebot.requests.get", lambda *a, **k: FakeResp(200, "APIKey is invalid"))
    with pytest.raises(NotifyError):
        CallMeBotWhatsApp("+33600000000", "bad").send(Message("test", "x"))
    assert not CallMeBotWhatsApp("", "").configured()


# ---------------------------------------------------------------- the tick on demo data
@pytest.fixture()
def demo_session(session):
    # Demo "now" = Saturday 28 Nov 2026 15:00 -> the demo week is Mon 23 – Sun 29 Nov.
    demo.load_demo(session, now_dt=at(date(2026, 11, 28), "15:00"))
    session.flush()
    return session


def _kinds(s):
    return [(o.kind, o.status) for o in s.query(Outbox).order_by(Outbox.id)]


def test_tick_morning_nudge_debrief(demo_session):
    s = demo_session
    sun = date(2026, 11, 29)
    first = min((b for b in s.query(Block) if b.state == "approved" and b.start.date() >= sun - timedelta(days=1)
                 and b.start >= at(sun, "00:00")), key=lambda b: b.start)
    # Morning, on time: full brief (dry-run). No class on Sunday -> auto time = 07:30.
    run_notifications(s, at(sun, "07:20"))
    assert ("morning", "dry_run") not in _kinds(s)
    run_notifications(s, at(sun, "07:35"))
    assert ("morning", "dry_run") in _kinds(s)
    text = s.query(Outbox).filter_by(kind="morning").one().text
    assert "Sunday 29/11" in text and "▶" in text and text.count("\n") < 12  # one phone screen
    # Running again changes nothing (dedupe).
    n = len(_kinds(s))
    run_notifications(s, at(sun, "07:40"))
    assert len(_kinds(s)) == n
    # Nudge a few minutes before the first block, with a link to the block page.
    run_notifications(s, first.start - timedelta(minutes=3))
    nudge = s.query(Outbox).filter_by(kind="nudge").first()
    assert nudge and nudge.link.endswith(f"/blocks/{first.id}")


def test_tick_catchup_when_mac_slept(demo_session):
    s = demo_session
    sun = date(2026, 11, 29)
    # Mac asleep all morning, wakes at 11:30 -> short catch-up, nudges for ended blocks skipped.
    run_notifications(s, at(sun, "11:30"))
    kinds = _kinds(s)
    assert ("catchup", "dry_run") in kinds and ("morning", "dry_run") not in kinds
    ended = [b for b in s.query(Block) if b.state == "approved" and b.end <= at(sun, "11:30") and b.start >= at(sun, "00:00")]
    nudged = {o.link.rsplit("/", 1)[-1] for o in s.query(Outbox).filter_by(kind="nudge")}
    assert not any(str(b.id) in nudged for b in ended)


def test_debrief_sent_on_wake_before_noon(demo_session):
    s = demo_session
    sat = date(2026, 11, 28)  # demo leaves Saturday's blocks unchecked
    run_notifications(s, at(sat + timedelta(days=1), "08:00"))
    deb = s.query(Outbox).filter_by(kind="debrief", dedupe_key=f"debrief:{sat.isoformat()}").one()
    assert deb.link.endswith(f"/checkin?day={sat.isoformat()}")


def test_tick_uses_given_db_and_never_crashes_offline(db_path):
    # No ADE configured, nothing planned: the tick just runs and reports nothing due.
    assert tick(now_dt=at(D, "07:20"), target=str(db_path)) == []
    assert tick(now_dt=at(D, "17:45"), target=str(db_path)) == []  # no empty catch-up either


def test_launchd_plists_are_correct():
    from planner.apple.launchd import plist_for

    web, job = plist_for("com.plannner.web"), plist_for("com.plannner.tick")
    assert web["ProgramArguments"][1:] == ["-m", "planner.web"] and web["KeepAlive"] is True
    assert job["ProgramArguments"][1:] == ["-m", "planner.jobs", "tick"] and job["StartInterval"] == 300


def test_phone_agent_is_opt_in(tmp_path, monkeypatch):
    from planner.apple import launchd

    monkeypatch.setattr(launchd, "AGENTS_DIR", tmp_path)
    phone = launchd.plist_for(launchd.PHONE)
    assert phone["ProgramArguments"][1:] == ["-m", "planner.web", "--phone"] and phone["KeepAlive"] is True
    assert launchd.PHONE not in launchd._labels()
    launchd._plist(launchd.PHONE).touch()
    assert launchd.PHONE in launchd._labels()


def test_phone_copy_listens_only_on_the_tailscale_address(monkeypatch):
    from types import SimpleNamespace

    from planner.web import __main__ as web

    monkeypatch.setenv("PLANNNER_HOST", "127.0.0.1")
    monkeypatch.setenv("PLANNNER_PASSWORD_HASH", "x")
    seen = {}
    monkeypatch.setattr(web.uvicorn, "run", lambda app, **kw: seen.update(kw))
    out = SimpleNamespace(returncode=0, stdout="100.99.1.2\n")
    monkeypatch.setattr(web.subprocess, "run", lambda *a, **k: out)
    web.main(["--phone"])
    assert seen["host"] == "100.99.1.2"
    monkeypatch.setenv("PLANNNER_PASSWORD_HASH", "")
    with pytest.raises(SystemExit):  # never without a password
        web.main(["--phone"])
    for bad in ("", "0.0.0.0", "192.168.1.20", "Logged out."):
        out.stdout = bad
        with pytest.raises(SystemExit):
            web.main(["--phone"])



def test_nudges_capped_at_two_per_block(demo_session):
    s = demo_session
    b = s.query(Block).filter(Block.state == "approved", Block.result.is_(None), Block.start > at(date(2026, 11, 28), "15:00"),
                              Block.kind != "gym").order_by(Block.start).first()
    for minutes in (-4, 0, 11, 20, 30):  # job runs; you never press Started
        run_notifications(s, b.start + timedelta(minutes=minutes))
    nudges = [o for o in s.query(Outbox).filter_by(kind="nudge") if o.link.endswith(f"/blocks/{b.id}")]
    assert len(nudges) == 2 and "Still there?" in nudges[1].text


def test_personal_calendars_refresh_without_ade(session, monkeypatch):
    """Personal ICS feeds have their own timer: no ADE link needed, once per refresh interval."""
    from planner import config
    from planner.jobs.runner import maybe_import
    from planner.services import imports

    calls = []
    monkeypatch.setattr(config, "ade_url", lambda: "")
    monkeypatch.setattr(config, "personal_ics_urls", lambda: ["https://example.com/cal.ics"])
    monkeypatch.setattr(config, "moodle_url", lambda: "")
    monkeypatch.setattr(imports, "import_personal", lambda s: calls.append(1) or [])
    t0 = at(D, "09:00")
    maybe_import(session, t0)
    maybe_import(session, t0 + timedelta(minutes=30))  # too soon
    maybe_import(session, t0 + timedelta(hours=2, minutes=1))
    assert len(calls) == 2
