"""Shared test helpers. No test needs internet or a real account."""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Tests get their own data folder, in "real" mode: never yours, and the result doesn't depend on it.
_DATA = tempfile.TemporaryDirectory(prefix="atlas-tests-")
os.environ["PLANNNER_DATA_DIR"] = _DATA.name
(Path(_DATA.name) / "app_state.json").write_text('{"mode": "real"}')
# Tests never use your real .env secrets:
# Your real .env is loaded when `planner.config` is imported: remove every key it can hold
# (all names in .env.example), so no test ever reaches your real ADE / email / phone.
import planner.config  # noqa: E402,F401  (loads .env now; it is never re-read)

for _line in (ROOT / ".env.example").read_text().splitlines():
    _k = _line.split("=", 1)[0].strip()
    if "=" in _line and _k and not _k.startswith("#"):
        os.environ.pop(_k, None)
# Mail keys that .env.example only mentions in comments (legacy IMAP_*, SMTP_*, EMAIL_4…9_*)
for _k in [k for k in os.environ if k.startswith(("EMAIL_", "IMAP_", "SMTP_"))]:
    os.environ.pop(_k, None)
os.environ["PLANNNER_SECRET_KEY"] = "test-secret-key"
os.environ["NOTIFY_DRY_RUN"] = "true"
FIXTURES = Path(__file__).parent / "fixtures"

from planner.config import TZ  # noqa: E402
from planner.engine.types import Busy, SchedulerConfig, Window  # noqa: E402
from planner.timeutil import local_dt, parse_hhmm  # noqa: E402

MON = date(2026, 11, 30)  # a normal week (no DST change)


def at(d: date, hhmm: str) -> datetime:
    """Paris wall time -> aware UTC."""
    return local_dt(d, parse_hhmm(hhmm))


def win(d: date, a: str, b: str, energy: str = "medium") -> Window:
    return Window(at(d, a), at(d, b), energy)


def busy(d: date, a: str, b: str, kind: str = "class", label: str = "") -> Busy:
    return Busy(at(d, a), at(d, b), kind, label)


def cfg(**kw) -> SchedulerConfig:
    base = dict(daily_cap_min={i: 150 for i in range(7)})
    base.update(kw)
    return SchedulerConfig(**base)


def local(dt: datetime) -> datetime:
    return dt.astimezone(TZ)


@pytest.fixture()
def db_path(tmp_path, monkeypatch):
    """A fresh SQLite file per test (+ exports go to the tmp folder)."""
    from planner import config
    from planner.db import reset_engines

    path = tmp_path / "test.db"
    monkeypatch.setenv("PLANNNER_DB_PATH", str(path))
    monkeypatch.setattr(config, "EXPORT_DIR", tmp_path / "exports")
    reset_engines()
    yield path
    reset_engines()


@pytest.fixture()
def session(db_path):
    from planner.db import session_scope

    with session_scope(db_path) as s:
        yield s


@pytest.fixture()
def rules():
    from planner.subjects import load_rules

    return load_rules()

