"""Central configuration: folders, timezone, and secrets read from `.env`.

Secrets (ADE URL, passwords, tokens) are ONLY read from the local `.env` file.
They are never stored in the database and never shown in the UI.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# Project root = the folder that contains README.md and requirements.txt
ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("PLANNNER_DATA_DIR", str(ROOT / "data")))
EXPORT_DIR = Path(os.getenv("PLANNNER_EXPORT_DIR", str(ROOT / "exports")))
CONFIG_DIR = ROOT / "config"
CACHE_DIR = DATA_DIR / "cache"

TZ_NAME = os.getenv("PLANNNER_TZ", "Europe/Paris")
TZ = ZoneInfo(TZ_NAME)


def env(name: str, default: str = "") -> str:
    """Read one environment variable (from .env or the shell), stripped."""
    return os.getenv(name, default).strip()


def about_me() -> str:
    """One or two sentences about you for Claude's prompts (ATLAS_ABOUT in .env)."""
    return env("ATLAS_ABOUT") or "The user is a 2nd-year engineering student at INSA Lyon (prépa intégrée)."


def ade_url() -> str:
    """Secret ADE iCal URL, or '' if not configured."""
    return env("ADE_ICS_URL")


def personal_ics_urls() -> list[str]:
    """Private ICS URLs of personal calendars (comma-separated in .env)."""
    return [u.strip() for u in env("PERSONAL_ICS_URLS").split(",") if u.strip()]


# --------------------------------------------------------------------------
# Demo mode vs real mode
# --------------------------------------------------------------------------
# Demo data lives in a separate database file so it can never mix with your
# real data. The current mode is remembered in data/app_state.json.

_STATE_FILE = DATA_DIR / "app_state.json"


def _read_state() -> dict:
    try:
        return json.loads(_STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def current_mode() -> str:
    """'demo' or 'real'. Default: demo until an ADE URL is configured."""
    mode = _read_state().get("mode")
    if mode in ("demo", "real"):
        return mode
    return "real" if ade_url() else "demo"


def set_mode(mode: str) -> None:
    """Switch between 'demo' and 'real' (persists across restarts)."""
    assert mode in ("demo", "real")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    state = _read_state()
    state["mode"] = mode
    _STATE_FILE.write_text(json.dumps(state))


def db_path(mode: str | None = None) -> Path:
    """Path of the SQLite file for a mode. PLANNNER_DB_PATH overrides (used by tests)."""
    override = env("PLANNNER_DB_PATH")
    if override:
        return Path(override)
    name = "demo.db" if (mode or current_mode()) == "demo" else "plannner.db"
    return DATA_DIR / name


def database_url(mode: str | None = None) -> str:
    """SQLAlchemy URL of the database to use.

    - demo mode   -> always the local SQLite file data/demo.db
    - real mode   -> DATABASE_URL from .env if set (e.g. postgresql+psycopg://...),
                     otherwise the local SQLite file data/plannner.db
    Switching to Postgres later = set DATABASE_URL + `pip install "psycopg[binary]"`.
    """
    mode = mode or current_mode()
    url = env("DATABASE_URL")
    if url and mode == "real" and not env("PLANNNER_DB_PATH"):
        return url
    return f"sqlite:///{db_path(mode)}"


# --------------------------------------------------------------------------
# Web app (FastAPI) — everything comes from .env, nothing is Mac-specific
# --------------------------------------------------------------------------
def web_host() -> str:
    """Interface to listen on. Keep 127.0.0.1: Tailscale reaches it via `tailscale serve`."""
    return env("PLANNNER_HOST", "127.0.0.1")


def web_port() -> int:
    return int(env("PLANNNER_PORT", "8000") or 8000)


def public_url() -> str:
    """Base URL used in WhatsApp/ntfy links, e.g. https://my-mac.tail1234.ts.net"""
    return env("PLANNNER_PUBLIC_URL", f"http://localhost:{web_port()}").rstrip("/")


def secret_key() -> str:
    """Key that signs the login cookie. Generated once into data/ if not in .env."""
    key = env("PLANNNER_SECRET_KEY")
    if key:
        return key
    f = DATA_DIR / "secret_key"
    try:
        return f.read_text().strip()
    except OSError:
        import secrets

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        key = secrets.token_urlsafe(48)
        f.write_text(key)
        f.chmod(0o600)
        return key


def password_hash() -> str:
    """scrypt hash of your login password (make it with `python -m planner.web.auth`)."""
    return env("PLANNNER_PASSWORD_HASH")


def session_days() -> int:
    return int(env("PLANNNER_SESSION_DAYS", "30") or 30)


# --------------------------------------------------------------------------
# Notifications (WhatsApp via CallMeBot, ntfy backup)
# --------------------------------------------------------------------------
def env_bool(name: str, default: bool) -> bool:
    v = env(name)
    return default if not v else v.lower() in ("1", "true", "yes", "on")


def notify_dry_run() -> bool:
    """True (default) = messages only go to the outbox in Settings, nothing is sent."""
    return env_bool("NOTIFY_DRY_RUN", True)


def apple_dry_run() -> bool:
    """True (default) = the Apple page only SHOWS what would be written to Reminders/Calendar."""
    return env_bool("APPLE_DRY_RUN", True)


def nextup_db_path() -> str:
    """NextUp's tasks.db (read-only). Empty = off."""
    return env("NEXTUP_DB_PATH")


def garmin_db_path() -> str:
    """The Garmin dashboard's garmin.db (read-only). Empty = off."""
    return env("GARMIN_DB_PATH")


def resources_backup_file() -> str:
    """The Resources app's automatic backup, resources-latest.json (read-only). Empty = off."""
    return env("RESOURCES_BACKUP_FILE")


def flights_db_path() -> str:
    """Flight finder's flightfinder.sqlite (read-only). Empty = off."""
    return env("FLIGHTS_DB_PATH")


def moodle_url() -> str:
    """Moodle calendar export (.ics) URL — secret, only in .env."""
    return env("MOODLE_ICS_URL")


EMAIL_ROLES = ("school", "personal", "career", "other")


def email_accounts() -> list[dict]:
    """Mailboxes EMAIL_1_* … EMAIL_9_* (only those with a user). The old IMAP_* variables
    count as account 1 when EMAIL_1_USER is empty, so a Phase 3 .env keeps working."""
    out = []
    for n in range(1, 10):
        p = f"EMAIL_{n}_"
        user, password, host, folder = env(p + "USER"), env(p + "PASSWORD"), env(p + "HOST"), env(p + "FOLDER")
        if n == 1 and not user and env("IMAP_USER"):
            user, password = env("IMAP_USER"), env("IMAP_APP_PASSWORD")
            host, folder = host or env("IMAP_HOST", "imap.gmail.com"), folder or env("IMAP_FOLDER")
        if not user:
            continue
        role = env(p + "ROLE", "school" if n == 1 else "other").lower()
        out.append({"n": n, "label": env(p + "LABEL") or f"Mail {n}", "role": role if role in EMAIL_ROLES else "other",
                    "host": host, "user": user, "password": password, "folder": folder or "INBOX"})
    return out


def smtp_settings() -> dict:
    """The account that emails the digest to yourself (EMAIL_SEND_FROM, default: the first one)."""
    accts = email_accounts()
    pick = next((a for a in accts if str(a["n"]) == env("EMAIL_SEND_FROM", "1")), accts[0] if accts else {})
    return {"host": env("SMTP_HOST", "smtp.gmail.com"), "port": int(env("SMTP_PORT", "465") or 465),
            "user": pick.get("user", ""), "password": pick.get("password", "")}


def llm_provider() -> str:
    """'off' (default) | 'gemini' | 'groq' | 'ollama' (local, no key)."""
    p = env("LLM_PROVIDER", "off").lower()
    return p if p in ("gemini", "groq", "ollama") else "off"


def notify_channels() -> list[str]:
    """Order to try channels in, e.g. 'whatsapp,ntfy'. The first that works wins."""
    return [c.strip() for c in env("NOTIFY_CHANNELS", "whatsapp,ntfy").split(",") if c.strip()]
