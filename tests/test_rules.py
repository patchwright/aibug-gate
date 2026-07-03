"""Tests for aibug-gate detectors.

Positive cases mirror the real upstream bug each rule was distilled from; the
provenance URL must appear in every finding's formatted output (that is the
product's whole premise). Negative cases are the legitimate code the rule must
stay silent on.
"""

from __future__ import annotations

import re

from aibug_gate import dataset as corpus
from aibug_gate.runner import ProvenancedFinding, scan_source

_INDEX = corpus.index(corpus.load())

# The integrity tests encode the product's whole premise: every rule must
# link a REAL upstream PR. Format + status checks run in CI; URL resolution
# is verified by the author at commit time (see CONTRIBUTING).
_PR_URL = re.compile(r"^https://github\.com/[^/]+/[^/]+/pull/\d+$")
# Generator attribution must never name a specific tool unless that claim is
# backed by verified evidence (none is, today). The corpus frames every rule
# as "bug-class commonly shipped by AI generators" -- this denylist guards
# against an attribution creep that the product explicitly disclaims.
_GENERATOR_DENYLIST = (
    "copilot",
    "chatgpt",
    "gpt",
    "claude",
    "gemini",
    "cursor",
    "codex",
    "codewhisperer",
    "deepseek",
    "llama",
    "mistral",
)


def _scan(src: str, *, pedantic: bool = False, codes=None) -> list[ProvenancedFinding]:
    return scan_source(src, "t.py", _INDEX, pedantic=pedantic, codes=codes)


def _codes(src: str, *, pedantic: bool = False, codes=None) -> list[str]:
    return [f.code for f in _scan(src, pedantic=pedantic, codes=codes)]


# --------------------------------------------------------------------------- #
# Corpus integrity -- the moat. Every entry must carry provenance.
# --------------------------------------------------------------------------- #
def test_corpus_size_and_codes():
    """The corpus is the moat -- this test grows with every new rule.

    AB001-AB005 are the wildlint-ported seed rules; AB006-AB008 are the v0.2
    merged-PR-backed additions (shortuuid/humanize/boltons).
    """
    rules = corpus.load()
    assert len(rules) == 8
    assert {r.code for r in rules} == {
        "AB001", "AB002", "AB003", "AB004", "AB005",
        "AB006", "AB007", "AB008",
    }


def test_every_entry_has_verifiable_upstream_fix_url():
    for r in corpus.load():
        assert _PR_URL.match(r.upstream_fix_url), r
        assert r.upstream_status in ("merged", "open", "closed"), r
        # generator attribution must NOT name a specific tool unless verified
        lowered = r.generator.lower().replace("bug-class ", "")
        for denied in _GENERATOR_DENYLIST:
            assert denied not in lowered, (r, denied)
        assert "commonly shipped by AI generators" in r.generator, r


def test_merged_backed_rules_outnumber_open_backed_at_v0_2():
    """v0.2 prioritizes merged-PR provenance over open-PR.

    AB003/AB004/AB005 are open-PR (bug verified on master, fix under review);
    every other rule is merged-PR-backed. We never let the open-PR tail grow
    past the merged-PR body -- that is the provenance-strength discipline.
    """
    rules = corpus.load()
    merged = [r for r in rules if r.upstream_status == "merged"]
    open_ = [r for r in rules if r.upstream_status == "open"]
    assert len(merged) >= len(open_), (merged, open_)
    # v0.2 floor: at least 5 merged-backed rules (5 seed + 3 v0.2 - 3 open).
    assert len(merged) >= 5, merged


def test_finding_inlines_upstream_fix_url_in_message():
    # AB001 fixture (giturlparse #149 origin)
    src = (
        "def f(path):\n"
        "    if path.startswith('/blob/'):\n"
        "        return path.replace('/blob/', '')\n"
    )
    findings = _scan(src)
    assert findings
    text = findings[0].format("default")
    assert "AB001" in text
    assert "https://github.com/nephila/giturlparse/pull/152" in text


# --------------------------------------------------------------------------- #
# AB001 — replace-to-empty prefix/suffix (giturlparse #149 / merged #152)
# --------------------------------------------------------------------------- #
def test_ab001_fires_on_startswith_replace_empty():
    src = (
        "def f(path):\n"
        "    if path.startswith('/blob/'):\n"
        "        return path.replace('/blob/', '')\n"
    )
    assert _codes(src) == ["AB001"]


def test_ab001_fires_on_endswith_suffix():
    src = (
        "def f(name):\n"
        "    if name.endswith('.py'):\n"
        "        return name.replace('.py', '')\n"
    )
    assert _codes(src) == ["AB001"]


def test_ab001_silent_when_replacement_not_empty():
    src = (
        "def f(p):\n"
        "    if p.startswith('/x/'):\n"
        "        return p.replace('/x/', '/y/')\n"
    )
    assert "AB001" not in _codes(src)


def test_ab001_silent_when_literals_differ():
    src = (
        "def f(p):\n    if p.startswith('/a/'):\n        return p.replace('/b/', '')\n"
    )
    assert "AB001" not in _codes(src)


def test_ab001_silent_on_removeprefix_fix():
    # Fixed form (the rule's own recommendation): drop the strip-via-replace
    # entirely and call str.removeprefix / removesuffix. The rule shape (If
    # startswith + Call replace(literal, "")) is broken by using the right
    # method, so the rule has nothing to match.
    src = (
        "def f(path):\n"
        "    if path.startswith('/blob/'):\n"
        "        return path.removeprefix('/blob/')\n"
    )
    assert "AB001" not in _codes(src)


# --------------------------------------------------------------------------- #
# AB002 — str.split(' ') (nameparser #164, merged)
# --------------------------------------------------------------------------- #
def test_ab002_fires_on_split_single_space():
    src = "def f(s):\n    return s.split(' ')\n"
    assert _codes(src, pedantic=True) == ["AB002"]


def test_ab002_silent_on_split_no_args():
    src = "def f(s):\n    return s.split()\n"
    assert "AB002" not in _codes(src, pedantic=True)


def test_ab002_silent_on_comma_delimiter():
    src = "def f(s):\n    return s.split(',')\n"
    assert "AB002" not in _codes(src, pedantic=True)


# --------------------------------------------------------------------------- #
# AB003 — deep negative index (num2words #661, open)
# --------------------------------------------------------------------------- #
def test_ab003_fires_on_deep_negative_index():
    src = "def f(s):\n    return s[-2]\n"
    assert _codes(src, pedantic=True) == ["AB003"]


def test_ab003_silent_on_minus_one():
    src = "def f(s):\n    return s[-1]\n"
    assert "AB003" not in _codes(src, pedantic=True)


def test_ab003_silent_when_dominated_by_ge_len_guard():
    # The length guard IS the fix -- ``if len(s) >= 2: return s[-2]`` cannot
    # raise IndexError. Reported as a false positive in v0.2; the guard
    # detection pass now suppresses it.
    src = (
        "def f(s):\n"
        "    if len(s) >= 2:\n"
        "        return s[-2]\n"
    )
    assert "AB003" not in _codes(src, pedantic=True)


def test_ab003_silent_when_dominated_by_gt_len_guard():
    # ``len(s) > 1`` is ``len(s) >= 2`` for integer len -- must also suppress.
    src = (
        "def f(s):\n"
        "    if len(s) > 1:\n"
        "        return s[-2]\n"
    )
    assert "AB003" not in _codes(src, pedantic=True)


def test_ab003_silent_when_dominated_by_eq_len_guard():
    src = (
        "def f(s):\n"
        "    if len(s) == 2:\n"
        "        return s[-2]\n"
    )
    assert "AB003" not in _codes(src, pedantic=True)


def test_ab003_silent_inside_try_except_indexerror():
    # The wrapping try/except swallows the IndexError; the rule must stay
    # silent because the access is guarded at runtime.
    src = (
        "def f(s):\n"
        "    try:\n"
        "        return s[-2]\n"
        "    except IndexError:\n"
        "        return None\n"
    )
    assert "AB003" not in _codes(src, pedantic=True)


def test_ab003_fires_when_len_guard_below_threshold():
    # ``len(s) >= 1`` does NOT protect ``s[-2]`` -- effective min len is 1,
    # but magnitude is 2. The guard-detection pass must not over-suppress.
    src = (
        "def f(s):\n"
        "    if len(s) >= 1:\n"
        "        return s[-2]\n"
    )
    assert _codes(src, pedantic=True) == ["AB003"]


def test_ab003_fires_when_len_guard_on_other_name():
    # A guard on ``t`` does not protect ``s[-2]``.
    src = (
        "def f(s, t):\n"
        "    if len(t) >= 2:\n"
        "        return s[-2]\n"
    )
    assert _codes(src, pedantic=True) == ["AB003"]


def test_ab003_fires_when_subscript_in_orelse_of_guard():
    # The subscript sits in the else-branch of ``if len(s) >= 2``, i.e. it
    # runs precisely when ``len(s) < 2``, so the guard does NOT dominate it
    # and the rule must still fire. Guard detection must not over-suppress.
    src = (
        "def f(s):\n"
        "    if len(s) >= 2:\n"
        "        return None\n"
        "    else:\n"
        "        return s[-2]\n"
    )
    assert _codes(src, pedantic=True) == ["AB003"]


def test_ab003_fires_when_guard_negated_in_early_return_but_unreachable():
    # The guard ``if len(s) < 2: return`` IS an early-return shape that
    # protects the trailing access semantically, but it is NOT in an enclosing
    # if/while body -- dominance-based guard detection intentionally does not
    # recognize the early-return form. We assert the conservative behavior
    # (rule still fires) so a future improvement is a deliberate change.
    src = (
        "def f(s):\n"
        "    if len(s) < 2:\n"
        "        return None\n"
        "    return s[-2]\n"
    )
    assert _codes(src, pedantic=True) == ["AB003"]


# --------------------------------------------------------------------------- #
# AB004 — argparse dead dest (slugify #176, open)
# --------------------------------------------------------------------------- #
def test_ab004_fires_when_dest_parsed_but_never_read():
    # Mirrors the slugify shape: --regex-pattern defined, sibling used, this one dropped.
    src = (
        "import argparse\n"
        "def main():\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--regex-pattern')\n"
        "    p.add_argument('--output')\n"
        "    args = p.parse_args()\n"
        "    return args.output\n"
    )
    assert _codes(src) == ["AB004"]


def test_ab004_silent_when_dest_is_read():
    src = (
        "import argparse\n"
        "def main():\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--regex-pattern')\n"
        "    args = p.parse_args()\n"
        "    return args.regex_pattern\n"
    )
    assert "AB004" not in _codes(src)


def test_ab004_silent_when_no_namespace_bound():
    # A definitions file -- consumption is elsewhere. Must not false-positive.
    src = (
        "import argparse\n"
        "def build(p):\n"
        "    p.add_argument('--regex-pattern')\n"
    )
    assert "AB004" not in _codes(src)


# --------------------------------------------------------------------------- #
# AB005 — not A and B or C precedence (coolname #34, open)
# --------------------------------------------------------------------------- #
def test_ab005_fires_on_not_and_in_or():
    src = "def f(a, b, c):\n    return not a and b or c\n"
    assert _codes(src, pedantic=True) == ["AB005"]


def test_ab005_silent_when_and_chain_parenthesized():
    src = "def f(a, b, c):\n    return (not a and b) or c\n"
    # Author disambiguated with parens -- rule must stay silent.
    assert "AB005" not in _codes(src, pedantic=True)


def test_ab005_silent_when_no_not_in_and_chain():
    src = "def f(a, b, c):\n    return a and b or c\n"
    assert "AB005" not in _codes(src, pedantic=True)


# --------------------------------------------------------------------------- #
# Default vs pedantic tiering
# --------------------------------------------------------------------------- #
def test_default_tier_runs_only_default_rules():
    # AB001 is default; AB002/AB003/AB005 are pedantic; AB004 is default.
    src = (
        "def f(s, p):\n"
        "    if p.startswith('/x/'):\n"
        "        return p.replace('/x/', '')\n"
        "    return s.split(' ')\n"
    )
    # Without --pedantic, AB001 fires; AB002 stays silent.
    assert "AB001" in _codes(src)
    assert "AB002" not in _codes(src)


# --------------------------------------------------------------------------- #
# --list-rules path exercises the corpus end-to-end
# --------------------------------------------------------------------------- #
def test_print_rules_lists_all_fix_urls(capsys):
    from aibug_gate.runner import _print_rules

    rc = _print_rules(corpus.load())
    assert rc == 0
    out = capsys.readouterr().out
    for url in (
        "https://github.com/nephila/giturlparse/pull/152",
        "https://github.com/derek73/python-nameparser/pull/164",
        "https://github.com/savoirfairelinux/num2words/pull/661",
        "https://github.com/un33k/python-slugify/pull/176",
        "https://github.com/alexanderlukanin13/coolname/pull/34",
        "https://github.com/skorokithakis/shortuuid/pull/115",
        "https://github.com/python-humanize/humanize/pull/329",
        "https://github.com/mahmoud/boltons/pull/403",
    ):
        assert url in out, url


# --------------------------------------------------------------------------- #
# AB006 -- radix/length from original param after override guard
# Origin: skorokithakis/shortuuid #115 (merged)
# --------------------------------------------------------------------------- #
def test_ab006_fires_on_len_alphabet_after_index_guard():
    # Mirrors shortuuid string_to_int: alphabet_index is the documented
    # override, but alpha_len = len(alphabet) keeps the radix on the stale
    # source.
    src = (
        "def string_to_int(string, alphabet, alphabet_index=None):\n"
        "    if alphabet_index is None:\n"
        "        alphabet_index = {c: i for c, i in enumerate(alphabet)}\n"
        "    alpha_len = len(alphabet)\n"
        "    number = 0\n"
        "    for char in string:\n"
        "        number = number * alpha_len + alphabet_index[char]\n"
        "    return number\n"
    )
    assert _codes(src) == ["AB006"]


def test_ab006_silent_when_len_derived_from_override():
    # Fixed shape: alpha_len = len(alphabet_index) -- override is wired through.
    src = (
        "def string_to_int(string, alphabet, alphabet_index=None):\n"
        "    if alphabet_index is None:\n"
        "        alphabet_index = {c: i for c, i in enumerate(alphabet)}\n"
        "    alpha_len = len(alphabet_index)\n"
        "    number = 0\n"
        "    for char in string:\n"
        "        number = number * alpha_len + alphabet_index[char]\n"
        "    return number\n"
    )
    assert "AB006" not in _codes(src)


def test_ab006_silent_when_no_override_guard():
    # No `if alphabet_index is None:` guard -> the override idiom is not in
    # play; len(alphabet) is the legitimate source. Must not false-positive.
    src = (
        "def f(string, alphabet, alphabet_index):\n"
        "    return len(alphabet)\n"
    )
    assert "AB006" not in _codes(src)


def test_ab006_silent_when_no_companion_index_param():
    # Plain len(alphabet) with no alphabet_index companion -- not the
    # override idiom at all.
    src = "def f(alphabet):\n    return len(alphabet)\n"
    assert "AB006" not in _codes(src)


def test_ab006_silent_when_len_in_error_message_only():
    # Reviewer FP, reproduced: ``len(alphabet)`` appears in an error message
    # but does NOT flow into radix arithmetic. The bug class is the radix
    # flowing into a multiply (shortuuid's ``* alpha_len``), so a length that
    # only appears in a raise/log is not the bug and must stay silent.
    src = (
        "def f(x, x_index=None):\n"
        "    if x_index is None:\n"
        "        x_index = list(x)\n"
        "    raise ValueError(f\"len was {len(x)}\")\n"
    )
    assert "AB006" not in _codes(src)


def test_ab006_fires_when_len_flows_into_multiplication_directly():
    # The bug class in its direct form: ``x_index * len(x)`` -- len of the
    # stale source is the radix operand of a multiply. The flow check must
    # catch this even without an intervening alias.
    src = (
        "def f(x, x_index=None):\n"
        "    if x_index is None:\n"
        "        x_index = list(x)\n"
        "    return x_index[0] * len(x)\n"
    )
    assert _codes(src) == ["AB006"]


# --------------------------------------------------------------------------- #
# AB007 -- log-derived exponent + rounded mantissa, no carry-guard
# Origin: python-humanize/humanize #329 (merged)
# --------------------------------------------------------------------------- #
def test_ab007_fires_on_log_exp_without_carry_guard():
    # Mirrors humanize naturalsize: exp = int(min(log(abs_bytes, base), ...))
    # then bytes_ / (base**exp), with no exp += 1 carry-guard.
    src = (
        "def naturalsize(bytes_, base, suffix, format):\n"
        "    from math import log\n"
        "    abs_bytes = abs(bytes_)\n"
        "    exp = int(min(log(abs_bytes, base), len(suffix)))\n"
        "    ret = format % (bytes_ / (base ** exp))\n"
        "    return ret\n"
    )
    assert _codes(src, pedantic=True) == ["AB007"]


def test_ab007_silent_when_carry_guard_present():
    # Fixed shape: the carry-guard `if ... >= base: exp += 1` is present, so
    # the rollover is handled. The AugAssign(Add) on exp is the discriminator.
    src = (
        "def naturalsize(bytes_, base, suffix, format):\n"
        "    from math import log\n"
        "    abs_bytes = abs(bytes_)\n"
        "    exp = int(min(log(abs_bytes, base), len(suffix)))\n"
        "    if exp < len(suffix) and abs(format % (abs_bytes / (base**exp))) >= base:\n"
        "        exp += 1\n"
        "    ret = format % (bytes_ / (base ** exp))\n"
        "    return ret\n"
    )
    assert "AB007" not in _codes(src, pedantic=True)


def test_ab007_silent_when_carry_guard_is_plain_assign():
    # Reviewer FP, reproduced: the carry-guard written as
    # ``exp = exp + 1`` (Assign with BinOp(Add) rhs) instead of ``exp += 1``
    # used to fire because the discriminator only recognized AugAssign. Both
    # forms bump the exponent on rollover, so both must stay silent.
    src = (
        "def naturalsize(bytes_, base, suffix, format):\n"
        "    from math import log\n"
        "    abs_bytes = abs(bytes_)\n"
        "    exp = int(min(log(abs_bytes, base), len(suffix)))\n"
        "    if abs(format % (abs_bytes / (base**exp))) >= base:\n"
        "        exp = exp + 1\n"
        "    ret = format % (bytes_ / (base ** exp))\n"
        "    return ret\n"
    )
    assert "AB007" not in _codes(src, pedantic=True)


def test_ab007_silent_on_log_without_pow_usage():
    # A stats function using log() without any base**exp magnitude scaling --
    # not the humanizer pattern, must stay silent.
    src = (
        "def entropy(probs, base):\n"
        "    from math import log\n"
        "    return -sum(p * log(p, base) for p in probs)\n"
    )
    assert "AB007" not in _codes(src, pedantic=True)


# --------------------------------------------------------------------------- #
# AB008 -- magnitude-binning loop breaks on `<=` at the boundary
# Origin: mahmoud/boltons #403 (merged)
# --------------------------------------------------------------------------- #
def test_ab008_fires_on_lte_boundary_break():
    # Mirrors boltons bytes2human: walking (size, symbol), (next_size,
    # next_symbol) pairs and breaking on `<=` keeps 1024 in the smaller bin.
    src = (
        "def bytes2human(nbytes):\n"
        "    abs_bytes = abs(nbytes)\n"
        "    for (size, symbol), (next_size, next_symbol) in _SIZE_RANGES:\n"
        "        if abs_bytes <= next_size:\n"
        "            break\n"
        "    return symbol\n"
    )
    assert _codes(src, pedantic=True) == ["AB008"]


def test_ab008_silent_on_lt_boundary_break():
    # Fixed shape: `< next_size` -- the boundary belongs to the larger bin.
    src = (
        "def bytes2human(nbytes):\n"
        "    abs_bytes = abs(nbytes)\n"
        "    for (size, symbol), (next_size, next_symbol) in _SIZE_RANGES:\n"
        "        if abs_bytes < next_size:\n"
        "            break\n"
        "    return symbol\n"
    )
    assert "AB008" not in _codes(src, pedantic=True)


def test_ab008_silent_on_non_consecutive_pairs_loop():
    # A flat-tuple unpack (not consecutive pairs) with `<=` + break -- outside
    # the scope. The rule only fires on the nested-tuple-of-pairs binning
    # pattern, because that is where the inclusive break is the bug class.
    src = (
        "def f(xs):\n"
        "    for a, b in xs:\n"
        "        if a <= b:\n"
        "            break\n"
        "    return a\n"
    )
    assert "AB008" not in _codes(src, pedantic=True)
