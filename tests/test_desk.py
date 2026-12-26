"""Addendum 3 A2: the Desk, follow-ups from Sent folders (always proposals), the morning brief
order, the weekly secretary report, the secretary CLI. Fake IMAP, demo data, no internet."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from email.utils import format_datetime

import pytest
from fastapi.testclient import TestClient

from planner import cli, config, settings
from planner.db import session_scope
from planner.ingest.email_imap import RawMail, fetch_sent
from planner.jobs import messages
from planner.models import EmailItem, SecretaryAction, Waiting
from planner.secretary import actions
from planner.services import demo, desk, emails, followups
from planner.timeutil import local_dt, now, today, week_start

TODAY = date(2026, 11, 29)


def _sent(mid: str, to: str, subject: str, body: str, days_ago: int) -> RawMail:
    return RawMail(mid, "me@gmail.com", subject, local_dt(TODAY - timedelta(days=days_ago), time(10, 0)), body, to)


@pytest.fixture()
def s(session):
    return session


@pytest.fixture()
def demo_db(db_path, monkeypatch):
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    with session_scope(db_path) as s:
        demo.load_demo(s)
        settings.set_kv(s, "demo_loaded", True)
    return db_path


# ---------------------------------------------------------------- IMAP: Sent folder + replies
def _raw(mid, to, subject, body):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "me@gmail.com", to, subject, mid
    m["Date"] = format_datetime(datetime(2026, 11, 22, 10, 0).astimezone())
    m.set_content(body)
    return m.as_bytes()


class SentIMAP:
    """Gmail in French: the Sent folder is only found by its \\Sent flag."""

    def __init__(self, sent, replied):
        self.sent, self.replied, self.folder, self.searched = sent, replied, None, []

    def __call__(self, host):
        return self

    def login(self, u, p):
        pass

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Messages envoy&AOk-s"']

    def select(self, folder, readonly=False):
        assert readonly  # never changes the mailbox
        self.folder = folder
        return "OK", [b"1"]

    def search(self, charset, *crit):
        if self.folder == "INBOX":
            mid = crit[-1].strip('"')
            self.searched.append(mid)
            return "OK", [b"9" if mid in self.replied else b""]
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.sent)))]

    def fetch(self, num, what):
        assert "PEEK" in what  # never marks as read
        return "OK", [(b"", self.sent[int(num) - 1])]

    def logout(self):
        pass


def test_fetch_sent_finds_the_sent_folder_and_replies():
    imap = SentIMAP([_raw("<a@x>", "Prof <prof@insa-lyon.fr>", "Stage ?", "Bonjour"),
                     _raw("<b@x>", "caf@caf.fr", "Dossier", "Merci")], replied={"<b@x>", "<old@x>"})
    sent, replied = fetch_sent("h", "u", "p", 14, ["<old@x>"], connect=imap)
    assert {m.message_id for m in sent} == {"<a@x>", "<b@x>"} and sent[0].to
    assert replied == {"<b@x>", "<old@x>"}  # a tracked older follow-up is checked too
    assert set(imap.searched) == {"<a@x>", "<b@x>", "<old@x>"}


# ---------------------------------------------------------------- follow-ups are proposals
def test_followups_are_always_proposals_and_undoable(s):
    settings.set_(s, "autonomy_level", 2)
    settings.set_(s, "auto_rules", list(actions.AUTO_RULES))  # even the most automatic setting still asks
    sent = [_sent("<q@x>", "Mme Martin <martin@insa-lyon.fr>", "Stage d'été", "Pourriez-vous me dire si c'est possible ?", 6),
            _sent("<new@x>", "ami@gmail.com", "Ciné ?", "", 1),  # too recent
            _sent("<info@x>", "caf@caf.fr", "Dossier", "Voici mon dossier.", 6),  # asks nothing
            _sent("<rep@x>", "bank@bank.fr", "RIB ?", "", 6),  # already answered
            _sent("<self@x>", "me@gmail.com", "Note ?", "", 6)]  # to myself
    assert followups.sync(s, "Perso", "me@gmail.com", sent, {"<rep@x>"}, TODAY) == 1
    [a] = followups.pending(s)
    assert a.status == "proposed" and "Mme Martin" in a.title and "[Perso]" in a.title
    assert s.query(Waiting).count() == 0  # nothing tracked before you say yes
    assert followups.sync(s, "Perso", "me@gmail.com", sent, {"<rep@x>"}, TODAY) == 0  # no duplicate

    assert actions.approve(s, a.id)
    w = s.query(Waiting).one()
    assert (w.who, w.account, w.message_id, w.since) == ("Mme Martin", "Perso", "<q@x>", TODAY - timedelta(days=6))
    assert followups.watched_ids(s, "Perso") == ["<q@x>"]

    followups.sync(s, "Perso", "me@gmail.com", [], {"<q@x>"}, TODAY)  # she replied
    [close] = followups.pending(s)
    assert close.kind == "close_waiting" and not w.done
    actions.approve(s, close.id)
    assert w.done
    actions.undo(s, close.id)
    assert not w.done
    actions.undo(s, a.id)
    assert s.query(Waiting).count() == 0


def test_a_reply_before_you_decide_drops_the_proposal(s):
    followups.sync(s, "INSA", "me@x", [_sent("<q@x>", "p@insa-lyon.fr", "Question ?", "", 5)], set(), TODAY)
    followups.sync(s, "INSA", "me@x", [], {"<q@x>"}, TODAY)
    assert s.query(SecretaryAction).one().status == "rejected" and not followups.pending(s)


# ---------------------------------------------------------------- weekly report
def test_weekly_report_counts_per_account(s):
    n = now()
    emails.process(s, [RawMail("<1>", "a@insa-lyon.fr", "Dossier à rendre", n, "x")], n, "INSA")
    emails.process(s, [RawMail("<2>", "a@insa-lyon.fr", "Info", n, "y")], n, "Perso")
    emails.to_task(s, s.query(EmailItem).filter_by(message_id="<1>").one().id)
    r = desk.weekly_report(s, week_start(today()))
    assert r["handled"] == {"INSA": 1} and r["still_open"] == {"Perso": 1} and r["followups_open"] == 0


# ---------------------------------------------------------------- Desk, Today, brief, CLI
def test_desk_is_the_start_page(demo_db):
    from planner.web.app import create_app

    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    desk_page = c.get("/").text
    assert "Needs you today" in desk_page and "Today's plan" in desk_page and "Waiting on others" in desk_page
    assert "Dossier de bourse" in desk_page  # demo email with a deadline
    assert "Next block" in c.get("/today").text


def test_morning_brief_leads_with_what_needs_you(demo_db):
    with session_scope(demo_db) as s:
        lines = messages.morning_content(s, now())
    mail = next(i for i, x in enumerate(lines) if x.startswith("✉️"))
    plan = [i for i, x in enumerate(lines) if x.startswith(("🏫", "▶", "📝"))]
    assert "[INSA]" in lines[mail] and all(mail < i for i in plan)


def test_cli_desk_inbox_draft_followups(demo_db, capsys):
    def run(*args):
        assert cli.main(["--db", str(demo_db), *args]) == 0
        return json.loads(capsys.readouterr().out)

    d = run("desk")
    assert d["needs_me"]["emails"] and d["needs_me"]["emails"][0]["account"] == "INSA"
    inbox = run("inbox", "--account", "insa")
    assert inbox["total"] >= 1 and all(e["account"] == "INSA" for e in inbox["emails"])
    assert run("inbox", "--account", "Perso")["total"] == 0
    raw = json.dumps(inbox)
    assert "Merci de déposer votre dossier complet" not in raw  # never the body
    dr = run("draft", str(inbox["emails"][0]["id"]))
    assert dr["subject"].startswith("Re: ") and dr["draft"] and "yourself" in dr["note"]
    f = run("followups")
    assert f["waiting_on_others"][0]["who"] == "Scolarité" and f["proposed"] == []  # the demo's hand-added one
