"""Provenance-pinned rule corpus loader.

The corpus (``dataset.jsonl``) is the moat: every entry is pinned to a real
upstream bug an AI code generator shipped, with the fix PR linked. The runner
reads this file at import time and resolves each finding's ``code`` back to its
provenance so the upstream fix URL can be inlined in the finding message.

Each line is one JSON object with at least:
  id, code, name, bug_class, symptom, generator, origin,
  upstream_fix_url, upstream_status, pattern, severity, tier

Lines beginning with ``#`` are comments (none currently) and blank lines are
skipped. Malformed JSON aborts load -- fail loud, never silently ship a rule
without its provenance.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Rule:
    """One provenance-pinned rule."""

    id: str
    code: str
    name: str
    bug_class: str
    symptom: str
    generator: str
    origin: str
    upstream_fix_url: str
    upstream_status: str
    pattern: str
    severity: str
    tier: str

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Rule:
        # Fail loud on missing fields -- a rule without provenance is the one
        # thing this tool must never ship silently.
        missing = [
            k
            for k in (
                "id",
                "code",
                "name",
                "bug_class",
                "upstream_fix_url",
                "upstream_status",
            )
            if not raw.get(k)
        ]
        if missing:
            raise ValueError(
                f"dataset entry missing required provenance field(s): {missing} "
                f"(entry={raw!r})"
            )
        return cls(
            id=raw["id"],
            code=raw["code"],
            name=raw["name"],
            bug_class=raw["bug_class"],
            symptom=raw.get("symptom", ""),
            generator=raw.get("generator", ""),
            origin=raw.get("origin", ""),
            upstream_fix_url=raw["upstream_fix_url"],
            upstream_status=raw["upstream_status"],
            pattern=raw.get("pattern", ""),
            severity=raw.get("severity", "medium"),
            tier=raw.get("tier", "default"),
        )


_DATASET_PATH = Path(__file__).resolve().parent / "dataset.jsonl"


def load(path: Path | None = None) -> list[Rule]:
    """Load the rule corpus. Single source of truth for provenance."""
    p = path or _DATASET_PATH
    rules: list[Rule] = []
    seen_codes: set[str] = set()
    with p.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                raw = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"dataset.jsonl:{lineno}: malformed JSON: {exc.msg}"
                ) from exc
            rule = Rule.from_dict(raw)
            if rule.code in seen_codes:
                raise RuntimeError(
                    f"dataset.jsonl:{lineno}: duplicate code {rule.code!r}"
                )
            seen_codes.add(rule.code)
            rules.append(rule)
    if not rules:
        raise RuntimeError("dataset.jsonl: no rules loaded (empty corpus?)")
    return rules


def index(rules: list[Rule]) -> dict[str, Rule]:
    """Build a code -> Rule lookup for the runner to resolve findings."""
    return {r.code: r for r in rules}


def __iter__(self: object) -> Iterator[Rule]:  # pragma: no cover - convenience
    return iter(load())
