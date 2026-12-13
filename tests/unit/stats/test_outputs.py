# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Whether two sides gave the same outputs: known answers, as constants."""

from __future__ import annotations

import math

import pytest

from pairbench.stats.outputs import (
    OutputCheck,
    check_hashes,
    check_texts,
    exact_outputs,
    launch_outputs,
    numeric_outputs,
    read_numbers,
    read_tokens,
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


# --- reading the outputs of a launch -----------------------------------------


def test_the_standard_output_without_the_value_lines_is_the_outputs() -> None:
    stdout = b'\xef\xbb\xbfanswer 42\n::pairbench:: {"case": "a", "value": 1}\nmore\n'
    assert launch_outputs(stdout, "stdout") == b"answer 42\nmore\n"


def test_a_standard_output_without_value_lines_is_kept_as_it_is() -> None:
    assert launch_outputs(b"a\r\nb", "stdout") == b"a\r\nb"


def test_marked_outputs_are_the_rest_of_each_marked_line() -> None:
    stdout = b"noise\n::pairbench-output::1 2\n::pairbench:: {}\n::pairbench-output:: 3\n"
    assert launch_outputs(stdout, "marked") == b"1 2\n 3"
    assert launch_outputs(b"no marked line\n", "marked") == b""


def test_an_unknown_source_is_refused() -> None:
    with pytest.raises(ValueError, match="source is 'stdout' or 'marked'"):
        launch_outputs(b"", "file")  # type: ignore[arg-type]


def test_numbers_and_tokens_are_read_from_white_space() -> None:
    read = read_numbers(" 1 2.5\n-3e2\tnan ")
    assert read[:3] == [1.0, 2.5, -300.0]
    assert len(read) == 4 and math.isnan(read[3])
    assert read_tokens("101 -2 +3\n") == [101, -2, 3]
    with pytest.raises(ValueError, match="word 1 is not a number: 'x'"):
        read_numbers("1 x")
    with pytest.raises(ValueError, match=r"word 0 is not a whole number: '1\.5'"):
        read_tokens("1.5")
    with pytest.raises(ValueError, match="word 0 is not a whole number"):
        read_tokens(chr(0x661))


def test_texts_are_checked_under_each_rule() -> None:
    assert check_texts("a b", "a b", rule="exact").passed is True
    assert check_texts("1 2", "1 2.0000000001", rule="numeric").passed is True
    assert check_texts("1 2", "1 2.1", rule="numeric", abs_tol=0.2).passed is True
    assert check_texts("1 2 3", "1 2 4", rule="tokens", positions=2).passed is True
    assert check_texts("1 2 3", "1 2 4", rule="tokens").reason == "too_few_tokens_agree"


def test_texts_that_do_not_read_as_the_rule_s_numbers_fail() -> None:
    for rule in ("numeric", "tokens"):
        check = check_texts("1 2", "1 two", rule=rule)  # type: ignore[arg-type]
        assert check == OutputCheck(
            rule=rule,  # type: ignore[arg-type]
            passed=False,
            compared=0,
            agreed=0,
            first_difference=None,
            reason="outputs_unreadable",
        )


def test_two_empty_token_lists_agree() -> None:
    assert check_texts("", "\n", rule="tokens") == OutputCheck(
        rule="tokens", passed=True, compared=0, agreed=0, first_difference=None, reason=None
    )


def test_hashes_decide_the_exact_rule_only() -> None:
    a, b = "0" * 64, "1" * 64
    assert check_hashes("exact", a, a) == OutputCheck(
        rule="exact", passed=True, compared=0, agreed=0, first_difference=None, reason=None
    )
    same = check_hashes("exact", a, b)
    assert same is not None and (same.passed, same.reason) == (False, "outputs_differ")
    assert check_hashes("numeric", a, a) is None
    assert check_hashes("tokens", a, a) is None


def test_an_unknown_rule_is_refused() -> None:
    with pytest.raises(ValueError, match="rule is 'exact', 'numeric' or 'tokens'"):
        check_texts("a", "a", rule="made-up")  # type: ignore[arg-type]
