"""Decide what to write to Apple (PURE: no store, no database).

desired items (from your approved plan) + links (what we already wrote)
    -> a list of operations: create / update / archive

- not written yet                -> create
- you deleted it on your phone   -> leave it alone (never recreated)
- written, but it changed        -> update (time, title, tiny step, alarms)
- written, but no longer planned -> archive (never delete)
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from planner.sync.base import ItemSpec


@dataclass
class Desired:
    key: str  # "block:42" | "deadline:7"
    kind: str  # 'reminder' | 'event'
    spec: ItemSpec


@dataclass
class LinkInfo:
    key: str
    kind: str
    external_id: str
    fingerprint: str
    archived: bool = False
    gone: bool = False  # you deleted it on your phone -> never recreate it


@dataclass
class Op:
    action: str  # 'create' | 'update' | 'archive'
    key: str
    kind: str
    spec: ItemSpec | None = None
    external_id: str | None = None

    def describe(self) -> str:
        what = "reminder" if self.kind == "reminder" else "calendar event"
        title = self.spec.title if self.spec else self.key
        when = ""
        if self.spec and (self.spec.start or self.spec.due):
            from planner.timeutil import fmt_dt

            when = f" — {fmt_dt(self.spec.start or self.spec.due)}"
        verb = {"create": "➕ Add", "update": "✏️ Update", "archive": "🗄 Archive"}[self.action]
        return f"{verb} {what}: {title}{when}"


def fingerprint(spec: ItemSpec) -> str:
    parts = [
        spec.title,
        spec.start.isoformat() if spec.start else "",
        spec.end.isoformat() if spec.end else "",
        spec.due.isoformat() if spec.due else "",
        spec.notes,
        ",".join(sorted(a.isoformat() for a in spec.alarms)),
    ]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def plan_ops(desired: list[Desired], links: dict[str, LinkInfo]) -> list[Op]:
    ops: list[Op] = []
    want = {(d.key, d.kind): d for d in desired}
    for (key, kind), d in want.items():
        link = links.get(f"{kind}|{key}")
        if link is not None and link.gone:
            continue
        if link is None or link.archived:
            ops.append(Op("create", key, kind, d.spec))
        elif link.fingerprint != fingerprint(d.spec):
            ops.append(Op("update", key, kind, d.spec, link.external_id))
    for link in links.values():
        if not link.archived and (link.key, link.kind) not in want:
            ops.append(Op("archive", link.key, link.kind, None, link.external_id))
    return ops
