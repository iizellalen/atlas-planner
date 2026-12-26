"""Forgiving consistency for weekly habits (gym, backlog-killer slots).

- Weekly targets, not daily perfection.
- "Never miss twice": one missed week doesn't break your streak; two in a row do.
  A missed week followed by a hit week is a *repaired* streak.
"""

from __future__ import annotations


def streak(weeks_hit: list[bool]) -> tuple[int, bool]:
    """Current streak (in weeks) from oldest -> newest results, and whether it was repaired.

    [True, True, False, True] -> (3, True)    one miss, then back: still going (3 hit weeks)
    [True, False, False, True] -> (1, False)  two misses in a row broke it
    The current week counts only if it's a hit (a miss this week might still be fixed).
    """
    count, repaired, misses_in_row = 0, False, 0
    for hit in weeks_hit:
        if hit:
            if misses_in_row == 1 and count > 0:
                repaired = True
            count += 1
            misses_in_row = 0
        else:
            misses_in_row += 1
            if misses_in_row >= 2:
                count, repaired = 0, False
    return count, repaired


def never_miss_twice(last_results: list[str | None]) -> bool:
    """True when the most recent session of a habit was missed: the next one must happen."""
    checked = [r for r in last_results if r is not None]
    return bool(checked) and checked[-1] in ("missed", "dropped")
