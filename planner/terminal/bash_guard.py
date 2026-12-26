"""PreToolUse hook for Atlas's Claude (thinking runs, chat): a Bash command must be ONE plain
`atlas …` / `bin/atlas …` call. No chaining, pipes, redirections, substitutions or new lines,
so a mail that tricks Claude can't make it run anything else. Exit 2 = blocked (Claude Code
shows the reason to Claude). The --allowedTools list stays the first barrier; this is the second."""

from __future__ import annotations

import json
import re
import shlex
import sys

_FORBIDDEN = re.compile(r"[;&|`$<>\n\r\\]")


def check(command: str) -> str | None:
    """None = allowed; otherwise why it is refused."""
    cmd = (command or "").strip()
    if _FORBIDDEN.search(cmd):
        return "Only one plain atlas command: no ; & | ` $ < > \\ or new lines."
    try:
        words = shlex.split(cmd)
    except ValueError:
        return "Unbalanced quotes."
    if not words or words[0] not in ("atlas", "bin/atlas"):
        return "Only atlas commands are allowed."
    return None


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        print("Blocked: unreadable hook input.", file=sys.stderr)
        return 2
    if data.get("tool_name") != "Bash":
        return 0
    why = check(str((data.get("tool_input") or {}).get("command") or ""))
    if why:
        print(f"Blocked by Atlas: {why}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
