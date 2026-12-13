# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The config of the output check, of fresh folders and of several baselines."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pairbench import config, model
from pairbench.errors import Refusal
from pairbench.model import OutputSettings

SIDES = """
[sides.new]
cmd = "python bench.py --variant b"
[sides.old]
cmd = "python bench.py --variant a"
baseline = true
"""
THREE = ("new=cmd:true b", "old=cmd:true a", "older=cmd:true c")


def _load(tmp_path: Path, text: str, **kwargs: Any) -> model.Experiment:
    path = tmp_path / "experiment.toml"
    path.write_text(SIDES + text, encoding="utf-8")
    return config.load_experiment(path, environ={}, **kwargs)


def _refused(tmp_path: Path, text: str) -> Refusal:
    with pytest.raises(Refusal) as caught:
        _load(tmp_path, text)
    assert (caught.value.code, caught.value.exit_code) == ("E_CONFIG", 2)
    return caught.value


# --- outputs -------------------------------------------------------------


def test_the_check_is_off_by_default_and_records_no_table(tmp_path: Path) -> None:
    experiment = _load(tmp_path, "")
    assert experiment.outputs == OutputSettings()
    assert experiment.outputs.on is False
    assert "outputs" not in experiment.to_json()


def test_the_outputs_table_is_read_and_recorded(tmp_path: Path) -> None:
    text = '[outputs]\nrule = "tokens"\nsource = "marked"\npositions = 32\nmin_share = 0.9\n'
    experiment = _load(tmp_path, text)
    assert experiment.outputs == OutputSettings(
        rule="tokens", source="marked", positions=32, min_share=0.9
    )
    assert experiment.to_json()["outputs"] == {
        "rule": "tokens",
        "source": "marked",
        "rel_tol": 1e-9,
        "abs_tol": 0.0,
        "positions": 32,
        "min_share": 0.9,
    }


def test_the_outputs_keys_are_set_from_the_command_line(tmp_path: Path) -> None:
    experiment = _load(tmp_path, "", sets=["outputs.rule=numeric", "outputs.abs_tol=0.5"])
    assert (experiment.outputs.rule, experiment.outputs.abs_tol) == ("numeric", 0.5)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ('rule = "close"', "outputs.rule"),
        ('source = "file"', "outputs.source"),
        ("rel_tol = -1", "outputs.rel_tol"),
        ("positions = 0", "outputs.positions"),
        ("min_share = 1.5", "outputs.min_share"),
        ("tolerance = 1", "outputs.tolerance"),
    ],
)
def test_a_bad_outputs_value_is_a_config_error(tmp_path: Path, text: str, words: str) -> None:
    refusal = _refused(tmp_path, f"[outputs]\n{text}\n")
    assert words in refusal.message


# --- launch.fresh_dirs ---------------------------------------------------


def test_fresh_folders_are_read_shared_and_per_side(tmp_path: Path) -> None:
    text = (
        '[launch]\nfresh_dirs = ["XDG_CACHE_HOME"]\n[sides.new.launch]\nfresh_dirs = ["A", "B"]\n'
    )
    experiment = _load(tmp_path, text)
    new, old = (experiment.side(n) for n in ("new", "old"))
    assert experiment.launch.for_side(new).fresh_dirs == ("A", "B")
    assert experiment.launch.for_side(old).fresh_dirs == ("XDG_CACHE_HOME",)
    assert experiment.to_json()["launch"]["fresh_dirs"] == ["XDG_CACHE_HOME"]


def test_a_run_without_fresh_folders_keeps_the_fingerprint_inputs_it_had(tmp_path: Path) -> None:
    plain = model.LaunchSettings().effective()
    assert "fresh_dirs" not in plain
    named = model.LaunchSettings(fresh_dirs=("B", "A")).effective()
    assert named["fresh_dirs"] == ["A", "B"]


@pytest.mark.parametrize(
    ("names", "words"),
    [
        ('["1ST"]', "fresh_dirs names an environment variable"),
        ('["A-B"]', "fresh_dirs names an environment variable"),
        ('["PAIRBENCH_CACHE"]', "fresh_dirs cannot name pairbench's own variable"),
        ('["pairbench_x"]', "fresh_dirs cannot name pairbench's own variable"),
        ('["A", "A"]', "fresh_dirs names 'A' twice"),
    ],
)
def test_a_bad_fresh_folder_name_is_a_config_error(tmp_path: Path, names: str, words: str) -> None:
    refusal = _refused(tmp_path, f"[launch]\nfresh_dirs = {names}\n")
    assert words in refusal.message


# --- several baselines ---------------------------------------------------


@pytest.mark.parametrize(
    "given",
    [("old,older",), ("old", "older"), (" old , older ",), ("old,older", "old")],
)
def test_baseline_takes_names_split_at_commas(given: tuple[str, ...]) -> None:
    assert config.baseline_names(given) == ("old", "older")


def test_baseline_of_one_text_and_of_none() -> None:
    assert config.baseline_names("old") == ("old",)
    assert config.baseline_names(None) == ()


def test_an_empty_baseline_name_is_refused() -> None:
    with pytest.raises(Refusal) as caught:
        config.baseline_names(("old,",))
    assert (caught.value.code, caught.value.message) == (
        "E_USAGE",
        "--baseline names an empty side: 'old,'",
    )


def test_every_side_the_command_line_names_becomes_a_baseline() -> None:
    flags = config.flag_config({}, sides=THREE, baseline="old,older")
    experiment = config.load_experiment(None, environ={}, flags=flags)
    assert experiment.baselines == ("old", "older")
    assert experiment.baseline == "old"
    assert experiment.subjects == ("new",)


def test_the_command_line_baselines_replace_those_of_the_file(tmp_path: Path) -> None:
    text = '[sides.older]\ncmd = "true c"\n'
    experiment = _load(tmp_path, text, flags={"sides": {"new": {"baseline": True}}})
    assert experiment.baselines == ("new",)


def test_a_set_that_makes_another_side_a_baseline_is_refused() -> None:
    flags = config.flag_config({}, sides=THREE, baseline="old,older")
    with pytest.raises(Refusal) as caught:
        config.load_experiment(None, environ={}, flags=flags, sets=["sides.new.baseline=true"])
    assert caught.value.message == (
        "--baseline names 'old', 'older' and --set makes 'new' the baseline"
    )


def test_two_baselines_in_the_file_are_both_baselines(tmp_path: Path) -> None:
    experiment = _load(tmp_path, '[sides.older]\ncmd = "true c"\nbaseline = true\n')
    assert experiment.baselines == ("old", "older")
    assert model.compared_pairs(experiment.lineup()) == (
        ("new", "old"),
        ("new", "older"),
        ("new", "new~same"),
        ("old", "old~same"),
        ("older", "older~same"),
    )
