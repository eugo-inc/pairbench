# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""A real run through the command line beside generated load, kept tiny: two seeded command
sides, one generated process at one level, eight rounds.

The run writes a capture and results per level, prints the load and the noise floor under the
verdict table and the levels side by side, records each side's thread team from its own
processes, and leaves no process of the generated load behind.
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pairbench.model import DIR_BESIDE, FILE_CAPTURE, FILE_RESULTS

from .conftest import SEEDED_SIDE, read_json

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not sys.platform.startswith("linux"),
        reason="needs Linux: the thread teams and the generated load's time are read from /proc",
    ),
]

# A word of the generated load's program, which no other process runs.
GENERATOR_WORD = "kind, size, cap = sys.argv"


def seeded(factor: float, name: str) -> str:
    words = [sys.executable, str(SEEDED_SIDE), "--factor", repr(factor), "--name", name]
    return " ".join(shlex.quote(word) for word in words) + " --wait 0.2"


def _generators() -> list[int]:
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            line = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if GENERATOR_WORD.encode() in line:
            found.append(int(entry.name))
    return found


def test_a_run_beside_generated_load_writes_each_level_and_leaves_nothing_running(
    cli: Callable[..., Any], tmp_path: Path
) -> None:
    folder = tmp_path / "run"
    result = cli(
        "run",
        "--side",
        f"new=cmd:{seeded(2.0, 'new')}",
        "--side",
        f"old=cmd:{seeded(1.0, 'old')}",
        "--baseline",
        "old",
        "--driver",
        "lines",
        "--vary-env-size",
        "--gates",
        "off",
        "--rounds",
        "8",
        "--explain",
        "off",
        "--plots",
        "off",
        "--positive-control",
        "off",
        "--beside",
        "cpu:1",
        "--set",
        "beside.buffer_mib=1",
        "--set",
        'launch.env.OMP_NUM_THREADS="2"',
        "--out",
        str(folder),
    )

    assert result.code == 0, result.err
    assert _generators() == []
    results = read_json(folder / FILE_RESULTS)
    load = results["machine_state"]["load"]
    assert load["cpus"] >= 1 and load["rounds"] == 8
    assert [level["level"] for level in results["beside"]["levels"]] == ["idle", "cpu:1"]
    assert results["beside"]["levels"][1]["processes"] == 1
    level = read_json(folder / DIR_BESIDE / "cpu-1" / FILE_RESULTS)
    assert level["machine_state"]["load"]["generated"] > 0
    assert (folder / DIR_BESIDE / "cpu-1" / FILE_CAPTURE).is_file()
    teams = {team["name"]: team for team in results["teams"]}
    assert set(teams) == {"new", "old"}
    assert teams["new"]["launches"] >= 1
    assert teams["new"]["variables"]["OMP_NUM_THREADS"] == "<hidden>"
    assert teams["new"]["variables_source"] == "process"
    assert teams["new"]["asked_threads"] == 2
    lines = result.out.splitlines()
    title = lines.index("new against old (baseline)")
    assert lines[title + 1].startswith("Load: ")
    assert lines[title + 2].startswith("Noise floor from the twins: ")
    assert "Beside generated load" in lines
    assert any(line.startswith("Team of new: ") for line in lines)
