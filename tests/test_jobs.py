"""Jobs tab: job-mail detection, fake `claude` runs (ok / broken JSON / timeout / lock), dedupe + scoring,
Add to applications, nightly catch-up, morning line, overview, page and CLI. No internet, no real accounts."""

from __future__ import annotations

import json
from datetime import date, time, timedelta

import pytest

from planner import config, settings
from planner.db import session_scope
from planner.models import Application, EmailItem, JobOffer, JobSearch, Task
from planner.services import emails, mailstore
from planner.terminal import brief, jobs
from planner.timeutil import local_dt, now
from tests.test_newsletters import INSA, SUBSTACK, mk, store
from tests.test_think import _fake, _result

TUE = date(2026, 12, 8)
LINKEDIN = mk("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "New jobs for you: quant intern", "<j1@x>",
              {"List-Unsubscribe": "<mailto:u@x>"}, body="Optiver - Spring Insight - Amsterdam https://optiver.com/a")
WTTJ = mk("Welcome to the Jungle <hello@welcometothejungle.com>", "3 nouvelles offres de stage", "<j2@x>",
          {"X-Mailer": "Mailchimp"})


def offer(**kw):
    base = {"company": "Optiver", "title": "Spring Insight", "location": "Amsterdam", "type": "spring", "start": "Apr 2027",
            "duration": "1 week", "deadline": "2027-01-10", "url": "https://optiver.com/a", "source": "LinkedIn",
            "found_in": "mail", "eligibility": "ok", "eligibility_why": "", "why": "Top firm, open to 2nd years",
            "scores": {"prestige": 90, "fit": 80, "eligibility": 100, "freshness": 50}}
    return base | kw


ANSWER = {"offers": [offer(), offer(company="BNP Paribas", title="Global Markets Discovery", location="Paris",
                                    url="https://bnp.com/x", found_in="web", deadline=None)]}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")


def at(d, hhmm):
    h, m = hhmm.split(":")
    return local_dt(d, time(int(h), int(m)))


def search(s, saved=True, **filters):
    x = JobSearch(title="quant trader", saved=saved, filters={"locations": ["Paris"], "sources": "both", **filters})
    s.add(x)
    s.flush()
    return x


def test_job_mail_detected_hidden_and_corrected(session):
    got = store(session, LINKEDIN, WTTJ, INSA, SUBSTACK)
    assert got["<j1@x>"].category == "jobs" and got["<j2@x>"].category == "jobs"
    assert got["<insa1@x>"].triage != "newsletter" and got["<nl1@x>"].category == "tech"
    assert not {got["<j1@x>"].id, got["<j2@x>"].id} & {e.id for e in emails.inbox(session)}
    assert [e.subject for e in jobs.job_mail(session, at(TUE, "00:00") - timedelta(days=60))] != []
    mailstore.set_newsletter(session, got["<j1@x>"].id, "other")  # "Not job mail"
    mailstore.set_newsletter(session, got["<nl1@x>"].id, "jobs")  # and the other way
    again = store(session, mk("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "More jobs", "<j9@x>",
                              {"List-Unsubscribe": "<x>"}),
                  mk("TLDR AI <dan@tldrnewsletter.com>", "AI news", "<nl9@x>", {"List-Unsubscribe": "<x>"}))
    assert again["<j9@x>"].category == "other" and again["<nl9@x>"].category == "jobs"


def test_run_ok_web_tools_input_and_lock(db_path, tmp_path, monkeypatch):
    log = tmp_path / "args"
    (tmp_path / "data" / "jobs").mkdir(parents=True)
    jobs.save_profile("## Skills\n- C++ (learning)")
    with session_scope(db_path) as s:
        store(s, LINKEDIN)
        for e in s.query(EmailItem):
            e.created_at = at(TUE, "01:00")
        sid = search(s).id
        settings.set_kv(s, brief.LOCK_KEY, at(TUE, "03:00").isoformat())
    _fake(tmp_path, monkeypatch, f'for a in "$@"; do echo "[$a]" >> {log}; done; cat >> {tmp_path}/stdin; '
                                 + _result(json.dumps(ANSWER)).replace("cat > /dev/null; ", ""))
    assert jobs.execute(sid, target=str(db_path), now_dt=at(TUE, "03:01")) == 2
    with session_scope(db_path) as s:
        x = s.get(JobSearch, sid)
        assert x.last_status == "ok" and not settings.get_kv(s, brief.LOCK_KEY)
        assert {o.company for o in s.query(JobOffer)} == {"Optiver", "BNP Paribas"}
    args, stdin = log.read_text(), (tmp_path / "stdin").read_text()
    assert "[WebSearch,WebFetch]" in args and "[--tools]\n[]\n" in args and "dangerously" not in args
    assert "New jobs for you: quant intern" in stdin and "C++ (learning)" in stdin and "Job title: quant trader" in stdin


def test_the_web_run_never_sees_the_mail(db_path, monkeypatch):
    """A hostile mail can't make Claude send anything out: whoever reads it has no tools."""
    runs = []

    def fake(extra, prompt, timeout, origin, tools_kind="think", model="", resume=None, env_extra=None):
        runs.append((tools_kind, prompt))
        ok = tools_kind == "none"  # the web run fails: the mail's offers are still kept
        return {"ok": ok, "text": json.dumps(ANSWER) if ok else "", "session_id": "s", "duration_s": 1.0,
                "error": "" if ok else "usage limit"}

    monkeypatch.setattr(jobs.tools, "run_json", fake)
    with session_scope(db_path) as s:
        store(s, LINKEDIN)
        for e in s.query(EmailItem):
            e.created_at = at(TUE, "01:00")
        sid = search(s).id
    for _ in range(2):  # the 2nd time, offers taken from the mail are already known
        jobs.execute(sid, target=str(db_path), now_dt=at(TUE, "03:01"))
    assert [k for k, _ in runs] == ["none", "brief"] * 2
    for kind, prompt in runs:
        assert ("New jobs for you: quant intern" in prompt) == (kind == "none")
    assert "Optiver" in runs[2][1] and "Optiver" not in runs[3][1]
    with session_scope(db_path) as s:
        x = s.get(JobSearch, sid)
        assert x.last_status == "ok" and "web: usage limit" in x.last_error
        assert {o.found_in for o in s.query(JobOffer)} == {"mail"}


def test_mail_only_search_has_no_tools(db_path, tmp_path, monkeypatch):
    log = tmp_path / "args"
    with session_scope(db_path) as s:
        sid = search(s, sources="mail").id
    _fake(tmp_path, monkeypatch, f'for a in "$@"; do echo "[$a]" >> {log}; done; ' + _result(json.dumps(ANSWER)))
    jobs.execute(sid, target=str(db_path), now_dt=at(TUE, "03:01"))
    assert "[--tools]\n[]\n" in log.read_text() and "WebSearch" not in log.read_text()


def test_broken_json_retried_then_raw_and_timeout(db_path, tmp_path, monkeypatch):
    calls = tmp_path / "calls"
    with session_scope(db_path) as s:
        sid = search(s).id
    _fake(tmp_path, monkeypatch, f"echo x >> {calls}; " + _result("Sorry, here are some jobs: Optiver…"))
    assert jobs.execute(sid, target=str(db_path), now_dt=at(TUE, "03:01")) == 0
    assert len(calls.read_text().split()) == 2  # one retry
    with session_scope(db_path) as s:
        x = s.get(JobSearch, sid)
        assert x.last_status == "partial" and "Optiver" in x.raw
    monkeypatch.setattr(jobs, "TIMEOUT_S", 1)
    _fake(tmp_path, monkeypatch, "sleep 5")
    jobs.execute(sid, target=str(db_path), now_dt=at(TUE, "03:10"))
    with session_scope(db_path) as s:
        x = s.get(JobSearch, sid)
        assert x.last_status == "failed" and "Timed out" in x.last_error and not settings.get_kv(s, brief.LOCK_KEY)


def test_lock_shared_with_briefs(db_path):
    with session_scope(db_path) as s:
        brief.acquire_lock(s, now())
    assert "busy" in jobs.start_now("run", "1", url=f"sqlite:///{db_path}", run=False)


def test_dedupe_hidden_passed_and_weights(session):
    sid = search(session).id
    now_dt = at(TUE, "03:00")
    p = jobs.parse_answer(json.dumps(ANSWER))
    assert jobs.merge(session, sid, p, now_dt) == 2
    web_copy = offer(found_in="web", location="amsterdam ", url="https://other.com/optiver")  # same offer, from the web
    by_url = offer(company="Optiver BV", title="Insight", url="https://bnp.com/x", found_in="web")  # same URL
    passed = offer(company="Old", title="Old", url="https://old.com", deadline="2026-12-01")
    assert jobs.merge(session, sid, jobs.parse_answer(json.dumps({"offers": [web_copy, by_url, passed]})), now_dt) == 0
    rows = {o.company: o for o in session.query(JobOffer)}
    assert len(rows) == 2 and rows["Optiver"].found_in == "both"
    jobs.set_status(session, rows["Optiver"].id, "hidden")
    jobs.merge(session, sid, jobs.parse_answer(json.dumps(ANSWER)), now_dt)
    assert rows["Optiver"].status == "hidden" and rows["Optiver"] not in jobs.offers(session, sid, TUE)
    # deadline 2027-01-10 from Tue 8/12 = 33 days -> 67; weighted with the defaults
    assert rows["Optiver"].score_json["deadline"] == 67
    assert rows["Optiver"].score == round((30 * 67 + 25 * 90 + 30 * 80 + 10 * 100 + 5 * 50) / 100)
    settings.set_(session, "jobs_weights", {"deadline": 0, "fit": 100, "prestige": 0, "eligibility": 0, "freshness": 0})
    jobs.merge(session, sid, jobs.parse_answer(json.dumps(ANSWER)), now_dt)
    assert rows["Optiver"].score == 80


def test_add_to_applications(session):
    sid = search(session).id
    jobs.merge(session, sid, jobs.parse_answer(json.dumps(ANSWER)), at(TUE, "03:00"))
    o = session.query(JobOffer).filter_by(company="Optiver").one()
    app = jobs.add_to_applications(session, o.id)
    assert session.get(Application, app.id).link == "https://optiver.com/a" and o.status == "added"
    assert session.get(Task, app.task_id).title == "Apply: Optiver — Spring Insight"
    with pytest.raises(ValueError):
        jobs.add_to_applications(session, o.id)
    assert jobs.set_status(session, o.id, "hidden").status == "added"


def test_nightly_catch_up_and_max(session):
    for _ in range(4):
        search(session)
    search(session, saved=False)
    assert jobs.maybe_jobs(session, at(TUE, "02:59")) is None
    assert jobs.maybe_jobs(session, at(TUE, "07:00")) is None
    ran = []
    for hhmm in ("05:00", "05:05", "05:10", "05:15"):  # asleep at 03:00: caught up on wake
        sid = jobs.maybe_jobs(session, at(TUE, hhmm))
        if sid:
            ran.append(sid)
            session.get(JobSearch, sid).last_run = at(TUE, hhmm)
            settings.set_kv(session, brief.LOCK_KEY, None)
    assert len(ran) == 3 and len(set(ran)) == 3  # max 3 per night, one by one
    settings.set_kv(session, brief.LOCK_KEY, at(TUE, "06:00").isoformat())
    settings.set_(session, "jobs_max_per_night", 5)
    assert jobs.maybe_jobs(session, at(TUE, "06:01")) is None  # another claude run holds the lock


def test_brief_line_and_overview(session):
    now_dt = at(TUE, "07:00")
    assert jobs.brief_line(session, now_dt) is None
    sid = search(session).id
    jobs.merge(session, sid, jobs.parse_answer(json.dumps(ANSWER)), at(TUE, "03:00"))
    line = jobs.brief_line(session, now_dt)
    assert line.startswith("💼 Jobs: 2 new matches (top: Optiver Spring Insight") and "/jobs" in line
    o = session.query(JobOffer).filter_by(company="BNP Paribas").one()
    o.deadline = TUE + timedelta(days=5)
    jobs.add_to_applications(session, session.query(JobOffer).filter_by(company="Optiver").one().id, now_dt)
    ov = jobs.overview(session, now_dt)
    assert ov["new_per_search"] == {"quant trader": 2} and [x.company for x in ov["top"]] == ["BNP Paribas"]
    assert [x.company for x in ov["deadlines"]] == ["BNP Paribas"] and [x.company for x in ov["added"]] == ["Optiver"]
    assert "1 deadline in 7 days (BNP Paribas, in 5 days)" in jobs.brief_line(session, now_dt)


def test_page_cli_and_profile(db_path, monkeypatch):
    from tests.test_review_fixes import client as make_client
    from tests.test_review_fixes import run

    started = []
    monkeypatch.setattr(jobs, "spawn", lambda *a: started.append(a))
    with session_scope(db_path) as s:
        sid = search(s).id
        jobs.merge(s, sid, jobs.parse_answer(json.dumps({"offers": [offer(deadline="2099-01-01"),
                                                                     offer(company="Nope", url="https://n.com",
                                                                           eligibility="no", deadline=None)]})), at(TUE, "03:00"))
        store(s, LINKEDIN)
    client = make_client()
    page = client.get("/jobs").text
    assert "Optiver" in page and "Not eligible (1)" in page and "New jobs for you" in page and "Not job mail" in page
    client.post("/jobs/search", data={"title": "M&A spring week", "locations": ["Paris", "London"], "action": "save"})
    assert started and started[-1][0] == "run"
    oid = next(o["id"] for o in run(db_path, "jobs", "list")[1]["offers"] if o["company"] == "Optiver")
    assert run(db_path, "jobs", "show", str(oid))[1]["offer"]["scores"]["fit"] == 80
    assert run(db_path, "jobs", "star", str(oid))[1]["status"] == "starred"
    assert run(db_path, "jobs", "list", "--starred")[1]["offers"][0]["id"] == oid
    assert run(db_path, "jobs", "add", str(oid))[1]["apply_task_id"]
    assert run(db_path, "jobs", "overview")[1]["added"][0]["id"] == oid
    searches = run(db_path, "jobs", "searches")[1]["searches"]
    assert searches[0]["title"] == "M&A spring week" and searches[0]["saved"] and searches[0]["filters"]["locations"] == ["Paris", "London"]
    assert run(db_path, "jobs", "mail")[1]["job_mail"][0]["subject"] == "New jobs for you: quant intern"
    assert "body" not in run(db_path, "jobs", "mail")[1]["job_mail"][0]
    jobs.draft_path().parent.mkdir(parents=True, exist_ok=True)
    jobs.draft_path().write_text("## Skills\n- Python")
    assert "Claude's draft" in client.get("/jobs").text
    client.post("/jobs/profile", data={"action": "save", "text": "## Skills\n- Python, C++"})
    assert run(db_path, "jobs", "profile", "show")[1] == {"profile": "## Skills\n- Python, C++\n", "draft": ""}
    client.post("/jobs/settings", data={"w_fit": "50", "jobs_max_per_night": "2", "jobs_locations": "Lyon, Paris"})
    with session_scope(db_path) as s:
        assert settings.get(s, "jobs_weights")["fit"] == 50 and settings.get(s, "jobs_locations") == ["Lyon", "Paris"]


def test_profile_build_reads_only_his_pdfs(db_path, tmp_path, monkeypatch):
    log, cv = tmp_path / "args", tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4")
    with session_scope(db_path) as s:
        settings.set_(s, "jobs_cv_path", str(cv))
        settings.set_(s, "jobs_linkedin_pdf_path", str(tmp_path / "missing.pdf"))
    _fake(tmp_path, monkeypatch, f'for a in "$@"; do echo "[$a]" >> {log}; done; ' + _result("## Skills\n- Python"))
    assert jobs.build_profile(str(db_path)) == ""
    args = log.read_text()
    assert f"[Read(/{cv})]" in args and "[--tools]\n[Read]" in args and "missing.pdf" not in args and "Bash" not in args
    assert jobs.read_text(jobs.draft_path()).startswith("## Skills") and not jobs.profile_path().exists()
