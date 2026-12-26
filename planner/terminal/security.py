"""Who may use the embedded Claude terminal and `POST /api/claude/run`: this Mac only.

Every request must pass ALL of these (any failure = refused, nothing runs):
1. The web app listens on a loopback address (PLANNNER_HOST = 127.0.0.1 / localhost / ::1).
   Any other address turns the terminal routes off completely (they aren't even registered).
2. The connection arrived on a loopback socket, from a loopback client, with a loopback
   Host header and no proxy headers (so `tailscale serve`, which connects from 127.0.0.1
   but forwards a phone's request, is refused too).
3. The Origin header is this app on localhost (another website open in your browser can't
   connect). The WebSocket requires it; the API accepts no Origin (curl / launchd) but
   refuses a wrong one.
4. The secret token from data/terminal_token (made on first start, mode 600, git-ignored).
"""

from __future__ import annotations

import hmac
import ipaddress
import secrets
from urllib.parse import urlparse

from planner import config

TOKEN_FILE_NAME = "terminal_token"
SUBPROTOCOL = "atlas-terminal"
TOKEN_PREFIX = "atlas-token."  # the browser sends the token as a second WebSocket subprotocol
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded", "tailscale-user-login")


def is_loopback(host: str | None) -> bool:
    host = (host or "").strip().lower().strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def enabled() -> bool:
    """Off when the app is configured to listen on anything but loopback, or ATLAS_TERMINAL=off."""
    return is_loopback(config.web_host()) and config.env_bool("ATLAS_TERMINAL", True)


def token() -> str:
    """The terminal token (created once, readable only by you)."""
    f = config.DATA_DIR / TOKEN_FILE_NAME
    try:
        tok = f.read_text().strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_hex(32)
    f.write_text(tok)
    f.chmod(0o600)
    return tok


def token_ok(given: str | None) -> bool:
    return bool(given) and hmac.compare_digest(str(given).encode(), token().encode())


def _split_host(value: str) -> str:
    """'localhost:8000' -> 'localhost', '[::1]:8000' -> '::1'."""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def refuse_reason(scope: dict, headers, *, origin_required: bool, given_token: str | None) -> str | None:
    """None = allowed; otherwise why it is refused (short, safe to show)."""
    if not enabled():
        return "terminal disabled: the app listens on a non-loopback address"
    server = scope.get("server") or ("", 0)
    client = scope.get("client") or ("", 0)
    if not is_loopback(server[0]):
        return "not on a loopback interface"
    if not is_loopback(client[0]):
        return "client is not this Mac"
    if any(headers.get(h) for h in PROXY_HEADERS):
        return "proxied request (e.g. tailscale serve)"
    host_header = headers.get("host") or ""
    if not is_loopback(_split_host(host_header)):
        return "Host header is not localhost"
    origin = headers.get("origin")
    if origin or origin_required:
        o = urlparse(origin or "")
        if o.scheme not in ("http", "https") or not is_loopback(o.hostname) or o.netloc.lower() != host_header.lower():
            return "bad Origin"
    if not token_ok(given_token):
        return "missing or wrong token"
    return None


def ws_token(scope: dict) -> str | None:
    for p in scope.get("subprotocols") or []:
        if p.startswith(TOKEN_PREFIX):
            return p[len(TOKEN_PREFIX):]
    return None
