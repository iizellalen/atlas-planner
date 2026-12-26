"""'I'm motivated NOW' and 'I'm overwhelmed' — pure choices.

motivated: you have N free minutes right now -> the best task that's worth starting.
overwhelmed: keep only the 1–2 most important blocks of today, move the rest.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Candidate:
    task_id: int
    title: str
    remaining: int  # minutes still to do
    score: float
    min_chunk: int = 15  # less than this isn't worth starting


def best_for_now(cands: list[Candidate], minutes_free: int, top: int = 3) -> list[tuple[Candidate, int]]:
    """Best tasks for `minutes_free` minutes: highest score first, among those that can
    really move forward in that time. Returns (candidate, minutes to do now)."""
    out = []
    for c in sorted(cands, key=lambda c: (-c.score, c.task_id)):
        m = min(c.remaining, minutes_free)
        if m >= min(c.min_chunk, c.remaining) and m >= 10:
            out.append((c, m))
        if len(out) >= top:
            break
    return out


def essentials(blocks: list[tuple[int, float, bool]], keep: int = 2) -> list[int]:
    """Which of today's blocks to KEEP when overwhelmed.

    blocks = [(block_id, score, pinned)] -> pinned blocks are always kept (you chose them),
    then the highest-scored ones up to `keep` in total.
    """
    pinned = [b for b, _, p in blocks if p]
    rest = [b for b, _ in sorted(((b, s) for b, s, p in blocks if not p), key=lambda x: -x[1])]
    return pinned + rest[: max(keep - len(pinned), 0)]
