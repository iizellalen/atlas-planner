"""Non-interactive Claude: `claude -p "<prompt>"` in the Atlas folder (buttons + launchd debriefs).

    .venv/bin/python -m planner.terminal.run debrief morning|afternoon|night   # saves data/debriefs/
    .venv/bin/python -m planner.terminal.run ask "what's left today?"
    .venv/bin/python -m planner.terminal.run plists     # writes the launchd files, prints how to install

No permission is skipped. `claude -p` can't ask you anything, so it may only run the
read-only / proposal-only `atlas` commands in ALLOWED_TOOLS (reading files is allowed by
Claude Code by default). Anything else it wants to do is refused, and it says so.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime

from planner import config
from planner.terminal.claude import INSTALL_HELP, child_env, find_claude

TIMEOUT_S = 120
MAX_OUTPUT = 100_000
MAX_PROMPT = 4000
# Read-only commands, plus `replan` (it only computes a proposal: you approve it in the app).
READ_ONLY = ["desk", "today", "week", "replan", "tasks list", "exams list", "checkin list", "inbox", "followups",
             "debt", "stats", "courses list", "pending-topics",
             "crunch show", "crunch list", "jobs list", "jobs overview"]
ALLOWED_TOOLS = [f"Bash({prefix} {cmd}:*)" for cmd in READ_ONLY for prefix in ("atlas", "bin/atlas")]

_STYLE = ("Answer in plain text (no markdown tables), short lines, the numbers that matter. Use only `atlas` "
          "commands to read data. Change nothing: if something should change, say what you'd propose.")
PRESETS = {
    "replan": "Run `atlas replan` (atlas is on PATH) and tell me in at most 6 short lines what the re-plan would change and why. "
              "Remind me that I approve it on the Night check-in → Re-plan page. " + _STYLE,
    "morning": "Morning debrief. Run `atlas desk` and `atlas today`. Tell me: what needs me first, today's plan "
               "(times + first tiny step), and one nudge. Max 10 lines. " + _STYLE,
    "afternoon": "Afternoon debrief. Run `atlas today` and `atlas desk`. What's done, what's left this afternoon "
                 "and evening, and the very next block to start. Max 8 lines. " + _STYLE,
    "night": "Night debrief. Run `atlas checkin list` and `atlas week show`. Which blocks still need a check-in "
             "result, what moves to tomorrow, and remind me: half-done counts as not done. Max 8 lines. " + _STYLE,
}


def run_prompt(prompt: str, timeout: int = TIMEOUT_S) -> dict:
    """Run claude -p in the repo. Never raises: the dict says what happened."""
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "error": "Empty prompt.", "output": ""}
    if len(prompt) > MAX_PROMPT:
        return {"ok": False, "error": f"Prompt too long (max {MAX_PROMPT} characters).", "output": ""}
    claude = find_claude()
    if not claude:
        return {"ok": False, "error": INSTALL_HELP, "output": ""}
    argv = [claude, "-p", prompt, "--allowedTools", *ALLOWED_TOOLS]
    t0 = time.monotonic()
    proc = subprocess.Popen(argv, cwd=str(config.ROOT), env=child_env(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        out, err = proc.communicate()
        timed_out = True
    out, err = (out or "")[-MAX_OUTPUT:], (err or "")[-4000:]
    ok = proc.returncode == 0 and not timed_out
    return {"ok": ok, "exit_code": proc.returncode, "timed_out": timed_out, "seconds": round(time.monotonic() - t0, 1),
            "output": out.strip(), "error": "" if ok else (f"Timed out after {timeout} s." if timed_out else err.strip())}


def run_preset(name: str) -> dict:
    if name not in PRESETS:
        return {"ok": False, "error": f"Unknown action {name!r}.", "output": ""}
    return run_prompt(PRESETS[name])


def debrief(when: str) -> dict:
    """A launchd debrief: run it and keep the text in data/debriefs/ (shown on the Terminal page)."""
    res = run_preset(when)
    folder = config.DATA_DIR / "debriefs"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(config.TZ)
    body = res["output"] if res["ok"] else f"(failed) {res['error']}\n{res['output']}"
    (folder / f"{stamp:%Y-%m-%d}-{when}.txt").write_text(f"{stamp:%a %d/%m %H:%M} · {when}\n\n{body}\n")
    return res


def latest_debriefs(n: int = 3) -> list[dict]:
    folder = config.DATA_DIR / "debriefs"
    if not folder.is_dir():
        return []
    files = sorted(folder.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    return [{"name": p.stem, "text": p.read_text()[:4000]} for p in files]


# ---------------------------------------------------------------- launchd (never installed for you)
DEBRIEF_TIMES = {"morning": (7, 15), "afternoon": (13, 30), "night": (22, 15)}
TEMPLATE = config.ROOT / "scripts" / "launchd" / "com.plannner.claude-debrief.plist.template"


def make_plists() -> list[str]:
    """Fill the template once per debrief into data/launchd/. Returns the file paths."""
    from planner.apple.launchd import _python

    out_dir = config.DATA_DIR / "launchd"
    out_dir.mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    tpl = TEMPLATE.read_text()
    paths = []
    for when, (h, m) in DEBRIEF_TIMES.items():
        label = f"com.plannner.claude-{when}"
        text = (tpl.replace("{{LABEL}}", label).replace("{{PYTHON}}", _python()).replace("{{ROOT}}", str(config.ROOT))
                .replace("{{WHEN}}", when).replace("{{HOUR}}", str(h)).replace("{{MINUTE}}", str(m))
                .replace("{{LOGS}}", str(config.DATA_DIR / "logs")))
        p = out_dir / f"{label}.plist"
        p.write_text(text)
        paths.append(str(p))
    return paths


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else ""
    if cmd == "debrief" and len(args) == 2 and args[1] in DEBRIEF_TIMES:
        res = debrief(args[1])
    elif cmd == "ask" and len(args) == 2:
        res = run_prompt(args[1])
    elif cmd == "plists":
        paths = make_plists()
        print("Wrote (not installed):\n  " + "\n  ".join(paths))
        print("\nTo install them (runs at 07:15, 13:30 and 22:15; edit the files to change the times):\n")
        print(f'  cp "{config.DATA_DIR}/launchd/"com.plannner.claude-*.plist ~/Library/LaunchAgents/')
        for p in paths:
            print(f"  launchctl load -w ~/Library/LaunchAgents/{os.path.basename(p)}")
        print("\nTo remove them later:\n")
        for p in paths:
            print(f"  launchctl unload -w ~/Library/LaunchAgents/{os.path.basename(p)} && "
                  f"rm ~/Library/LaunchAgents/{os.path.basename(p)}")
        return 0
    else:
        print(__doc__)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
