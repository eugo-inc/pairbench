# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""py-spy in the explain step, through the installed command, on two command sides.

py-spy is an outside program that ``pip install 'pairbench[pyspy]'``
installs. The environment the ``installed`` fixture makes holds no extra, so
the py-spy of the test's own environment, or the one on its ``PATH``, is
linked into a folder of its own that the run finds on its ``PATH``. Without
py-spy, or where the system does not permit it to read the processes it
starts, the test is skipped and says why; ``PAIRBENCH_REQUIRE_PYSPY=1``
turns that skip into a failure. The same check of an image side is in
``test_containers.py``.

Only the shape of what the explain step writes is checked: which launches
ran and how they ended, which functions the stacks hold, and what stays out
of the files. The number of samples is never checked.

On a busy machine py-spy can miss a short side, or the child process of one,
before it has taken a sample. A run in which py-spy missed something is
therefore run once more, with a warning that says what was missed; a second
miss fails the test. A run that fails in any other way fails at once.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from .conftest import REQUIRE_PYSPY, Done, Installed, read_json

pytestmark = [pytest.mark.delivery, pytest.mark.slow]

SPIN_MARKER = "e2e_spin_marker_qz8"
SUBPROCESS = "[subprocess]"
SPIN_S = "0.3"
RESULTS_FILES = ("results.json", "results.md")
YAMA = Path("/proc/sys/kernel/yama/ptrace_scope")
# The highest Yama setting under which a process may read the memory of its
# own descendants without a capability.
YAMA_OPEN = 1
SHELL_PROGRAMS = ("sh", "sleep")
SIDES = ("new", "old")
# How many runs a test makes at most: one more after a run in which py-spy
# missed a side or a child process.
RUNS = 2


def pyspy_or_skip() -> Path:
    """The py-spy program the tests give the run, or a skip that says what is missing."""
    beside = Path(sys.executable).parent / "py-spy"
    found = (
        str(beside) if beside.is_file() and os.access(beside, os.X_OK) else shutil.which("py-spy")
    )
    reason = None
    if found is None:
        reason = "SKIPPED: needs py-spy: pip install 'pairbench[pyspy]'"
    elif sys.platform == "darwin" and os.geteuid() != 0:
        reason = "SKIPPED: on macOS py-spy runs only as root"
    elif sys.platform.startswith("linux") and YAMA.is_file():
        scope = int(YAMA.read_text(encoding="utf-8").strip())
        if scope > YAMA_OPEN and os.geteuid() != 0:
            reason = f"SKIPPED: kernel.yama.ptrace_scope is {scope}, which forbids py-spy here"
    if reason is not None:
        if REQUIRE_PYSPY:
            pytest.fail(f"{reason} (PAIRBENCH_REQUIRE_PYSPY=1 turns this skip into a failure)")
        pytest.skip(reason)
    assert found is not None
    return Path(found)


def environment_with_pyspy(installed: Installed, folder: Path) -> dict[str, str]:
    """The run's environment with a folder of links to py-spy and the shell added to its PATH.

    The launch runs py-spy through ``sh`` found on the side's ``PATH``, as the
    ``stacks`` launch runs ``perf``, and its script waits with ``sleep``.
    """
    program = pyspy_or_skip()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "py-spy").symlink_to(program)
    for name in SHELL_PROGRAMS:
        found = shutil.which(name)
        if found is None:
            pytest.skip(f"SKIPPED: needs the program {name}")
        (folder / name).symlink_to(found)
    env = installed.environment()
    env["PATH"] = os.pathsep.join([env["PATH"], str(folder)])
    return env


def rows_of(diagnostics: dict[str, Any], name: str) -> dict[str, tuple[str, Any]]:
    return {
        row["side"]: (row["status"], row.get("reason"))
        for row in diagnostics["instruments"]
        if row["name"] == name
    }


def folded_frames(path: Path) -> set[str]:
    """The frames of a folded file, or none when the file is not there."""
    if not path.is_file():
        return set()
    text = path.read_text(encoding="utf-8")
    return {frame for line in text.splitlines() for frame in line.rpartition(" ")[0].split(";")}


def sampling_misses(folder: Path) -> list[str]:
    """What py-spy did not sample in the run written to ``folder``; empty when nothing."""
    misses: list[str] = []
    rows = rows_of(read_json(folder / "diagnostics.json"), "pyspy")
    if rows != dict.fromkeys(SIDES, ("ok", None)):
        misses.append(f"py-spy rows {rows}")
    for name in SIDES:
        frames = folded_frames(folder / "profiles" / f"{name}.folded")
        if f"{SPIN_MARKER} (seeded_side.py)" not in frames:
            misses.append(f"{name}: the spinning function was not sampled")
        if SUBPROCESS not in frames:
            misses.append(f"{name}: no child process was sampled")
    return misses


def run_until_sampled(run: Callable[[Path], Done], base: Path) -> Path:
    """Run, and run once more if py-spy missed something; return the folder of the last run.

    Each run writes to a folder of its own. A run that does not exit 0 fails
    the test at once: only a miss of py-spy is run again.
    """
    for number in range(1, RUNS + 1):
        folder = base / f"run-{number}"
        done = run(folder)
        assert done.code == 0, done.err
        misses = sampling_misses(folder)
        if not misses or number == RUNS:
            return folder
        warnings.warn(
            f"py-spy missed {'; '.join(misses)} in run {number}; running once more",
            stacklevel=2,
        )
    raise AssertionError("unreachable")


def test_py_spy_samples_two_command_sides_and_their_child_processes(
    installed: Installed, tmp_path: Path
) -> None:
    env = environment_with_pyspy(installed, tmp_path / "pyspy-bin")

    def side(name: str, factor: float) -> str:
        command = installed.seeded(factor, "--name", name, "--spin", SPIN_S, "--spin-child")
        return f"{name}=cmd:{command}"

    def run(folder: Path) -> Done:
        return installed.run(
            "run",
            "--side",
            side("new", 2.0),
            "--side",
            side("old", 1.0),
            "--baseline",
            "old",
            "--driver",
            "lines",
            "--gates",
            "off",
            "--rounds",
            "8",
            "--positive-control",
            "off",
            "--explain",
            "always",
            "--plots",
            "off",
            "--set",
            'explain.stack_instrument="pyspy"',
            "--out",
            folder,
            cwd=tmp_path,
            env=env,
        )

    folder = run_until_sampled(run, tmp_path)
    results = read_json(folder / "results.json")
    assert results["diagnostics"]["status"] == "written"
    diagnostics = read_json(folder / "diagnostics.json")
    assert rows_of(diagnostics, "pyspy") == {"new": ("ok", None), "old": ("ok", None)}
    assert rows_of(diagnostics, "stacks") == {}
    assert rows_of(diagnostics, "pystacks") == {}
    assert sorted((row["side"], row["instrument"]) for row in diagnostics["stacks"]) == [
        ("new", "pyspy"),
        ("old", "pyspy"),
    ]

    assert sampling_misses(folder) == []

    profiles = folder / "profiles"
    for path in sorted(profiles.iterdir()):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name
        text = path.read_text(encoding="utf-8", errors="replace")
        assert str(tmp_path) not in text, path.name
        assert str(installed.venv) not in text, path.name
        assert "process " not in text, path.name
    assert str(tmp_path) not in (folder / "diagnostics.json").read_text(encoding="utf-8")
    for name in RESULTS_FILES:
        assert SPIN_MARKER not in (folder / name).read_text(encoding="utf-8"), name
