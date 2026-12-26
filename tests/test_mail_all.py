"""Step 1: read every mail (seen + unseen, read-only), store the cleaned body, privacy controls.
Fake IMAP only: no internet, no real account."""

from __future__ import annotations

import email
import re
from datetime import datetime, time, timedelta
from email.message import EmailMessage

import pytest

from planner import settings
from planner.ingest import mailtext
from planner.ingest.email_imap import RawMail, fetch_recent
from planner.models import EmailItem
from planner.services import emails, mailstore
from planner.timeutil import local_dt, today

NOW = local_dt(datetime(2026, 11, 28).date(), time(15, 0))


def raw(sender, subject, body, mid, attach: str | None = None, html: str | None = None) -> bytes:
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"], m["Date"] = sender, subject, mid, "Sat, 28 Nov 2026 10:00:00 +0100"
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype="html")
    if attach:
        m.add_attachment(b"%PDF secret contents", maintype="application", subtype="pdf", filename=attach)
    return m.as_bytes()


class Box:
    """A fake IMAP server. `seen` = numbers flagged \\Seen. Records every command."""

    def __init__(self, mails, seen=()):
        self.mails, self.seen, self.calls = list(mails), set(seen), []

    def __call__(self, host):
        return self

    def login(self, u, p):
        self.calls.append(("login",))

    def select(self, folder, readonly=False):
        self.calls.append(("select", folder, readonly))
        return "OK", [str(len(self.mails)).encode()]

    def search(self, charset, *crit):
        self.calls.append(("search", " ".join(crit)))
        nums = [i + 1 for i in range(len(self.mails))]
        if "UNSEEN" in " ".join(crit):
            nums = [n for n in nums if n not in self.seen]
        return "OK", [b" ".join(str(n).encode() for n in nums)]

    def fetch(self, num, what):
        self.calls.append(("fetch", what))
        r = self.mails[int(num) - 1]
        if "HEADER.FIELDS" in what:
            return "OK", [(b"", r.split(b"\n\n", 1)[0] + b"\n\n")]
        return "OK", [(b"", r)]

    def logout(self):
        pass

    def __getattr__(self, name):  # store / expunge / copy / move… would change the mailbox
        raise AssertionError(f"mailbox-changing IMAP command used: {name}")


@pytest.fixture()
def s(session):
    return session


@pytest.fixture()
def two_boxes(monkeypatch):
    for n, (label, role) in enumerate([("INSA", "school"), ("Perso", "personal")], start=1):
        for k, v in {"LABEL": label, "ROLE": role, "HOST": f"imap{n}", "USER": f"me{n}@x", "PASSWORD": "pw"}.items():
            monkeypatch.setenv(f"EMAIL_{n}_{k}", v)


def test_reads_seen_and_unseen_readonly_peek():
    box = Box([raw("a@x.fr", "Seen one", "hello", "<1@x>"), raw("b@x.fr", "Unseen one", "hi", "<2@x>")], seen={1})
    mails, left = fetch_recent("h", "u", "p", "INBOX", today() - timedelta(days=14), lambda mid: False, connect=box)
    assert sorted(m.subject for m in mails) == ["Seen one", "Unseen one"] and left == 0
    assert all("PEEK" in c[1] for c in box.calls if c[0] == "fetch")
    assert all(c[2] is True for c in box.calls if c[0] == "select")
    assert not any("UNSEEN" in c[1] for c in box.calls if c[0] == "search")


def test_known_ids_are_not_downloaded_again():
    box = Box([raw("a@x.fr", "Old", "x", "<1@x>"), raw("b@x.fr", "New", "y", "<2@x>")])
    mails, _ = fetch_recent("h", "u", "p", "INBOX", today(), lambda mid: mid == "<1@x>", connect=box)
    assert [m.subject for m in mails] == ["New"]
    assert sum(1 for c in box.calls if c[0] == "fetch" and c[1] == "(BODY.PEEK[])") == 1


def test_cap_and_catch_up(s, two_boxes, monkeypatch):
    monkeypatch.delenv("EMAIL_2_USER")  # only INSA
    box = Box([raw("p@insa-lyon.fr", f"Mail {i}", "x", f"<{i}@x>") for i in range(250)])
    emails.refresh(s, connect=box)
    assert s.query(EmailItem).count() == 200
    assert settings.get_kv(s, "email_last_read:INSA") is None  # capped: not advanced
    emails.refresh(s, connect=box)
    assert s.query(EmailItem).count() == 250
    assert settings.get_kv(s, "email_last_read:INSA") == today().isoformat()


def test_first_read_goes_back_14_days(s, two_boxes, monkeypatch):
    monkeypatch.delenv("EMAIL_2_USER")
    box = Box([])
    emails.refresh(s, connect=box)
    since = (today() - timedelta(days=14))
    assert any(since.strftime("%d-%b-%Y") in c[1] for c in box.calls if c[0] == "search")


def test_no_allow_list_for_fetching(s):
    cfg = {"allow": ["insa-lyon.fr"], "keywords": [], "passes": ["triage"]}
    emails.process(s, [RawMail("<p>", "promo@shop.com", "-50% today", NOW, "Pub text", body="Pub text full")],
                   NOW, "Perso", cfg)
    e = s.query(EmailItem).one()
    assert e.subject == "-50% today" and e.body == "Pub text full" and e.sender == "promo@shop.com"
    assert e.status == "ignored"  # not allow-listed: stored for Claude, hidden from the Inbox


def test_clean_body_strips_quotes_signature_footer_and_caps():
    text = ("Bonjour,\nLe DS est lundi.\n\n-- \nJean Prof\nINSA Lyon\n")
    m = email.message_from_bytes(raw("a@x", "s", text, "<c@x>"))
    out = mailtext.clean_body(m)
    assert "Le DS est lundi." in out and "Jean Prof" not in out

    reply = ("Oui ça marche.\n\nLe sam. 28 nov. 2026 à 10:00, Ami <ami@x.fr> a écrit :\n> ancienne question\n> ligne 2\n")
    out = mailtext.clean_body(email.message_from_bytes(raw("a@x", "s", reply, "<d@x>")))
    assert out.strip() == "Oui ça marche."

    footer = "Promo du jour.\nCliquez ici pour vous désinscrire.\nUnsubscribe | View in browser\n"
    out = mailtext.clean_body(email.message_from_bytes(raw("a@x", "s", footer, "<e@x>")))
    assert "Promo du jour." in out and not re.search(r"(?i)désinscrire|unsubscribe|view in browser", out)

    quoted = "Réponse.\n> cité\n>> cité 2\nFin."
    out = mailtext.clean_body(email.message_from_bytes(raw("a@x", "s", quoted, "<f@x>")))
    assert "cité" not in out and "Fin." in out

    big = mailtext.clean_body(email.message_from_bytes(raw("a@x", "s", "mot " * 20_000, "<g@x>")))
    assert len(big) <= 50_000

    html_only = EmailMessage()
    html_only["From"], html_only["Subject"] = "a@x", "h"
    html_only.set_content("<p>Salut <b>toi</b></p><style>.x{}</style>", subtype="html")
    assert mailtext.clean_body(html_only).strip() == "Salut toi"


def test_attachment_names_not_contents():
    from planner.ingest.email_imap import parse_message

    m = parse_message(raw("a@x", "TD", "Voir PJ", "<h@x>", attach="sujet_td3.pdf"))
    assert m.attachments == ["sujet_td3.pdf"] and "PDF secret" not in m.body


def test_picked_mode_and_blocked_sender_defaults(s):
    settings.set_(s, "email_accounts", {"Perso": {"claude_reads": "picked"}})
    assert mailstore.default_can_read(s, "Perso", "Ami <ami@x.fr>") is False
    assert mailstore.default_can_read(s, "INSA", "Ami <ami@x.fr>") is True
    settings.set_(s, "email_claude_blocked_senders", ["ami@x.fr"])
    assert mailstore.default_can_read(s, "INSA", "Ami <AMI@x.fr>") is False
    cfg = {"allow": ["*"], "keywords": [], "passes": ["triage"]}
    emails.process(s, [RawMail("<z>", "Ami <ami@x.fr>", "Salut", NOW, "x", body="x")], NOW, "INSA", cfg)
    assert s.query(EmailItem).one().claude_can_read is False


def test_toggle_and_block_sender(s):
    for i, snd in enumerate(["Ami <ami@x.fr>", "ami@x.fr", "prof@insa-lyon.fr"]):
        s.add(EmailItem(message_id=f"<{i}>", sender=snd, subject="s", body="b"))
    s.flush()
    first = s.query(EmailItem).filter_by(message_id="<0>").one()
    mailstore.set_claude_read(s, first.id, False)
    assert first.claude_can_read is False
    mailstore.set_claude_read(s, first.id, True)
    mailstore.block_sender(s, first.id)
    flags = {e.message_id: e.claude_can_read for e in s.query(EmailItem)}
    assert flags == {"<0>": False, "<1>": False, "<2>": True}
    assert settings.get(s, "email_claude_blocked_senders") == ["ami@x.fr"]


def test_wipe_keeps_metadata(s):
    n = NOW
    s.add(EmailItem(message_id="<old>", sender="a", subject="Vieux", body="texte", created_at=n - timedelta(days=2)))
    s.flush()
    assert mailstore.purge_old_bodies(s, n) == 1
    old = s.query(EmailItem).filter_by(message_id="<old>").one()
    assert old.body == "" and old.body_purged and old.subject == "Vieux"


def test_inbox_toggle_routes(db_path):
    from fastapi.testclient import TestClient

    from planner.db import session_scope
    from planner.web.app import create_app

    with session_scope(db_path) as s:
        s.add(EmailItem(message_id="<w>", sender="Ami <ami@x.fr>", subject="Hello", body="b", triage="info"))
    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    with session_scope(db_path) as s:
        eid = s.query(EmailItem).one().id
    assert c.post(f"/inbox/{eid}/claude", data={"allow": "0"}, follow_redirects=False).status_code in (200, 303)
    with session_scope(db_path) as s:
        assert s.get(EmailItem, eid).claude_can_read is False
    c.post(f"/inbox/{eid}/claude", data={"allow": "1"})
    c.post(f"/inbox/{eid}/block-sender")
    with session_scope(db_path) as s:
        assert s.get(EmailItem, eid).claude_can_read is False
        assert settings.get(s, "email_claude_blocked_senders") == ["ami@x.fr"]
    page = c.get("/inbox?all=1").text
    assert "Hello" in page and "Let Claude read this" in page
