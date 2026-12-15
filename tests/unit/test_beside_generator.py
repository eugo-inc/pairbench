# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The generated load of a level of ``beside.levels``: real processes, kept tiny and short.

Each test starts at most two processes, of the interpreter that runs the tests, each with a
buffer of at most 1 MiB, for well under a second, and checks that none is left behind: not
after ``stop``, not after a start that fails, and not after the process that started them is
killed with SIGKILL.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterable
from pathlib import Path

import pytest

from pairbench import beside
from pairbench.beside import LoadGenerator
from pairbench.errors import Refusal

LINUX = sys.platform.startswith("linux")
needs_linux = pytest.mark.skipif(not LINUX, reason="needs Linux: reads /proc to see the processes")


@pytest.fixture(autouse=True)
def _short_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(beside, "SETTLE_S", 0.0)


def _running(pid: int) -> bool:
    """Whether a process runs: it exists and is not a zombie waiting to be collected."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as stat:
            state = stat.read().rpartition(")")[2].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state not in ("Z", "X")


def _all_gone(pids: Iterable[int], within_s: float = 10.0) -> bool:
    deadline = time.monotonic() + within_s
    pids = list(pids)
    while time.monotonic() < deadline:
        if not any(_running(pid) for pid in pids):
            return True
        time.sleep(0.05)
    return False


@needs_linux
def test_a_cpu_level_starts_its_processes_counts_their_time_and_stops_them() -> None:
    generator = LoadGenerator("cpu:100", 1, 1)
    assert generator.count == 1
    generator.start()
    try:
        pids = generator.pids
        assert len(pids) == 1 and generator.alive() == 1
        first = generator.cpu_seconds()
        time.sleep(0.2)
        later = generator.cpu_seconds()
        assert first is not None and later is not None and later > first
        # Every process is in one group of its own, led by the first.
        assert {os.getpgid(pid) for pid in pids} == {pids[0]}
    finally:
        generator.stop()
    assert generator.pids == ()
    assert _all_gone(pids)
    generator.stop()


@needs_linux
def test_a_cache_level_starts_once_its_buffers_are_swept() -> None:
    with LoadGenerator("cache:100", 2, 1) as generator:
        pids = generator.pids
        assert len(pids) == 2 and generator.alive() == 2
    assert _all_gone(pids)


def test_a_process_that_stops_before_it_is_ready_is_refused_and_nothing_is_left(
    tmp_path: Path,
) -> None:
    script = tmp_path / "not-ready"
    script.write_text("#!/bin/sh\nexit 3\n")
    script.chmod(0o700)
    generator = LoadGenerator("cpu:100", 2, 1, python=str(script))
    with pytest.raises(Refusal) as caught:
        generator.start()
    assert (caught.value.code, caught.value.exit_code) == ("E_BESIDE_FAILED", 5)
    assert caught.value.message == (
        "a process of the generated load cpu:100 stopped before it was ready: it may lack the "
        "memory for its buffer (beside.buffer_mib)"
    )
    assert generator.pids == ()


def test_an_interpreter_that_cannot_start_is_refused(tmp_path: Path) -> None:
    generator = LoadGenerator("cpu:100", 1, 1, python=str(tmp_path / "no-such-python"))
    with pytest.raises(Refusal) as caught:
        generator.start()
    assert caught.value.code == "E_BESIDE_FAILED"
    assert caught.value.message.startswith(
        "a process of the generated load cpu:100 could not start"
    )


def test_a_level_not_ready_in_time_is_refused_and_stopped(tmp_path: Path) -> None:
    script = tmp_path / "slow"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o700)
    generator = LoadGenerator("cpu:100", 1, 1, python=str(script), ready_timeout_s=0.2)
    with pytest.raises(Refusal) as caught:
        generator.start()
    assert caught.value.message == (
        "1 of 1 processes of the generated load cpu:100 were not ready within 0.2 s"
    )
    assert generator.pids == ()


@needs_linux
def test_no_process_outlives_a_tool_killed_with_sigkill(tmp_path: Path) -> None:
    owner = textwrap.dedent(
        """
        import sys, time
        from pairbench import beside
        beside.SETTLE_S = 0.0
        generator = beside.LoadGenerator("cpu:100", 2, 1)
        generator.start()
        print(" ".join(str(p) for p in generator.pids), flush=True)
        time.sleep(60)
        """
    )
    env = dict(os.environ)
    src = str(Path(beside.__file__).resolve().parents[1])
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    child = subprocess.Popen(
        [sys.executable, "-c", owner], stdout=subprocess.PIPE, env=env, text=True
    )
    try:
        assert child.stdout is not None
        line = child.stdout.readline()
        pids = [int(word) for word in line.split()]
        assert len(pids) == 2
        assert all(_running(pid) for pid in pids)
        os.kill(child.pid, signal.SIGKILL)
        child.wait(10)
        assert _all_gone(pids), "a process of the generated load outlived its tool"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(10)


def test_a_cache_level_larger_than_half_the_available_memory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "meminfo").write_text("MemTotal: 4096000 kB\nMemAvailable: 1024000 kB\n")
    generator = LoadGenerator("cache:100", 8, 64, root=tmp_path)
    with pytest.raises(Refusal) as caught:
        generator.start()
    assert (caught.value.code, caught.value.exit_code) == ("E_BESIDE_FAILED", 5)
    assert caught.value.message == (
        "the generated load cache:100 would take 512 MiB of buffers, more than 50% of the 1000 "
        "MiB the machine has available: give it a smaller beside.buffer_mib or a smaller level"
    )
    assert generator.pids == ()
