"""Finding the `claude` binary and the environment it runs in (shared by the terminal and `claude -p`)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from dotenv import dotenv_values

from planner import config

INSTALL_HELP = ("The claude CLI was not found. Install it with:\n"
                "  curl -fsSL https://claude.ai/install.sh | bash\n"
                "then run `claude` once in a normal terminal to log in, and press Restart here.\n"
                "(Or set CLAUDE_BIN in .env to the full path of the claude binary.)")


def _extra_dirs() -> list[str]:
    """launchd starts the web app with a tiny PATH: also look where installers put claude / node."""
    home = Path.home()
    return [str(home / ".local" / "bin"), str(home / ".claude" / "local"), str(home / ".local" / "node" / "bin"),
            "/opt/homebrew/bin", "/usr/local/bin"]


def search_path() -> str:
    parts = [str(config.ROOT / "bin"), str(config.ROOT / ".venv" / "bin"), *_extra_dirs(),
             *os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin").split(os.pathsep)]
    seen: list[str] = []
    for p in parts:
        if p and p not in seen:
            seen.append(p)
    return os.pathsep.join(seen)


def find_claude() -> str | None:
    """CLAUDE_BIN, else `claude` on PATH (plus the usual install folders)."""
    override = config.env("CLAUDE_BIN")
    if override:
        return override if os.access(override, os.X_OK) else None
    return shutil.which("claude", path=search_path())


def child_env() -> dict[str, str]:
    """The web app's environment WITHOUT the secrets it loaded from .env (Claude never sees them;
    `atlas` commands read .env themselves), plus a terminal-friendly TERM / PATH / LANG."""
    env = dict(os.environ)
    try:
        secret_keys = set(dotenv_values(config.ROOT / ".env"))  # names only; the values are dropped
    except OSError:
        secret_keys = set()
    for k in list(env):
        if k in secret_keys or k.startswith(("CLAUDECODE", "CLAUDE_CODE_")):
            env.pop(k)
    env.update(TERM="xterm-256color", COLORTERM="truecolor", PATH=search_path(), ATLAS_ROOT=str(config.ROOT))
    env.setdefault("LANG", "en_US.UTF-8")
    return env
