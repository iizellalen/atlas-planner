"""Week calendar rendered as HTML (no extra dependency). Styles: static/app.css (.pw-*).

Fixed things are grey/violet/red; flexible blocks are coloured by kind.
Proposed blocks have a dashed border; approved ones are solid.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from planner.timeutil import WEEKDAYS_EN, fmt_hhmm, to_local
from markupsafe import Markup, escape

from planner.web.deps import KIND_COLORS

START_H, END_H = 7, 24
PX_PER_H = 44


@dataclass
class GridItem:
    start: datetime
    end: datetime
    title: str
    kind: str  # 'class'|'exam'|'personal'|'protected'|'course_fixed'|'routine'| block kinds
    state: str = "fixed"  # 'fixed' | 'proposed' | 'approved'
    result: str | None = None
    sub: str = ""
    block_id: int | None = None  # set for your blocks (drag and drop on the Week page)
    event_id: int | None = None  # classes / appointments you can skip
    meal: str = ""  # meal title (can be skipped for one day)


_RESULT_MARK = {"done": "✓ ", "half": "◐ ", "missed": "✗ ", "dropped": "🗑 "}


def _cls_style(it: GridItem) -> tuple[str, str]:
    """CSS classes + inline style (only the kind colour). Colours per theme live in static/app.css (.pw-ev)."""
    if it.state == "fixed":
        return it.kind if it.kind in ("class", "exam", "personal", "protected", "course", "routine") else "class", ""
    c = KIND_COLORS.get(it.kind, KIND_COLORS["other"])
    return f"{it.state} {it.result or ''}".strip(), f"--k:{c};"


def week_items(s, ws: date, include_blocks: bool = True) -> tuple[list[date], list[GridItem]]:
    """Everything to draw for the week starting on Monday `ws`."""
    from planner.services import planning
    from planner.timeutil import day_end, day_start, week_days

    days = week_days(ws)
    items: list[GridItem] = []
    for e in planning.fixed_events(s, day_start(days[0]), day_end(days[-1])):
        items.append(GridItem(e.start, e.end, e.title, planning.event_kind(e), sub=e.location,
                              event_id=None if e.is_exam else e.id))
    for b in planning.routine_busy(s, days):
        meal = b.label if b.label in planning.meals_on(s, to_local(b.start).date()) else ""
        items.append(GridItem(b.start, b.end, b.label, "routine", meal=meal))
    for b in planning.protected_busy(s, days):
        items.append(GridItem(b.start, b.end, f"🔒 {b.label}", "protected"))
    for b in planning.course_session_busy(s, days):
        items.append(GridItem(b.start, b.end, b.label, "course"))
    if include_blocks:
        for b in planning.week_blocks(s, ws):
            items.append(GridItem(b.start, b.end, b.title, b.kind, b.state, b.result, sub=b.tiny_step, block_id=b.id))
    return days, items


def _remove_button(it: GridItem, d: date, back: str) -> str:
    """The × on a week-grid card: remove your block, skip a class / appointment, or skip a meal that day."""
    extra = ""
    if it.block_id and it.result is None:
        action, what = f"/blocks/{it.block_id}/drop", "Remove this block"
    elif it.event_id:
        action, what = f"/events/{it.event_id}/skip", "I'm skipping this: free the time"
    elif it.meal:
        action, what = "/week/meal", "Skip this meal today only"
        extra = (f'<input type="hidden" name="day" value="{d.isoformat()}"><input type="hidden" name="mode" value="skip">'
                 f'<input type="hidden" name="title" value="{escape(it.meal)}">')
    else:
        return ""
    return (f'<form class="pw-x" method="post" action="{action}"><input type="hidden" name="back" value="{escape(back)}">{extra}'
            f'<button type="submit" aria-label="{what}: {escape(it.title)}" title="{what}">×</button></form>')


def render_week(days: list[date], items: list[GridItem], today: date | None = None, interactive: bool = False) -> str:
    """interactive=True (Week page): columns carry their date, open blocks are draggable, day headers get a "+"."""
    height = (END_H - START_H) * PX_PER_H
    cols = len(days)

    data = f' data-start-h="{START_H}" data-end-h="{END_H}" data-px="{PX_PER_H}"' if interactive else ""
    parts = [f'<div class="pw-wrap"><div class="pw"{data} style="grid-template-columns:44px repeat({cols}, minmax(118px, 1fr))">',
             '<div class="pw-head"></div>']
    for d in days:
        cls = "pw-head today" if d == today else "pw-head"
        label = f"{WEEKDAYS_EN[d.weekday()]} {d.day:02d}/{d.month:02d}"
        add = (f'<button type="button" class="pw-add" data-date="{d.isoformat()}" aria-label="Add something on {label}"'
               f' title="Add at a time you choose">+</button>') if interactive else ""
        parts.append(f'<div class="{cls}">{label}{add}</div>')
    parts.append(f'<div class="pw-gut" style="height:{height}px">')
    for h in range(START_H, END_H):
        parts.append(f'<span style="top:{(h - START_H) * PX_PER_H}px">{h:02d}:00</span>')
    parts.append("</div>")

    by_day: dict[date, list[GridItem]] = {d: [] for d in days}
    for it in items:
        d = to_local(it.start).date()
        if d in by_day:
            by_day[d].append(it)

    for d in days:
        col_data = f' data-date="{d.isoformat()}"' if interactive else ""
        parts.append(f'<div class="pw-col{" today" if d == today else ""}"{col_data} style="height:{height}px">')
        for h in range(START_H, END_H):
            parts.append(f'<div class="pw-hour" style="top:{(h - START_H) * PX_PER_H}px"></div>')
        # routines first so they sit underneath
        for it in sorted(by_day[d], key=lambda i: (i.kind != "routine", to_local(i.start))):
            s, e = to_local(it.start), to_local(it.end)
            top_h = max(s.hour + s.minute / 60, START_H)
            end_h = e.hour + e.minute / 60 if e.date() == s.date() else 24
            end_h = min(end_h, END_H)
            if end_h <= START_H or top_h >= END_H:
                continue
            top = (top_h - START_H) * PX_PER_H
            h = max((end_h - top_h) * PX_PER_H - 2, 14)
            mark = _RESULT_MARK.get(it.result or "", "")
            title = escape(it.title)
            time_txt = f"{fmt_hhmm(s)}–{fmt_hhmm(e)}"
            sub = f'<div class="t">{escape(it.sub)}</div>' if it.sub and h > 40 else ""
            cls, style = _cls_style(it)
            drag = ""
            if interactive and it.block_id and it.result is None and it.state in ("proposed", "approved"):
                mins = int((it.end - it.start).total_seconds() // 60)
                cls += " drag"
                drag = (f' tabindex="0" role="button" data-block="{it.block_id}" data-state="{it.state}"'
                        f' data-minutes="{mins}" data-date="{s.date().isoformat()}" data-start="{fmt_hhmm(s)}"'
                        f' aria-label="{title}, {time_txt}. Drag to move, Enter to open."')
            parts.append(
                f'<div class="pw-ev {cls}"{drag} style="top:{top:.0f}px; height:{h:.0f}px; {style}" title="{title} {time_txt}">'
                f'{_remove_button(it, d, f"/week?ws={days[0].isoformat()}") if interactive else ""}'
                f'<b>{mark}{title}</b><div class="t">{time_txt}</div>{sub}</div>'
            )
        parts.append("</div>")
    parts.append("</div></div>")
    return Markup("".join(parts))  # safe: every text inside was escaped above
