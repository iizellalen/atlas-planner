"""Command line for the background job.

    .venv/bin/python -m planner.jobs tick            # what launchd runs every 5 minutes
    .venv/bin/python -m planner.jobs tick --dry-run  # force dry-run (outbox only)
"""

from __future__ import annotations

import sys

from planner.jobs.runner import tick
from planner.timeutil import fmt_dt, now


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "tick":
        print(__doc__)
        return 2
    lines = tick(dry_run=True if "--dry-run" in argv else None)
    stamp = fmt_dt(now())
    for line in lines or ["nothing due"]:
        print(f"[{stamp}] {line}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
