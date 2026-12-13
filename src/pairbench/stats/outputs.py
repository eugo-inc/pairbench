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
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

OutputRule = Literal["exact", "numeric", "tokens"]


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
