"""aibug-gate runner: load the corpus, scan Python source, emit findings with
each rule's upstream fix URL inlined in the message.

The provenance is the point. A finding without its evidence link is just another
lint hit; with it, the reviewer can read the real bug, the real fix, and decide
whether the same class is in flight in their own code. So the runner resolves
every raw detection back to its ``dataset.jsonl`` entry and composes the final
message as ``<detail> Provenance: <url> (<status>)``.
"""

from __future__ import annotations

import argparse
import fnmatch
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from . import dataset as corpus
from .checkers import Finding, select_checkers

# Mirror wildlint's exclude list -- these dirs are never worth scanning.
_DEFAULT_EXCLUDE_DIRS = frozenset(
    {
        ".venv",
        ".virtualenv",
        "venv",
        ".tox",
        "node_modules",
        "__pycache__",
        ".git",
        ".hg",
        ".svn",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".benchmarks",
        "build",
        "dist",
        ".eggs",
        ".idea",
        ".vscode",
        "site-packages",
    }
)


@dataclass(frozen=True)
class ProvenancedFinding:
    """A finding with its provenance resolved from the corpus."""

    path: str
    line: int
    col: int
    code: str
    detail: str
    upstream_fix_url: str
    upstream_status: str
    severity: str
    rule_name: str
    bug_class: str

    def format(self, fmt: str) -> str:
        body = self.detail
        if fmt == "default":
            return (
                f"{self.path}:{self.line}:{self.col}: {self.code} "
                f"[{self.severity}] {body}\n"
                f"  Provenance: {self.upstream_fix_url} "
                f"({self.upstream_status}) — {self.bug_class}"
            )
        if fmt == "one-line":
            return (
                f"{self.path}:{self.line}:{self.col}: {self.code} {body} "
                f"Provenance: {self.upstream_fix_url} ({self.upstream_status})"
            )
        raise ValueError(f"unknown format {fmt!r}")


def _is_excluded(
    path: Path, *, skip_first: int, extra_excludes: Iterable[str]
) -> bool:
    sub_parts = path.parts[skip_first:]
    if any(p in _DEFAULT_EXCLUDE_DIRS for p in sub_parts):
        return True
    if extra_excludes:
        full = str(path)
        rel = Path(*sub_parts).as_posix() if sub_parts else ""
        for pat in extra_excludes:
            if (
                fnmatch.fnmatch(full, pat)
                or (rel and fnmatch.fnmatch(rel, pat))
                or any(fnmatch.fnmatch(part, pat) for part in sub_parts)
            ):
                return True
    return False


def _iter_python_files(
    paths: Iterable[str], *, extra_excludes: Iterable[str] = ()
) -> Iterator[Path]:
    for raw in paths:
        root = Path(raw)
        if root.is_dir():
            skip = len(root.parts)
            for f in sorted(root.rglob("*.py")):
                if _is_excluded(
                    f, skip_first=skip, extra_excludes=extra_excludes
                ):
                    continue
                yield f
        elif root.is_file():
            yield root
        else:
            print(f"aibug-gate: cannot scan {raw} (not found)", file=sys.stderr)


def scan_source(
    source: str,
    path: str,
    index: dict[str, corpus.Rule],
    *,
    pedantic: bool = False,
    codes: set[str] | None = None,
) -> list[ProvenancedFinding]:
    """Run the selected checkers over one source string; resolve provenance."""
    import ast

    tree = ast.parse(source)
    raw: list[Finding] = []
    for checker in select_checkers(pedantic=pedantic, codes=codes):
        raw.extend(checker.check(tree, path, source))

    out: list[ProvenancedFinding] = []
    for f in raw:
        rule = index.get(f.code)
        if rule is None:
            # Should never happen -- the dataset is the source of truth for
            # codes. Fail loud rather than emit an unprovenanced finding.
            raise RuntimeError(
                f"checker emitted code {f.code!r} but no dataset entry exists"
            )
        out.append(
            ProvenancedFinding(
                path=f.path,
                line=f.line,
                col=f.col,
                code=f.code,
                detail=f.message,
                upstream_fix_url=rule.upstream_fix_url,
                upstream_status=rule.upstream_status,
                severity=rule.severity,
                rule_name=rule.name,
                bug_class=rule.bug_class,
            )
        )
    out.sort(key=lambda f: (f.path, f.line, f.col, f.code))
    return out


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="aibug-gate",
        description=(
            "Quality gate whose lint rules are each provenance-pinned to a real "
            "bug an AI code generator shipped, with the upstream fix linked."
        ),
    )
    p.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="Files or directories to scan (default: cwd).",
    )
    p.add_argument(
        "--pedantic",
        action="store_true",
        help="Include opt-in (pedantic) rules in addition to defaults.",
    )
    p.add_argument(
        "--select",
        action="append",
        default=[],
        help="Restrict to specific rule codes (e.g. --select AB001). Repeatable.",
    )
    p.add_argument(
        "--format",
        choices=("default", "one-line"),
        default="default",
        help="Output format (default: two-line with provenance on line 2).",
    )
    p.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Extra glob excludes (in addition to the built-in junk dirs).",
    )
    p.add_argument(
        "--list-rules",
        action="store_true",
        help="Print the corpus (id, bug-class, fix URL, status) and exit.",
    )
    p.add_argument("--version", action="version", version="aibug-gate 0.2.1")
    return p.parse_args(argv)


def _print_rules(rules: list[corpus.Rule]) -> int:
    for r in rules:
        print(f"{r.code} [{r.severity}/{r.tier}] {r.name}")
        print(f"  class:   {r.bug_class}")
        print(f"  symptom: {r.symptom}")
        print(f"  fix:     {r.upstream_fix_url} ({r.upstream_status})")
        print(f"  origin:  {r.origin}")
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    rules = corpus.load()
    if args.list_rules:
        return _print_rules(rules)

    index = corpus.index(rules)
    codes = set(args.select) if args.select else None
    if codes:
        unknown = codes - set(index)
        if unknown:
            print(
                f"aibug-gate: unknown --select code(s): {sorted(unknown)}",
                file=sys.stderr,
            )
            return 2

    exit_code = 0
    total = 0
    for src_path in _iter_python_files(args.paths, extra_excludes=args.exclude):
        try:
            source = src_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"aibug-gate: skip {src_path}: {exc}", file=sys.stderr)
            continue
        try:
            findings = scan_source(
                source,
                str(src_path),
                index,
                pedantic=args.pedantic,
                codes=codes,
            )
        except SyntaxError as exc:
            print(
                f"aibug-gate: skip {src_path}: syntax error: {exc.msg}",
                file=sys.stderr,
            )
            continue
        for f in findings:
            print(f.format(args.format))
            total += 1
    if total:
        exit_code = 1
    print(f"aibug-gate: {total} finding(s)", file=sys.stderr)
    return exit_code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
