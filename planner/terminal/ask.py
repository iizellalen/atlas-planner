"""Short background Claude jobs for the start aids: one JSON answer, no tools, no web.

A page saves a row, calls start("prove", row_id) and shows "writing…"; the job runs
planner.services.NAME.execute(row_id, target), which must save its own result and fall back to rules
when Claude fails. One job at a time (lock file); a waiting job starts when the lock is free.

    ask_json(prompt, "question")  -> (dict | None, error)      # tests: monkeypatch tools.run_json
"""

from __future__ import annotations

import fcntl
import subprocess
import sys
from importlib import import_module

from planner import config, settings
from planner.terminal import tools

TIMEOUT_S = 150
JOBS = ("prove", "avoid", "debrief", "quant")


def ask_json(prompt: str, want: str, origin: str = "ask", model: str = "sonnet") -> tuple[dict | None, str]:
    """One question to Claude, the JSON object holding the key `want`. Never raises: (None, why) on failure."""
    res = tools.run_json([], prompt, TIMEOUT_S, origin, "none", model)
    if not res["ok"]:
        return None, (res["error"] or "Claude gave no answer")[:400]
    try:
        out = tools.extract_json(res["text"], want)
    except ValueError as exc:
        return None, str(exc)
    return (out, "") if isinstance(out, dict) and want in out else (None, f"no {want!r} in the answer")


def model(s) -> str:
    return settings.get(s, "claude_model") or "sonnet"


def start(name: str, row_id: int) -> None:
    """Run the job in its own process (it uses the database of the current mode). Commit the row first."""
    assert name in JOBS
    logs = config.DATA_DIR / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "ask.log", "a") as log:
        subprocess.Popen([sys.executable, "-m", "planner.terminal.ask", name, str(int(row_id))], cwd=str(config.ROOT),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in JOBS or not args[1].isdigit():
        print(__doc__)
        return 2
    with open(config.DATA_DIR / "ask.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # released when the process ends, even after a crash
        import_module(f"planner.services.{args[0]}").execute(int(args[1]), config.database_url())
    return 0


if __name__ == "__main__":
    sys.exit(main())
