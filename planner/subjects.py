"""Turn raw calendar titles into subject / class kind / exam flag using config/subjects.yaml."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from planner.config import CONFIG_DIR

UNKNOWN_SUBJECT = "Autre"


@dataclass
class SubjectRules:
    subjects: list[tuple[str, list[re.Pattern]]] = field(default_factory=list)
    exam_patterns: list[re.Pattern] = field(default_factory=list)
    kinds: list[tuple[str, list[re.Pattern]]] = field(default_factory=list)
    ignore: list[re.Pattern] = field(default_factory=list)

    # -- queries ------------------------------------------------------------
    def subject(self, title: str) -> str:
        """First matching subject name, or 'Autre'."""
        for name, pats in self.subjects:
            if any(p.search(title) for p in pats):
                return name
        return UNKNOWN_SUBJECT

    def is_exam(self, title: str) -> bool:
        return any(p.search(title) for p in self.exam_patterns)

    def kind(self, title: str) -> str:
        """'exam', 'CM', 'TD', 'TP' or 'class'."""
        if self.is_exam(title):
            return "exam"
        for name, pats in self.kinds:
            if any(p.search(title) for p in pats):
                return name
        return "class"

    def ignored(self, title: str) -> bool:
        return any(p.search(title) for p in self.ignore)

    @property
    def subject_names(self) -> list[str]:
        return [n for n, _ in self.subjects]


def _compile(patterns: list[str]) -> list[re.Pattern]:
    return [re.compile(p) for p in patterns or []]


def load_rules(path: Path | None = None) -> SubjectRules:
    """Load the YAML rules file. Falls back to empty rules if the file is missing."""
    path = path or (CONFIG_DIR / "subjects.yaml")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        data = {}
    return SubjectRules(
        subjects=[(name, _compile(pats)) for name, pats in (data.get("subjects") or {}).items()],
        exam_patterns=_compile(data.get("exam_patterns")),
        kinds=[(name, _compile(pats)) for name, pats in (data.get("kinds") or {}).items()],
        ignore=_compile(data.get("ignore")),
    )
