"""Shared helpers for all pages: DB session, templates, flash messages, form parsing."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlparse

from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Match

from planner import config, settings
from planner.db import session_scope
from planner.models import Event, Task
from planner.timeutil import (
    WEEKDAYS_EN,
    WEEKDAYS_FULL,
    fmt_day,
    fmt_dt,
    fmt_hhmm,
    fmt_minutes,
    local_date,
    now,
    parse_hhmm,
    to_local,
    today,
)

WEB_DIR = Path(__file__).resolve().parent

KIND_COLORS = {
    "homework": "#3B82F6",
    "revision": "#A855F7",
    "course": "#14B8A6",
    "gym": "#F97316",
    "backlog": "#EAB308",
    "admin": "#64748B",
    "project": "#22C55E",
    "personal": "#EC4899",
    "other": "#94A3B8",
    "task": "#94A3B8",
}
KIND_LABELS = {
    "homework": "Homework",
    "revision": "Revision",
    "course": "Course",
    "gym": "Gym",
    "backlog": "Backlog killer",
    "admin": "Admin & life",
    "project": "Project",
    "personal": "Personal",
    "other": "Other",
}
CATEGORIES = list(KIND_LABELS)
PRIORITY_LABELS = {4: "4 · critical", 3: "3 · high", 2: "2 · normal", 1: "1 · low"}
RESULT_LABELS = {"done": "✅ Done", "half": "🟡 Half", "missed": "❌ Not done", "dropped": "🗑 Drop"}

templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
templates.env.globals.update(
    KIND_COLORS=KIND_COLORS,
    KIND_LABELS=KIND_LABELS,
    CATEGORIES=CATEGORIES,
    PRIORITY_LABELS=PRIORITY_LABELS,
    RESULT_LABELS=RESULT_LABELS,
    WEEKDAYS_EN=WEEKDAYS_EN,
    WEEKDAYS_FULL=WEEKDAYS_FULL,
    timedelta=timedelta,
)
templates.env.filters.update(
    hhmm=fmt_hhmm,
    dt=fmt_dt,
    minutes=fmt_minutes,
    day=fmt_day,
    ldate=local_date,
    local=to_local,
    pct=lambda x: f"{max(0.0, min(float(x or 0), 1.0)) * 100:.0f}",
    dmy=lambda d: d.strftime("%d/%m/%Y") if d else "",
    iso=lambda d: d.isoformat() if d else "",
    color=lambda kind: KIND_COLORS.get(kind, "#94A3B8"),
    label=lambda kind: KIND_LABELS.get(kind, kind),
    zip=lambda a, b: list(zip(a, b)),
)

# ---------------------------------------------------------------- database
_bootstrapped: set[str] = set()


@contextmanager
def db() -> Iterator[Session]:
    """DB session for the current mode (demo / real). Commits at the end of the `with`."""
    url = config.database_url()
    with session_scope(url) as s:
        if url not in _bootstrapped:
            _bootstrap(s)
            _bootstrapped.add(url)
        yield s


def _bootstrap(s: Session) -> None:
    """First use of a database: default rows; in demo mode, the demo data."""
    from planner.services import catalog, demo

    catalog.ensure_defaults(s)
    empty = s.scalars(select(Event.id)).first() is None and s.scalars(select(Task.id)).first() is None
    if config.current_mode() == "demo" and empty and not settings.get_kv(s, "demo_loaded"):
        demo.load_demo(s)
        settings.set_kv(s, "demo_loaded", True)


def forget_bootstrap() -> None:
    _bootstrapped.clear()


# ---------------------------------------------------------------- responses
def flash(request: Request, msg: str, kind: str = "ok") -> None:
    """A message shown once, on the next page (kind: ok | warn | err)."""
    request.session.setdefault("flash", [])
    request.session["flash"] = [*request.session["flash"], [kind, msg]][-6:]


def render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
    """Render a page template with what every page needs."""
    flashes = request.session.pop("flash", []) if "session" in request.scope else []
    base = {
        "request": request,
        "mode": config.current_mode(),
        "now": now(),
        "today": today(),
        "flashes": flashes,
        "path": request.url.path,
        "ade_ok": bool(config.ade_url()),
        "logged_in": request.session.get("user") == "me" if "session" in request.scope else False,
        "login_on": bool(config.password_hash()),
        "theme": "light" if request.cookies.get("theme") == "light" else "dark",  # per device (cookie)
    }
    base.update(ctx)
    return templates.TemplateResponse(request, name, base)


def redirect(url: str) -> RedirectResponse:
    """After a POST, go back to a page (303 = 'see other', the browser does a GET)."""
    return RedirectResponse(url, status_code=303)


# ---------------------------------------------------------------- form parsing
def fstr(form, key: str, default: str = "") -> str:
    v = form.get(key)
    return str(v).strip() if v is not None else default


def fint(form, key: str, default: int = 0, lo: int | None = None, hi: int | None = None) -> int:
    try:
        v = int(float(str(form.get(key, "")).strip()))
    except ValueError:
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def ffloat(form, key: str, default: float = 0.0, lo: float | None = None, hi: float | None = None) -> float:
    try:
        v = float(str(form.get(key, "")).replace(",", ".").strip())
    except ValueError:
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def fbool(form, key: str) -> bool:
    return str(form.get(key, "")).lower() in ("1", "on", "true", "yes")


def parse_date(value: str | None, default: date | None = None) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else default
    except ValueError:
        return default


def parse_time(value: str | None, default: time | None = None) -> time | None:
    try:
        return parse_hhmm(str(value)) if value else default
    except ValueError:
        return default


def valid_hhmm(v: Any) -> bool:
    return parse_time(str(v)) is not None


def parse_rows(form, prefix: str, fields: list[str]) -> list[dict[str, str]]:
    """Read a table editor: inputs named '<prefix>-<i>-<field>'.

    Rows with the 'delete' box ticked, or with every field empty, are left out.
    """
    idx = sorted({int(k.split("-")[1]) for k in form.keys() if k.startswith(f"{prefix}-") and k.split("-")[1].isdigit()})
    rows = []
    for i in idx:
        if fbool(form, f"{prefix}-{i}-delete"):
            continue
        row = {f: fstr(form, f"{prefix}-{i}-{f}") for f in fields}
        if any(row.values()):
            rows.append(row)
    return rows


def safe_next(url: str | None, default: str = "/") -> str:
    """Only allow redirects inside this app (never to another website)."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url and url.isprintable():
        # (isprintable: browsers drop tabs and newlines, so "/<tab>/other.site" would leave the app)
        return url
    return default


def _is_page(request: Request, path: str) -> bool:
    """True when a GET on this path opens a page (some addresses only exist as a POST)."""
    if path in ("/login", "/offline"):
        return False
    scope = {"type": "http", "method": "GET", "path": path, "root_path": "", "headers": []}
    return any(route.matches(scope)[0] == Match.FULL for route in request.app.router.routes)


def back(request: Request, default: str = "/") -> str:
    """The page the button was pressed on, with its query string (only pages of this app).

    htmx says exactly which page is open (HX-Current-URL); without it, the Referer; without both, `default`.
    A page that was the answer to a POST (e.g. /week/edit) can't be opened again: its section is used (/week).
    """
    for raw in (request.headers.get("hx-current-url"), request.headers.get("referer")):
        try:
            url = urlparse(raw or "")
        except ValueError:
            continue
        if not url.path or url.scheme not in ("", "http", "https") or (url.netloc and url.netloc != request.headers.get("host")):
            continue
        path = safe_next(url.path, "")
        if path and _is_page(request, path):
            return path + (f"?{url.query}" if url.query else "")
        while path.count("/") > 1:
            path = path.rsplit("/", 1)[0]
            if _is_page(request, path):
                return path
    return default


def iso(d: date | datetime) -> str:
    return d.isoformat()
