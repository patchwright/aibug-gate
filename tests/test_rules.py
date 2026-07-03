"""Tests for aibug-gate detectors.

Positive cases mirror the real upstream bug each rule was distilled from; the
provenance URL must appear in every finding's formatted output (that is the
product's whole premise). Negative cases are the legitimate code the rule must
stay silent on.
"""

from __future__ import annotations

from pathlib import Path

from aibug_gate import dataset as corpus
from aibug_gate.runner import ProvenancedFinding, scan_source

_INDEX = corpus.index(corpus.load())


def _scan(src: str, *, pedantic: bool = False, codes=None) -> list[ProvenancedFinding]:
    return scan_source(src, "t.py", _INDEX, pedantic=pedantic, codes=codes)


def _codes(src: str, *, pedantic: bool = False, codes=None) -> list[str]:
    return [f.code for f in _scan(src, pedantic=pedantic, codes=codes)]


# --------------------------------------------------------------------------- #
# Corpus integrity — the moat. Every entry must carry provenance.
# --------------------------------------------------------------------------- #
def test_dataset_loads_five_seed_rules():
    rules = corpus.load()
    assert len(rules) == 5
    assert {r.code for r in rules} == {"AB001", "AB002", "AB003", "AB004", "AB005"}


def test_every_entry_has_verifiable_upstream_fix_url():
    for r in corpus.load():
        assert r.upstream_fix_url.startswith("https://github.com/"), r
        assert r.upstream_status in ("merged", "open", "closed"), r
        # generator attribution must NOT name a specific tool unless verified
        assert "copilot" not in r.generator.lower().replace("bug-class ", "")
        assert "commonly shipped by AI generators" in r.generator, r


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
    ):
        assert url in out, url
