"""What Atlas's Claude may run, and how `claude -p` is started (thinking runs, chat, Memory paste).

Only the Bash tool exists for it, and only `atlas` commands are allowed: reads, the small writes
the user asked for (decision 7, each recorded with an Undo) and proposals. No file reads or edits, no
web, no MCP servers, and never a permission bypass. Anything else is refused by Claude Code."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time

from planner import config
from planner.terminal.claude import INSTALL_HELP, child_env, find_claude

READ_CMDS = ["desk", "today", "week show", "replan", "tasks list", "events list", "exams list", "pending-topics",
             "inbox", "followups", "draft", "exam-emails", "debt", "stats", "courses list", "settings show", "feed",
             "mail list", "mail show", "memory show", "checkin list"]
WRITE_CMDS = ["tasks add", "tasks done", "tasks half", "checkin", "memory add"]
PROPOSE_CMDS = ["propose-move", "propose-topics", "tasks move", "week propose"]
LIMITED = re.compile(r"(?i)usage limit|rate.?limit|limit reached|out of (extra )?usage|not logged in|please run /login|"
                     r"invalid api key|credit balance|overloaded")


def allowed(kind: str) -> list[str]:
    if kind == "none":
        return []
    cmds = READ_CMDS + WRITE_CMDS + PROPOSE_CMDS
    return [f"Bash({prefix} {c}:*)" for c in cmds for prefix in ("atlas", "bin/atlas")]


def base_argv(kind: str, model: str) -> list[str] | None:
    """`claude -p` with a model, Bash only (or no tool at all for kind "none"), the atlas allow-list, no MCP."""
    claude = find_claude()
    if not claude:
        return None
    if kind == "brief":  # tech brief: web search + fetch only, nothing that writes or runs commands
        return [claude, "-p", "--model", model or "sonnet", "--tools", "WebSearch,WebFetch", "--strict-mcp-config",
                "--setting-sources", "project", "--allowedTools", "WebSearch", "WebFetch"]
    if kind.startswith("read:"):  # jobs profile: Read of exactly these files (the user's CV / LinkedIn PDFs), nothing else
        return [claude, "-p", "--model", model or "sonnet", "--tools", "Read", "--strict-mcp-config",
                "--setting-sources", "project", "--allowedTools", *[f"Read(/{p})" for p in kind[5:].split("|")]]
    argv = [claude, "-p", "--model", model or "sonnet", "--tools", "" if kind == "none" else "Bash", "--strict-mcp-config",
            # only this repo's settings (no global allow rules widen these runs) + a guard on every Bash command
            "--setting-sources", "project", "--settings", json.dumps(guard_settings())]
    if kind != "none":
        argv += ["--allowedTools", *allowed(kind)]
    return argv


def guard_settings() -> dict:
    """A PreToolUse hook: every Bash command must be one plain `atlas …` call (planner/terminal/bash_guard.py)."""
    import shlex
    import sys

    script = config.ROOT / "planner" / "terminal" / "bash_guard.py"  # stdlib only: runs isolated, by path
    cmd = f"{shlex.quote(sys.executable)} -I {shlex.quote(str(script))}"
    return {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]}]}}


def extract_json(text: str, want: str | None = None):
    """The JSON value in an answer (it may be wrapped in prose or ```json fences). With `want`, the LAST
    object that has that key (Claude may quote other JSON before its answer); else the first value."""
    text = text or ""
    found = []
    for fence in re.findall(r"```(?:json)?\s*(.+?)```", text, re.S):
        found += _values(fence)
    found += _values(text)
    if want:
        hits = [v for v in found if isinstance(v, dict) and want in v]
        if hits:
            return hits[-1]
    if found:
        return found[0]
    raise ValueError("no JSON in the answer")


def _values(text: str) -> list:
    out, i, dec = [], 0, json.JSONDecoder()
    while i < len(text):
        if text[i] in "{[":
            try:
                obj, end = dec.raw_decode(text, i)
                out.append(obj)
                i = end
                continue
            except json.JSONDecodeError:
                pass
        i += 1
    return out


def run_json(extra: list[str], prompt: str, timeout: int, origin: str, tools_kind: str = "think",
             model: str = "sonnet", resume: str | None = None, env_extra: dict | None = None) -> dict:
    """Run claude -p (--output-format json) with the prompt on stdin. Never raises.
    {ok, text, session_id, usage, cost_usd, duration_s, error, limited}"""
    base = base_argv(tools_kind, model)
    if base is None:
        return {"ok": False, "text": "", "session_id": "", "usage": {}, "cost_usd": 0.0, "duration_s": 0.0,
                "error": INSTALL_HELP.splitlines()[0], "limited": False}
    argv = [*base, "--output-format", "json", *extra] + (["--resume", resume] if resume else [])
    env = {**child_env(), "ATLAS_ORIGIN": origin, **(env_extra or {})}
    t0 = time.monotonic()
    proc = subprocess.Popen(argv, cwd=str(config.ROOT), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(prompt, timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        out, err = proc.communicate()
        timed_out = True
    dur = round(time.monotonic() - t0, 1)
    res = {"ok": False, "text": "", "session_id": "", "usage": {}, "cost_usd": 0.0, "duration_s": dur,
           "error": "", "limited": False}
    try:
        data = json.loads((out or "").strip().splitlines()[-1]) if (out or "").strip() else {}
    except (json.JSONDecodeError, IndexError):
        data = {}
    if isinstance(data, dict) and data:
        res.update(text=str(data.get("result") or ""), session_id=str(data.get("session_id") or ""),
                   usage=data.get("usage") or {}, cost_usd=float(data.get("total_cost_usd") or 0.0))
    if timed_out:
        res["error"] = f"Timed out after {timeout} s."
    elif proc.returncode != 0 or data.get("is_error"):
        res["error"] = (res["text"] or (err or "").strip() or f"claude exited with {proc.returncode}")[-400:]
    else:
        res["ok"] = True
    res["limited"] = bool(not res["ok"] and LIMITED.search(res["error"] + " " + (err or "")))
    return res


def ask_parsed(prompt: str, parse, timeout: int, retry_s: int, origin: str, kind: str, model: str) -> tuple:
    """One run + one retry when `parse(text)` refuses the answer -> (answer or None, raw text, run result)."""
    res = run_json([], prompt, timeout, origin, kind, model)
    raw = res["text"]
    if not res["ok"]:
        return None, raw, res
    try:
        return parse(raw), raw, res
    except ValueError as exc:
        retry = run_json([], f"Your answer wasn't the JSON I need ({exc}). Reply with ONLY the JSON.",
                         retry_s, origin, kind, model, resume=res["session_id"] or None)
    res["duration_s"] += retry["duration_s"]
    try:
        return (parse(retry["text"]) if retry["ok"] else None), retry["text"] or raw, res
    except ValueError:
        return None, retry["text"] or raw, res


def db_env(url: str | None) -> dict:
    """Make Claude's `atlas` commands use this database (a SQLite path; tests and the demo)."""
    if url and url.startswith("sqlite:///"):
        url = url.removeprefix("sqlite:///")
    if url and "://" not in url:
        return {"PLANNNER_DB_PATH": url}
    return {}
