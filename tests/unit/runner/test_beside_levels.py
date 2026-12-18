# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""A run with generated load beside its sides (``beside.levels``), with the made-up sides of
conftest.py and a stand-in for the generated load, so nothing real is started: one capture per
level, the levels turned from round to round, the generated load's cores left out of the load of
other work, the thread team of each launch, and no generated load left running however the run
ends."""

from __future__ import annotations

import dataclasses
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest

from pairbench import registry, runner
from pairbench.api import (
    API_VERSION,
    GROUP_GATES,
    CpuFacts,
    GateContext,
    LaunchRequest,
    Temperature,
)
from pairbench.capture.reader import JsonlReader
from pairbench.capture.writer import CaptureWriter
from pairbench.errors import Refusal
from pairbench.gates.base import machine_checks
from pairbench.gates.platform import format_cpu_list, parse_cpu_list
from pairbench.model import (
    DIR_BESIDE,
    FILE_CAPTURE,
    BesideSettings,
    CooldownSettings,
    Experiment,
    GateRecord,
    GateSettings,
    LaunchCostSettings,
    LaunchSettings,
    MachineStateRecord,
    RunSettings,
    Side,
    Witness,
)
from pairbench.runner import (
    generated_left_out,
    less_generated,
    level_order,
    own_load_left_out,
    run_experiment,
)

World = Any

SIDES = (
    Side(name="new", kind="fake", spec={"argv": ["./new"]}),
    Side(name="old", kind="fake", spec={"argv": ["./old"]}),
)


class StandIn:
    """Stands in for ``beside.LoadGenerator``: it records what it was asked, starts nothing,
    and reports one core of processor time a second."""

    made: ClassVar[list[StandIn]] = []

    def __init__(self, level: str, cpus: int, buffer_mib: int, **more: Any) -> None:
        self.level, self.cpus, self.buffer_mib = level, cpus, buffer_mib
        # The CPUs it is given to run on, and those of the thread that makes it.
        self.affinity = more.get("affinity")
        self.maker_cpus = _thread_cpus()
        self.count = 2
        self.started = 0
        self.stopped = 0
        self.fail = False
        StandIn.made.append(self)

    @property
    def running(self) -> bool:
        return self.started > self.stopped

    def start(self) -> None:
        self.started += 1
        if self.fail:
            raise Refusal("E_BESIDE_FAILED", "a made-up start that fails")

    def alive(self) -> int:
        return self.count if self.running else 0

    def cpu_seconds(self) -> float | None:
        return float(runner.time.monotonic()) if self.running else None

    def stop(self) -> None:
        self.stopped += 1


class SteppedTime:
    """Stands in for the ``time`` module the runner reads: ``monotonic`` goes up one second
    at each read, and the rest is the real module's.

    The runner reads the stand-in's processor time, then its own clock, and divides the
    one's change over a launch by the other's. On the real clock the two reads of each pair
    lie apart by however long the machine takes between them, which changes from launch to
    launch, and a fake launch is short, so the quotient strays from one core: once it read
    0.9886. On this clock both changes are the same whole number of seconds, so it is one
    core exactly."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        self.now += 1.0
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def _thread_cpus() -> frozenset[int] | None:
    getter = getattr(os, "sched_getaffinity", None)
    return None if getter is None else frozenset(getter(0))


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[StandIn]]:
    StandIn.made = []
    monkeypatch.setattr(runner, "LoadGenerator", StandIn)
    yield StandIn
    assert not any(made.running for made in StandIn.made), "a generated load was left running"


def _experiment(*levels: str) -> Experiment:
    return Experiment(
        sides=SIDES,
        driver="fakedriver",
        run=RunSettings(rounds=6, rounds_exact=True, allow_underpowered=True),
        gates=GateSettings(mode="off"),
        launch_cost=LaunchCostSettings(launches=0),
        beside=BesideSettings(levels=levels, buffer_mib=8),
    )


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_the_levels_turn_from_round_to_round_and_reverse_every_other_cycle() -> None:
    levels = ("cpu:25", "cache:50")
    orders = [level_order(levels, r) for r in range(1, 7)]
    assert orders == [
        ["idle", "cpu:25", "cache:50"],
        ["cpu:25", "cache:50", "idle"],
        ["cache:50", "idle", "cpu:25"],
        ["cache:50", "cpu:25", "idle"],
        ["idle", "cache:50", "cpu:25"],
        ["cpu:25", "idle", "cache:50"],
    ]
    # Over two cycles each level runs in each place twice.
    for level in ("idle", *levels):
        assert sorted(order.index(level) for order in orders) == [0, 0, 1, 1, 2, 2]
    one = [level_order(("cpu:25",), r) for r in range(1, 5)]
    assert one == [["idle", "cpu:25"], ["cpu:25", "idle"], ["cpu:25", "idle"], ["idle", "cpu:25"]]
    assert level_order((), 5) == ["idle"]


def test_an_image_side_s_own_load_is_estimated_from_its_container_s_time() -> None:
    held = Witness(busy_cores=10.0, includes_launch=("busy_cores",))
    assert own_load_left_out(held, {"cpu_s": 16.0}, 2.0) == 2.0
    assert own_load_left_out(held, {"cpu_s": 40.0}, 2.0) == 0.0
    assert own_load_left_out(held, {}, 2.0) is None
    assert own_load_left_out(Witness(busy_cores=1.0), {"cpu_s": 1.0}, 2.0) is None


def test_the_generated_load_is_left_out_of_the_busy_cores_of_other_work() -> None:
    seen = Witness(busy_cores=5.0, busy_cores_cache=1.0, includes_launch=("busy_cores",))
    assert less_generated(seen, 4.25, 0.5) == Witness(
        busy_cores=0.75, busy_cores_cache=0.5, includes_launch=("busy_cores",)
    )
    assert less_generated(seen, 4.25, 4.25) == Witness(
        busy_cores=0.75, busy_cores_cache=0.0, includes_launch=("busy_cores",)
    )
    assert less_generated(Witness(), 1.0, 1.0) == Witness()


@pytest.mark.parametrize(
    ("pinned", "allowed", "domains", "left_out"),
    [
        # Unpinned, the witness counts the whole machine: every core comes out.
        (None, "0-19", (), (4.0, 4.0)),
        # Pinned, all of the cores come out of the busy cores of other work, whatever share
        # of the machine lies outside the set; out of the cache witness, the share of the
        # load's CPUs that share a cache with the set: 0-9 of 0-19, a half.
        ("0-1", "0-19", ("0-9", "10-19"), (4.0, 2.0)),
        # A domain that holds no pinned CPU is not the cache of the set.
        ("10-11", "0-19", ("0-9", "10-15"), (4.0, 1.2)),
        # The tool was started on 0-9 only: its load may use those, all in the set's cache.
        ("0-1", "0-9", ("0-9",), (4.0, 4.0)),
        # The domains are not known: the cache of the set is the set, 2 of the 20 CPUs.
        ("0-1", "0-19", (), (4.0, 0.4)),
    ],
)
def test_the_share_of_the_generated_load_left_out_of_each_witness(
    pinned: str | None, allowed: str, domains: tuple[str, ...], left_out: tuple[float, float]
) -> None:
    got = generated_left_out(4.0, pinned=pinned, allowed=parse_cpu_list(allowed), domains=domains)
    assert got == left_out


def test_in_a_pinned_run_the_generated_load_runs_where_the_tool_ran_before_it_moved(
    world: World, stand_in: type[StandIn], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _thread_cpus()
    if before is None or not hasattr(os, "sched_setaffinity"):
        pytest.skip("this platform does not let a process choose its CPUs")
    if len(before) < 2:
        pytest.skip("moving the tool off a pinned CPU needs at least two CPUs")
    # The runner's clock, which the stand-in reads too, steps (SteppedTime): the stand-in
    # then uses exactly one core over every launch, whatever the machine does meanwhile.
    monkeypatch.setattr(runner, "time", SteppedTime())
    pinned = max(before)
    # The pinned CPU and its neighbor share a cache; the other CPUs the tool had do not.
    neighbor = max(before - {pinned})
    world.cpu_facts = CpuFacts(cache_domains=(format_cpu_list({neighbor, pinned}),))
    world.moving = machine_checks()
    world.witness = Witness(busy_cores=3.0, busy_cores_cache=3.0)
    experiment = dataclasses.replace(_experiment("cpu:25"), launch=LaunchSettings(cpus=str(pinned)))
    try:
        run_experiment(experiment, out=tmp_path / "run", services=world.services())
        assert _thread_cpus() == before
    finally:
        os.sched_setaffinity(0, before)
    assert len(stand_in.made) == 6
    # The tool had moved off the pinned CPU when the levels started; the load did not.
    assert {m.maker_cpus for m in stand_in.made} == {before - {pinned}}
    assert {m.affinity for m in stand_in.made} == {before}
    # The stand-in uses one core a second: all of it comes out of the three cores of other
    # work, and out of the cache witness the share of its CPUs in the pinned CPU's cache.
    loaded = _records(tmp_path / "run" / DIR_BESIDE / "cpu-25" / FILE_CAPTURE)
    rounds = [r["witness"] for r in loaded if r["t"] == "launch" and r["phase"] == "round"]
    assert rounds
    for witness in rounds:
        assert witness["busy_cores"] == pytest.approx(2.0, abs=0.01)
        assert witness["busy_cores_cache"] == pytest.approx(3.0 - 2 / len(before), abs=0.01)


def test_each_level_has_a_capture_of_its_own_with_every_round(
    world: World, stand_in: type[StandIn], tmp_path: Path
) -> None:
    levels_seen: list[tuple[int, str | None]] = []

    def during(request: LaunchRequest) -> None:
        running = [m.level for m in stand_in.made if m.running]
        levels_seen.append((request.round, running[0] if running else None))

    world.behaviour.during = during
    world.witness = Witness(busy_cores=3.0)
    capture = run_experiment(
        _experiment("cpu:25", "cache:50"), out=tmp_path / "run", services=world.services()
    )
    run = tmp_path / "run"
    assert capture.header.beside == "idle"
    for level, folder, ident in (
        ("cpu:25", "cpu-25", f"{capture.capture_id}-cpu-25"),
        ("cache:50", "cache-50", f"{capture.capture_id}-cache-50"),
    ):
        records = _records(run / DIR_BESIDE / folder / FILE_CAPTURE)
        assert records[0]["t"] == "header"
        assert (records[0]["beside"], records[0]["capture_id"]) == (level, ident)
        launches = [r for r in records if r["t"] == "launch"]
        assert [x["phase"] for x in launches] == ["round"] * 6 * 5
        assert {x["witness"]["beside_cores"] for x in launches} != set()
        assert records[-1]["t"] == "end" and records[-1]["status"] == "complete"
    idle = [r for r in _records(run / FILE_CAPTURE) if r["t"] == "launch"]
    assert [x["phase"] for x in idle].count("round") == 6 * 5
    assert all("beside_cores" not in x["witness"] for x in idle)
    # Round 1 runs idle, then cpu:25, then cache:50; round 2 cpu:25, cache:50, idle.
    first = [level for round_, level in levels_seen if round_ == 1]
    assert first == [None] * 5 + ["cpu:25"] * 5 + ["cache:50"] * 5
    second = [level for round_, level in levels_seen if round_ == 2]
    assert second == ["cpu:25"] * 5 + ["cache:50"] * 5 + [None] * 5
    assert [(m.level, m.buffer_mib, m.started, m.stopped) for m in stand_in.made[:2]] == [
        ("cpu:25", 8, 1, 1),
        ("cache:50", 8, 1, 1),
    ]
    # The stand-in uses one core a second, so other work's three cores come out about two.
    loaded = [r for r in _records(run / DIR_BESIDE / "cpu-25" / FILE_CAPTURE) if r["t"] == "launch"]
    assert all(x["witness"]["busy_cores"] <= 3.0 for x in loaded)


def test_a_launch_that_fails_at_a_level_stops_its_generated_load(
    world: World, stand_in: type[StandIn], tmp_path: Path
) -> None:
    # Two warm-up launches, then round 1: five without load, then five at cpu:25.
    world.behaviour.fail_at = 9
    with pytest.raises(Refusal) as caught:
        run_experiment(_experiment("cpu:25"), out=tmp_path / "run", services=world.services())
    assert caught.value.code == "E_LAUNCH_FAILED"
    ended = _records(tmp_path / "run" / DIR_BESIDE / "cpu-25" / FILE_CAPTURE)[-1]
    assert (ended["t"], ended["status"]) == ("end", "failed")


def test_an_interrupt_at_a_level_stops_its_generated_load(
    world: World, stand_in: type[StandIn], tmp_path: Path
) -> None:
    world.behaviour.interrupt_at = 10
    with pytest.raises(Refusal) as caught:
        run_experiment(_experiment("cpu:25"), out=tmp_path / "run", services=world.services())
    assert caught.value.code == "E_INTERRUPTED"
    ended = _records(tmp_path / "run" / DIR_BESIDE / "cpu-25" / FILE_CAPTURE)[-1]
    assert (ended["t"], ended["status"]) == ("end", "interrupted")


def test_an_interrupt_between_the_levels_end_states_records_one_in_each_capture(
    world: World, stand_in: type[StandIn], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The end state goes into every level's capture; the interrupt comes once the first
    # capture holds it and before the next one does.
    made = CaptureWriter.write
    interrupted: list[Path] = []

    def write(self: CaptureWriter, record: Any) -> None:
        made(self, record)
        if isinstance(record, MachineStateRecord) and record.when == "end" and not interrupted:
            interrupted.append(self.path)
            raise KeyboardInterrupt

    monkeypatch.setattr(CaptureWriter, "write", write)
    with pytest.raises(Refusal) as caught:
        run_experiment(_experiment("cpu:25"), out=tmp_path / "run", services=world.services())
    assert caught.value.code == "E_INTERRUPTED"
    run = tmp_path / "run"
    assert interrupted == [run / FILE_CAPTURE]
    for path in (run / FILE_CAPTURE, run / DIR_BESIDE / "cpu-25" / FILE_CAPTURE):
        kept = [(r["t"], r.get("when")) for r in _records(path) if r["t"] == "machine_state"]
        assert kept == [("machine_state", "start"), ("machine_state", "end")]
        (capture,) = JsonlReader().read(path)
        assert [s.when for s in capture.machine_states] == ["start", "end"]
        assert capture.end is not None and capture.end.status == "interrupted"


def test_a_generated_load_that_cannot_start_fails_the_run(
    world: World, stand_in: type[StandIn], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Failing(StandIn):
        def start(self) -> None:
            self.started += 1
            raise Refusal("E_BESIDE_FAILED", "a made-up start that fails")

    monkeypatch.setattr(runner, "LoadGenerator", Failing)
    with pytest.raises(Refusal) as caught:
        run_experiment(_experiment("cpu:25"), out=tmp_path / "run", services=world.services())
    assert (caught.value.code, caught.value.exit_code) == ("E_BESIDE_FAILED", 5)


def test_a_run_without_levels_writes_one_capture_without_a_level(
    world: World, stand_in: type[StandIn], tmp_path: Path
) -> None:
    capture = run_experiment(_experiment(), out=tmp_path / "run", services=world.services())
    assert capture.header.beside is None
    assert not (tmp_path / "run" / DIR_BESIDE).exists()
    assert "beside" not in _records(tmp_path / "run" / FILE_CAPTURE)[0]
    assert stand_in.made == []


def test_off_linux_no_thread_team_is_recorded(
    world: World, stand_in: type[StandIn], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "TEAM_PLATFORM", False)
    run_experiment(_experiment(), out=tmp_path / "run", services=world.services())
    launches = [r for r in _records(tmp_path / "run" / FILE_CAPTURE) if r["t"] == "launch"]
    assert launches and all("team" not in x["witness"] for x in launches)
    assert all(request.watch is None for request in world.requests)


def test_on_linux_every_round_launch_records_its_team(
    world: World, stand_in: type[StandIn], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "TEAM_PLATFORM", True)
    run_experiment(_experiment(), out=tmp_path / "run", services=world.services())
    launches = [r for r in _records(tmp_path / "run" / FILE_CAPTURE) if r["t"] == "launch"]
    rounds = [x for x in launches if x["phase"] == "round"]
    assert rounds and all(x["witness"]["team"]["samples"] == 0 for x in rounds)
    assert all("team" not in x["witness"] for x in launches if x["phase"] == "warmup")


class _PassingGate:
    api_version: int = API_VERSION

    def __init__(self, name: str) -> None:
        self.name = name

    def check(self, ctx: GateContext) -> GateRecord:
        return GateRecord(name=self.name, mode=ctx.mode, status="pass")


def test_the_cool_down_wait_comes_once_per_round_before_its_first_level(
    world: World, stand_in: type[StandIn], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The wait runs once before a round's first level; the later levels of the round start
    # after the launches and the generated load of the level before them, with no wait.
    for name in ("cpus", "quiet", "census"):
        monkeypatch.setitem(registry._state.builtins, (GROUP_GATES, name), _PassingGate(name))
    events: list[tuple[str, int, str | None]] = []
    made = runner._cool_down

    def cool_down(run: Any, round_: int) -> None:
        events.append(("wait", round_, None))
        made(run, round_)

    def during(request: LaunchRequest) -> None:
        running = [m.level for m in stand_in.made if m.running]
        events.append(("launch", request.round, running[0] if running else None))

    monkeypatch.setattr(runner, "_cool_down", cool_down)
    world.behaviour.during = during
    world.temperatures = [Temperature(celsius=40.0, sensor="made_up_zone")]
    experiment = dataclasses.replace(
        _experiment("cpu:25"),
        gates=GateSettings(mode="warn", cooldown=CooldownSettings(below_c=60.0)),
    )
    run_experiment(experiment, out=tmp_path / "run", services=world.services())
    rounds = [e for e in events if e[1] in (1, 2)]
    assert rounds == [
        ("wait", 1, None),
        *[("launch", 1, None)] * 5,
        *[("launch", 1, "cpu:25")] * 5,
        ("wait", 2, None),
        *[("launch", 2, "cpu:25")] * 5,
        *[("launch", 2, None)] * 5,
    ]
    assert [e[1] for e in events if e[0] == "wait"] == [1, 2, 3, 4, 5, 6]
    run = tmp_path / "run"
    for path in (run / FILE_CAPTURE, run / DIR_BESIDE / "cpu-25" / FILE_CAPTURE):
        waits = [r["round"] for r in _records(path) if r["t"] == "cooldown"]
        assert waits == [1, 2, 3, 4, 5, 6]
