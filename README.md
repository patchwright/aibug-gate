# aibug-gate

A pre-commit / GitHub-Action quality gate whose lint rules are each **provenance-pinned to a real bug an AI code generator shipped**, with the upstream fix linked inline in every finding.

The **moat is the corpus**: every rule is distilled from a real upstream PR (found and fixed in the wild), and the corpus grows as the [gift-PR fleet](https://github.com/patchwright/patchwright-ops) finds and fixes more real AI bugs. Each finding cites its evidence link so the reviewer can read the original bug, the original fix, and decide whether the same class is in flight in their own code.

A finding without its evidence link is just another lint hit. With it, the rule is auditable.

## Why this exists

Off-the-shelf linters catch style. Type checkers catch type errors. Neither catches the *class* of bug that AI code generators ship reliably enough to be worth a named rule: `str.replace` used as a strip, `str.split(' ')` where `str.split()` was meant, an argparse flag that parses then silently vanishes, a `not A and B or C` precedence slip. Each of these is **provenance-pinned**: a real maintainer merged (or is reviewing) a real fix for it right now. `aibug-gate` is the discipline that turns those one-off fixes into reusable CI gates.

## The corpus (v0.2: 8 rules, 5 merged-PR-backed)

Each entry is pinned to a verified upstream fix. The `generator` field is framed honestly as "bug-class commonly shipped by AI generators" rather than attributing a specific bug to a specific tool — that inference is not proven, and `aibug-gate` does not fabricate attributions.

| Code | Bug class | Severity | Upstream fix | Status |
|------|-----------|----------|--------------|--------|
| AB001 | `str.replace` as prefix/suffix strip (use `removeprefix`/`removesuffix`) | high | nephila/giturlparse#152 | merged |
| AB002 | `str.split(' ')` keeps empty tokens (use `str.split()`) | medium | derek73/python-nameparser#164 | merged |
| AB003 | Deep negative index `x[-k]` with no length guard → `IndexError` | medium | savoirfairelinux/num2words#661 | open |
| AB004 | argparse option defined but its dest never read (flag silently ignored) | high | un33k/python-slugify#176 | open |
| AB005 | `not A and B or C` precedence (`and` binds tighter than `or`) | low | alexanderlukanin13/coolname#34 | open |
| AB006 | Radix/length derived from the original param after an override guard (silent wrong values) | high | skorokithakis/shortuuid#115 | merged |
| AB007 | log-derived exponent + rounded mantissa, no carry-guard ("1000.0 kB") | medium | python-humanize/humanize#329 | merged |
| AB008 | Magnitude-binning loop breaks on `<=` at the boundary (1024→"1024B") | medium | mahmoud/boltons#403 | merged |

AB001/AB004/AB006 are default-tier (low false-positive); AB002/AB003/AB005/AB007/AB008 are pedantic (opt-in via `--pedantic`).

**v0.2 hardening.** AB006-AB008 extend the corpus with three new rules distilled from *merged* gift-PR fleet fixes (shortuuid, humanize, boltons) — stronger provenance than the open-PR rules already in AB003-005. Every entry's URL is a real, verifiable GitHub PR (format-validated in CI; resolution verified by the author at commit time). The corpus-integrity and generator-attribution invariants are now a named CI gate (`Corpus integrity gate`), not just a local test — a regression fails the build with a labeled step.

## Install

### As a CLI

```bash
pip install git+https://github.com/patchwright/aibug-gate@v0.2.1
aibug-gate --list-rules
aibug-gate path/to/your/code            # default tier
aibug-gate --pedantic path/to/your/code # include opt-in rules
```

### As a pre-commit hook

In `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/patchwright/aibug-gate
    rev: v0.2.1
    hooks:
      - id: aibug-gate        # pedantic tier (catches more, may be noisy)
        args: [--pedantic]
      # or, for the low-false-positive tier only:
      # - id: aibug-gate-default
```

### As a GitHub Action

```yaml
- uses: patchwright/aibug-gate@v0.2.1
  with:
    paths: src/                # files or dirs to scan (default: '.')
    pedantic: 'true'           # include opt-in rules (default: 'false')
```

The action installs from its own checkout, so it works the same way on a tagged release.

## What a finding looks like

```
src/app.py:42:8: AB001 [high] .replace('/blob/', "") guarded by startswith('/blob/') removes every occurrence; use str.removeprefix('/blob/')
  Provenance: https://github.com/nephila/giturlparse/pull/152 (merged) — str.replace-as-strip (removeprefix/removesuffix mixup)
```

The two-line shape is deliberate: the fix link is on its own line so it survives copy-paste into a PR comment, a Slack thread, or a ticket.

## Honesty notes (v0.2)

- **8 rules; 5 merged-PR-backed.** AB001-AB005 are ported from [wildlint](https://github.com/patchwright/wildlint)'s `WL001`-`WL005`, hardened against false positives over multiple releases. AB006-AB008 are v0.2 additions distilled from *merged* gift-PR fleet fixes (shortuuid #115, humanize #329, boltons #403) — each one verified merged before being cited. The codes are re-issued as `AB001`-`AB008` to match the corpus.
- **No specific generator attribution.** The `generator` field is "bug-class commonly shipped by AI generators" — `aibug-gate` does not claim "Copilot shipped this exact bug" without verified evidence. Bugs are attributed to their real upstream maintainers and fixes, not to a specific LLM tool. The CI gate rejects entries naming a specific generator (copilot/chatgpt/claude/gemini/cursor/codex/...).
- **Open vs merged status.** AB003, AB004, and AB005 pin to open PRs (the bug is verified on master; the fix is under review). Every other rule is merged-PR-backed. The status is shown in every finding so the reviewer knows whether the fix has landed upstream, and a CI invariant enforces `merged >= open` so the open-PR tail never grows past the merged-PR body.
- **URL structure gate.** Every `upstream_fix_url` must match `^https://github\.com/{owner}/{repo}/pull/\d+$` — checked in CI. URL resolution (the PR exists and is merged when the status says so) is verified by the author at commit time against the GitHub API.
- **Fleet-growing corpus.** The corpus grows as the gift-PR fleet (patchwright-ops) finds and fixes more real bugs. Each new rule adds one `dataset.jsonl` entry + one checker class — the runner resolves the provenance automatically.

## Contributing a rule

A new rule is two artifacts:

1. **One `dataset.jsonl` line** with `id`, `bug_class`, `upstream_fix_url`, `upstream_status`, `pattern`, `severity`, and `tier`. The upstream fix MUST be a real, verifiable PR.
2. **One `checkers.py` class** with the matching `code`, exposing `check(tree, path, source) -> list[Finding]`.

Add a positive fixture (mirroring the origin bug) and a negative fixture (legitimate code the rule must stay silent on) to `tests/test_rules.py`. The build-honesty discipline is load-bearing: a rule that does not bite on its origin bug, or that false-positives on clean code, does not ship.

## License

MIT. See [LICENSE](LICENSE).
