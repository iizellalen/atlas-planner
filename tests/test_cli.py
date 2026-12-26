"""planner.cli: every command on demo data, checking the JSON. No internet, no Claude."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from planner import cli, config
from planner.db import session_scope
from planner.models import ActionLog, Block, Exam, SecretaryAction, Topic
from planner.services import demo, planning
from planner.timeutil import now, today, week_start


@pytest.fixture()
def dbp(db_path, monkeypatch):
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    with session_scope(db_path) as s:
        demo.load_demo(s)
        ex = s.scalars(select(Exam).where(Exam.status == "confirmed")).first()
        s.add(Topic(exam_id=ex.id, name="Séries de Fourrier", status="proposed", rated=False, source="email"))
    return str(db_path)


def run(dbp, capsys, *argv) -> tuple[int, dict]:
    code = cli.main(["--db", dbp, *argv])
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("cmd", [["week"], ["week", "--next"], ["today"], ["exams"], ["pending-topics"], ["tasks"],
                                 ["debt"], ["stats"]])
def test_read_commands_print_json(dbp, capsys, cmd):
    code, out = run(dbp, capsys, *cmd)
    assert code == 0 and isinstance(out, dict)


def test_topic_flow_keep_rename_rate(dbp, capsys):
    _, out = run(dbp, capsys, "pending-topics")
    t = next(x for x in out["pending"] if x["name"] == "Séries de Fourrier")
    assert t["name"] == "Séries de Fourrier" and t["ready"] is False and t["confidence"] is None
    assert run(dbp, capsys, "rename-topic", str(t["id"]), "Séries de Fourier")[1]["topic"]["status"] == "kept"
    code, out = run(dbp, capsys, "set-confidence", str(t["id"]), "2")
    assert code == 0 and out["topic"]["ready"] is True
    assert all(x["id"] != t["id"] for x in run(dbp, capsys, "pending-topics")[1]["pending"])
    with session_scope(dbp) as s:
        acts = [a.action for a in s.scalars(select(ActionLog))]
        assert "topic_rename" in acts and "topic_confidence" in acts
        # ready -> it now gets revision sessions
        planning.sync_revision_tasks(s, today(), now())
        tp = s.get(Topic, t["id"])
        assert tp.sessions_planned >= 3  # confidence 2 = several sessions


def test_unready_topic_gets_no_revision_and_reject_drops(dbp, capsys):
    _, out = run(dbp, capsys, "pending-topics")
    tid = next(x["id"] for x in out["pending"] if x["name"] == "Séries de Fourrier")
    with session_scope(dbp) as s:
        planning.sync_revision_tasks(s, today(), now())
        assert s.get(Topic, tid).sessions_planned == 0
    assert run(dbp, capsys, "reject-topic", str(tid))[1]["topic"]["status"] == "rejected"
    code, out = run(dbp, capsys, "set-confidence", str(tid), "3")
    assert code == 1 and out["ok"] is False


def test_bad_values_fail_cleanly(dbp, capsys):
    assert run(dbp, capsys, "keep-topic", "99999")[0] == 1
    with pytest.raises(SystemExit):  # argparse refuses 7
        cli.main(["--db", dbp, "set-confidence", "1", "7"])


def test_add_task_and_mark_block(dbp, capsys):
    code, out = run(dbp, capsys, "add-task", "Physique DM due Fri ~2h")
    assert code == 0 and out["task"]["remaining_minutes"] == 120
    with session_scope(dbp) as s:
        b = s.scalars(select(Block).where(Block.state == "approved", Block.result.is_(None))
                      .order_by(Block.start)).first()
        bid = b.id
    code, out = run(dbp, capsys, "mark-block", str(bid), "half", "--left", "25")
    assert code == 0 and out["block"]["result"] == "half"
    assert run(dbp, capsys, "mark-block", str(bid), "done")[0] == 1  # already checked in


def test_propose_move_is_only_a_proposal(dbp, capsys):
    ws = week_start(today()) + timedelta(days=7)
    with session_scope(dbp) as s:
        planning.generate_proposal(s, ws)
        b = planning.week_blocks(s, ws)[0]
        bid, before = b.id, b.start
    target = (ws + timedelta(days=6)).isoformat() + " 08:05"
    code, out = run(dbp, capsys, "propose-move", str(bid), target)
    assert code == 0 and out["status"] == "proposed"
    with session_scope(dbp) as s:
        assert s.get(Block, bid).start == before  # nothing moved until you approve it in the app
        assert s.get(SecretaryAction, out["proposal_id"]).kind == "move_block"


def test_output_never_contains_secrets(dbp, capsys, monkeypatch):
    monkeypatch.setenv("ADE_ICS_URL", "https://secret.example/ade?token=TOPSECRET")
    for cmd in (["week"], ["today"], ["exams"], ["tasks"], ["stats"]):
        cli.main(["--db", dbp, *cmd])
    assert "TOPSECRET" not in capsys.readouterr().out
