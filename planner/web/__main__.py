"""`python -m planner.web` — start the web app with uvicorn (host/port from .env).

`python -m planner.web --phone` listens on this Mac's private Tailscale address instead
(the "phone copy", next to the normal one on localhost; same data, login required).
"""

from __future__ import annotations

import ipaddress
import os
import subprocess
import sys

import uvicorn

from planner import config


TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale only hands out addresses in here


def tailscale_ip() -> str | None:
    """This Mac's private Tailscale address, or None (not installed / logged out)."""
    for cli in ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", "tailscale"):
        try:
            r = subprocess.run([cli, "ip", "-4"], capture_output=True, text=True, timeout=15,
                               env={**os.environ, "TAILSCALE_BE_CLI": "1"})
            if r.returncode == 0 and ipaddress.ip_address(r.stdout.strip()) in TAILSCALE_NET:
                return r.stdout.strip()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue
    return None


def main(argv: list[str] | None = None) -> None:
    if "--phone" in (sys.argv[1:] if argv is None else argv):
        ip = tailscale_ip()
        if not ip:
            raise SystemExit("Tailscale isn't connected.")  # launchd tries again (planner/apple/launchd.py)
        os.environ["PLANNNER_HOST"] = ip  # not loopback: password required, Terminal page + Claude chat off
    host, port = config.web_host(), config.web_port()
    if host not in ("127.0.0.1", "localhost", "::1") and not config.password_hash():
        raise SystemExit(
            f"Refusing to listen on {host} without a password. Set PLANNNER_PASSWORD_HASH in .env "
            "(python -m planner.web.auth), or keep PLANNNER_HOST=127.0.0.1 and use `tailscale serve`."
        )
    print(f"Atlas on http://{'localhost' if host == '127.0.0.1' else host}:{port}  (Ctrl+C to stop)")
    # proxy_headers: trust X-Forwarded-* only from this Mac (that's where tailscale serve connects from)
    uvicorn.run("planner.web.app:app", host=host, port=port, proxy_headers=True, forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
