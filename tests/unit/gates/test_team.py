# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The thread team of a launch, read from a synthetic kernel tree: its processes, their threads,
the CPUs each may use, how long each waited for a CPU, and the variables that shape the team."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from pairbench.gates.team import (
    TeamSampler,
    cgroup_path,
    read_allowed,
    read_environ,
    read_schedstat,
)

from .conftest import Tree


class Clock:
    """A clock that a test moves by hand."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def thread(tree: Tree, tid: int, cpus: str, ran_ns: int, waited_ns: int) -> None:
    tree.write(f"proc/{tid}/status", f"Name:\tbench\nCpus_allowed_list:\t{cpus}\n")
    tree.write(f"proc/{tid}/schedstat", f"{ran_ns} {waited_ns} 7\n")


def process(tree: Tree, pid: int, tids: Sequence[int], children: Sequence[int] = ()) -> None:
    for tid in tids:
        tree.write(f"proc/{pid}/task/{tid}/children", "")
    tree.write(f"proc/{pid}/task/{pid}/children", " ".join(str(c) for c in children))


def sampler(tree: Tree, clock: Clock, **more: object) -> TeamSampler:
    options: dict[str, object] = {
        "root": tree.root,
        "settings_env": {"OMP_NUM_THREADS": "8", "HOME": "/markerhome-a"},
        "cpus_set": None,
        "clock": clock,
        "poll": False,
    }
    options.update(more)
    return TeamSampler(**options)  # type: ignore[arg-type]


def test_the_readers_of_the_kernel_files() -> None:
    assert read_schedstat("1500 250 9\n") == (1500, 250)
    assert read_schedstat("1500\n") is None
    assert read_schedstat(None) is None
    assert read_allowed("Name:\tx\nCpus_allowed_list:\t0-2,5\n") == frozenset({0, 1, 2, 5})
    assert read_allowed("Name:\tx\n") is None
    assert read_environ("A=1\0B=x=y\0\0") == {"A": "1", "B": "x=y"}
    assert cgroup_path("0::/system.slice/docker-ab.scope\n") == "/system.slice/docker-ab.scope"
    assert cgroup_path("1:cpu:/x\n") is None


def test_a_host_process_and_its_child_are_read_with_every_thread(tmp_path: Path) -> None:
    tree, clock = Tree(tmp_path), Clock()
    process(tree, 100, [100, 101], children=[200])
    process(tree, 200, [200])
    tree.write("proc/100/environ", "OMP_NUM_THREADS=3\0OMP_PROC_BIND=close\0HOME=/x\0")
    thread(tree, 100, "0-3", 0, 0)
    thread(tree, 101, "2", 0, 0)
    thread(tree, 200, "3", 0, 0)
    team = sampler(tree, clock)
    team.process(100)
    team.sample()
    clock.now += 1.0
    # One second later: 100 ran the whole second, 101 a tenth of it, 200 half of it.
    thread(tree, 100, "0-3", 1_000_000_000, 5_000_000)
    thread(tree, 101, "2", 100_000_000, 20_000_000)
    thread(tree, 200, "3", 500_000_000, 25_000_000)
    team.sample()
    assert team.stop() == {
        "samples": 2,
        "cpus_set": None,
        "threads": 3,
        "busy_threads": 2,
        "cpus": 4,
        "pinned_threads": 2,
        "pinned_cpus": 2,
        "run_queue_wait_s": 0.05,
        "env": {"OMP_NUM_THREADS": "3", "OMP_PROC_BIND": "close"},
        "env_source": "process",
    }


def test_a_container_is_found_by_its_id_and_read_from_its_control_group(tmp_path: Path) -> None:
    tree, clock = Tree(tmp_path / "root"), Clock()
    ident = "ab" * 32
    tree.write("proc/1/cgroup", "0::/init.scope\n")
    tree.write("proc/300/cgroup", f"0::/system.slice/docker-{ident}.scope\n")
    group = f"sys/fs/cgroup/system.slice/docker-{ident}.scope"
    tree.write(f"{group}/cgroup.threads", "300\n301\n")
    tree.write(f"{group}/cpu.stat", "usage_usec 2500000\nuser_usec 2000000\n")
    thread(tree, 300, "0-7", 0, 0)
    thread(tree, 301, "0-7", 0, 1_500_000_000)
    id_file = tmp_path / "container.id"
    team = sampler(tree, clock, cpus_set="0-7")
    team.container_id_file(id_file)
    team.sample()
    assert team.stop()["samples"] == 0
    team = sampler(tree, clock, cpus_set="0-7")
    team.container_id_file(id_file)
    id_file.write_text(ident)
    team.sample()
    assert team.stop() == {
        "samples": 1,
        "cpus_set": "0-7",
        "threads": 2,
        "busy_threads": None,
        "cpus": 8,
        "pinned_threads": 0,
        "pinned_cpus": 0,
        "run_queue_wait_s": 1.5,
        "cpu_s": 2.5,
        "env": {"OMP_NUM_THREADS": "8"},
        "env_source": "settings",
    }


def test_a_launch_never_seen_gives_the_variables_of_its_settings(tmp_path: Path) -> None:
    team = sampler(Tree(tmp_path), Clock())
    team.process(999)
    team.sample()
    first = team.stop()
    assert first == {
        "samples": 0,
        "cpus_set": None,
        "env": {"OMP_NUM_THREADS": "8"},
        "env_source": "settings",
    }
    assert team.stop() is first


def test_the_sampling_thread_samples_soon_and_stops_at_once(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    process(tree, 100, [100])
    thread(tree, 100, "0", 10, 0)
    team = TeamSampler(
        root=tree.root,
        settings_env={},
        cpus_set=None,
        first_samples_s=(0.0, 0.01),
        poll_s=0.01,
    )
    team.process(100)
    record = _wait(team, lambda: team._samples >= 2)
    assert record["samples"] >= 2
    assert record["threads"] == 1


def _wait(team: TeamSampler, done: Callable[[], bool]) -> dict[str, Any]:
    deadline = time.monotonic() + 5.0
    while not done() and time.monotonic() < deadline:
        time.sleep(0.01)
    return team.stop()


# The container's own group under each engine and cgroup manager, and the processes beside it
# whose group names the container too: podman's monitor, conmon, in a group of its own.
IDENT = "cd" * 32
# The slice a rootless engine runs its containers in.
USER_SLICE = "/user.slice/user-1.slice/user@1.service/user.slice"


def _container_tree(tmp_path: Path, groups: dict[int, str], own: str) -> tuple[Tree, Path]:
    """A tree whose processes ``groups`` sit in those control groups, with the container's
    threads 1201 and 1202 listed in the group ``own``."""
    tree = Tree(tmp_path / "root")
    tree.write("proc/1/cgroup", "0::/init.scope\n")
    for pid, group in groups.items():
        tree.write(f"proc/{pid}/cgroup", f"0::{group}\n")
        thread(tree, pid, "0-7", 0, 0)
    tree.write(f"sys/fs/cgroup{own}/cgroup.threads", "1201\n1202\n")
    tree.write(f"sys/fs/cgroup{own}/cpu.stat", "usage_usec 4000000\n")
    thread(tree, 1202, "0-7", 0, 0)
    id_file = tmp_path / "container.id"
    id_file.write_text(IDENT)
    return tree, id_file


@pytest.mark.parametrize(
    ("groups", "own"),
    [
        pytest.param(
            {1201: f"/system.slice/docker-{IDENT}.scope"},
            f"/system.slice/docker-{IDENT}.scope",
            id="docker-systemd",
        ),
        pytest.param(
            {1201: f"/system.slice/docker-{IDENT}.scope/init"},
            f"/system.slice/docker-{IDENT}.scope/init",
            id="docker-systemd-subgroup",
        ),
        pytest.param(
            {
                1200: f"/machine.slice/libpod-conmon-{IDENT}.scope",
                1201: f"/machine.slice/libpod-{IDENT}.scope",
            },
            f"/machine.slice/libpod-{IDENT}.scope",
            id="podman-systemd-conmon-first",
        ),
        pytest.param(
            {
                1200: f"{USER_SLICE}/libpod-conmon-{IDENT}.scope",
                1201: f"{USER_SLICE}/libpod-{IDENT}.scope/container",
            },
            f"{USER_SLICE}/libpod-{IDENT}.scope/container",
            id="podman-systemd-rootless-subgroup",
        ),
        pytest.param(
            {1201: f"/docker/{IDENT}"},
            f"/docker/{IDENT}",
            id="docker-cgroupfs",
        ),
        pytest.param(
            {1200: f"/libpod_parent/libpod-{IDENT}/conmon", 1201: f"/libpod_parent/libpod-{IDENT}"},
            f"/libpod_parent/libpod-{IDENT}",
            id="podman-cgroupfs-conmon-first",
        ),
    ],
)
def test_the_container_s_own_group_is_found_never_its_monitor_s(
    tmp_path: Path, groups: dict[int, str], own: str
) -> None:
    tree, id_file = _container_tree(tmp_path, groups, own)
    team = sampler(tree, Clock(), cpus_set="0-7")
    team.container_id_file(id_file)
    team.sample()
    record = team.stop()
    assert team._cgroup == own
    assert (record["samples"], record["threads"], record["cpu_s"]) == (1, 2, 4.0)


def test_a_group_that_only_holds_the_id_inside_a_longer_name_is_not_the_container(
    tmp_path: Path,
) -> None:
    tree, id_file = _container_tree(
        tmp_path,
        {
            1200: f"/machine.slice/libpod-conmon-{IDENT}.scope",
            1201: f"/system.slice/other-{IDENT}-copy.scope",
        },
        "/unused",
    )
    team = sampler(tree, Clock(), cpus_set="0-7")
    team.container_id_file(id_file)
    team.sample()
    assert team._cgroup is None
    assert team.stop()["samples"] == 0
