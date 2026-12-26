"""Addendum 3 A1: several mailboxes. Three fake accounts, one failing, one mail in two
accounts. No internet, no real account."""

from __future__ import annotations

import imaplib
from datetime import datetime, time

import pytest

from planner import config, settings
from planner.models import EmailItem, Topic
from planner.services import emails
from planner.timeutil import local_dt
from tests.test_phase3 import FakeIMAP, _raw

NOW = local_dt(datetime(2026, 11, 28).date(), time(15, 0))


@pytest.fixture()
def s(session):
    return session


@pytest.fixture()
def three_accounts(monkeypatch):
    for n, (label, role, host) in enumerate([("INSA", "school", "imap.insa"), ("Perso", "personal", "imap.g1"),
                                              ("Pro", "career", "imap.g2")], start=1):
        for k, v in {"LABEL": label, "ROLE": role, "HOST": host, "USER": f"me{n}@x", "PASSWORD": "pw"}.items():
            monkeypatch.setenv(f"EMAIL_{n}_{k}", v)


class DownIMAP(FakeIMAP):
    def login(self, u, p):
        raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")


def test_old_imap_vars_are_account_1(monkeypatch):
    monkeypatch.setenv("IMAP_USER", "old@insa-lyon.fr")
    monkeypatch.setenv("IMAP_APP_PASSWORD", "pw")
    [a] = config.email_accounts()
    assert (a["n"], a["role"], a["host"], a["folder"]) == (1, "school", "imap.gmail.com", "INBOX")
    assert config.smtp_settings()["user"] == "old@insa-lyon.fr"


def test_three_accounts_one_failing_one_duplicate(s, three_accounts, monkeypatch):
    monkeypatch.setenv("EMAIL_SEND_FROM", "2")
    assert config.smtp_settings()["user"] == "me2@x"
    shared = _raw("scol@insa-lyon.fr", "Dossier à rendre avant le 02/12", "Merci", "<same@x>")
    servers = {
        "imap.insa": FakeIMAP([shared, _raw("prof@insa-lyon.fr", "DS de physique", "Le DS portera sur : optique", "<ds@x>")]),
        "imap.g1": FakeIMAP([shared, _raw("banque@bank.fr", "Votre RIB", "x", "<rib@x>"),
                             _raw("ami@gmail.com", "Bourse CROUS : rendez-vous", "Lundi", "<crous@x>")]),
        "imap.g2": DownIMAP([]),
    }
    settings.set_(s, "email_accounts", {"Perso": {"allow": ["insa-lyon.fr"], "keywords": ["bourse"]}})
    res = emails.refresh(s, connect=lambda host: servers[host])

    assert not res.ok and "Pro ❌" in res.summary() and "AUTHENTICATIONFAILED" in res.summary()
    assert "INSA 2 new" in res.summary() and "Perso 1 new" in res.summary()  # the others still ran
    by_id = {e.message_id: e for e in s.query(EmailItem)}
    assert by_id["<same@x>"].account in ("INSA", "Perso") and s.query(EmailItem).filter_by(message_id="<same@x>").count() == 1
    assert by_id["<crous@x>"].account == "Perso"  # let through by a keyword in the subject
    assert by_id["<rib@x>"].status == "ignored" and by_id["<rib@x>"].body  # not allowed: stored, kept out of the Inbox
    status = settings.get_kv(s, "email_status")
    assert status["Pro"]["ok"] is False and status["INSA"]["ok"] and "pw" not in str(status)


def test_topic_pass_only_on_school_accounts(s, three_accounts):
    acct = {a["label"]: a for a in config.email_accounts()}
    assert emails.account_settings(s, acct["INSA"])["passes"] == ["triage", "topics", "followups"]
    assert emails.account_settings(s, acct["Perso"])["passes"] == ["triage", "followups"]
    from planner.ingest.email_imap import RawMail

    body = "Le DS de physique portera sur :\n- Optique\n- Ondes"
    cfg = dict(emails.account_settings(s, acct["Perso"]), allow=["insa-lyon.fr"])
    emails.process(s, [RawMail("<p@x>", "prof@insa-lyon.fr", "DS de physique", NOW, body)], NOW, "Perso", cfg)
    assert s.query(Topic).count() == 0  # no topic pass on a personal mailbox
    off = dict(cfg, passes=[])
    emails.process(s, [RawMail("<q@x>", "prof@insa-lyon.fr", "Info", NOW, "x")], NOW, "Perso", off)
    assert s.query(EmailItem).filter_by(message_id="<q@x>").one().status == "ignored"  # triage off: not in the inbox


def test_secretary_page_saves_a_mailbox(db_path, three_accounts):
    from fastapi.testclient import TestClient

    from planner.db import session_scope
    from planner.web.app import create_app

    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    r = c.post("/mailbox/2", data={"on": "1", "allow": "gmail.com, x@y.fr", "keywords": "CAF",
                                           "pass_triage": "1", "claude_reads": "picked"}, follow_redirects=False)
    assert r.status_code in (302, 303)
    with session_scope(db_path) as s:
        assert settings.get(s, "email_accounts")["Perso"] == {"on": True, "allow": ["gmail.com", "x@y.fr"],
                                                              "keywords": ["caf"], "passes": ["triage"],
                                                              "claude_reads": "picked"}
    page = c.get("/secretary").text
    assert "Perso" in page and "Save Pro" in page
