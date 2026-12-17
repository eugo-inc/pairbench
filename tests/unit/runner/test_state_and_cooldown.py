# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The machine's state at the start and the end of a run, and the cool-down wait before rounds."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from pairbench import registry, runner
from pairbench.api import API_VERSION, GROUP_GATES, GateContext, Temperature
from pairbench.capture import writer as writer_module
from pairbench.capture.reader import JsonlReader
from pairbench.capture.writer import CaptureWriter
from pairbench.errors import EXIT_USAGE, Refusal
from pairbench.model import (
    FILE_CAPTURE,
    NOTE_COOLDOWN_NO_SENSOR,
    NOTE_COOLDOWN_NOT_REACHED,
    NOTE_COOLDOWN_SENSOR_LOST,
    NOTE_END_CHECK_FAILED,
    NOTE_MACHINE_STATE_CHANGED,
    NOTE_MACHINE_STATE_UNREAD,
    Capture,
    Cooldown,
    CooldownSettings,
    Experiment,
    GateMode,
    GateRecord,
    GateSettings,
    MachineStateRecord,
    Note,
    RunSettings,
    Side,
)
from pairbench.plan import build_plan
from pairbench.provenance import MachineFacts, Platform
from pairbench.runner import run_experiment

World = Any

SIDES = (
    Side(name="new", kind="fake", spec={"argv": ["./new"]}),
    Side(name="old", kind="fake", spec={"argv": ["./old"]}),
)
# The rounds of a quick plan of two sides.
ROUNDS = 8
SENSOR = "made_up_zone"
STATE = {"cpufreq_governor": "performance", "boost": "off"}


class _PassingGate:
    api_version: int = API_VERSION

    def __init__(self, name: str) -> None:
        self.name = name

    def check(self, ctx: GateContext) -> GateRecord:
        return GateRecord(name=self.name, mode=ctx.mode, status="pass")


class _Clock:
    """A made-up clock that moves only when the run sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    made = _Clock()
    monkeypatch.setattr(runner, "_clock", made.clock)
    monkeypatch.setattr(runner, "_sleep", made.sleep)
    for name in ("cpus", "quiet", "census"):
        monkeypatch.setitem(registry._state.builtins, (GROUP_GATES, name), _PassingGate(name))
    return made


def _experiment(*, mode: GateMode = "warn", **cooldown: Any) -> Experiment:
    return Experiment(
        sides=SIDES,
        driver="fakedriver",
        run=RunSettings(quick=True),
        gates=GateSettings(mode=mode, cooldown=CooldownSettings(**cooldown)),
    )


def _run(world: World, tmp_path: Path, experiment: Experiment) -> Capture:
    return run_experiment(experiment, out=tmp_path / "run", services=world.services())


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    text = (tmp_path / "run" / FILE_CAPTURE).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _notes(capture: Capture, code: str) -> list[str]:
    return [n.message for n in capture.notes if n.code == code]


def _hot(celsius: float) -> Temperature:
    return Temperature(celsius=celsius, sensor=SENSOR)


# ---------------------------------------------------------------------------
# The machine's state
# ---------------------------------------------------------------------------


def test_the_state_is_recorded_at_the_start_and_the_end(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capture = _run(world, tmp_path, _experiment(mode="off"))
    assert capture.machine_states == (
        MachineStateRecord(when="start", values=STATE),
        MachineStateRecord(when="end", values=STATE),
    )
    kinds = [r["t"] for r in _records(tmp_path)]
    assert kinds[2] == "machine_state"
    assert kinds[-2:] == ["machine_state", "end"]
    assert _notes(capture, NOTE_MACHINE_STATE_CHANGED) == []
    assert NOTE_MACHINE_STATE_CHANGED not in capsys.readouterr().err


def test_a_setting_that_changed_during_the_run_gives_a_loud_note(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.machine_states = [
        {"cpufreq_governor": "powersave", "boost": "on"},
        {"cpufreq_governor": "performance", "boost": "on", "smt": "off"},
    ]
    capture = _run(world, tmp_path, _experiment(mode="off"))
    message = (
        "the machine's settings changed during the run: cpufreq_governor powersave -> "
        "performance; smt absent -> off; launches before and after the change ran under "
        "different settings"
    )
    assert _notes(capture, NOTE_MACHINE_STATE_CHANGED) == [message]
    assert f"pairbench: note: {NOTE_MACHINE_STATE_CHANGED}: {message}" in capsys.readouterr().err
    assert [s.when for s in capture.machine_states] == ["start", "end"]
    assert capture.complete


def test_a_failed_run_still_records_the_state_at_its_end(world: World, tmp_path: Path) -> None:
    world.lock_refused = True
    experiment = Experiment(
        sides=SIDES,
        driver="fakedriver",
        run=RunSettings(quick=True),
        gates=GateSettings(mode="off", locks=("made-up.lock",)),
    )
    with pytest.raises(Refusal):
        _run(world, tmp_path, experiment)
    records = [r for r in _records(tmp_path) if r["t"] in ("machine_state", "end")]
    assert [(r["t"], r.get("when"), r.get("status")) for r in records] == [
        ("machine_state", "start", None),
        ("machine_state", "end", None),
        ("end", None, "failed"),
    ]


def test_the_records_read_back_and_write_out_in_the_same_order(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    world.temperatures = [_hot(70.0), _hot(50.0)]
    capture = _run(world, tmp_path, _experiment(below_c=60.0))
    again = Capture.from_records(capture.to_records())
    assert again.machine_states == capture.machine_states
    assert again.cooldowns == capture.cooldowns
    kinds = [r["t"] for r in capture.to_records()]
    assert kinds[2] == "machine_state"
    assert kinds[-2:] == ["machine_state", "end"]


def test_two_start_states_in_one_capture_are_refused(world: World, tmp_path: Path) -> None:
    capture = _run(world, tmp_path, _experiment(mode="off"))
    records = capture.to_records()
    with pytest.raises(Refusal) as caught:
        Capture.from_records([*records[:3], records[2], *records[3:]])
    assert caught.value.code == "E_USAGE"
    assert caught.value.message == "a capture has two machine_state records of the start"


# ---------------------------------------------------------------------------
# The cool-down wait
# ---------------------------------------------------------------------------


def test_the_wait_is_off_by_default_and_reads_no_sensor(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    capture = _run(world, tmp_path, _experiment())
    assert capture.cooldowns == ()
    assert world.sensors_asked == []
    assert "cooldown" not in [r["t"] for r in _records(tmp_path)]
    assert "cooldown" not in capture.header.config["gates"]


def test_each_round_waits_until_the_machine_is_below_the_limit(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    world.temperatures = [_hot(70.0), _hot(65.0), _hot(55.0)]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, interval_s=2.0, sensors=(SENSOR,)))
    assert clock.slept == [2.0, 2.0]
    first = Cooldown(
        round=1,
        below_c=60.0,
        waited_s=4.0,
        reached=True,
        before_c=70.0,
        after_c=55.0,
        sensor=SENSOR,
    )
    later = [
        Cooldown(
            round=n,
            below_c=60.0,
            waited_s=0.0,
            reached=True,
            before_c=55.0,
            after_c=55.0,
            sensor=SENSOR,
        )
        for n in range(2, ROUNDS + 1)
    ]
    assert capture.cooldowns == (first, *later)
    assert set(world.sensors_asked) == {(SENSOR,)}
    assert capture.header.config["gates"]["cooldown"] == {
        "below_c": 60.0,
        "max_wait_s": 600.0,
        "interval_s": 2.0,
        "sensors": (SENSOR,),
    }
    assert _notes(capture, NOTE_COOLDOWN_NOT_REACHED) == []


def test_each_wait_comes_just_before_the_first_launch_of_its_round(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    capture = _run(world, tmp_path, _experiment(below_c=60.0))
    records = _records(tmp_path)
    places = [i for i, r in enumerate(records) if r["t"] == "cooldown"]
    assert [records[i]["round"] for i in places] == list(range(1, ROUNDS + 1))
    for i in places:
        launch = records[i + 1]
        assert (launch["t"], launch["phase"], launch["round"], launch["pos"]) == (
            "launch",
            "round",
            records[i]["round"],
            1,
        )
    warmups = [r for r in records if r["t"] == "launch" and r["phase"] == "warmup"]
    assert warmups
    assert places[0] > records.index(warmups[-1])
    assert len(capture.cooldowns) == ROUNDS


def test_a_round_starts_at_the_cap_with_a_loud_note(
    world: World, tmp_path: Path, clock: _Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    world.temperatures = [_hot(80.0)]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, interval_s=2.0, max_wait_s=5.0))
    assert clock.slept == [2.0, 2.0, 1.0] * ROUNDS
    assert {(c.waited_s, c.reached, c.after_c) for c in capture.cooldowns} == {(5.0, False, 80.0)}
    message = (
        f"{ROUNDS} of {ROUNDS} rounds started at or above the cool-down limit of 60 C after the "
        "longest wait, 5 s; the first was round 1, at 80 C on the sensor made_up_zone; the "
        "capture holds each round's wait"
    )
    assert _notes(capture, NOTE_COOLDOWN_NOT_REACHED) == [message]
    assert f"pairbench: note: {NOTE_COOLDOWN_NOT_REACHED}: {message}" in capsys.readouterr().err
    assert capture.complete


def test_a_limit_the_reading_equals_is_not_reached(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    world.temperatures = [_hot(60.0)]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, max_wait_s=0.0))
    assert clock.slept == []
    assert {(c.waited_s, c.reached) for c in capture.cooldowns} == {(0.0, False)}


@pytest.mark.parametrize(
    ("sensors", "named"),
    [
        ((), ""),
        (("cpu_zone", "other_zone"), " named in gates.cooldown.sensors (cpu_zone, other_zone)"),
    ],
)
def test_without_a_sensor_the_rounds_start_with_one_loud_note(
    world: World,
    tmp_path: Path,
    clock: _Clock,
    capsys: pytest.CaptureFixture[str],
    sensors: tuple[str, ...],
    named: str,
) -> None:
    world.temperatures = [None]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, sensors=sensors))
    assert clock.slept == []
    assert capture.cooldowns == tuple(
        Cooldown(round=n, below_c=60.0, waited_s=0.0, reached=False) for n in range(1, ROUNDS + 1)
    )
    message = (
        f"no temperature sensor{named} could be read, so round 1 started without the cool-down wait"
    )
    assert _notes(capture, NOTE_COOLDOWN_NO_SENSOR) == [message]
    assert _notes(capture, NOTE_COOLDOWN_NOT_REACHED) == []
    assert capsys.readouterr().err.count(f"pairbench: note: {NOTE_COOLDOWN_NO_SENSOR}:") == 1


def test_the_wait_needs_the_machine_checks_on() -> None:
    with pytest.raises(Refusal) as caught:
        build_plan(_experiment(mode="off", below_c=60.0))
    assert caught.value.code == "E_USAGE"
    assert caught.value.exit_code == EXIT_USAGE
    assert caught.value.message == (
        "gates.cooldown.below_c needs --gates warn or enforce: --gates off skips the machine "
        "checks, the cool-down wait before each round among them"
    )


def test_a_sensor_lost_during_a_wait_keeps_the_wait_going_to_the_cap(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    world.temperatures = [_hot(85.0), None]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, interval_s=2.0, max_wait_s=5.0))
    assert clock.slept == [2.0, 2.0, 1.0]
    assert capture.cooldowns[0] == Cooldown(
        round=1,
        below_c=60.0,
        waited_s=5.0,
        reached=False,
        before_c=85.0,
        after_c=85.0,
        sensor=SENSOR,
    )
    assert capture.cooldowns[1:] == tuple(
        Cooldown(round=n, below_c=60.0, waited_s=0.0, reached=False) for n in range(2, ROUNDS + 1)
    )
    assert _notes(capture, NOTE_COOLDOWN_NOT_REACHED) == [
        f"1 of {ROUNDS} rounds started at or above the cool-down limit of 60 C after the longest "
        "wait, 5 s; the first was round 1, at 85 C on the sensor made_up_zone; the capture holds "
        "each round's wait"
    ]
    assert _notes(capture, NOTE_COOLDOWN_NO_SENSOR) == [
        "no temperature sensor could be read, so round 2 started without the cool-down wait"
    ]


def test_an_interrupt_while_the_end_state_is_written_records_it_once(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(start: Any, end: Any) -> list[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "state_changes", interrupted)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    records = [r for r in _records(tmp_path) if r["t"] in ("machine_state", "end")]
    assert [(r["t"], r.get("when"), r.get("status")) for r in records] == [
        ("machine_state", "start", None),
        ("machine_state", "end", None),
        ("end", None, "interrupted"),
    ]
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert [s.when for s in capture.machine_states] == ["start", "end"]


def _interrupt_the_end_state(monkeypatch: pytest.MonkeyPatch, *, after: bool) -> list[Path]:
    """Interrupt the first write of the end state into a capture, before or after its line is
    written; return the capture interrupted."""
    made = CaptureWriter.write
    interrupted: list[Path] = []

    def write(self: CaptureWriter, record: Any) -> None:
        end_state = isinstance(record, MachineStateRecord) and record.when == "end"
        if end_state and not interrupted and not after:
            interrupted.append(self.path)
            raise KeyboardInterrupt
        made(self, record)
        if end_state and not interrupted:
            interrupted.append(self.path)
            raise KeyboardInterrupt

    monkeypatch.setattr(CaptureWriter, "write", write)
    return interrupted


@pytest.mark.parametrize("after", [True, False], ids=["after-the-line", "before-the-line"])
def test_an_interrupt_as_the_end_state_is_written_records_it_once(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    interrupted = _interrupt_the_end_state(monkeypatch, after=after)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    assert interrupted == [tmp_path / "run" / FILE_CAPTURE]
    records = [r for r in _records(tmp_path) if r["t"] in ("machine_state", "end")]
    assert [(r["t"], r.get("when"), r.get("status")) for r in records] == [
        ("machine_state", "start", None),
        ("machine_state", "end", None),
        ("end", None, "interrupted"),
    ]
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert capture.machine_states == (
        MachineStateRecord(when="start", values=STATE),
        MachineStateRecord(when="end", values=STATE),
    )
    assert capture.end is not None and capture.end.status == "interrupted"


def test_an_interrupt_while_the_end_state_line_is_synced_records_it_once(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The interrupt comes as the line, already written, is synced to disk: the slowest step
    # of a write, and before the writer counts the line in its hash.
    made_write, made_sync = CaptureWriter.write, writer_module.os.fsync
    armed: list[bool] = []
    fired: list[bool] = []

    def write(self: CaptureWriter, record: Any) -> None:
        armed.append(isinstance(record, MachineStateRecord) and record.when == "end")
        try:
            made_write(self, record)
        finally:
            armed.pop()

    def sync(fd: int) -> None:
        made_sync(fd)
        if armed and armed[-1] and not fired:
            fired.append(True)
            raise KeyboardInterrupt

    monkeypatch.setattr(CaptureWriter, "write", write)
    monkeypatch.setattr(writer_module.os, "fsync", sync)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    assert fired == [True]
    states = [r.get("when") for r in _records(tmp_path) if r["t"] == "machine_state"]
    assert states == ["start", "end"]
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert [s.when for s in capture.machine_states] == ["start", "end"]


def test_an_interrupt_after_the_change_note_is_written_keeps_one_end_state(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The end state is written, then the note on the changed setting, then the interrupt
    # comes: the end state is not the capture's last line, and is still written once.
    world.machine_states = [{"boost": "on"}, {"boost": "off"}]
    made = CaptureWriter.write
    interrupted: list[bool] = []

    def write(self: CaptureWriter, record: Any) -> None:
        made(self, record)
        if (
            isinstance(record, Note)
            and record.code == NOTE_MACHINE_STATE_CHANGED
            and not interrupted
        ):
            interrupted.append(True)
            raise KeyboardInterrupt

    monkeypatch.setattr(CaptureWriter, "write", write)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    assert interrupted == [True]
    states = [r.get("when") for r in _records(tmp_path) if r["t"] == "machine_state"]
    assert states == ["start", "end"]
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert capture.machine_states == (
        MachineStateRecord(when="start", values={"boost": "on"}),
        MachineStateRecord(when="end", values={"boost": "off"}),
    )
    assert capture.end is not None and capture.end.status == "interrupted"


def test_an_error_while_the_end_state_is_compared_gives_a_note_on_a_complete_run(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(start: Any, end: Any) -> list[str]:
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(runner, "state_changes", broken)
    capture = _run(world, tmp_path, _experiment(mode="off"))
    assert capture.complete
    assert [s.when for s in capture.machine_states] == ["start", "end"]
    assert _notes(capture, NOTE_MACHINE_STATE_CHANGED) == []
    assert _notes(capture, NOTE_END_CHECK_FAILED) == [
        "the machine's settings at the end could not be compared (RuntimeError), so a change "
        "of them during the run would not show"
    ]


# ---------------------------------------------------------------------------
# Several sensors, and the steps at the end of a run
# ---------------------------------------------------------------------------

LINUX = Platform(
    system="Linux", machine="x86_64", release="0.0.0-made-up", mac_version="", processor=""
)
HOT_ZONE = "made_up_hot_zone"
COOL_ZONE = "made_up_cool_zone"
OTHER_ZONE = "made_up_other_zone"


class _Facts:
    """The made-up world's facts, with the temperature read from a made-up system tree
    when one is given, and the reads of the machine's state that fail named by their turn."""

    def __init__(
        self,
        world: World,
        *,
        root: Path | None = None,
        state_fails: Mapping[int, BaseException] | None = None,
    ) -> None:
        self.world_facts = world.services().facts
        self.tree = None if root is None else MachineFacts(root=root, system=LINUX)
        self.state_fails = dict(state_fails or {})
        self.state_reads = 0

    def machine_record(self, **kwargs: Any) -> Any:
        return self.world_facts.machine_record(**kwargs)

    def tools(self) -> Sequence[Any]:
        return self.world_facts.tools()

    def machine_state(self) -> dict[str, str]:
        self.state_reads += 1
        failure = self.state_fails.get(self.state_reads)
        if failure is not None:
            raise failure
        return self.world_facts.machine_state()

    def temperature(self, sensors: Sequence[str] = ()) -> Temperature | None:
        if self.tree is None:
            return self.world_facts.temperature(sensors)
        return self.tree.temperature(sensors)


def _zones(root: Path, temps: Mapping[str, str]) -> dict[str, Path]:
    """Write one thermal zone per sensor name, with its reading in millidegrees; return the
    file of each zone's reading."""
    files: dict[str, Path] = {}
    for number, (name, millidegrees) in enumerate(temps.items()):
        zone = root / "sys" / "class" / "thermal" / f"thermal_zone{number}"
        zone.mkdir(parents=True)
        (zone / "type").write_text(f"{name}\n", encoding="utf-8")
        (zone / "temp").write_text(f"{millidegrees}\n", encoding="utf-8")
        files[name] = zone / "temp"
    return files


def _run_with(world: World, tmp_path: Path, experiment: Experiment, facts: _Facts) -> Capture:
    services = dataclasses.replace(world.services(), facts=facts)
    return run_experiment(experiment, out=tmp_path / "run", services=services)


def test_losing_the_hottest_of_several_sensors_keeps_the_wait_going_to_the_cap(
    world: World, tmp_path: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "tree"
    files = _zones(root, {HOT_ZONE: "80000", COOL_ZONE: "50000"})

    def sleep(seconds: float) -> None:
        # The hottest sensor stops reading during the first wait; the cooler one goes on.
        files[HOT_ZONE].unlink(missing_ok=True)
        clock.sleep(seconds)

    monkeypatch.setattr(runner, "_sleep", sleep)
    experiment = _experiment(below_c=60.0, interval_s=2.0, max_wait_s=5.0)
    capture = _run_with(world, tmp_path, experiment, _Facts(world, root=root))
    assert clock.slept == [2.0, 2.0, 1.0]
    assert capture.cooldowns[0] == Cooldown(
        round=1,
        below_c=60.0,
        waited_s=5.0,
        reached=False,
        before_c=80.0,
        after_c=80.0,
        sensor=HOT_ZONE,
    )
    assert capture.cooldowns[1:] == tuple(
        Cooldown(
            round=n,
            below_c=60.0,
            waited_s=0.0,
            reached=True,
            before_c=50.0,
            after_c=50.0,
            sensor=COOL_ZONE,
        )
        for n in range(2, ROUNDS + 1)
    )
    assert _notes(capture, NOTE_COOLDOWN_NOT_REACHED) == [
        f"1 of {ROUNDS} rounds started at or above the cool-down limit of 60 C after the longest "
        "wait, 5 s; the first was round 1, at 80 C on the sensor made_up_hot_zone; the capture "
        "holds each round's wait"
    ]
    assert _notes(capture, NOTE_COOLDOWN_SENSOR_LOST) == [
        "the sensor made_up_hot_zone could not be read when the cool-down wait of round 2 "
        "began, so that wait, and any later one without it, read only the other sensors"
    ]


def test_a_sensor_lost_and_back_during_a_wait_lets_it_end(
    world: World, tmp_path: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "tree"
    files = _zones(root, {HOT_ZONE: "80000", COOL_ZONE: "50000"})
    readings = iter([None, "55000"])

    def sleep(seconds: float) -> None:
        # The hottest sensor stops reading, then reads again, cooler.
        text = next(readings, "55000")
        if text is None:
            files[HOT_ZONE].unlink(missing_ok=True)
        else:
            files[HOT_ZONE].write_text(f"{text}\n", encoding="utf-8")
        clock.sleep(seconds)

    monkeypatch.setattr(runner, "_sleep", sleep)
    experiment = _experiment(below_c=60.0, interval_s=2.0, max_wait_s=600.0)
    capture = _run_with(world, tmp_path, experiment, _Facts(world, root=root))
    assert capture.cooldowns[0] == Cooldown(
        round=1,
        below_c=60.0,
        waited_s=4.0,
        reached=True,
        before_c=80.0,
        after_c=55.0,
        sensor=HOT_ZONE,
    )
    assert _notes(capture, NOTE_COOLDOWN_SENSOR_LOST) == []


def test_another_sensor_becoming_the_hottest_can_end_the_wait(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    both = (COOL_ZONE, HOT_ZONE)
    world.temperatures = [
        Temperature(celsius=80.0, sensor=HOT_ZONE, read=both),
        Temperature(celsius=65.0, sensor=COOL_ZONE, read=both),
        Temperature(celsius=58.0, sensor=COOL_ZONE, read=both),
    ]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, interval_s=2.0))
    assert clock.slept == [2.0, 2.0]
    assert capture.cooldowns[0] == Cooldown(
        round=1,
        below_c=60.0,
        waited_s=4.0,
        reached=True,
        before_c=80.0,
        after_c=58.0,
        sensor=COOL_ZONE,
    )
    assert _notes(capture, NOTE_COOLDOWN_NOT_REACHED) == []


def test_a_second_sensor_of_the_same_name_that_stops_reading_is_seen(
    world: World, tmp_path: Path, clock: _Clock
) -> None:
    world.temperatures = [
        Temperature(celsius=80.0, sensor=HOT_ZONE, read=(HOT_ZONE, HOT_ZONE)),
        Temperature(celsius=50.0, sensor=HOT_ZONE, read=(HOT_ZONE,)),
    ]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, interval_s=2.0, max_wait_s=4.0))
    assert capture.cooldowns[0] == Cooldown(
        round=1,
        below_c=60.0,
        waited_s=4.0,
        reached=False,
        before_c=80.0,
        after_c=80.0,
        sensor=HOT_ZONE,
    )


def test_an_interrupt_while_the_end_state_is_read_still_records_it(
    world: World, tmp_path: Path
) -> None:
    # The first read is the start; the second, the end, is interrupted.
    facts = _Facts(world, state_fails={2: KeyboardInterrupt()})
    with pytest.raises(Refusal) as caught:
        _run_with(world, tmp_path, _experiment(mode="off"), facts)
    assert caught.value.code == "E_INTERRUPTED"
    records = [r for r in _records(tmp_path) if r["t"] in ("machine_state", "end")]
    assert [(r["t"], r.get("when"), r.get("status")) for r in records] == [
        ("machine_state", "start", None),
        ("machine_state", "end", None),
        ("end", None, "interrupted"),
    ]
    assert facts.state_reads == 3


def test_an_interrupt_while_the_warm_rounds_note_is_made_still_records_the_end_state(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = runner._cooldown_note
    calls: list[int] = []

    def interrupted_once(run: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise KeyboardInterrupt
        made(run)

    monkeypatch.setattr(runner, "_cooldown_note", interrupted_once)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    records = [r for r in _records(tmp_path) if r["t"] in ("machine_state", "end")]
    assert [(r["t"], r.get("when"), r.get("status")) for r in records] == [
        ("machine_state", "start", None),
        ("machine_state", "end", None),
        ("end", None, "interrupted"),
    ]
    assert len(calls) == 2


def test_an_error_while_the_end_state_is_read_gives_a_note_on_a_complete_run(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    facts = _Facts(world, state_fails={2: RuntimeError("made-up failure")})
    capture = _run_with(world, tmp_path, _experiment(mode="off"), facts)
    assert capture.complete
    assert [s.when for s in capture.machine_states] == ["start"]
    message = (
        "the machine's settings at the end could not be read (RuntimeError), so a change of "
        "them during the run would not show"
    )
    assert _notes(capture, NOTE_END_CHECK_FAILED) == [message]
    assert f"pairbench: note: {NOTE_END_CHECK_FAILED}: {message}" in capsys.readouterr().err


def test_an_error_in_the_warm_rounds_note_still_records_the_end_state(
    world: World, tmp_path: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(run: Any) -> None:
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(runner, "_cooldown_note", broken)
    world.temperatures = [_hot(80.0)]
    capture = _run(world, tmp_path, _experiment(below_c=60.0, max_wait_s=0.0))
    assert capture.complete
    assert [s.when for s in capture.machine_states] == ["start", "end"]
    assert _notes(capture, NOTE_END_CHECK_FAILED) == [
        "the note on rounds that started at or above the cool-down limit could not be made "
        "(RuntimeError); the capture holds each round's wait"
    ]


# ---------------------------------------------------------------------------
# The notes at the end, a second interrupt, and errors in the steps' own notes
# ---------------------------------------------------------------------------

END_STATE_UNREAD_BY_INTERRUPT = (
    "the machine's settings at the end could not be read (KeyboardInterrupt), so a change of "
    "them during the run would not show"
)


def _interrupt_a_note(monkeypatch: pytest.MonkeyPatch, code: str, where: str) -> list[bool]:
    """Interrupt the first write of the note ``code``: before its line is written, as its
    line is synced, or once the write has returned."""
    made_write, made_sync = CaptureWriter.write, writer_module.os.fsync
    armed: list[bool] = []
    fired: list[bool] = []

    def write(self: CaptureWriter, record: Any) -> None:
        mine = isinstance(record, Note) and record.code == code and not fired
        if mine and where == "before-the-line":
            fired.append(True)
            raise KeyboardInterrupt
        armed.append(mine)
        try:
            made_write(self, record)
        finally:
            armed.pop()
        if mine and where == "after-the-write":
            fired.append(True)
            raise KeyboardInterrupt

    def sync(fd: int) -> None:
        made_sync(fd)
        if where == "as-it-is-synced" and armed and armed[-1] and not fired:
            fired.append(True)
            raise KeyboardInterrupt

    monkeypatch.setattr(CaptureWriter, "write", write)
    monkeypatch.setattr(writer_module.os, "fsync", sync)
    return fired


def _written_notes(tmp_path: Path, code: str) -> list[str]:
    return [r["message"] for r in _records(tmp_path) if r["t"] == "note" and r["code"] == code]


WHERE = ["before-the-line", "as-it-is-synced", "after-the-write"]


@pytest.mark.parametrize("where", WHERE)
def test_an_interrupt_as_the_change_note_is_written_gives_it_once(
    world: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    world.machine_states = [{"boost": "on"}, {"boost": "off"}]
    fired = _interrupt_a_note(monkeypatch, NOTE_MACHINE_STATE_CHANGED, where)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    assert fired == [True]
    message = (
        "the machine's settings changed during the run: boost on -> off; launches before and "
        "after the change ran under different settings"
    )
    assert _written_notes(tmp_path, NOTE_MACHINE_STATE_CHANGED) == [message]
    assert capsys.readouterr().err.count(f"note: {NOTE_MACHINE_STATE_CHANGED}:") == 1
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert _notes(capture, NOTE_MACHINE_STATE_CHANGED) == [message]
    ended = _records(tmp_path)[-1]
    assert (ended["t"], ended["status"]) == ("end", "interrupted")


@pytest.mark.parametrize("where", WHERE)
def test_an_interrupt_as_the_warm_rounds_note_is_written_gives_it_once(
    world: World,
    tmp_path: Path,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    world.temperatures = [_hot(80.0)]
    fired = _interrupt_a_note(monkeypatch, NOTE_COOLDOWN_NOT_REACHED, where)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(below_c=60.0, max_wait_s=0.0))
    assert caught.value.code == "E_INTERRUPTED"
    assert fired == [True]
    message = (
        f"{ROUNDS} of {ROUNDS} rounds started at or above the cool-down limit of 60 C after the "
        "longest wait, 0 s; the first was round 1, at 80 C on the sensor made_up_zone; the "
        "capture holds each round's wait"
    )
    assert _written_notes(tmp_path, NOTE_COOLDOWN_NOT_REACHED) == [message]
    assert capsys.readouterr().err.count(f"note: {NOTE_COOLDOWN_NOT_REACHED}:") == 1
    states = [r.get("when") for r in _records(tmp_path) if r["t"] == "machine_state"]
    assert states == ["start", "end"]


def test_a_second_interrupt_while_the_end_state_is_read_gives_a_note(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The first interrupt stops the read on the complete path; the second stops it again on
    # the end that follows.
    facts = _Facts(world, state_fails={2: KeyboardInterrupt(), 3: KeyboardInterrupt()})
    with pytest.raises(Refusal) as caught:
        _run_with(world, tmp_path, _experiment(mode="off"), facts)
    assert caught.value.code == "E_INTERRUPTED"
    assert facts.state_reads == 3
    assert _written_notes(tmp_path, NOTE_END_CHECK_FAILED) == [END_STATE_UNREAD_BY_INTERRUPT]
    note = f"pairbench: note: {NOTE_END_CHECK_FAILED}: {END_STATE_UNREAD_BY_INTERRUPT}"
    assert note in capsys.readouterr().err
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert [s.when for s in capture.machine_states] == ["start"]
    assert capture.end is not None and capture.end.status == "interrupted"


def test_a_second_interrupt_after_a_launch_was_interrupted_gives_a_note(
    world: World, tmp_path: Path
) -> None:
    # The run is interrupted during a round; a second interrupt stops the end state's read.
    world.behaviour.interrupt_at = 3
    facts = _Facts(world, state_fails={2: KeyboardInterrupt()})
    with pytest.raises(Refusal) as caught:
        _run_with(world, tmp_path, _experiment(mode="off"), facts)
    assert caught.value.code == "E_INTERRUPTED"
    assert _written_notes(tmp_path, NOTE_END_CHECK_FAILED) == [END_STATE_UNREAD_BY_INTERRUPT]
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert [s.when for s in capture.machine_states] == ["start"]
    assert capture.end is not None and capture.end.status == "interrupted"


def test_a_second_interrupt_once_the_end_state_is_written_says_it_was_not_compared(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both interrupts come as the two states are compared: the end state is in the capture.
    def interrupted(start: Any, end: Any) -> list[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "state_changes", interrupted)
    world.machine_states = [{"boost": "on"}, {"boost": "off"}]
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    assert _written_notes(tmp_path, NOTE_END_CHECK_FAILED) == [
        "the machine's settings at the end could not be compared (KeyboardInterrupt), so a "
        "change of them during the run would not show"
    ]
    (capture,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert [s.when for s in capture.machine_states] == ["start", "end"]


@pytest.mark.parametrize("where", WHERE)
def test_a_second_interrupt_as_the_change_note_is_written_keeps_the_change(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    # The run is interrupted during a round; the second interrupt comes as the note on the
    # changed setting is written, once the comparison has found the change.
    world.behaviour.interrupt_at = 3
    world.machine_states = [{"boost": "on"}, {"boost": "off"}]
    fired = _interrupt_a_note(monkeypatch, NOTE_MACHINE_STATE_CHANGED, where)
    with pytest.raises(Refusal) as caught:
        _run(world, tmp_path, _experiment(mode="off"))
    assert caught.value.code == "E_INTERRUPTED"
    assert fired == [True]
    assert _written_notes(tmp_path, NOTE_MACHINE_STATE_CHANGED) == [
        "the machine's settings changed during the run: boost on -> off; launches before and "
        "after the change ran under different settings"
    ]
    assert _written_notes(tmp_path, NOTE_END_CHECK_FAILED) == []
    ended = _records(tmp_path)[-1]
    assert (ended["t"], ended["status"]) == ("end", "interrupted")


def test_an_end_state_whose_write_fails_is_said_to_be_not_recorded(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = CaptureWriter.write

    def write(self: CaptureWriter, record: Any) -> None:
        if isinstance(record, MachineStateRecord) and record.when == "end":
            raise OSError("made-up failure")
        made(self, record)

    monkeypatch.setattr(CaptureWriter, "write", write)
    capture = _run(world, tmp_path, _experiment(mode="off"))
    assert capture.complete
    assert [s.when for s in capture.machine_states] == ["start"]
    assert _notes(capture, NOTE_END_CHECK_FAILED) == [
        "the machine's settings at the end could not be recorded (OSError), so a change of "
        "them during the run would not show"
    ]


def _fail_the_end_check_note(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make the first note ``end_check_failed`` fail as it is given; return what failed."""
    made = runner._Notes.__call__
    failed: list[str] = []

    def call(self: Any, code: str, message: str) -> None:
        if code == NOTE_END_CHECK_FAILED and not failed:
            failed.append(message)
            raise RuntimeError("made-up failure of a note")
        made(self, code, message)

    monkeypatch.setattr(runner._Notes, "__call__", call)
    return failed


def test_an_error_in_an_end_step_s_note_leaves_a_failed_run_s_own_refusal(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.lock_refused = True
    experiment = Experiment(
        sides=SIDES,
        driver="fakedriver",
        run=RunSettings(quick=True),
        gates=GateSettings(mode="off", locks=("made-up.lock",)),
    )
    facts = _Facts(world, state_fails={2: RuntimeError("made-up failure")})
    failed = _fail_the_end_check_note(monkeypatch)
    with pytest.raises(Refusal) as caught:
        _run_with(world, tmp_path, experiment, facts)
    assert (caught.value.code, caught.value.message) == ("E_LOCK", "a lock could not be taken")
    assert caught.value.detail["run_dir"] == str(tmp_path / "run")
    assert len(failed) == 1
    ended = _records(tmp_path)[-1]
    assert (ended["t"], ended["status"]) == ("end", "failed")


def test_an_error_in_an_end_step_s_note_leaves_an_interrupted_run_s_own_refusal(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.behaviour.interrupt_at = 3
    facts = _Facts(world, state_fails={2: RuntimeError("made-up failure")})
    failed = _fail_the_end_check_note(monkeypatch)
    with pytest.raises(Refusal) as caught:
        _run_with(world, tmp_path, _experiment(mode="off"), facts)
    assert caught.value.code == "E_INTERRUPTED"
    assert len(failed) == 1
    ended = _records(tmp_path)[-1]
    assert (ended["t"], ended["status"]) == ("end", "interrupted")


def test_a_start_state_that_cannot_be_read_gives_a_note_and_the_run_goes_on(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    facts = _Facts(world, state_fails={1: RuntimeError("made-up failure")})
    capture = _run_with(world, tmp_path, _experiment(mode="off"), facts)
    assert capture.complete
    assert capture.machine_states == ()
    assert facts.state_reads == 1
    message = (
        "the machine's settings at the start could not be read (RuntimeError), so a change of "
        "them during the run would not show"
    )
    assert _notes(capture, NOTE_MACHINE_STATE_UNREAD) == [message]
    assert _notes(capture, NOTE_END_CHECK_FAILED) == []
    assert f"pairbench: note: {NOTE_MACHINE_STATE_UNREAD}: {message}" in capsys.readouterr().err
