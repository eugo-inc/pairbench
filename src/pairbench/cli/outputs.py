# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""``pairbench outputs``: check that two saved outputs agree under a rule.

The first file holds the baseline's outputs, the second the subject's. The
rule is that of ``outputs.rule`` in a run: ``exact``, ``numeric`` or
``tokens``, with the same tolerances. ``--source`` reads each file as a run
reads a launch's standard output (``stdout`` or ``marked``), or, by default,
whole. The check is the one a run makes of a round (``check_kept``): the
bytes of the two files decide where their texts cannot, and two files that
hold nothing to compare do not agree. The check is printed on standard
output, as text or as JSON; the exit code is 0 when the outputs agree and 1
when they do not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pairbench.cli.common import emit
from pairbench.errors import EXIT_CHECK_FAILED, EXIT_OK, Refusal

if TYPE_CHECKING:
    from pairbench.stats.outputs import OutputCheck

RULES: Final[tuple[str, ...]] = ("exact", "numeric", "tokens")
SOURCES: Final[tuple[str, ...]] = ("whole", "stdout", "marked")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The two files, the rule, its tolerances, where the outputs are read and the format."""
    parser.add_argument("baseline", metavar="BASELINE_FILE", help="the baseline's outputs")
    parser.add_argument("subject", metavar="SUBJECT_FILE", help="the subject's outputs")
    parser.add_argument("--rule", choices=RULES, required=True, help="how the outputs compare")
    parser.add_argument(
        "--source",
        choices=SOURCES,
        default="whole",
        help="read each file whole, or as a launch's standard output (default: whole)",
    )
    parser.add_argument(
        "--rel-tol", dest="rel_tol", metavar="X", help="numeric: relative tolerance"
    )
    parser.add_argument(
        "--abs-tol", dest="abs_tol", metavar="X", help="numeric: absolute tolerance"
    )
    parser.add_argument("--positions", metavar="N", help="tokens: the places compared")
    parser.add_argument("--min-share", dest="min_share", metavar="X", help="tokens: share to agree")
    parser.add_argument("--json", action="store_true", help="print the check as JSON")


def _number(flag: str, text: str | None, default: float) -> float:
    if text is None:
        return default
    try:
        return float(text)
    except ValueError:
        raise Refusal("E_USAGE", f"{flag} is a number: {text!r}") from None


def _read(path: str, source: str) -> tuple[str, str]:
    """The outputs a file holds, as a run keeps them: the text and the SHA-256 of the bytes."""
    from pairbench.stats.outputs import launch_outputs

    file = Path(path)
    try:
        data = file.read_bytes()
    except OSError as exc:
        raise Refusal("E_USAGE", f"cannot read {file.name}: {exc.strerror or exc}") from exc
    if source != "whole":
        data = launch_outputs(data, "marked" if source == "marked" else "stdout")
    return data.decode("utf-8", errors="replace"), hashlib.sha256(data).hexdigest()


def _settings(options: argparse.Namespace) -> tuple[float, float, int | None, float]:
    """The tolerances the rule takes; a flag of another rule is ``E_USAGE``."""
    numeric = {"--rel-tol": options.rel_tol, "--abs-tol": options.abs_tol}
    tokens = {"--positions": options.positions, "--min-share": options.min_share}
    other = {"exact": {**numeric, **tokens}, "numeric": tokens, "tokens": numeric}[options.rule]
    given = [flag for flag, value in other.items() if value is not None]
    if given:
        raise Refusal("E_USAGE", f"the rule {options.rule} takes no {', '.join(given)}")
    positions: int | None = None
    if options.positions is not None:
        text = options.positions
        if not text.isdecimal() or int(text) < 1:
            raise Refusal("E_USAGE", f"--positions is a whole number of 1 or more: {text!r}")
        positions = int(text)
    return (
        _number("--rel-tol", options.rel_tol, 1e-9),
        _number("--abs-tol", options.abs_tol, 0.0),
        positions,
        _number("--min-share", options.min_share, 1.0),
    )


# The reason of a check of two files that hold nothing to compare; a run does not compare such a
# round at all.
NOTHING_TO_COMPARE: Final = "nothing_to_compare"


def check_text(check: OutputCheck) -> str:
    """The check in words, one line."""
    if check.reason == NOTHING_TO_COMPARE:
        return f"{check.rule}: nothing to compare: both outputs hold nothing the rule reads"
    words = "the outputs agree" if check.passed else f"the outputs disagree ({check.reason})"
    parts = [f"{check.rule}: {words}", f"{check.agreed} of {check.compared} agree"]
    if check.first_difference is not None:
        parts.append(f"first difference at {check.first_difference}")
    if check.max_abs_error is not None:
        parts.append(f"largest absolute error {check.max_abs_error:.3g}")
    if check.max_rel_error is not None:
        parts.append(f"largest relative error {check.max_rel_error:.3g}")
    return "; ".join(parts)


def command(options: argparse.Namespace) -> int:
    """Check the two files and print the check; 0 when they agree, 1 when they do not."""
    from pairbench.stats.outputs import OutputCheck, check_kept

    rel_tol, abs_tol, positions, min_share = _settings(options)
    baseline = _read(options.baseline, options.source)
    subject = _read(options.subject, options.source)
    try:
        check = check_kept(
            baseline,
            subject,
            rule=options.rule,
            rel_tol=rel_tol,
            abs_tol=abs_tol,
            positions=positions,
            min_share=min_share,
        )
    except ValueError as exc:
        raise Refusal("E_USAGE", str(exc)) from None
    if check is None:
        check = OutputCheck(
            rule=options.rule,
            passed=False,
            compared=0,
            agreed=0,
            first_difference=None,
            reason=NOTHING_TO_COMPARE,
        )
    emit(json.dumps(check.to_json(), sort_keys=True) if options.json else check_text(check))
    return EXIT_OK if check.passed else EXIT_CHECK_FAILED


__all__ = ["NOTHING_TO_COMPARE", "RULES", "SOURCES", "add_arguments", "check_text", "command"]
