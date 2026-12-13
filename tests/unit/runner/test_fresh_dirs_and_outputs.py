# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Fresh folders for each launch (``launch.fresh_dirs``) and the outputs a run keeps for the
output check (``outputs.rule``), with the made-up sides of conftest.py."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from pairbench.api import ARTIFACT_STDOUT, LaunchRequest
from pairbench.capture.reader import JsonlReader
from pairbench.model import (
    FILE_CAPTURE,
    Capture,
    Experiment,
    GateSettings,
    LaunchCostSettings,
    LaunchSettings,
    OutputSettings,
    RunSettings,
    Side,
)
from pairbench.runner import FRESH_FOLDER, run_experiment

World = Any

FAKE_SIDES = (
    Side(name="new", kind="fake", spec={"argv": ["./new"]}),
    Side(name="old", kind="fake", spec={"argv": ["./old"]}),
)
CMD_SIDES = (
    Side(name="new", kind="cmd", spec={"argv": ["./new"]}),
    Side(name="old", kind="cmd", spec={"argv": ["./old"]}),
)
CACHE = "MADE_UP_CACHE"
OTHER_CACHE = "MADE_UP_OTHER_CACHE"
ROUND_ENTRIES = {"new", "new~same", "old", "old~same"}


def _experiment(sides: tuple[Side, ...], **more: Any) -> Experiment:
    return Experiment(
        sides=sides,
        driver="fakedriver",
        run=RunSettings(quick=True),
        gates=GateSettings(mode="off"),
        launch_cost=LaunchCostSettings(launches=0),
        **more,
    )


def _run(world: World, tmp_path: Path, experiment: Experiment) -> Capture:
    return run_experiment(experiment, out=tmp_path / "run", services=world.services())


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    text = (tmp_path / "run" / FILE_CAPTURE).read_text()
    return [json.loads(line) for line in text.splitlines()]


# ---------------------------------------------------------------------------
# launch.fresh_dirs
# ---------------------------------------------------------------------------


def _watch_folders(world: World) -> list[tuple[str, dict[str, Any]]]:
    """Record, in each launch, the folders its variables name and what they hold; write a file
    into each, as a cache would."""
    seen: list[tuple[str, dict[str, Any]]] = []

    def during(request: LaunchRequest) -> None:
        found: dict[str, Any] = {}
        envs = [request.env] + ([request.second.env] if request.second is not None else [])
        for i, env in enumerate(envs):
            for name in (CACHE, OTHER_CACHE):
                if name in env:
                    folder = Path(env[name])
                    found[f"{name}/{i}"] = (folder, sorted(os.listdir(folder)))
                    (folder / "warm").write_text("made-up cache entry\n")
        seen.append((request.name, found))

    world.behaviour.during = during
    return seen


def test_each_launch_of_a_command_side_gets_new_empty_folders(
    as_cmd: World, tmp_path: Path
) -> None:
    seen = _watch_folders(as_cmd)
    experiment = _experiment(CMD_SIDES, launch=LaunchSettings(fresh_dirs=(CACHE, OTHER_CACHE)))
    _run(as_cmd, tmp_path, experiment)
    folders = [f for _, found in seen for f, _ in found.values()]
    # One folder per variable per run of every launch: warm-ups, rounds, the control's two runs.
    runs = sum(2 if name == "old~twice" else 1 for name, _ in seen)
    assert len(folders) == 2 * runs
    assert len(folders) == len(set(folders))
    assert all(listed == [] for _, found in seen for _, listed in found.values())
    artifacts = tmp_path / "run" / "artifacts"
    assert all(artifacts in f.parents and FRESH_FOLDER in f.parts for f in folders)
    assert not any(f.exists() for f in folders)
    assert not list(artifacts.rglob(FRESH_FOLDER))


def test_the_two_runs_of_the_control_get_folders_of_their_own(
    as_cmd: World, tmp_path: Path
) -> None:
    seen = _watch_folders(as_cmd)
    experiment = _experiment(CMD_SIDES, launch=LaunchSettings(fresh_dirs=(CACHE,)))
    _run(as_cmd, tmp_path, experiment)
    control = [found for name, found in seen if name == "old~twice"]
    assert control
    for found in control:
        assert sorted(found) == [f"{CACHE}/0", f"{CACHE}/1"]
        assert found[f"{CACHE}/0"][0] != found[f"{CACHE}/1"][0]
        assert found[f"{CACHE}/0"][1] == found[f"{CACHE}/1"][1] == []


def test_a_side_of_another_kind_gets_no_fresh_folder(world: World, tmp_path: Path) -> None:
    seen = _watch_folders(world)
    experiment = _experiment(FAKE_SIDES, launch=LaunchSettings(fresh_dirs=(CACHE,)))
    _run(world, tmp_path, experiment)
    assert seen
    assert all(found == {} for _, found in seen)


def test_a_fresh_folder_set_for_one_side_only_is_given_to_that_side_and_its_twin(
    as_cmd: World, tmp_path: Path
) -> None:
    seen = _watch_folders(as_cmd)
    settings = LaunchSettings(overrides={"new": {"fresh_dirs": (CACHE,)}})
    _run(as_cmd, tmp_path, _experiment(CMD_SIDES, launch=settings))
    given = {name for name, found in seen if found}
    assert given == {"new", "new~same"}


def test_the_folders_stay_out_of_the_recorded_config_and_the_fingerprints(
    as_cmd: World, tmp_path: Path
) -> None:
    _watch_folders(as_cmd)
    experiment = _experiment(CMD_SIDES, launch=LaunchSettings(fresh_dirs=(CACHE,)))
    _run(as_cmd, tmp_path, experiment)
    text = (tmp_path / "run" / FILE_CAPTURE).read_text()
    assert FRESH_FOLDER + os.sep not in text
    header = _records(tmp_path)[0]
    assert header["config"]["launch"]["fresh_dirs"] == [CACHE]


def test_a_run_without_fresh_folders_records_no_key_for_them(world: World, tmp_path: Path) -> None:
    _run(world, tmp_path, _experiment(FAKE_SIDES))
    header = _records(tmp_path)[0]
    assert "fresh_dirs" not in header["config"]["launch"]


# ---------------------------------------------------------------------------
# outputs.rule
# ---------------------------------------------------------------------------


def _writes(world: World, texts: dict[str, bytes]) -> None:
    """Make each launch write the standard output its side is given."""

    def during(request: LaunchRequest) -> None:
        source = request.name.split("~")[0]
        (request.artifacts / ARTIFACT_STDOUT).write_bytes(texts.get(source, b""))

    world.behaviour.during = during


def test_a_run_with_the_check_on_keeps_the_outputs_of_every_round_launch(
    world: World, tmp_path: Path
) -> None:
    _writes(world, {"new": b"::pairbench:: {}\nanswer 42\n", "old": b"answer 42\n"})
    experiment = _experiment(FAKE_SIDES, outputs=OutputSettings(rule="exact"))
    capture = _run(world, tmp_path, experiment)
    kept = {(x.name, x.outputs, x.outputs_sha256) for x in capture.launches if x.phase == "round"}
    want = hashlib.sha256(b"answer 42\n").hexdigest()
    assert {(n, o, s) for n, o, s in kept if n in ROUND_ENTRIES} == {
        (name, "answer 42\n", want) for name in ROUND_ENTRIES
    }
    assert {(o, s) for n, o, s in kept if n not in ROUND_ENTRIES} == {(None, None)}
    assert all(x.outputs_sha256 is None for x in capture.launches if x.phase == "warmup")


def test_marked_outputs_are_the_rest_of_the_marked_lines(world: World, tmp_path: Path) -> None:
    _writes(
        world, {"new": b"noise 1\n::pairbench-output::7 8\n", "old": b"::pairbench-output::7 8"}
    )
    experiment = _experiment(FAKE_SIDES, outputs=OutputSettings(rule="numeric", source="marked"))
    capture = _run(world, tmp_path, experiment)
    kept = {x.outputs for x in capture.launches if x.name in ROUND_ENTRIES and x.phase == "round"}
    assert kept == {"7 8"}


def test_outputs_larger_than_the_capture_keeps_leave_their_hash(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pairbench.runner.OUTPUTS_MAX_BYTES", 4)
    _writes(world, {"new": b"12345", "old": b"1234"})
    experiment = _experiment(FAKE_SIDES, outputs=OutputSettings(rule="exact"))
    capture = _run(world, tmp_path, experiment)
    rounds = [x for x in capture.launches if x.phase == "round"]
    new = {(x.outputs, x.outputs_sha256) for x in rounds if x.name == "new"}
    old = {(x.outputs, x.outputs_sha256) for x in rounds if x.name == "old"}
    assert new == {(None, hashlib.sha256(b"12345").hexdigest())}
    assert old == {("1234", hashlib.sha256(b"1234").hexdigest())}
    records = [r for r in _records(tmp_path) if r.get("t") == "launch" and r["name"] == "new"]
    round_records = [r for r in records if r["phase"] == "round"]
    assert all("outputs" not in r and "outputs_sha256" in r for r in round_records)


def test_a_run_with_the_check_off_keeps_no_outputs(world: World, tmp_path: Path) -> None:
    _writes(world, {"new": b"answer 42\n", "old": b"answer 42\n"})
    capture = _run(world, tmp_path, _experiment(FAKE_SIDES))
    assert all(x.outputs is None and x.outputs_sha256 is None for x in capture.launches)
    launches = [r for r in _records(tmp_path) if r.get("t") == "launch"]
    assert not any("outputs" in r or "outputs_sha256" in r for r in launches)
    assert "outputs" not in _records(tmp_path)[0]["config"]


def test_the_kept_outputs_read_back_from_the_capture_file(world: World, tmp_path: Path) -> None:
    _writes(world, {"new": b"answer 41\n", "old": b"answer 42\n"})
    experiment = _experiment(FAKE_SIDES, outputs=OutputSettings(rule="exact"))
    capture = _run(world, tmp_path, experiment)
    (read,) = JsonlReader().read(tmp_path / "run" / FILE_CAPTURE)
    assert [dataclasses.astuple(x) for x in read.launches] == [
        dataclasses.astuple(x) for x in capture.launches
    ]
    assert read.output_settings() == OutputSettings(rule="exact")


@pytest.mark.parametrize("mode", [0o300, 0o000, 0o555])
def test_a_folder_the_launch_left_unreadable_is_removed_and_the_run_goes_on(
    as_cmd: World, tmp_path: Path, mode: int
) -> None:
    def during(request: LaunchRequest) -> None:
        if CACHE in request.env:
            inner = Path(request.env[CACHE]) / "made-up-module" / "locked"
            (inner / "deeper").mkdir(parents=True)
            (inner / "deeper" / "entry").write_text("made-up cache entry\n")
            (inner / "deeper" / "entry").chmod(0o444)
            inner.chmod(mode)

    as_cmd.behaviour.during = during
    experiment = _experiment(CMD_SIDES, launch=LaunchSettings(fresh_dirs=(CACHE,)))
    capture = _run(as_cmd, tmp_path, experiment)
    assert capture.end is not None
    assert not list((tmp_path / "run" / "artifacts").rglob(FRESH_FOLDER))
