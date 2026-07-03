#!/usr/bin/env python3
"""Diff aibug-gate's finding counts over a pinned real-world corpus against a
baseline.

This is the pre-release gate that internalizes the adversarial red-team: a
checker change that explodes false positives (a guard-detection tweak that
silences a real finding, or a broadening that floods the corpus) fails here
before a tag is cut, instead of requiring an external reviewer to notice after
release. Mirrors mcp-lint's ``scripts/corpus_diff.py`` (RELEASING.md), which in
turn mirrors wildlint's FP-gate discipline.

The corpus is the pip-installable site-packages of four pinned Pallets
packages: flask, jinja2, click, werkzeug. Together they cover the
string-handling / CLI / web-util surfaces where AB001-AB008 patterns actually
appear in mature code. Counts are deterministic for a pinned set of versions;
a package releasing a new version would drift the counts and mask a real
checker change, so every package is pinned.

Adaptation note: mcp-lint invokes its CLI (``mcp-lint --format json``) per
package. aibug-gate has no JSON output and the prompt scopes this hardening to
*no behavior change to the 8 rules*, so adding a JSON format is out of scope.
Instead we import ``scan_source`` -- the exact same detection core the CLI
runner calls -- and walk each ``.py`` file in the package dir. The detection
logic under test is identical; only the harness differs. The CLI's own smoke
test lives in the ``test`` job (``python -m aibug_gate --version``).

The runner's default exclude list contains ``site-packages``, which would
silence a tree-walking scan that pointed at the venv root. This script points
at a *single package dir* inside site-packages, so the exclude (which matches
on path components *below* the scan root) never triggers -- and we walk files
ourselves anyway, so the runner's exclude is not on this code path at all.

Usage (from the aibug-gate repo root):
    uv run python scripts/corpus_diff.py          # compare; exit 1 on drift
    uv run python scripts/corpus_diff.py --update  # rewrite baseline
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BASELINE = REPO / "scripts" / "corpus_baseline.json"

# pip-install spec -> import name (the site-packages dir aibug-gate scans).
# Pinned for reproducibility (a new package release would otherwise drift the
# counts and mask a checker change). The four Pallets packages cover the
# string/CLI/web-util surfaces where AB001-AB008 patterns appear in mature
# code; they are also small (117 .py files total), so the gate runs in well
# under a minute in CI.
CORPUS = {
    "flask==3.0.3": "flask",
    "jinja2==3.1.4": "jinja2",
    "click==8.1.7": "click",
    "werkzeug==3.0.3": "werkzeug",
}
RULES = ["AB001", "AB002", "AB003", "AB004", "AB005", "AB006", "AB007", "AB008"]


def _run(argv: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=REPO, capture_output=True, text=True, **kw)


def _count(imp: str, site_packages: Path) -> dict[str, int]:
    """Scan one package dir with ALL rules (``pedantic=True``) and count per code.

    Pedantic tier is used because the higher-FP rules (AB002, AB003, AB005,
    AB007, AB008) are exactly the ones whose counts matter for FP-stability --
    a default-tier-only scan would read 0 on those and silently miss a
    regression. The default-tier rules (AB001, AB004, AB006) are also in the
    pedantic pass; their counts are tracked alongside.
    """
    # Local import -- the script runs under ``uv run`` where aibug-gate is
    # installed editable, so this resolves to the repo source.
    from aibug_gate import dataset as corpus
    from aibug_gate.runner import scan_source

    index = corpus.index(corpus.load())
    pkg_dir = site_packages / imp
    if not pkg_dir.is_dir():
        print(f"  ! package dir missing: {pkg_dir}", file=sys.stderr)
        return dict.fromkeys(RULES, -1)

    counts = dict.fromkeys(RULES, 0)
    for src_path in sorted(pkg_dir.rglob("*.py")):
        try:
            source = src_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            findings = scan_source(source, str(src_path), index, pedantic=True)
        except SyntaxError:
            continue
        for f in findings:
            if f.code in counts:
                counts[f.code] += 1
    return counts


def main() -> int:
    update = "--update" in sys.argv
    with tempfile.TemporaryDirectory() as venv:
        py = f"{venv}/bin/python"
        _run(["uv", "venv", venv, "--quiet"])
        inst = _run(["uv", "pip", "install", "--python", py, "--quiet", *CORPUS])
        if inst.returncode != 0:
            print("corpus install failed:\n" + inst.stderr, file=sys.stderr)
            return 3
        sp = subprocess.run(
            [py, "-c", "import site; print(site.getsitepackages()[0])"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        site_packages = Path(sp)
        live = {imp: _count(imp, site_packages) for imp in CORPUS.values()}

    if update:
        data = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
        data["counts"] = live  # preserves _comment / _pinned / etc.
        BASELINE.write_text(json.dumps(data, indent=2) + "\n")
        print(f"baseline rewritten: {BASELINE}")
        return 0

    expected = json.loads(BASELINE.read_text())["counts"]
    drift = []
    print(
        f"{'package':<12} " + " ".join(f"{r:>5}" for r in RULES) + "   (base -> live)"
    )
    for imp in CORPUS.values():
        cells = []
        for rule in RULES:
            base = expected[imp][rule]
            now = live[imp][rule]
            mark = "" if base == now else f" {base}->{now} *"
            if base != now:
                drift.append((imp, rule, base, now))
            cells.append(f"{now:>5}{mark}")
        print(f"{imp:<12} " + " ".join(cells))

    if drift:
        print("\ncorpus drift -- counts changed:", file=sys.stderr)
        for imp, rule, base, now in drift:
            print(f"  {imp} {rule}: {base} -> {now}", file=sys.stderr)
        print(
            "\nIf the change is intended (real fix, not an FP explosion), re-run with "
            "--update and record why in the commit message.",
            file=sys.stderr,
        )
        return 1
    print("\ncorpus stable: all counts match baseline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
