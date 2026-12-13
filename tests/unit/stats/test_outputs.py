# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Whether two sides gave the same outputs: known answers, as constants."""

from __future__ import annotations

import math

import pytest

from pairbench.stats.outputs import (
    OutputCheck,
    exact_outputs,
    numeric_outputs,
    token_outputs,
)

# --- exact -----------------------------------------------------------------


def test_equal_texts_pass() -> None:
    check = exact_outputs("the made-up answer", "the made-up answer")
    assert check == OutputCheck(
        rule="exact",
        passed=True,
        compared=18,
        agreed=18,
        first_difference=None,
        reason=None,
    )
    assert check.share == 1.0


def test_texts_that_differ_name_the_first_place() -> None:
    check = exact_outputs("abcdef", "abcXef")
    assert check.passed is False
    assert check.first_difference == 3
    assert check.agreed == 3
    assert check.compared == 6
    assert check.reason == "outputs_differ"


def test_a_text_that_starts_the_other_differs_at_its_end() -> None:
    check = exact_outputs(b"abc", b"abcd")
    assert check.passed is False
    assert check.first_difference == 3
    assert check.compared == 4
    assert check.agreed == 3


def test_two_empty_outputs_pass() -> None:
    check = exact_outputs("", "")
    assert check.passed is True
    assert check.compared == 0
    assert check.share == 1.0


def test_a_text_and_bytes_are_refused() -> None:
    with pytest.raises(ValueError, match="two texts or two byte strings"):
        exact_outputs("abc", b"abc")


# --- numeric ---------------------------------------------------------------


def test_numbers_within_the_relative_tolerance_pass() -> None:
    check = numeric_outputs([1.0, 2.0, 4.0], [1.0005, 2.0, 3.999], rel_tol=1e-3)
    assert check.passed is True
    assert check.agreed == 3
    assert check.first_difference is None
    assert check.max_abs_error == pytest.approx(0.001)
    assert check.max_rel_error == pytest.approx(0.0005 / 1.0005)


def test_a_number_outside_the_tolerance_is_named() -> None:
    check = numeric_outputs([1.0, 2.0, 4.0], [1.0, 2.5, 4.0], rel_tol=1e-3)
    assert check.passed is False
    assert check.first_difference == 1
    assert check.agreed == 2
    assert check.reason == "outside_tolerance"
    assert check.max_abs_error == pytest.approx(0.5)
    assert check.max_rel_error == pytest.approx(0.2)


def test_the_absolute_tolerance_covers_values_near_zero() -> None:
    assert numeric_outputs([0.0], [1e-7], rel_tol=0.0, abs_tol=1e-6).passed is True
    assert numeric_outputs([0.0], [1e-7], rel_tol=1e-3).passed is False


def test_the_default_tolerance_is_tight() -> None:
    assert numeric_outputs([0.1 + 0.2], [0.3]).passed is True
    assert numeric_outputs([1.0], [1.000001]).passed is False


def test_nan_agrees_with_nothing_and_an_infinity_with_itself() -> None:
    nan_check = numeric_outputs([math.nan], [math.nan], rel_tol=1.0)
    assert nan_check.passed is False
    assert nan_check.max_abs_error is None
    assert numeric_outputs([math.inf], [math.inf]).passed is True
    assert numeric_outputs([math.inf], [-math.inf], rel_tol=1.0).passed is False


def test_two_zeros_have_no_relative_error() -> None:
    check = numeric_outputs([0.0], [0.0])
    assert check.passed is True
    assert check.max_rel_error == 0.0


def test_lists_of_different_lengths_fail_and_compare_nothing() -> None:
    check = numeric_outputs([1.0, 2.0], [1.0])
    assert check.passed is False
    assert check.reason == "lengths_differ"
    assert check.compared == 0
    assert check.first_difference is None


@pytest.mark.parametrize("bad", [-1e-3, math.nan, math.inf, True, "0.1"])
def test_a_tolerance_that_is_not_a_number_of_zero_or_more_is_refused(bad: object) -> None:
    with pytest.raises(ValueError, match="rel_tol is a number of zero or more"):
        numeric_outputs([1.0], [1.0], rel_tol=bad)  # type: ignore[arg-type]


# --- tokens ----------------------------------------------------------------


def test_tokens_that_agree_at_every_position_pass() -> None:
    check = token_outputs([5, 9, 2, 7], [5, 9, 2, 7, 1], positions=4)
    assert check.passed is True
    assert check.agreed == 4
    assert check.first_difference is None
    assert check.reason is None


def test_one_token_that_differs_fails_the_default_share() -> None:
    check = token_outputs([5, 9, 2, 7], [5, 9, 3, 7], positions=4)
    assert check.passed is False
    assert check.first_difference == 2
    assert check.agreed == 3
    assert check.share == 0.75
    assert check.reason == "too_few_tokens_agree"


def test_a_lower_share_lets_some_positions_differ() -> None:
    baseline = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    subject = [1, 2, 3, 4, 5, 6, 7, 8, 0, 0]
    assert token_outputs(baseline, subject, positions=10, min_share=0.8).passed is True
    assert token_outputs(baseline, subject, positions=10, min_share=0.9).passed is False
    check = token_outputs(baseline, subject, positions=10, min_share=0.8)
    assert check.first_difference == 8


def test_a_sequence_that_stops_short_disagrees_at_the_missing_places() -> None:
    check = token_outputs([1, 2, 3, 4], [1, 2], positions=4)
    assert check.passed is False
    assert check.agreed == 2
    assert check.first_difference == 2
    assert check.compared == 4


def test_only_the_first_positions_count() -> None:
    check = token_outputs([1, 2, 3, 4], [1, 2, 9, 9], positions=2)
    assert check.passed is True
    assert check.compared == 2


@pytest.mark.parametrize("bad", [0, -1, True, 2.0])
def test_positions_must_be_a_whole_number_of_one_or_more(bad: object) -> None:
    with pytest.raises(ValueError, match="positions is a whole number of one or more"):
        token_outputs([1], [1], positions=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-0.1, 1.5, math.nan])
def test_min_share_must_lie_between_zero_and_one(bad: float) -> None:
    with pytest.raises(ValueError, match="min_share"):
        token_outputs([1], [1], positions=1, min_share=bad)


# --- the JSON form -----------------------------------------------------------


def test_the_json_form_holds_every_field_and_the_share() -> None:
    check = token_outputs([1, 2, 3, 4], [1, 2, 3, 0], positions=4, min_share=0.75)
    assert check.to_json() == {
        "rule": "tokens",
        "passed": True,
        "compared": 4,
        "agreed": 3,
        "share": 0.75,
        "first_difference": 3,
        "reason": None,
        "max_abs_error": None,
        "max_rel_error": None,
    }
