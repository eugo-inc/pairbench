# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""A launch on the host tells the run each process it starts, right after it starts, so the run
can watch its thread team (``api.LaunchWatch``). Nothing real is started."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pairbench.sides.base import HostRun, launch_on_host


def _runs(tmp_path: Path, count: int) -> list[HostRun]:
    return [
        HostRun(
            argv=("./bench",),
            env={},
            stdout=tmp_path / f"out-{i}.txt",
            stderr=tmp_path / f"err-{i}.txt",
        )
        for i in range(count)
    ]


def test_each_process_is_told_right_after_it_starts(tmp_path: Path, recording_host: Any) -> None:
    host = recording_host(durations_ns=(1, 1), rcs=(0, 0))
    told: list[int] = []

    def started(pid: int) -> None:
        host.log.append(f"told {pid}")
        told.append(pid)

    result = launch_on_host(_runs(tmp_path, 2), host=host, started=started)
    assert told == [4001, 4002] == list(result.pids)
    assert host.log[host.log.index("told 4001") - 1] == "spawn"
    assert host.log[host.log.index("told 4002") - 1] == "spawn"


def test_a_process_that_cannot_start_is_not_told(tmp_path: Path, recording_host: Any) -> None:
    host = recording_host(spawn_error=OSError(2, "No such file or directory"))
    told: list[int] = []
    result = launch_on_host(_runs(tmp_path, 1), host=host, started=told.append)
    assert told == []
    assert result.rc != 0
