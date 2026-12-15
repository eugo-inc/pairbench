# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""``pairbench run`` with generated load: each level's capture analyzed on its own, its results
written in its folder, and every level laid beside the level without load in the run's results.
The captures are synthetic captures of the self-test, written where a run writes them."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from pairbench.cli.run import beside_levels
from pairbench.model import (
    DIR_BESIDE,
    FILE_CAPTURE,
    FILE_RESULTS,
    NOTE_BESIDE_LEVEL_SHORT,
    STRICT,
    BesideSettings,
    Experiment,
    Results,
    Side,
)
from pairbench.stats.analyze import analyze_captures
from pairbench.stats.selftest import synthetic_capture


def _value(new: float) -> Any:
    def value(entry: str, case: str, round_: int, u: float) -> float:
        side = new if entry.startswith("new") else 1.0
        if entry.endswith("~same"):
            return side * (1.01 if round_ % 2 else 0.99)
        return side

    return value


def _write(folder: Path, new: float, ident: str) -> None:
    cap = synthetic_capture(_value(new), capture_id=ident)
    assert cap.machine is not None
    cap = dataclasses.replace(cap, machine=dataclasses.replace(cap.machine, cpu_count=16))
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in cap.to_records())
    (folder / FILE_CAPTURE).write_text(text, encoding="utf-8")


def _experiment(*levels: str) -> Experiment:
    return Experiment(
        sides=(
            Side(name="new", kind="cmd", spec={"argv": ["./new"]}),
            Side(name="old", kind="cmd", spec={"argv": ["./old"]}),
        ),
        beside=BesideSettings(levels=levels),
    )


def _idle() -> Results:
    return analyze_captures((synthetic_capture(_value(2.0), capture_id="idle-doc"),), rule=STRICT)


def test_each_level_is_analyzed_written_and_laid_beside_the_idle_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path / DIR_BESIDE / "cpu-25", 0.5, "doc-cpu-25")
    got = beside_levels(_experiment("cpu:25"), _idle(), tmp_path)
    assert got.beside is not None
    assert [(level.level, level.processes, level.results) for level in got.beside.levels] == [
        ("idle", 0, FILE_RESULTS),
        ("cpu:25", 4, "beside/cpu-25/results.json"),
    ]
    assert got.beside.flipped == 1
    written = json.loads((tmp_path / DIR_BESIDE / "cpu-25" / FILE_RESULTS).read_text())
    assert written["comparisons"][0]["outcome"] == "better"
    assert written["diagnostics"] == {"status": "off", "reason": None}
    assert (tmp_path / DIR_BESIDE / "cpu-25" / "results.md").exists()
    assert capsys.readouterr().err == ""


def test_a_level_whose_capture_is_missing_is_a_note_and_no_figure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    got = beside_levels(_experiment("cache:50"), _idle(), tmp_path)
    assert got.beside is not None
    assert got.beside.levels[1].results is None
    assert [n.code for n in got.notes] == [NOTE_BESIDE_LEVEL_SHORT]
    assert got.notes[0].message.startswith(
        "the rounds at the generated load cache:50 could not be analyzed"
    )
    err = capsys.readouterr().err
    assert err.startswith("pairbench: note: beside_level_short: the rounds at the generated load")


def test_a_run_without_levels_keeps_its_results_as_they_are(tmp_path: Path) -> None:
    idle = _idle()
    assert beside_levels(_experiment(), idle, tmp_path) is idle
