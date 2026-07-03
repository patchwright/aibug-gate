# Releasing aibug-gate

Two questions, kept separate:

1. **Is it ready?** — the checklist below. Deterministic; run it every time.
2. **Does it ship?** — a published PyPI version is *permanent* (yankable, not
   deletable) and ships under the **patchwright** identity. So:
   - **new public surface** (new AB rule, new exported symbol, behavior
     change) → assemble the filled checklist + diff, get a human go, then
     publish.
   - **routine patch** (test-only, docs, a fix that doesn't change a rule's
     surface) → green checklist → publish + report.

The checklist replaces "because I said so." If an item is red, it doesn't ship —
no exceptions for vibes. A gate with substance, not caution dressed as a rule.

## Readiness checklist — every release

- [ ] full suite green: `uv run python -m pytest -q` (43+ tests; includes the
      corpus-integrity, generator-attribution, and per-rule build-honesty
      fixture pairs).
- [ ] `ruff check src tests scripts` clean (CI-enforced in the `lint` job).
- [ ] `ruff format --check src tests scripts` clean (CI-enforced in the `lint`
      job).
- [ ] `mypy --strict src/aibug_gate` clean (CI-enforced in the `type` job).
- [ ] **provenance-resolution gate green**: `GITHUB_TOKEN=… python
      scripts/verify_provenance.py` resolves every `dataset.jsonl`
      `upstream_fix_url` against the GitHub API and asserts the live PR's
      merged/open state matches the entry's `upstream_status`. CI-enforced in
      the `provenance` job. A stale status, a typo'd PR number, or a
      re-opened/denied PR fails here with a named step.
- [ ] **corpus-diff gate green**: `uv run python scripts/corpus_diff.py` shows
      no drift vs `scripts/corpus_baseline.json` (per-rule finding counts over
      a pinned flask/jinja2/click/werkzeug corpus). CI-enforced in the `corpus`
      job. A jump — e.g. an AB003 guard-detection regression taking werkzeug
      from 2 to 20 hits — fails here before the tag, not after release via
      external red-teaming. If a count change is intended (a real fix), re-run
      with `--update` and record why in the commit. Default tier
      (AB001/AB004/AB006) must stay FP-near-zero on the corpus; pedantic-tier
      counts are tracked but advisory.
- [ ] **every rule's provenance pinned** to a real, verifiable upstream PR.
      `upstream_fix_url` must match
      `^https://github\.com/{owner}/{repo}/pull/\d+$` (format-validated in CI)
      AND resolve to a PR whose actual merged/open state matches the entry's
      `upstream_status` (resolution-validated in the `provenance` job). Do NOT
      invent PRs, PR numbers, or repo paths. If a rule's origin PR is unknown,
      the rule does not ship — full stop.
- [ ] **build-honesty gate per rule**: the checker goes RED on the vulnerable
      fixture (origin-bug shape) and GREEN on the fixed fixture (and on the
      negative fixtures that exercise the guard-detection suppressions). For
      AB003, that means the `len(s) >= K` / `try/except IndexError` guards
      silence the finding; for AB005, the parenthesized `(not A and B) or C`
      form is suppressed; etc. Mirrors wildlint / mcp-lint.
- [ ] **merged-backed rules outnumber open-backed** (`test_merged_backed_rules
      _outnumber_open_backed_at_v0_2`). The open-PR tail (AB003/AB004/AB005,
      where the bug is verified on master and the fix is under review) must
      never grow past the merged-PR body. A new open-PR rule requires either a
      matching merged rule or an explicit floor bump in the test.
- [ ] version bumped **consistently** in `src/aibug_gate/__init__.py` AND
      `pyproject.toml` AND `scripts/corpus_baseline.json`'s
      `_scanned_at_version` field (semver: new rule/surface = minor; internal
      fix = patch). A version mismatch between the package and the baseline
      metadata is a release-blocker — the baseline must record which package
      version produced the counts.
- [ ] `python -m build` succeeds; `twine check dist/*` PASSED.
- [ ] `git status` clean apart from the release diff (no stray unrelated
      changes — use pathspec-limited commits per the commit-discipline rule).
- [ ] **push access verified** — ensure you can push to `patchwright/aibug-gate`
      (the `[DECISION GATE]` / patchwright PAT lives outside the repo; see the
      patchwright push mechanism in project memory).

### Adding a new AB rule (the surface-changing case)

A new rule is three artifacts + four gates:

1. **One `src/aibug_gate/dataset.jsonl` line** with `id`, `code`, `name`,
   `bug_class`, `upstream_fix_url` (real, verifiable PR), `upstream_status`,
   `pattern`, `ast_signature`, `severity`, `tier`, `symptom`, `origin`,
   `generator` (always `"bug-class commonly shipped by AI generators"` — never
   attribute a specific bug to a specific LLM without verified evidence; the
   CI gate rejects entries naming copilot/chatgpt/claude/gemini/cursor/codex).
2. **One `src/aibug_gate/checkers.py` class** with the matching `code`,
   exposing `check(tree, path, source) -> list[Finding]`.
3. **Build-honesty fixtures** in `tests/test_rules.py`: positive (origin-bug
   shape → finding fires) + negative (fixed shape AND each guard-detection
   suppression → finding silent).

Then:

- [ ] `corpus_diff.py --update` run, the baseline diff reviewed, and the
      commit message records *why* the count moved (or confirms it didn't).
- [ ] `verify_provenance.py` run if the new rule adds a new `upstream_fix_url`
      (it always does) — confirms the PR resolves to the recorded status.
- [ ] README corpus table updated with the new row.
- [ ] `corpus_baseline.json` `_rules` block amended with an honest
      characterization of the new rule's behaviour on the Pallets corpus.

## Provenance honesty (the product's core claim)

`aibug-gate`'s differentiator is *auditable* provenance: every finding inlines
a real upstream fix URL. Three honesty invariants, all CI-enforced:

- **URL format gate** (test_every_entry_has_verifiable_upstream_fix_url): every
  `upstream_fix_url` matches the GitHub PR regex. No issue links, no commit
  links, no third-party trackers — only `github.com/{owner}/{repo}/pull/{n}`.
- **Resolution gate** (the `provenance` CI job): the PR exists and its live
  state matches `upstream_status`. A rule that cites a non-existent PR, or a
  "merged" status on a PR that is actually still open, fails the build.
- **Generator-attribution gate** (test corpus): the `generator` field is the
  honest frame ("bug-class commonly shipped by AI generators"), never a
  specific tool attribution without verified evidence.

If a rule's origin PR cannot be verified, the rule does not ship. This is the
one place `aibug-gate` refuses to punt: a finding without its evidence link is
just another lint hit, and the corpus is the moat.

## CVE-signature honesty

aibug-gate's rules are pinned to **real upstream PRs found by the gift-PR
fleet**, not to CVE advisories. This is a deliberate difference from mcp-lint
(which pins to MCP CVEs). The discipline is the same: when a bug report's
summary and its fix diverge, the **fix is the source of truth**. AB006
(shortuuid) is the canonical example — the bug was described as "wrong
numbers" but the actual shape was `alpha_len = len(alphabet)` instead of
`len(alphabet_index)` after an override guard. The rule is written against the
patched code shape, not the report summary.

If a future rule cites a CVE/GHSA directly (not just a PR), verify the CVE
exists in NVD before citing it. Do NOT invent CVE ids or signatures.

## Publish mechanics

aibug-gate does not yet have an OIDC trusted-publishing workflow (no
`.github/workflows/release.yml`); publishing is currently a manual step under
the patchwright identity. The mechanics:

```bash
# 1. all checklist items green, working tree clean.
git commit -am "release: vX.Y.Z"        # or stage precisely
git tag -a vX.Y.Z -m "vX.Y.Z — <one-line>"

# 2. build + check locally.
uv run python -m build
uv run twine check dist/*

# 3. publish under patchwright (credential held outside the repo).
uv run twine upload dist/aibug_gate-X.Y.Z*

# 4. push.
git push origin main vX.Y.Z
```

A future `release.yml` (trusted publishing, `skip-existing: true` for
idempotent re-tags) is the natural follow-up; until then, publish is a
human-go step because a PyPI version is permanent and the patchwright
identity is shared infrastructure.

Release notes live in the **tag annotation** (or an optional GitHub Release)
— there is no CHANGELOG file by project convention.

## Post-publish smoke (runs AFTER publish — the closing item)

- [ ] fresh install in a clean venv: `pip install aibug-gate==X.Y.Z`
- [ ] `aibug-gate --version` reports the new version
- [ ] `aibug-gate --list-rules` shows the full corpus including the new row
      (if any)
- [ ] the new rule fires on its origin-bug shape: construct a minimal repro
      from the `ast_signature` field and confirm `aibug-gate --pedantic` exits
      non-zero on it
- [ ] `python -c "import aibug_gate; print(aibug_gate.__version__,
      [c.code for c in aibug_gate.checkers.CHECKERS])"`

## What this gate is not

- Not a substitute for judgment on *what* ships under patchwright's name — that
  is the human-go tier for new surfaces.
- Not static — amend this file when the release process changes (e.g. when a
  `release.yml` lands), so the gate reflects reality rather than rotting into
  a fiction.
- Not a substitute for the gift-PR fleet — the corpus grows as the fleet finds
  and fixes more real bugs; this gate ensures the corpus that ships stays
  honest, not that the corpus grows.
