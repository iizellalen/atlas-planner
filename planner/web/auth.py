"""Single-user login.

How it works, in plain English:
- You choose a password once:   .venv/bin/python -m planner.web.auth
  It prints a *hash* (a scrambled version that can't be turned back into the
  password). You put that line in .env as PLANNNER_PASSWORD_HASH=...
- When you log in, the app hashes what you typed the same way and compares.
- If it matches, the browser gets a signed cookie (valid 30 days by default).
  "Signed" means the browser can't forge it without PLANNNER_SECRET_KEY.

Without a password set, the app only answers on this Mac (http://localhost).
Any request coming through Tailscale is refused until you set one.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import os
import sys
import time
from urllib.parse import quote, urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response

from planner import config
from planner.web.deps import back

# scrypt parameters: slow enough to make guessing expensive, fast enough for one login.
_N, _R, _P = 2**14, 8, 1

# /hook/ checks its own secret token (PLANNNER_HOOK_TOKEN) instead of the login; /api/claude/ checks
# the terminal token + this-Mac-only rules (planner/terminal/security.py).
PUBLIC_PATHS = ("/login", "/static/", "/manifest.webmanifest", "/sw.js", "/health", "/offline", "/favicon.ico", "/hook/",
                "/api/claude/")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}

# Brute-force protection: after 5 wrong passwords, wait 10 minutes.
MAX_FAILURES, LOCKOUT_S = 5, 600
_failures: list[float] = []


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str, salt: bytes | None = None) -> str:
    """'scrypt:N:r:p:salt:hash' (':'-separated so .env never tries to expand it)."""
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt:{_N}:{_R}:{_P}:{_b64(salt)}:{_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split(":")
        if algo != "scrypt":
            return False
        test = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p), dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(test, _unb64(digest))  # constant-time compare


def locked_out(now_s: float | None = None) -> bool:
    now_s = now_s or time.time()
    _failures[:] = [t for t in _failures if now_s - t < LOCKOUT_S]
    return len(_failures) >= MAX_FAILURES


def record_failure() -> None:
    _failures.append(time.time())


def is_local_request(request: Request) -> bool:
    """True only for a browser on this Mac talking directly to the app.

    `tailscale serve` also connects from 127.0.0.1, but it sends the real host name
    (my-mac.xxx.ts.net) and X-Forwarded-For, so it is NOT treated as local.
    """
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
    if host.startswith("[") and "]" in host:
        host = host[: host.index("]") + 1]
    client = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for") or request.headers.get("tailscale-user-login")
    return host in LOCAL_HOSTS and client in LOCAL_HOSTS and not forwarded


def is_logged_in(request: Request) -> bool:
    return request.session.get("user") == "me"


def login_needed() -> bool:
    return bool(config.password_hash())


class AuthMiddleware(BaseHTTPMiddleware):
    """Every page needs a login, except the login page, static files and the PWA files."""

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        # Cross-site form posts are refused (protects the buttons from other websites). "null" is refused too:
        # that is what a sandboxed iframe on another website sends.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and urlparse(origin).netloc != request.headers.get("host"):
                return PlainTextResponse("Cross-site request refused.", status_code=403)
        if path.startswith(PUBLIC_PATHS):
            return await call_next(request)
        if login_needed() and is_logged_in(request):
            return await call_next(request)
        if not login_needed() and is_local_request(request):
            return await call_next(request)  # no password yet: this Mac only
        # After the login: the page the user asked for, or the page whose button the user pressed (a POST address is not a page).
        if request.method == "GET":
            nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        else:
            nxt = back(request)
        login = "/login?next=" + quote(nxt, safe="/?=")
        if request.headers.get("hx-request"):
            resp = Response(status_code=204)
            resp.headers["HX-Redirect"] = login
            return resp
        return RedirectResponse(login, status_code=303)


def main() -> int:
    """`python -m planner.web.auth` — make the password hash for .env."""
    pw = getpass.getpass("New Atlas password: ")
    if len(pw) < 10:
        print("Use at least 10 characters (a short sentence is perfect).")
        return 1
    if getpass.getpass("Again: ") != pw:
        print("The two passwords differ.")
        return 1
    print("\nAdd this line to your .env (then restart the app):\n")
    print(f"PLANNNER_PASSWORD_HASH={hash_password(pw)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
