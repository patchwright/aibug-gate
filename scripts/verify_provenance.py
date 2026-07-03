#!/usr/bin/env python3
"""Resolve every ``dataset.jsonl`` upstream PR and assert its actual
merged/open state matches the entry's ``upstream_status`` field.

The product's premise is *auditable* provenance: each lint rule is pinned to a
real upstream fix. Pre-v0.2.1 the URL was format-gated in CI but its
*resolution* (PR exists + state matches the dataset) was author-attested at
commit time. This script closes that gap -- a regression in
``upstream_status`` or a typo'd PR number now fails the build with a named
CI step instead of slipping through.

Uses the auto-provided ``GITHUB_TOKEN`` in GitHub Actions (read access to
public repos is included). Locally, export ``GITHUB_TOKEN`` (or ``GH_TOKEN``)
to run the same check; without a token the script exits non-zero with a clear
message so CI never silently skips the gate.

Rate-limit note: the free ``GITHUB_TOKEN`` allows 5000 req/hr; the corpus
is 8 entries, so this is trivial.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET = REPO_ROOT / "src" / "aibug_gate" / "dataset.jsonl"

API_BASE = "https://api.github.com"
KNOWN_STATUSES = ("merged", "open", "closed")


def _token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


def _gh_api(url: str, token: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "aibug-gate-provenance-check",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_pr_url(url: str) -> tuple[str, str, str]:
    """``https://github.com/{owner}/{repo}/pull/{number}`` -> (owner, repo, n)."""
    parts = url.rstrip("/").split("/")
    if len(parts) < 5 or parts[-2] != "pull":
        raise ValueError(f"unparseable PR url: {url}")
    return parts[-4], parts[-3], parts[-1]


def _actual_status(pr_url: str, token: str) -> str:
    """The PR's effective status: ``merged`` / ``open`` / ``closed``.

    Mirrors the three values ``dataset.jsonl`` is allowed to carry, so the
    equality check is direct.
    """
    owner, repo, number = _parse_pr_url(pr_url)
    api_url = f"{API_BASE}/repos/{owner}/{repo}/pulls/{number}"
    try:
        data = _gh_api(api_url, token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError(f"PR not found: {pr_url}") from exc
        if exc.code == 403:
            # Rate-limit / forbidden -- surface explicitly so the CI log names
            # it rather than showing a generic "fail".
            raise RuntimeError(
                f"GitHub API returned 403 (rate-limited or forbidden) for {pr_url}: "
                f"{exc.reason}"
            ) from exc
        raise RuntimeError(
            f"GitHub API returned HTTP {exc.code} for {pr_url}: {exc.reason}"
        ) from exc
    if data.get("merged"):
        return "merged"
    state = data.get("state", "unknown")
    if state not in KNOWN_STATUSES:
        raise RuntimeError(f"unexpected PR state {state!r} for {pr_url}")
    return state


def _load_entries() -> list[dict]:
    entries: list[dict] = []
    for line in DATASET.read_text().splitlines():
        line = line.strip()
        if line:
            entries.append(json.loads(line))
    return entries


def main() -> int:
    token = _token()
    if not token:
        print(
            "verify_provenance: GITHUB_TOKEN not set; cannot resolve PRs. "
            "Set it in CI (auto-provided) or export it locally.",
            file=sys.stderr,
        )
        return 2

    entries = _load_entries()
    if not entries:
        print("verify_provenance: dataset is empty; nothing to check.")
        return 0

    failures: list[str] = []
    for entry in entries:
        code = entry["code"]
        url = entry["upstream_fix_url"]
        expected = entry["upstream_status"]
        if expected not in KNOWN_STATUSES:
            failures.append(
                f"{code} {url}: dataset upstream_status={expected!r} is not a known status"
            )
            continue
        try:
            actual = _actual_status(url, token)
        except (RuntimeError, ValueError) as exc:
            failures.append(f"{code} {url}: {exc}")
            continue
        if actual != expected:
            failures.append(
                f"{code} {url}: dataset={expected!r} actual={actual!r}"
            )
        else:
            print(f"OK   {code} {url} -> {actual}")

    if failures:
        print("\nProvenance resolution FAILED:", file=sys.stderr)
        for failure in failures:
            print(f"  FAIL {failure}", file=sys.stderr)
        return 1

    print(f"\nProvenance resolution OK ({len(entries)} entries checked).")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
