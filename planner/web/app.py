"""The FastAPI web app: pages, login, PWA files.

Run it:   .venv/bin/python -m planner.web      -> http://localhost:8000

How a page works (no JavaScript framework):
- Every page is an HTML template rendered by Python (templates/*.html).
- Buttons are normal <form method="post">. The route does the work, then
  redirects back to the page (the "post / redirect / get" pattern).
- htmx (static/htmx.min.js) with `hx-boost` turns those links and forms into
  background requests, so the page updates without a full reload and feels
  like an app on the phone. If JavaScript is off, everything still works.
"""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from planner import config
from planner.web import auth
from planner.web.deps import WEB_DIR, flash, redirect, render, safe_next

STATIC = WEB_DIR / "static"


def _startup_import() -> None:
    """Refresh ADE in the background when the app starts (if the last import is old)."""
    if config.current_mode() != "real" or not config.ade_url():
        return

    def run():
        try:
            from planner.jobs.runner import maybe_import
            from planner.timeutil import now
            from planner.web.deps import db

            with db() as s:
                maybe_import(s, now())
        except Exception as exc:  # the app must start even if ADE is down
            print(f"startup import failed: {exc}")

    threading.Thread(target=run, daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    from planner.terminal import bridge, security

    _startup_import()
    if security.enabled():
        security.token()  # made on first start (data/terminal_token, mode 600)
    yield

    bridge.kill_all()  # no claude process outlives the web app


def create_app() -> FastAPI:
    app = FastAPI(title="Atlas", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    # Middleware order: the LAST added runs FIRST. Session must exist before auth checks it.
    app.add_middleware(auth.AuthMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=config.secret_key(),
        session_cookie="plannner_session",
        max_age=config.session_days() * 86400,
        same_site="lax",  # other websites can't make your browser press our buttons
        # Secure cookies need https everywhere; localhost is http, so it's opt-in.
        # (Traffic through Tailscale is encrypted end-to-end anyway.)
        https_only=config.env_bool("PLANNNER_SECURE_COOKIE", False),
    )
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

    from planner.terminal import security as terminal_security
    from planner.web.routes import (apple, board, checkin, courses, crunch, dashboard, exams, extras, inbox, jobs, memory, review,
                                    settings, tasks, terminal, think, today, week)

    for module in (today, week, board, checkin, review, tasks, courses, exams, settings, dashboard, apple, inbox, extras,
                   terminal, memory, think, crunch, jobs):
        app.include_router(module.router)
    from planner import features

    for r in features.routers():
        app.include_router(r)
    if terminal_security.enabled():  # never on a non-loopback address (checked again on every request)
        app.include_router(terminal.api)

    # ------------------------------------------------------------ login
    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        return render(
            request, "login.html", next=safe_next(next), local=auth.is_local_request(request), error=""
        )

    @app.post("/login")
    async def login_submit(request: Request):
        form = await request.form()
        nxt = safe_next(str(form.get("next") or "/"))
        if not auth.login_needed():
            return redirect(nxt)
        if auth.locked_out():
            return render(request, "login.html", next=nxt, local=False, error="Too many tries. Wait 10 minutes.")
        if auth.verify_password(str(form.get("password") or ""), config.password_hash()):
            request.session.clear()
            request.session["user"] = "me"
            return redirect(nxt)
        auth.record_failure()
        return render(request, "login.html", next=nxt, local=False, error="Wrong password.")

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        flash(request, "Logged out.")
        return redirect("/login")

    # ------------------------------------------------------------ PWA + misc
    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        # Served from the root so it may control every page (a service worker's scope
        # is the folder it is served from).
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico")
    def favicon():
        return FileResponse(STATIC / "icons" / "icon-192.png", media_type="image/png")

    @app.get("/offline", response_class=HTMLResponse)
    def offline(request: Request):
        return render(request, "offline.html")

    @app.get("/health")
    def health():
        return PlainTextResponse("ok")

    @app.get("/more", response_class=HTMLResponse)
    def more(request: Request):
        from planner.services import desk
        from planner.web.deps import db

        with db() as s:
            return render(request, "more.html", apps=desk.apps(s))

    @app.post("/theme")
    async def set_theme(request: Request):
        """Light / dark theme, remembered on this device (cookie)."""
        from planner.web.deps import back, fstr

        theme = "light" if fstr(await request.form(), "theme") == "light" else "dark"
        resp = redirect(back(request, "/"))
        resp.set_cookie("theme", theme, max_age=400 * 86400, samesite="lax", httponly=True)
        return resp

    @app.get("/apps", response_class=HTMLResponse)
    def my_apps(request: Request):
        from planner.services import desk
        from planner.web.deps import db

        with db() as s:
            return render(request, "apps.html", apps=desk.apps(s))

    @app.post("/apps/{key}")
    async def app_switch(request: Request, key: str):
        """Your other apps (read-only): the on/off switch, or "Read now"."""
        from planner import settings as store
        from planner.services import desk, flights, garmin, nextup, resources
        from planner.web.deps import back, db, fbool

        form = await request.form()
        with db() as s:
            if key not in {a["key"] for a in desk.apps(s)}:
                return redirect("/more")
            if "read" in form:
                flash(request, {"nextup": nextup.sync, "garmin": garmin.sync, "resources": resources.sync,
                                 "flights": flights.sync}[key](s))
            else:
                store.set_(s, f"{key}_enabled", fbool(form, "on"))
                flash(request, "Saved.")
        return redirect(back(request, "/more"))  # the My apps page or More

    @app.exception_handler(404)
    async def not_found(request: Request, exc) -> Response:
        resp = render(request, "message.html", title="Not found", text="This page doesn't exist (anymore).")
        resp.status_code = 404
        return resp

    return app


app = create_app()
