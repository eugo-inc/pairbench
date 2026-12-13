# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""``pairbench outputs``: two saved outputs checked under a rule; exit codes, text and streams."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pairbench.errors import EXIT_CHECK_FAILED, EXIT_OK, EXIT_USAGE

from .conftest import refusal_text

Cli = Callable[..., Any]


def _files(tmp_path: Path, baseline: bytes, subject: bytes) -> tuple[Path, Path]:
    first, second = tmp_path / "baseline.txt", tmp_path / "subject.txt"
    first.write_bytes(baseline)
    second.write_bytes(subject)
    return first, second


def test_equal_outputs_agree_with_exit_0(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(tmp_path, b"answer 42\n", b"answer 42\n")
    result = cli("outputs", a, b, "--rule", "exact")
    assert (result.code, result.err) == (EXIT_OK, "")
    assert result.out == "exact: the outputs agree; 10 of 10 agree\n"


def test_outputs_that_differ_exit_1_and_name_the_first_place(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(tmp_path, b"answer 42\n", b"answer 41\n")
    result = cli("outputs", a, b, "--rule", "exact")
    assert (result.code, result.err) == (EXIT_CHECK_FAILED, "")
    assert result.out == (
        "exact: the outputs disagree (outputs_differ); 8 of 10 agree; first difference at 8\n"
    )


def test_numbers_are_checked_within_the_tolerance(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(tmp_path, b"1 2 3\n", b"1 2 3.0000001\n")
    close = cli("outputs", a, b, "--rule", "numeric", "--rel-tol", "1e-6")
    far = cli("outputs", a, b, "--rule", "numeric")
    assert close.code == EXIT_OK
    assert close.out == (
        "numeric: the outputs agree; 3 of 3 agree; largest absolute error 1e-07; "
        "largest relative error 3.33e-08\n"
    )
    assert far.code == EXIT_CHECK_FAILED
    assert far.out.startswith("numeric: the outputs disagree (outside_tolerance); 2 of 3 agree")


def test_tokens_are_checked_at_the_places_named(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(tmp_path, b"1 2 3 4", b"1 2 3 9")
    assert cli("outputs", a, b, "--rule", "tokens", "--positions", "3").code == EXIT_OK
    assert cli("outputs", a, b, "--rule", "tokens", "--min-share", "0.75").code == EXIT_OK
    assert cli("outputs", a, b, "--rule", "tokens").code == EXIT_CHECK_FAILED


def test_the_json_form_is_the_check(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(tmp_path, b"abc", b"abd")
    result = cli("outputs", a, b, "--rule", "exact", "--json")
    assert result.code == EXIT_CHECK_FAILED
    assert json.loads(result.out) == {
        "rule": "exact",
        "passed": False,
        "compared": 3,
        "agreed": 2,
        "share": 2 / 3,
        "first_difference": 2,
        "reason": "outputs_differ",
        "max_abs_error": None,
        "max_rel_error": None,
    }


def test_a_saved_standard_output_is_read_as_a_run_reads_it(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(
        tmp_path,
        b'answer 42\n::pairbench:: {"case": "t", "value": 1.0}\n',
        b'answer 42\n::pairbench:: {"case": "t", "value": 2.0}\n',
    )
    assert cli("outputs", a, b, "--rule", "exact").code == EXIT_CHECK_FAILED
    assert cli("outputs", a, b, "--rule", "exact", "--source", "stdout").code == EXIT_OK
    marked = _files(tmp_path, b"x\n::pairbench-output::7\n", b"y\n::pairbench-output::7\n")
    assert cli("outputs", *marked, "--rule", "tokens", "--source", "marked").code == EXIT_OK


@pytest.mark.parametrize(
    ("args", "line"),
    [
        (("--rule", "exact", "--rel-tol", "1"), "E_USAGE: the rule exact takes no --rel-tol"),
        (
            ("--rule", "numeric", "--positions", "2"),
            "E_USAGE: the rule numeric takes no --positions",
        ),
        (("--rule", "tokens", "--abs-tol", "1"), "E_USAGE: the rule tokens takes no --abs-tol"),
        (
            ("--rule", "tokens", "--positions", "0"),
            "E_USAGE: --positions is a whole number of 1 or more: '0'",
        ),
        (("--rule", "numeric", "--rel-tol", "x"), "E_USAGE: --rel-tol is a number: 'x'"),
        (
            ("--rule", "numeric", "--rel-tol", "-1"),
            "E_USAGE: rel_tol is a number of zero or more: -1.0",
        ),
        (
            ("--rule", "tokens", "--min-share", "2"),
            "E_USAGE: min_share lies between 0 and 1: 2.0",
        ),
    ],
)
def test_a_flag_the_rule_does_not_take_is_refused(
    cli: Cli, tmp_path: Path, args: tuple[str, ...], line: str
) -> None:
    a, b = _files(tmp_path, b"1", b"1")
    result = cli("outputs", a, b, *args)
    assert (result.code, result.out) == (EXIT_USAGE, "")
    assert result.err == refusal_text(line)


def test_a_file_that_cannot_be_read_is_refused(cli: Cli, tmp_path: Path) -> None:
    a, _ = _files(tmp_path, b"1", b"1")
    result = cli("outputs", a, tmp_path / "missing.txt", "--rule", "exact")
    assert (result.code, result.out) == (EXIT_USAGE, "")
    assert result.err == refusal_text("E_USAGE: cannot read missing.txt: No such file or directory")


def test_the_rule_is_required(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(tmp_path, b"1", b"1")
    result = cli("outputs", a, b)
    assert result.code == EXIT_USAGE
    assert result.err.startswith("E_USAGE: pairbench outputs: the following arguments are required")


def test_files_whose_bytes_differ_do_not_agree_under_exact(cli: Cli, tmp_path: Path) -> None:
    # Two bytes that are not UTF-8 read as one replacement character each.
    a, b = _files(tmp_path, b"result \xff\n", b"result \xfe\n")
    result = cli("outputs", a, b, "--rule", "exact")
    assert (result.code, result.err) == (EXIT_CHECK_FAILED, "")
    assert result.out == "exact: the outputs disagree (outputs_differ); 9 of 9 agree\n"


def test_files_with_the_same_bytes_agree_under_every_rule(cli: Cli, tmp_path: Path) -> None:
    a, b = _files(tmp_path, b"nan 1\n", b"nan 1\n")
    result = cli("outputs", a, b, "--rule", "numeric")
    assert (result.code, result.err) == (EXIT_OK, "")
    assert result.out == (
        "numeric: the outputs agree; 2 of 2 agree; largest absolute error 0; "
        "largest relative error 0\n"
    )
    words = _files(tmp_path, b"done\n", b"done\n")
    assert cli("outputs", *words, "--rule", "tokens").code == EXIT_OK


@pytest.mark.parametrize(
    ("rule", "baseline", "subject"),
    [
        ("exact", b"", b""),
        ("numeric", b"", b"\n"),
        ("tokens", b" ", b""),
    ],
)
def test_files_that_hold_nothing_to_compare_exit_1(
    cli: Cli, tmp_path: Path, rule: str, baseline: bytes, subject: bytes
) -> None:
    a, b = _files(tmp_path, baseline, subject)
    result = cli("outputs", a, b, "--rule", rule)
    assert (result.code, result.err) == (EXIT_CHECK_FAILED, "")
    assert result.out == f"{rule}: nothing to compare: both outputs hold nothing the rule reads\n"
    as_json = cli("outputs", a, b, "--rule", rule, "--json")
    assert as_json.code == EXIT_CHECK_FAILED
    assert json.loads(as_json.out) == {
        "rule": rule,
        "passed": False,
        "compared": 0,
        "agreed": 0,
        "share": 1.0,
        "first_difference": None,
        "reason": "nothing_to_compare",
        "max_abs_error": None,
        "max_rel_error": None,
    }


def test_marked_lines_missing_from_both_files_are_nothing_to_compare(
    cli: Cli, tmp_path: Path
) -> None:
    a, b = _files(tmp_path, b"answer 42\n", b"answer 41\n")
    result = cli("outputs", a, b, "--rule", "exact", "--source", "marked")
    assert result.code == EXIT_CHECK_FAILED
    assert result.out == "exact: nothing to compare: both outputs hold nothing the rule reads\n"
