# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Whether two sides gave the same outputs: exact, within a tolerance, or token by token.

A side that is faster but answers differently has not been compared with the
baseline on the same work. These checks take the outputs of the baseline and
of a subject, as values a caller has already read, and say whether they agree
under a stated rule. They read no file and start no process.

Three rules:

- ``exact_outputs(baseline, subject)``: the two texts or byte strings are
  equal;
- ``numeric_outputs(baseline, subject, rel_tol=..., abs_tol=...)``: two lists
  of numbers have the same length and each pair lies within the tolerance,
  ``abs(a - b) <= max(rel_tol * max(abs(a), abs(b)), abs_tol)``, the rule of
  ``math.isclose``;
- ``token_outputs(baseline, subject, positions=N, min_share=...)``: two
  sequences of token ids are compared at their first ``N`` positions, and the
  share of positions that hold the same token must reach ``min_share``.

Each returns an ``OutputCheck`` that states the rule, the result and where the
outputs first differ, so a report can show it beside the speed.

A run and ``pairbench outputs`` read the outputs from text: ``launch_outputs``
takes the part of a launch's standard output the check reads, and
``check_texts`` reads two such texts as the rule's values and checks them,
failing with the reason ``outputs_unreadable`` when a text does not read as
the rule's numbers. Both check through ``check_kept``, which adds what the
bytes say: outputs whose bytes differ never agree under ``exact``, the same
bytes always agree, and two outputs that hold nothing to compare are not
compared.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Literal

OutputRule = Literal["exact", "numeric", "tokens"]

VALUE_PREFIX: Final = b"::pairbench::"
"""The start of a line of values a workload prints for the ``lines`` driver."""

OUTPUT_MARK: Final = b"::pairbench-output::"
"""The start of a line whose rest is part of the outputs under ``outputs.source = "marked"``."""

BYTE_ORDER_MARK: Final = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class OutputCheck:
    """The result of comparing a subject's outputs with the baseline's.

    ``compared`` counts the units compared: characters or bytes for
    ``exact``, numbers for ``numeric``, positions for ``tokens``. ``agreed``
    counts those that agree. ``first_difference`` is the index of the first
    unit that differs, or ``None`` when none does. ``reason`` names why the
    check failed, or is ``None`` when it passed. ``max_abs_error`` and
    ``max_rel_error`` are set by ``numeric`` only, over the pairs of finite
    numbers.
    """

    rule: OutputRule
    passed: bool
    compared: int
    agreed: int
    first_difference: int | None
    reason: str | None
    max_abs_error: float | None = None
    max_rel_error: float | None = None

    @property
    def share(self) -> float:
        """The share of compared units that agree; 1.0 when nothing was compared."""
        return 1.0 if self.compared == 0 else self.agreed / self.compared

    def to_json(self) -> dict[str, Any]:
        """Return the check as a JSON-ready mapping."""
        return {
            "rule": self.rule,
            "passed": self.passed,
            "compared": self.compared,
            "agreed": self.agreed,
            "share": self.share,
            "first_difference": self.first_difference,
            "reason": self.reason,
            "max_abs_error": self.max_abs_error,
            "max_rel_error": self.max_rel_error,
        }


def _tolerance(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} is a number of zero or more: {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} is a number of zero or more: {value!r}")
    return number


def exact_outputs(baseline: str | bytes, subject: str | bytes) -> OutputCheck:
    """Return whether two outputs are equal, character by character or byte by byte.

    A text and a byte string are never equal: decode the bytes first.
    ``first_difference`` is the first index at which they differ, or the
    length of the shorter one when it is the start of the longer one.
    """
    if isinstance(baseline, str) != isinstance(subject, str):
        raise ValueError("compare two texts or two byte strings, not one of each")
    common = min(len(baseline), len(subject))
    first: int | None = None
    for i in range(common):
        if baseline[i] != subject[i]:
            first = i
            break
    if first is None and len(baseline) != len(subject):
        first = common
    compared = max(len(baseline), len(subject))
    agreed = compared if first is None else first
    return OutputCheck(
        rule="exact",
        passed=first is None,
        compared=compared,
        agreed=agreed,
        first_difference=first,
        reason=None if first is None else "outputs_differ",
    )


def _close(a: float, b: float, rel_tol: float, abs_tol: float) -> bool:
    if math.isnan(a) or math.isnan(b):
        return False
    if math.isinf(a) or math.isinf(b):
        return a == b
    return abs(a - b) <= max(rel_tol * max(abs(a), abs(b)), abs_tol)


def numeric_outputs(
    baseline: Sequence[float],
    subject: Sequence[float],
    *,
    rel_tol: float = 1e-9,
    abs_tol: float = 0.0,
) -> OutputCheck:
    """Return whether two lists of numbers agree within a tolerance.

    Each pair agrees when ``abs(a - b) <= max(rel_tol * max(abs(a), abs(b)),
    abs_tol)``. A NaN agrees with nothing, itself included; an infinity agrees
    only with the same infinity. Lists of different lengths fail with the
    reason ``lengths_differ`` and compare nothing. ``max_abs_error`` and
    ``max_rel_error`` are taken over the pairs of finite numbers; the relative
    error of a pair is its absolute error over the larger magnitude, and 0.0
    when both are zero.
    """
    rel = _tolerance(rel_tol, "rel_tol")
    absolute = _tolerance(abs_tol, "abs_tol")
    if len(baseline) != len(subject):
        return OutputCheck(
            rule="numeric",
            passed=False,
            compared=0,
            agreed=0,
            first_difference=None,
            reason="lengths_differ",
        )
    agreed = 0
    first: int | None = None
    max_abs: float | None = None
    max_rel: float | None = None
    for i, (a_raw, b_raw) in enumerate(zip(baseline, subject, strict=True)):
        a, b = float(a_raw), float(b_raw)
        if _close(a, b, rel, absolute):
            agreed += 1
        elif first is None:
            first = i
        if math.isfinite(a) and math.isfinite(b):
            error = abs(a - b)
            scale = max(abs(a), abs(b))
            relative = 0.0 if scale == 0 else error / scale
            max_abs = error if max_abs is None else max(max_abs, error)
            max_rel = relative if max_rel is None else max(max_rel, relative)
    return OutputCheck(
        rule="numeric",
        passed=first is None,
        compared=len(baseline),
        agreed=agreed,
        first_difference=first,
        reason=None if first is None else "outside_tolerance",
        max_abs_error=max_abs,
        max_rel_error=max_rel,
    )


def token_outputs(
    baseline: Sequence[int],
    subject: Sequence[int],
    *,
    positions: int,
    min_share: float = 1.0,
) -> OutputCheck:
    """Return whether two token sequences agree at their first ``positions`` places.

    Every one of the ``positions`` places is compared: a place that one
    sequence does not reach counts as a disagreement. The check passes when
    the share of agreeing places is at least ``min_share``; the default, 1.0,
    asks for every place to agree.

    When both sides generate freely, each place after the first difference
    follows a different text, so only the places before ``first_difference``
    compare like with like. Give the subject the baseline's tokens as its
    input, and compare the token it predicts at each place, when later places
    should count too.
    """
    if isinstance(positions, bool) or not isinstance(positions, int) or positions < 1:
        raise ValueError(f"positions is a whole number of one or more: {positions!r}")
    share = _tolerance(min_share, "min_share")
    if share > 1:
        raise ValueError(f"min_share lies between 0 and 1: {min_share!r}")
    agreed = 0
    first: int | None = None
    for i in range(positions):
        same = i < len(baseline) and i < len(subject) and baseline[i] == subject[i]
        if same:
            agreed += 1
        elif first is None:
            first = i
    passed = agreed / positions >= share
    return OutputCheck(
        rule="tokens",
        passed=passed,
        compared=positions,
        agreed=agreed,
        first_difference=first,
        reason=None if passed else "too_few_tokens_agree",
    )


def launch_outputs(stdout: bytes, source: Literal["stdout", "marked"]) -> bytes:
    """Return the outputs of a launch from its standard output.

    Under ``stdout`` they are the standard output without the lines that
    start with ``::pairbench::``, the values a workload prints for the
    ``lines`` driver, which change from launch to launch; an output without
    such lines is kept as it is. Under ``marked`` they are the rest of each
    line that starts with ``::pairbench-output::``, joined by newlines. A
    byte order mark at the start is no part of the first line.
    """
    data = stdout.removeprefix(BYTE_ORDER_MARK)
    lines = data.split(b"\n")
    if source == "marked":
        return b"\n".join(
            line[len(OUTPUT_MARK) :] for line in lines if line.startswith(OUTPUT_MARK)
        )
    if source != "stdout":
        raise ValueError(f"source is 'stdout' or 'marked': {source!r}")
    return b"\n".join(line for line in lines if not line.startswith(VALUE_PREFIX))


def read_numbers(text: str) -> list[float]:
    """Read a text as numbers separated by white space; raise ``ValueError`` naming the first
    word that is not a number."""
    out: list[float] = []
    for i, word in enumerate(text.split()):
        try:
            out.append(float(word))
        except ValueError:
            raise ValueError(f"word {i} is not a number: {word[:40]!r}") from None
    return out


def read_tokens(text: str) -> list[int]:
    """Read a text as whole numbers separated by white space, such as token ids; raise
    ``ValueError`` naming the first word that is not a whole number."""
    out: list[int] = []
    for i, word in enumerate(text.split()):
        if not word.lstrip("+-").isdecimal() or not word.isascii():
            raise ValueError(f"word {i} is not a whole number: {word[:40]!r}")
        out.append(int(word))
    return out


def _unreadable(rule: OutputRule) -> OutputCheck:
    return OutputCheck(
        rule=rule,
        passed=False,
        compared=0,
        agreed=0,
        first_difference=None,
        reason="outputs_unreadable",
    )


def check_texts(
    baseline: str,
    subject: str,
    *,
    rule: OutputRule,
    rel_tol: float = 1e-9,
    abs_tol: float = 0.0,
    positions: int | None = None,
    min_share: float = 1.0,
) -> OutputCheck:
    """Check two outputs given as text under ``rule``.

    ``exact`` compares the texts. ``numeric`` reads each as numbers
    separated by white space (``read_numbers``) and ``tokens`` as whole
    numbers (``read_tokens``); a text that does not read so fails with the
    reason ``outputs_unreadable``. ``positions`` of ``None`` compares every
    place of the longer token list, and two empty lists agree.
    """
    if rule == "exact":
        return exact_outputs(baseline, subject)
    if rule == "numeric":
        rel = _tolerance(rel_tol, "rel_tol")
        absolute = _tolerance(abs_tol, "abs_tol")
        try:
            a, b = read_numbers(baseline), read_numbers(subject)
        except ValueError:
            return _unreadable(rule)
        return numeric_outputs(a, b, rel_tol=rel, abs_tol=absolute)
    if rule == "tokens":
        try:
            x, y = read_tokens(baseline), read_tokens(subject)
        except ValueError:
            return _unreadable(rule)
        places = positions if positions is not None else max(len(x), len(y))
        if places == 0:
            return OutputCheck(
                rule="tokens",
                passed=True,
                compared=0,
                agreed=0,
                first_difference=None,
                reason=None,
            )
        return token_outputs(x, y, positions=places, min_share=min_share)
    raise ValueError(f"rule is 'exact', 'numeric' or 'tokens': {rule!r}")


def holds_nothing(rule: OutputRule, text: str) -> bool:
    """Whether an output holds nothing the rule compares: no character under ``exact``, and no
    word under ``numeric`` and ``tokens``."""
    return text == "" if rule == "exact" else not text.split()


def check_kept(
    baseline: tuple[str | None, str],
    subject: tuple[str | None, str],
    *,
    rule: OutputRule,
    rel_tol: float = 1e-9,
    abs_tol: float = 0.0,
    positions: int | None = None,
    min_share: float = 1.0,
) -> OutputCheck | None:
    """Check two outputs as a run keeps them, each its text and the SHA-256 of its bytes.

    A text of ``None`` is an output kept by its hash alone, which only
    ``exact`` compares (``check_hashes``). Otherwise the texts are checked by
    ``check_texts`` and the bytes decide two cases the texts cannot: under
    ``exact``, outputs whose bytes differ do not agree, also where they read
    as one text because they are not UTF-8; under every rule, the same bytes
    agree, also where they do not read as the rule's numbers. Return ``None``
    when the rule cannot compare the two: by hash under ``numeric`` or
    ``tokens``, or when both outputs hold nothing to compare
    (``holds_nothing``), such as a workload that printed no marked line.
    """
    (baseline_text, baseline_sha256), (subject_text, subject_sha256) = baseline, subject
    if baseline_text is None or subject_text is None:
        return check_hashes(rule, baseline_sha256, subject_sha256)
    if holds_nothing(rule, baseline_text) and holds_nothing(rule, subject_text):
        return None
    check = check_texts(
        baseline_text,
        subject_text,
        rule=rule,
        rel_tol=rel_tol,
        abs_tol=abs_tol,
        positions=positions,
        min_share=min_share,
    )
    same = baseline_sha256 == subject_sha256
    if rule == "exact" and check.passed and not same:
        # Two outputs whose bytes differ only where they are not UTF-8 read as one text.
        return replace(check, passed=False, reason="outputs_differ")
    if not check.passed and same:
        # The same bytes are the same outputs, also where they do not read as the rule's
        # numbers or hold a NaN, which agrees with no number.
        return replace(
            check, passed=True, agreed=check.compared, first_difference=None, reason=None
        )
    return check


def check_hashes(rule: OutputRule, baseline_sha256: str, subject_sha256: str) -> OutputCheck | None:
    """Check two outputs that are known only by their SHA-256, or ``None`` when the rule cannot.

    Only ``exact`` can: equal hashes are equal outputs. Nothing is counted,
    and a difference has no first place.
    """
    if rule != "exact":
        return None
    same = baseline_sha256 == subject_sha256
    return OutputCheck(
        rule="exact",
        passed=same,
        compared=0,
        agreed=0,
        first_difference=None,
        reason=None if same else "outputs_differ",
    )
