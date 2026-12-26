"""Install the two background services with launchd (macOS's built-in scheduler).

    .venv/bin/python -m planner.apple.launchd install     # start now + at every login
    .venv/bin/python -m planner.apple.launchd status
    .venv/bin/python -m planner.apple.launchd uninstall
    .venv/bin/python -m planner.apple.launchd phone-on    # optional: Atlas on your phone (Tailscale)
    .venv/bin/python -m planner.apple.launchd phone-off

It creates two "LaunchAgents" (small XML files in ~/Library/LaunchAgents):

  com.plannner.web   the web app (python -m planner.web), restarted if it crashes
  com.plannner.tick  the background job (python -m planner.jobs tick) every 5 min.
                     If the Mac was asleep, launchd runs it once when it wakes up,
                     and the catch-up rules (planner/jobs/catchup.py) decide what
                     is still worth sending.
  com.plannner.phone (only after phone-on) a second web app on this Mac's private
                     Tailscale address. Retried every 30 s until Tailscale is connected.

Logs go to data/logs/. This is the only place (with the future EventKit code) that
is Mac-specific; on a Linux server you'd use systemd or cron with the same commands.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from planner import config

AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
LABELS = ("com.plannner.web", "com.plannner.tick")
PHONE = "com.plannner.phone"  # opt-in; install / uninstall / status include it once it's on


def _python() -> str:
    """The venv's python (so launchd uses the same libraries as you do)."""
    venv = config.ROOT / ".venv" / "bin" / "python"
    return str(venv if venv.exists() else Path(sys.executable))


def plist_for(label: str) -> dict:
    """The launchd job description (a dict that becomes an XML .plist file)."""
    logs = config.DATA_DIR / "logs"
    name = label.split(".")[-1]
    base = {
        "Label": label,
        "WorkingDirectory": str(config.ROOT),
        "StandardOutPath": str(logs / f"{name}.log"),
        "StandardErrorPath": str(logs / f"{name}.err.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True,
    }
    if label == "com.plannner.web":
        base["ProgramArguments"] = [_python(), "-m", "planner.web"]
        base["KeepAlive"] = True  # restart if it stops
    elif label == PHONE:
        base["ProgramArguments"] = [_python(), "-m", "planner.web", "--phone"]
        base["KeepAlive"] = True
        base["ThrottleInterval"] = 30  # seconds between tries while Tailscale is off
    else:
        base["ProgramArguments"] = [_python(), "-m", "planner.jobs", "tick"]
        base["StartInterval"] = 300  # every 5 minutes
    return base


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _plist(label: str) -> Path:
    return AGENTS_DIR / f"{label}.plist"


def _labels() -> tuple[str, ...]:
    return LABELS + ((PHONE,) if _plist(PHONE).exists() else ())


def install(labels: tuple[str, ...] | None = None) -> None:
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    for label in labels or _labels():
        path = _plist(label)
        _launchctl("bootout", domain, str(path))  # stop the old version if any (ignore errors)
        with path.open("wb") as f:
            plistlib.dump(plist_for(label), f)
        r = _launchctl("bootstrap", domain, str(path))
        print(f"{'✅' if r.returncode == 0 else '❌'} {label}  {r.stderr.strip()}")


def uninstall(labels: tuple[str, ...] | None = None) -> None:
    domain = f"gui/{os.getuid()}"
    for label in labels or _labels():
        path = _plist(label)
        _launchctl("bootout", domain, str(path))
        path.unlink(missing_ok=True)
        print(f"removed {label}")


def status() -> None:
    for label in _labels():
        r = _launchctl("list", label)
        state = "running/loaded" if r.returncode == 0 else "not installed"
        print(f"{label}: {state}")
    print(f"logs: {config.DATA_DIR / 'logs'}")


def main(argv: list[str]) -> int:
    if sys.platform != "darwin":
        print("launchd only exists on macOS. On Linux: run `python -m planner.web` as a service "
              "and `python -m planner.jobs tick` every 5 minutes with cron/systemd.")
        return 1
    cmd = argv[0] if argv else "status"
    {"install": install, "uninstall": uninstall, "status": status,
     "phone-on": lambda: install((PHONE,)), "phone-off": lambda: uninstall((PHONE,))}.get(cmd, status)()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
