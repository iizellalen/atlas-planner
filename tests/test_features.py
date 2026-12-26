"""The start aids are wired: a Desk fragment, a CLI command and a page slot for each."""

from __future__ import annotations

import pytest

from planner import features
from planner.cli import COMMANDS, build_parser
from planner.terminal import ask, tools

from tests.test_web import client, demo_db  # noqa: F401  (fixtures)


@pytest.mark.parametrize("name", features.FEATURES)
def test_wired(client, name):  # noqa: F811
    assert client.get(f"/{name}/card").status_code in (200, 204)
    assert name in COMMANDS and f"{name}" in build_parser().format_help()


def test_ask_json(monkeypatch):
    def fake(text, ok=True):
        monkeypatch.setattr(tools, "run_json", lambda *a, **k: {"ok": ok, "text": text, "error": "" if ok else "limit"})

    fake('Sure: {"question": "2+2"}')
    assert ask.ask_json("p", "question") == ({"question": "2+2"}, "")
    fake("no json here")
    assert ask.ask_json("p", "question")[0] is None
    fake("", ok=False)
    assert ask.ask_json("p", "question") == (None, "limit")
