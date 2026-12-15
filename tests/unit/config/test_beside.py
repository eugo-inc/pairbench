# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The config of generated load beside the sides: ``[beside]`` and ``--beside``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pairbench import config, model
from pairbench.errors import Refusal
from pairbench.model import BesideSettings, beside_folder, beside_level_size, beside_processes

SIDES = """
[sides.new]
cmd = "python bench.py --variant b"
[sides.old]
cmd = "python bench.py --variant a"
baseline = true
"""


def _load(tmp_path: Path, text: str, **kwargs: Any) -> model.Experiment:
    path = tmp_path / "experiment.toml"
    path.write_text(SIDES + text, encoding="utf-8")
    return config.load_experiment(path, environ={}, **kwargs)


def _refused(tmp_path: Path, text: str) -> Refusal:
    with pytest.raises(Refusal) as caught:
        _load(tmp_path, text)
    assert (caught.value.code, caught.value.exit_code) == ("E_CONFIG", 2)
    return caught.value


def test_generated_load_is_off_by_default_and_records_no_table(tmp_path: Path) -> None:
    experiment = _load(tmp_path, "")
    assert experiment.beside == BesideSettings()
    assert experiment.beside.on is False
    assert "beside" not in experiment.to_json()


def test_the_beside_table_is_read_and_recorded(tmp_path: Path) -> None:
    experiment = _load(tmp_path, '[beside]\nlevels = ["cpu:25", "cache:50"]\nbuffer_mib = 8\n')
    assert experiment.beside == BesideSettings(levels=("cpu:25", "cache:50"), buffer_mib=8)
    assert experiment.beside.on is True
    assert experiment.to_json()["beside"] == {"levels": ["cpu:25", "cache:50"], "buffer_mib": 8}


def test_levels_are_read_from_one_text_as_the_flag_gives_them(tmp_path: Path) -> None:
    experiment = _load(tmp_path, "", sets=["beside.levels=cpu:25, cache:100"])
    assert experiment.beside.levels == ("cpu:25", "cache:100")


def test_the_flag_sets_the_levels() -> None:
    assert model.FLAG_KEYS["--beside"] == "beside.levels"
    flags = config.flag_config({"--beside": "cpu:100"}, sides=["new=cmd:true b", "old=cmd:true a"])
    experiment = config.load_experiment(None, flags=flags, environ={})
    assert experiment.beside.levels == ("cpu:100",)


@pytest.mark.parametrize(
    ("levels", "words"),
    [
        ('["gpu:25"]', "KIND:PERCENT"),
        ('["cpu:0"]', "KIND:PERCENT"),
        ('["cpu:401"]', "at most 400 percent"),
        ('["cpu:25", "cpu:25"]', "names a level twice"),
        ('"cpu"', "KIND:PERCENT"),
        ("[25]", "a list of levels"),
    ],
)
def test_a_level_that_is_not_kind_and_percent_is_refused(
    tmp_path: Path, levels: str, words: str
) -> None:
    refusal = _refused(tmp_path, f"[beside]\nlevels = {levels}\n")
    assert words in refusal.message


@pytest.mark.parametrize("size", [0, 4097])
def test_a_buffer_outside_its_limits_is_refused(tmp_path: Path, size: int) -> None:
    _refused(tmp_path, f'[beside]\nlevels = ["cache:50"]\nbuffer_mib = {size}\n')


def test_an_unknown_key_of_the_beside_table_is_refused(tmp_path: Path) -> None:
    refusal = _refused(tmp_path, '[beside]\nlevels = ["cpu:25"]\nprocesses = 4\n')
    assert "processes" in refusal.message


@pytest.mark.parametrize(
    ("level", "cpus", "processes"),
    [
        ("cpu:25", 16, 4),
        ("cpu:100", 20, 20),
        ("cache:50", 20, 10),
        ("cpu:1", 16, 1),
        ("cpu:200", 3, 6),
    ],
)
def test_a_level_starts_its_share_of_the_cpus_and_at_least_one(
    level: str, cpus: int, processes: int
) -> None:
    assert beside_processes(level, cpus) == processes


def test_a_level_is_split_and_named_as_a_folder() -> None:
    assert beside_level_size("cache:50") == ("cache", 50)
    assert beside_folder("cache:50") == "cache-50"
    with pytest.raises(ValueError, match="KIND:PERCENT"):
        beside_level_size("idle")


def test_generated_load_beside_result_files_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "experiment.toml"
    path.write_text(
        '[sides.new]\nfile = "new-*.json"\n[sides.old]\nfile = "old-*.json"\n'
        '[beside]\nlevels = ["cpu:25"]\n',
        encoding="utf-8",
    )
    with pytest.raises(Refusal) as caught:
        config.load_experiment(path, environ={})
    assert (caught.value.code, caught.value.exit_code) == ("E_USAGE", 2)
    assert caught.value.message == (
        "beside.levels runs generated load beside launches, and result files are not launched"
    )
