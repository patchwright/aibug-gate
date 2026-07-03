"""Detector registry for aibug-gate.

Each checker is provenance-pinned to a *real* bug found in the wild (a public
upstream PR). The detection logic is ported from wildlint's WL001-005 -- those
rules have already been hardened against false positives over multiple releases,
so re-deriving them from scratch would discard the build-honesty discipline.
The codes are re-issued as AB001-AB005 to match the ``dataset.jsonl`` entries.

A checker is any object exposing ``code``, ``name``, ``tier`` and a
``check(tree, path, source=None) -> list[Finding]`` method. ``source`` is the
raw text the tree was parsed from (``None`` when unavailable); checkers that
need to inspect grouping parentheses -- which ``ast.parse`` discards -- use it.
"""

from __future__ import annotations

import ast
import tokenize
from dataclasses import dataclass
from io import StringIO
from typing import Protocol

DEFAULT = "default"  # low false-positive; on unless deselected
PEDANTIC = "pedantic"  # higher false-positive; opt-in via --pedantic


@dataclass(frozen=True)
class Finding:
    """A raw detection. The runner enriches ``message`` with provenance."""

    path: str
    line: int
    col: int
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}:{self.col}: {self.code} {self.message}"


def _str_const(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _significant_tokens(source: str) -> list[tokenize.TokenInfo]:
    """Source tokens with comments and layout noise stripped.

    Parenthesization is invisible to ``ast.parse`` (grouping parens are not in
    the tree), so AB005 recovers it from the token stream.
    """
    tokens: list[tokenize.TokenInfo] = []
    try:
        for tok in tokenize.generate_tokens(StringIO(source).readline):
            if tok.type not in _INSIGNIFICANT_TOKENS:
                tokens.append(tok)
    except tokenize.TokenError:
        return []
    return tokens


_INSIGNIFICANT_TOKENS = frozenset(
    {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)

_NO_DEST_ACTIONS = {"help", "version"}


def _argparse_dest(call: ast.Call) -> tuple[str, str] | None:
    """Compute ``(dest, label)`` for an ``add_argument`` call, or ``None``."""
    dest: str | None = None
    dest_kw_seen = False
    action: str | None = None
    for kw in call.keywords:
        if kw.arg == "dest":
            dest_kw_seen = True
            dest = _str_const(kw.value)
        elif kw.arg == "action":
            action = _str_const(kw.value)
    if action in _NO_DEST_ACTIONS:
        return None
    if dest_kw_seen and dest is None:
        return None

    long_opt = short_opt = positional = None
    for arg in call.args:
        s = _str_const(arg)
        if s is None:
            continue
        if s.startswith("--"):
            long_opt = long_opt or s
        elif s.startswith("-") and len(s) > 1:
            short_opt = short_opt or s
        else:
            positional = positional or s

    label = long_opt or short_opt or positional
    if dest_kw_seen:
        return dest, label  # type: ignore[return-value]
    if long_opt:
        return long_opt.lstrip("-").replace("-", "_"), long_opt
    if short_opt:
        return short_opt.lstrip("-"), short_opt
    if positional:
        return positional, positional
    return None


# --------------------------------------------------------------------------- #
# Checker protocol -- structural interface every ABxxx rule implements.
# --------------------------------------------------------------------------- #
class Checker(Protocol):
    """Structural interface every ABxxx rule implements.

    Each rule exposes its ``code`` (looked up in ``dataset.jsonl`` to resolve
    provenance) and ``tier`` (DEFAULT / PEDANTIC, gating ``--pedantic``), plus a
    ``check`` method that walks the parsed module tree and emits raw findings.
    """

    code: str
    tier: str

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]: ...


# --------------------------------------------------------------------------- #
# AB001 — replace-to-empty used as a prefix/suffix strip
# Origin: nephila/giturlparse PR #149 (superseded by merged #152)
# Provenance: fix merged in #152 (cf249252ed5); bug = .replace(group, "") as a strip.
# --------------------------------------------------------------------------- #
def _format_ab001_message(literal: str, suggestion: str) -> str:
    """Build the AB001 finding message. Hoisted out of the call site so the
    ternary-tense read (``startswith`` vs ``endswith``) stays legible inside
    the ``Finding(...)`` construction."""
    guard = "startswith" if suggestion == "removeprefix" else "endswith"
    return (
        f'.replace({literal!r}, "") guarded by '
        f"{guard}({literal!r}) removes every occurrence; "
        f"use str.{suggestion}({literal!r})"
    )


class ReplaceToEmptyPrefix:
    """``x.replace(P, "")`` guarded by ``x.startswith(P)`` / ``x.endswith(P)``."""

    code = "AB001"
    name = "replace-to-empty-prefix"
    tier = DEFAULT

    @staticmethod
    def _guard(test: ast.expr) -> tuple[str, str, str] | None:
        if not (isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute)):
            return None
        method = test.func.attr
        if method not in ("startswith", "endswith"):
            return None
        if len(test.args) != 1 or test.keywords:
            return None
        literal = _str_const(test.args[0])
        if literal is None:
            return None
        suggestion = "removeprefix" if method == "startswith" else "removesuffix"
        return ast.unparse(test.func.value), literal, suggestion

    @staticmethod
    def _is_replace_to_empty(node: ast.Call, receiver_src: str, literal: str) -> bool:
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "replace"):
            return False
        if len(node.args) != 2 or node.keywords:
            return False
        if _str_const(node.args[0]) != literal or _str_const(node.args[1]) != "":
            return False
        return ast.unparse(node.func.value) == receiver_src

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        out: list[Finding] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.If):
                continue
            guard = self._guard(node.test)
            if guard is None:
                continue
            receiver_src, literal, suggestion = guard
            for stmt in node.body:
                for inner in ast.walk(stmt):
                    if isinstance(inner, ast.Call) and self._is_replace_to_empty(
                        inner, receiver_src, literal
                    ):
                        out.append(
                            Finding(
                                path,
                                inner.lineno,
                                inner.col_offset,
                                self.code,
                                _format_ab001_message(literal, suggestion),
                            )
                        )
        return out


# --------------------------------------------------------------------------- #
# AB002 — str.split(' ') instead of str.split()
# Origin: derek73/python-nameparser PR #164
# Provenance: fix merged in #164 (5c1954718cd); bug = .split(' ').
# --------------------------------------------------------------------------- #
class SplitSingleSpace:
    """``s.split(' ')`` where ``s.split()`` was almost certainly meant."""

    code = "AB002"
    name = "split-single-space"
    tier = PEDANTIC

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        out: list[Finding] = []
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            ):
                continue
            if node.func.attr not in ("split", "rsplit"):
                continue
            if not node.args:
                continue
            if _str_const(node.args[0]) != " ":
                continue
            out.append(
                Finding(
                    path,
                    node.lineno,
                    node.col_offset,
                    self.code,
                    f".{node.func.attr}(' ') keeps empty tokens and will not "
                    "collapse/trim whitespace; use "
                    f".{node.func.attr}() unless single-space splitting is intended",
                )
            )
        return out


# --------------------------------------------------------------------------- #
# AB003 — deep negative index without a length guard  (PEDANTIC)
# Origin: savoirfairelinux/num2words PR #661
# Provenance: PR #661 open; bug on master (07814cb11415) = ordinal [-2] IndexError.
# --------------------------------------------------------------------------- #
class NegativeIndexNoGuard:
    """``x[-k]`` with ``k >= 2`` — IndexError if the sequence is shorter than k.

    Suppressed when a *dominating* guard protects the access:

    * a ``len(x) >= K`` / ``len(x) > K`` / ``len(x) == K`` comparison (``K`` large
      enough that ``len(x) >= k`` is guaranteed) appearing in the test of an
      ``if`` / ``while`` whose body contains the subscript; OR
    * a ``try: ... except IndexError:`` wrapping the access.

    The length-guard-IS-the-fix case (``if len(s) >= 2: return s[-2]``) used to
    fire as a false positive because the rule only matched the subscript shape.
    The guard-detection pass below checks the enclosing scope before reporting.
    """

    code = "AB003"
    name = "negative-index-no-guard"
    tier = PEDANTIC

    @staticmethod
    def _target_name(node: ast.Subscript) -> str | None:
        # We only chain guards off simple ``Name`` receivers (``s[-2]``); richer
        # receivers (``self.x[-2]``, ``f()[0][-2]``) skip guard detection rather
        # than risk a mis-match on the wrong symbol.
        if isinstance(node.value, ast.Name):
            return node.value.id
        return None

    @staticmethod
    def _effective_min_len(op: ast.cmpop, cmp_val: int) -> int | None:
        """The minimum length the comparison guarantees, or None if it does not
        establish a lower bound on ``len(x)``.

        ``len(x) >= K`` -> K. ``len(x) > K`` -> K + 1. ``len(x) == K`` -> K.
        ``<`` / ``<=`` / ``!=`` establish no lower bound (they upper-bound or
        negate), so they cannot dominate a deep-index access.
        """
        if isinstance(op, (ast.GtE, ast.Eq)):
            return cmp_val
        if isinstance(op, ast.Gt):
            return cmp_val + 1
        return None

    @classmethod
    def _len_guard_thresholds(cls, test: ast.expr, target: str) -> list[int]:
        """Effective minimum lengths established by ``len(target)`` comparisons
        in ``test``. A test like ``len(s) >= 2 and other`` contributes ``[2]``.
        """
        out: list[int] = []
        for node in ast.walk(test):
            if not isinstance(node, ast.Compare):
                continue
            left = node.left
            if not (
                isinstance(left, ast.Call)
                and isinstance(left.func, ast.Name)
                and left.func.id == "len"
                and len(left.args) == 1
                and isinstance(left.args[0], ast.Name)
                and left.args[0].id == target
            ):
                continue
            for op, cmp in zip(node.ops, node.comparators):
                if not isinstance(cmp, ast.Constant) or not isinstance(cmp.value, int):
                    continue
                eff = cls._effective_min_len(op, cmp.value)
                if eff is not None:
                    out.append(eff)
        return out

    @staticmethod
    def _excepts_index_error(handler: ast.ExceptHandler) -> bool:
        """A handler that catches IndexError (bare ``except:`` counts)."""
        if handler.type is None:
            return True

        def names_in(t: ast.expr) -> set[str]:
            if isinstance(t, ast.Name):
                return {t.id}
            if isinstance(t, ast.Attribute):
                return {t.attr}
            if isinstance(t, ast.Tuple):
                out: set[str] = set()
                for e in t.elts:
                    out |= names_in(e)
                return out
            return set()

        return "IndexError" in names_in(handler.type)

    @staticmethod
    def _build_parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
        parent: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parent[child] = node
        return parent

    @classmethod
    def _is_within_body(cls, target: ast.AST, root: ast.AST) -> bool:
        """Whether ``target`` is textually within ``root.body`` (not ``orelse``)."""
        for stmt in getattr(root, "body", []):
            for n in ast.walk(stmt):
                if n is target:
                    return True
        return False

    @classmethod
    def _has_dominating_len_guard(
        cls,
        subscript: ast.Subscript,
        target: str,
        magnitude: int,
        tree: ast.AST,
        parent_map: dict[ast.AST, ast.AST],
    ) -> bool:
        # Walk every If/While in the tree; if its test establishes a sufficient
        # ``len(target)`` lower bound AND the subscript is within its body, the
        # guard dominates the access.
        for node in ast.walk(tree):
            if not isinstance(node, (ast.If, ast.While)):
                continue
            thresholds = cls._len_guard_thresholds(node.test, target)
            if not thresholds:
                continue
            if max(thresholds) < magnitude:
                continue
            if cls._is_within_body(subscript, node):
                return True
        return False

    @classmethod
    def _has_index_error_handler(
        cls,
        subscript: ast.Subscript,
        tree: ast.AST,
    ) -> bool:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            if not any(cls._excepts_index_error(h) for h in node.handlers):
                continue
            if cls._is_within_body(subscript, node):
                return True
        return False

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        out: list[Finding] = []
        parent_map = self._build_parent_map(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Subscript):
                continue
            idx = node.slice
            if not (
                isinstance(idx, ast.UnaryOp)
                and isinstance(idx.op, ast.USub)
                and isinstance(idx.operand, ast.Constant)
                and isinstance(idx.operand.value, int)
                and idx.operand.value >= 2
            ):
                continue
            target = self._target_name(node)
            magnitude = idx.operand.value
            # Guard detection: only suppress when a dominating length guard or
            # an IndexError handler protects THIS specific access. ``target``
            # is None for non-Name receivers -- those skip guard detection
            # (the access still fires, which is the safe default).
            if target is not None:
                if self._has_dominating_len_guard(
                    node, target, magnitude, tree, parent_map
                ):
                    continue
            if self._has_index_error_handler(node, tree):
                continue
            target_src = ast.unparse(node.value)
            out.append(
                Finding(
                    path,
                    node.lineno,
                    node.col_offset,
                    self.code,
                    f"{target_src}[-{magnitude}] raises IndexError if "
                    f"len({target_src}) < {magnitude}; add a length guard",
                )
            )
        return out


# --------------------------------------------------------------------------- #
# AB004 — argparse option defined but never wired (its dest is never read)
# Origin: un33k/python-slugify PR #180 (closed as duplicate of #176)
# Provenance: bug on master (7b6d5d96c19); fix PR #176 open.
# --------------------------------------------------------------------------- #
class ArgparseDeadDest:
    """An ``add_argument`` whose ``dest`` is never read — the flag is dropped."""

    code = "AB004"
    name = "argparse-dead-dest"
    tier = DEFAULT

    @staticmethod
    def _anno_is_namespace(anno: ast.expr) -> bool:
        return ast.unparse(anno) in ("argparse.Namespace", "Namespace")

    @staticmethod
    def _dynamic_namespace_access(node: ast.AST, ns_names: set[str]) -> bool:
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "__dict__"
            and isinstance(node.value, ast.Name)
            and node.value.id in ns_names
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("vars", "getattr", "setattr", "hasattr")
        ):
            return any(isinstance(a, ast.Name) and a.id in ns_names for a in node.args)
        return False

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        add_calls: list[tuple[str, str, int, int]] = []
        ns_names: set[str] = set()
        alias_sources: dict[str, set[str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                if (
                    isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)
                    and node.value.func.attr == "parse_args"
                ):
                    ns_names.update(
                        t.id for t in node.targets if isinstance(t, ast.Name)
                    )
                elif isinstance(node.value, ast.Name):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            alias_sources.setdefault(t.id, set()).add(node.value.id)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = node.args
                for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs):
                    if arg.annotation is not None and self._anno_is_namespace(
                        arg.annotation
                    ):
                        ns_names.add(arg.arg)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr == "parse_known_args":
                    return []
                if attr == "add_argument" and node.args:
                    dest_pair = _argparse_dest(node)
                    if dest_pair is not None:
                        add_calls.append(
                            (dest_pair[0], dest_pair[1], node.lineno, node.col_offset)
                        )

        prev = -1
        while len(ns_names) != prev:
            prev = len(ns_names)
            for tgt, srcs in alias_sources.items():
                if tgt not in ns_names and srcs & ns_names:
                    ns_names.add(tgt)

        if not add_calls or not ns_names:
            return []

        ns_attrs: set[str] = set()
        for node in ast.walk(tree):
            if self._dynamic_namespace_access(node, ns_names):
                return []
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in ns_names
            ):
                ns_attrs.add(node.attr)

        collected = {d for d, _, _, _ in add_calls}
        if not (collected & ns_attrs):
            return []

        out: list[Finding] = []
        seen: set[str] = set()
        for dest, label, line, col in add_calls:
            if dest in ns_attrs or dest in seen:
                continue
            seen.add(dest)
            out.append(
                Finding(
                    path,
                    line,
                    col,
                    self.code,
                    f"argparse option {label!r} (dest {dest!r}) is parsed but its "
                    "value is never read; the flag is silently ignored",
                )
            )
        return out


# --------------------------------------------------------------------------- #
# AB005 — `not A and B or C` precedence (and binds tighter than or)
# Origin: alexanderlukanin13/coolname PR #34
# Provenance: PR #34 open; bug on master (7f895eed330e) = __nocheck precedence.
# --------------------------------------------------------------------------- #
class NotAndInOr:
    """Advisory: ``not A and B or C`` precedence ambiguity."""

    code = "AB005"
    name = "not-and-in-or-precedence"
    tier = PEDANTIC

    @staticmethod
    def _and_chain_has_not(node: ast.BoolOp) -> bool:
        return isinstance(node.op, ast.And) and any(
            isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not)
            for v in node.values
        )

    @staticmethod
    def _chain_is_parenthesized(
        node: ast.expr, tokens: list[tokenize.TokenInfo]
    ) -> bool:
        """Whether ``node``'s source span is wrapped in a matching ``(...)`` pair.

        ``ast.parse`` discards grouping parentheses, so ``(not a and b) or c``
        and the unparenthesized bug parse to the *same* tree. Wrapping parens
        signal "I scoped this on purpose", at which point the precedence the
        rule warns about is no longer ambiguous, so we suppress.

        Working in token space (comments/layout already stripped), find the
        node's first and last significant tokens and check the ones immediately
        around them: if they are ``(`` and ``)``, the node is parenthesized.
        Only a pair wrapping *this* node suppresses: ``(not a) and b`` scopes
        the ``not`` to ``a`` alone and the trailing ``or`` still escapes, so it
        stays a real finding.
        """
        if (
            getattr(node, "end_lineno", None) is None
            or getattr(node, "end_col_offset", None) is None
        ):
            return False
        start = (node.lineno, node.col_offset)
        end = (node.end_lineno, node.end_col_offset)
        first = last = None
        for idx, tok in enumerate(tokens):
            if first is None and tok.start == start:
                first = idx
            if tok.end == end and first is not None:
                last = idx
                break
        if first is None or last is None:
            return False
        left = tokens[first - 1] if first > 0 else None
        right = tokens[last + 1] if last + 1 < len(tokens) else None
        return (
            left is not None
            and left.type == tokenize.OP
            and left.string == "("
            and right is not None
            and right.type == tokenize.OP
            and right.string == ")"
        )

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        out: list[Finding] = []
        tokens = _significant_tokens(source) if source is not None else None
        for node in ast.walk(tree):
            if not isinstance(node, ast.BoolOp) or not isinstance(node.op, ast.Or):
                continue
            for val in node.values:
                if not isinstance(val, ast.BoolOp) or not self._and_chain_has_not(val):
                    continue
                if tokens is not None and self._chain_is_parenthesized(val, tokens):
                    continue  # author disambiguated with parens -- suppress
                out.append(
                    Finding(
                        path,
                        val.lineno,
                        val.col_offset,
                        self.code,
                        "advisory: `not A and B or C` -- `and` binds tighter than "
                        "`or`, so the leading `not A and` guards only B, not the "
                        "trailing `or` branches; review whether the guard should "
                        "cover all (write `not A and (B or C)`)",
                    )
                )
                break  # one finding per `or` chain
        return out


# --------------------------------------------------------------------------- #
# AB006 — radix/length derived from the original param after an override guard
# Origin: skorokithakis/shortuuid PR #115
# Provenance: fix merged in #115 (496cddf186b6); bug = alpha_len = len(alphabet)
# even though alphabet_index (the override) was the documented source of truth.
# --------------------------------------------------------------------------- #
class RadixFromSourceNotOverride:
    """``len(<P>)`` after an ``if <P>_index is None:`` override guard.

    The override idiom -- ``def f(x, x_index=None): if x_index is None:
    x_index = ...`` -- promises the caller that passing ``x_index`` makes
    ``x`` irrelevant. Taking ``len(x)`` afterwards (for a radix, capacity,
    or count) silently breaks that promise: the derived value still tracks
    the stale ``x``. shortuuid's ``string_to_int`` shipped exactly this bug
    -- ``alpha_len = len(alphabet)`` instead of ``len(alphabet_index)`` --
    so every call that supplied a precomputed index decoded wrong numbers.
    """

    code = "AB006"
    name = "radix-from-source-not-override"
    tier = DEFAULT

    @staticmethod
    def _override_pairs(args: list[ast.arg] | tuple[ast.arg, ...]) -> set[str]:
        """Param names ``P`` for which a companion ``P_index`` param exists."""
        names = {a.arg for a in args}
        return {a.arg for a in args if a.arg + "_index" in names}

    @staticmethod
    def _has_none_guard(fn: ast.FunctionDef | ast.AsyncFunctionDef, base: str) -> bool:
        idx = base + "_index"
        for node in ast.walk(fn):
            if not isinstance(node, ast.If):
                continue
            test = node.test
            if not isinstance(test, ast.Compare):
                continue
            if not isinstance(test.left, ast.Name) or test.left.id != idx:
                continue
            if not any(isinstance(op, ast.Is) for op in test.ops):
                continue
            if not test.comparators:
                continue
            cmp = test.comparators[0]
            if isinstance(cmp, ast.Constant) and cmp.value is None:
                return True
        return False

    @staticmethod
    def _len_of(fn: ast.AST, name: str) -> bool:
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "len"
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == name
            ):
                return True
        return False

    @staticmethod
    def _len_flows_into_arithmetic(fn: ast.AST, base: str) -> bool:
        """Whether ``len(base)`` (directly or via a single-hop alias) appears
        as a multiplicand in the function body -- the radix-arithmetic signal.

        shortuuid's bug class is ``alpha_len = len(alphabet); ... * alpha_len``:
        the length derived from the stale source becomes the radix of a
        positional-notation multiply. A ``len(base)`` that only appears in an
        error message, log line, or string interpolation does not flow into
        arithmetic and is not this bug class.
        """
        aliases: set[str] = {base}
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "len"
                and len(node.value.args) == 1
                and isinstance(node.value.args[0], ast.Name)
                and node.value.args[0].id == base
            ):
                aliases.add(node.targets[0].id)
        for node in ast.walk(fn):
            if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Mult):
                continue
            for side in (node.left, node.right):
                if isinstance(side, ast.Name) and side.id in aliases:
                    return True
                if (
                    isinstance(side, ast.Call)
                    and isinstance(side.func, ast.Name)
                    and side.func.id == "len"
                    and len(side.args) == 1
                    and isinstance(side.args[0], ast.Name)
                    and side.args[0].id == base
                ):
                    return True
        return False

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        out: list[Finding] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            args = node.args
            all_args = (*args.posonlyargs, *args.args, *args.kwonlyargs)
            bases = self._override_pairs(all_args)
            for base in bases:
                if not self._has_none_guard(node, base):
                    continue
                # Fixed shape derives the length from the override, not the
                # original -- if len(<base>_index) appears, the author wired
                # the override through and there is no bug.
                if self._len_of(node, base + "_index"):
                    continue
                # The bug class is radix/length flowing into arithmetic -- a
                # bare ``len(base)`` in an error message or log line does not
                # reach a multiplicand and is not the shortuuid failure mode.
                if not self._len_flows_into_arithmetic(node, base):
                    continue
                idx = base + "_index"
                out.append(
                    Finding(
                        path,
                        node.lineno,
                        node.col_offset,
                        self.code,
                        f"len({base!r}) is derived from the original parameter "
                        f"even though {idx!r} is the documented override "
                        f"(see the `if {idx} is None:` guard); use "
                        f"len({idx!r}) or the radix/length will track the "
                        "stale source",
                    )
                )
        return out


# --------------------------------------------------------------------------- #
# AB007 — log-derived exponent + rounded mantissa, no carry-guard  (PEDANTIC)
# Origin: python-humanize/humanize PR #329
# Provenance: fix merged in #329 (823ad6096e1e); bug = naturalsize() chose the
# SI suffix from the unrounded byte count, then %.1f rounded 999.999 up to
# 1000.0 and the value rendered as "1000.0 kB" instead of "1.0 MB".
# --------------------------------------------------------------------------- #
class LogExpRoundedMantissaNoCarry:
    """``exp = int(log(x, base))`` then ``x / base**exp`` formatted, no carry.

    When the exponent is chosen from the unrounded value and the mantissa is
    formatted with rounding afterwards, the rounded mantissa can reach exactly
    ``base`` (e.g. 999.999 -> "1000.0"). Without a carry-guard that bumps the
    exponent when the mantissa overflows, the output renders as
    "1000.0 <unit>" instead of rolling into "1.0 <next-unit>". This is the
    naturalsize() class of bug -- any log-based humanizer without a carry step
    ships it.
    """

    code = "AB007"
    name = "log-exp-rounded-mantissa-no-carry"
    tier = PEDANTIC

    @staticmethod
    def _int_func(node: ast.Call) -> str | None:
        f = node.func
        if isinstance(f, ast.Name):
            return f.id
        if isinstance(f, ast.Attribute):
            return f.attr
        return None

    @classmethod
    def _log_call_args(cls, inner: ast.expr) -> tuple[str, str] | None:
        """Extract (x_src, base_src) from a ``log(x, base)`` call, possibly
        wrapped in ``min(...)`` / ``max(...)`` -- both forms appear in
        humanize's naturalsize and its derivatives."""
        if not isinstance(inner, ast.Call):
            return None
        fn = cls._int_func(inner)
        if fn in ("min", "max"):
            for arg in inner.args:
                rec = cls._log_call_args(arg)
                if rec is not None:
                    return rec
            return None
        if fn != "log":
            return None
        if len(inner.args) != 2:
            return None
        return ast.unparse(inner.args[0]), ast.unparse(inner.args[1])

    @classmethod
    def _exp_assignment(cls, fn: ast.AST) -> list[tuple[str, str, str, int, int]]:
        """Find ``<exp> = int(log(x, base))`` [-ish] assignments in ``fn``.

        Returns ``(exp_name, x_src, base_src, lineno, col)`` tuples.
        """
        hits: list[tuple[str, str, str, int, int]] = []
        for node in ast.walk(fn):
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            tgt = node.targets[0]
            if not isinstance(tgt, ast.Name):
                continue
            if not isinstance(node.value, ast.Call):
                continue
            if cls._int_func(node.value) != "int":
                continue
            if not node.value.args:
                continue
            log_args = cls._log_call_args(node.value.args[0])
            if log_args is None:
                continue
            x_src, base_src = log_args
            hits.append((tgt.id, x_src, base_src, node.lineno, node.col_offset))
        return hits

    @staticmethod
    def _exp_used_in_pow(fn: ast.AST, exp_name: str, base_src: str) -> bool:
        for node in ast.walk(fn):
            if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Pow):
                continue
            if ast.unparse(node.right) == exp_name and (
                ast.unparse(node.left) == base_src
                or ast.unparse(node.right) == base_src
            ):
                return True
        return False

    @staticmethod
    def _has_carry_guard(fn: ast.AST, exp_name: str) -> bool:
        """A carry-guard bumps the exponent after the format step.

        humanize's fix is ``if ... >= base: exp += 1``. The discriminator is an
        increment of ``exp``: either in-place (``AugAssign(Add)``) or a plain
        re-assignment ``exp = exp + <delta>`` whose right-hand side is a
        ``BinOp(Add)`` with ``exp`` as one operand. Either form's presence
        means the author handled the rollover and the rule must stay silent.
        """
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.AugAssign)
                and isinstance(node.op, ast.Add)
                and isinstance(node.target, ast.Name)
                and node.target.id == exp_name
            ):
                return True
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == exp_name
                and isinstance(node.value, ast.BinOp)
                and isinstance(node.value.op, ast.Add)
                and (
                    (
                        isinstance(node.value.left, ast.Name)
                        and node.value.left.id == exp_name
                    )
                    or (
                        isinstance(node.value.right, ast.Name)
                        and node.value.right.id == exp_name
                    )
                )
            ):
                return True
        return False

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        out: list[Finding] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for exp_name, _x_src, base_src, line, col in self._exp_assignment(node):
                if self._has_carry_guard(node, exp_name):
                    continue
                if not self._exp_used_in_pow(node, exp_name, base_src):
                    continue
                out.append(
                    Finding(
                        path,
                        line,
                        col,
                        self.code,
                        f"`{exp_name} = int(log(..., {base_src}))` selects the "
                        f"magnitude from the unrounded value; formatting "
                        f"`{base_src} ** {exp_name}`'s mantissa with rounding "
                        "can roll it up to the base (e.g. 999.999 -> '1000.0'). "
                        "Add a carry-guard that bumps the exponent when the "
                        "rounded mantissa reaches the base",
                    )
                )
                break  # one finding per function
        return out


# --------------------------------------------------------------------------- #
# AB008 — magnitude-binning loop breaks on `<=` at the boundary  (PEDANTIC)
# Origin: mahmoud/boltons PR #403
# Provenance: fix merged in #403 (766b5547392f); bug = bytes2human used
# `if abs_bytes <= next_size: break`, which keeps an exact power of 1024 in the
# smaller bin, so bytes2human(1024) rendered as '1024B' instead of '1K'.
# --------------------------------------------------------------------------- #
class MagnitudeBinInclusiveBoundary:
    """Consecutive-bin loop with an inclusive ``<=`` boundary break.

    Walking sorted ``((size, symbol), (next_size, next_symbol))`` ranges and
    breaking on ``value <= next_size`` includes the exact boundary in the
    smaller bin -- an off-by-one that surfaces at exact powers (1024,
    1_000_000, ...). The boundary belongs to the LARGER bin, so the break
    must be ``< next_size``. The consecutive-pairs unpacking is the scope
    guard: it signals "walking bins in order", at which point the inclusive
    break is the bug class.
    """

    code = "AB008"
    name = "magnitude-bin-inclusive-boundary-break"
    tier = PEDANTIC

    @staticmethod
    def _is_consecutive_pairs(target: ast.expr) -> bool:
        """``(a, b), (c, d)`` -- a tuple of two tuples."""
        return (
            isinstance(target, ast.Tuple)
            and len(target.elts) == 2
            and all(isinstance(e, ast.Tuple) for e in target.elts)
        )

    @staticmethod
    def _if_breaks_on_lte(for_node: ast.For) -> ast.If | None:
        for stmt in for_node.body:
            if not isinstance(stmt, ast.If):
                continue
            test = stmt.test
            if not isinstance(test, ast.Compare):
                continue
            if not any(isinstance(op, ast.LtE) for op in test.ops):
                continue
            if any(isinstance(s, ast.Break) for s in stmt.body):
                return stmt
        return None

    def check(
        self, tree: ast.AST, path: str, source: str | None = None
    ) -> list[Finding]:
        out: list[Finding] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.For):
                continue
            if not self._is_consecutive_pairs(node.target):
                continue
            iff = self._if_breaks_on_lte(node)
            if iff is None:
                continue
            out.append(
                Finding(
                    path,
                    iff.lineno,
                    iff.col_offset,
                    self.code,
                    "magnitude-binning loop breaks on `<=` against the next "
                    "bin's lower bound; the exact boundary belongs to the "
                    "larger unit (e.g. 1024 bytes -> '1K', not '1024B'). Use "
                    "`< next_size` so the boundary rolls over",
                )
            )
        return out


CHECKERS: list[Checker] = [
    ReplaceToEmptyPrefix(),
    SplitSingleSpace(),
    NegativeIndexNoGuard(),
    ArgparseDeadDest(),
    NotAndInOr(),
    RadixFromSourceNotOverride(),
    LogExpRoundedMantissaNoCarry(),
    MagnitudeBinInclusiveBoundary(),
]


def select_checkers(
    *, pedantic: bool = False, codes: set[str] | None = None
) -> list[Checker]:
    """Return the active checkers. ``codes`` overrides the tier filter."""
    if codes is not None:
        return [c for c in CHECKERS if c.code in codes]
    return [c for c in CHECKERS if c.tier == DEFAULT or pedantic]
