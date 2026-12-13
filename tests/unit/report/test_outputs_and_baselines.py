# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The output check beside the speed, and several baselines, in the three reports."""

from __future__ import annotations

import dataclasses
import hashlib

import pairbench
from pairbench.model import STRICT, Capture, Results
from pairbench.stats.analyze import analyze_captures
from pairbench.stats.selftest import synthetic_capture


def _halved(entry: str, case: str, round_: int, u: float) -> float:
    scale = {"new": 0.5, "mid": 0.75}.get(entry.split("~")[0], 1.0)
    side = scale * (1.0 + round_ / 64)
    return side * (1.01 if round_ % 2 else 0.99) if entry.endswith("~same") else side


def _with_outputs(cap: Capture, wrong: str) -> Capture:
    header = dataclasses.replace(cap.header, config={"outputs": {"rule": "exact"}})
    launches = []
    for x in cap.launches:
        if x.phase == "round":
            text = "41\n" if x.name.split("~")[0] == wrong else "42\n"
            x = dataclasses.replace(
                x, outputs=text, outputs_sha256=hashlib.sha256(text.encode()).hexdigest()
            )
        launches.append(x)
    return dataclasses.replace(cap, header=header, launches=tuple(launches))


def _results() -> Results:
    cap = _with_outputs(synthetic_capture(_halved, subjects=("new", "mid")), wrong="mid")
    return analyze_captures((cap,), rule=STRICT, baseline=("old", "mid"))


def test_the_terminal_report_shows_the_check_beside_the_speed_per_pair() -> None:
    text = pairbench.render(_results(), "terminal")
    assert "new against old (baseline)" in text
    assert "new against mid (baseline)" in text
    header = next(line for line in text.splitlines() if line.startswith("case"))
    assert header.split() == ["case", "new", "old", "change", "noise", "p", "outputs", "verdict"]
    assert "agree 16/16" in text
    assert "DISAGREE 0/16" in text
    assert "Baselines: old, mid." in text
    assert "Outputs of new against old (rule exact): agree in 16 of 16 rounds checked." in text
    assert (
        "Outputs of new against mid (rule exact): differ in 16 of 16 rounds checked, "
        "first in round 1." in text
    )
    assert "UNRESOLVED (faster or better, but the outputs differ from the baseline's)" in text


def test_the_markdown_report_has_the_outputs_column() -> None:
    text = pairbench.render(_results(), "markdown")
    assert "## new against mid (baseline)" in text
    assert "| case | new | mid | change | noise | p | outputs | verdict |" in text
    assert "DISAGREE 0/16" in text


def test_the_report_page_has_a_table_per_pair_with_the_outputs_column() -> None:
    page = pairbench.render(_results(), "html")
    assert "<h3>new against old</h3>" in page
    assert "<h3>new against mid</h3>" in page
    assert page.count("<th>outputs</th>") == 2
    assert "agree 16/16" in page
    assert "Baselines: old, mid." in page


def test_a_report_without_the_check_has_no_outputs_column() -> None:
    cap = synthetic_capture(_halved)
    results = analyze_captures((cap,), rule=STRICT)
    for form in ("terminal", "markdown", "html"):
        text = pairbench.render(results, form)
        assert "outputs" not in text.lower().replace("outputs of", ""), form
        assert "Baseline: old." in text, form
