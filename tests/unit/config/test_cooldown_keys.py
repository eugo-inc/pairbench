# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The keys of the cool-down wait, ``gates.cooldown.*``: read from ``--set`` and the
environment, refused when bad, and left out of the recorded config while they keep
their defaults.
"""

from __future__ import annotations

import pytest

from pairbench import config, model
from pairbench.errors import Refusal

TWO_SIDES = ("new=cmd:python bench.py --variant b", "old=cmd:python bench.py --variant a")
# The config hash of the two sides above with every default, as a build without the
# cool-down keys wrote it in a capture header.
DEFAULT_SHA256 = "468665ed0dc0504e794d001655f70bf688b90860742c841d5a5f0b92f0715175"


def _load(sets: list[str] | None = None, environ: dict[str, str] | None = None) -> model.Experiment:
    flags = config.flag_config({}, sides=TWO_SIDES)
    return config.load_experiment(environ=environ or {}, flags=flags, sets=sets or [])


def test_the_wait_is_off_by_default() -> None:
    assert _load().gates.cooldown == model.CooldownSettings(
        below_c=None, max_wait_s=600.0, interval_s=2.0, sensors=()
    )


def test_a_config_that_sets_none_keeps_its_config_hash() -> None:
    experiment = _load()
    assert "cooldown" not in experiment.to_json()["gates"]
    assert model.config_sha256(experiment.to_json()) == DEFAULT_SHA256


def test_the_keys_are_read_from_set_and_recorded() -> None:
    experiment = _load(
        [
            "gates.cooldown.below_c=55",
            "gates.cooldown.max_wait_s=120",
            "gates.cooldown.interval_s=0.5",
            'gates.cooldown.sensors=["made_up_zone"]',
        ]
    )
    assert experiment.gates.cooldown == model.CooldownSettings(
        below_c=55.0, max_wait_s=120.0, interval_s=0.5, sensors=("made_up_zone",)
    )
    assert experiment.to_json()["gates"]["cooldown"] == {
        "below_c": 55.0,
        "max_wait_s": 120.0,
        "interval_s": 0.5,
        "sensors": ["made_up_zone"],
    }
    assert model.config_sha256(experiment.to_json()) != DEFAULT_SHA256
    again = model.Experiment.from_json(experiment.to_json(redact=False))
    assert again.gates.cooldown == experiment.gates.cooldown


def test_a_key_set_without_the_limit_is_still_recorded() -> None:
    experiment = _load(["gates.cooldown.max_wait_s=30"])
    assert experiment.to_json()["gates"]["cooldown"] == {
        "max_wait_s": 30.0,
        "interval_s": 2.0,
        "sensors": [],
    }
    again = model.Experiment.from_json(experiment.to_json(redact=False))
    assert again.gates.cooldown == experiment.gates.cooldown


def test_the_keys_are_read_from_the_environment() -> None:
    cooldown = _load(
        environ={
            "PAIRBENCH__GATES__COOLDOWN__BELOW_C": "62.5",
            "PAIRBENCH__GATES__COOLDOWN__SENSORS": '["made_up_zone", "made_up_chip"]',
        }
    ).gates.cooldown
    assert cooldown.below_c == 62.5
    assert cooldown.sensors == ("made_up_zone", "made_up_chip")


@pytest.mark.parametrize(
    ("sets", "message"),
    [
        (["gates.cooldown.below_c=0"], "gates.cooldown.below_c: expected more than 0, got 0.0"),
        (["gates.cooldown.below_c=-1"], "gates.cooldown.below_c: expected more than 0, got -1.0"),
        (["gates.cooldown.below_c=warm"], "gates.cooldown.below_c must be a number"),
        (["gates.cooldown.below_c=nan"], "gates.cooldown.below_c must be a number"),
        (
            ["gates.cooldown.max_wait_s=-1"],
            "gates.cooldown.max_wait_s: expected at least 0, got -1.0",
        ),
        (
            ["gates.cooldown.interval_s=0"],
            "gates.cooldown.interval_s: expected more than 0, got 0.0",
        ),
        (["gates.cooldown.sensors=made_up_zone"], "gates.cooldown.sensors must be a list of texts"),
        (
            ['gates.cooldown.sensors=["made_up_zone", " "]'],
            "gates.cooldown.sensors must be a list of texts that are not empty",
        ),
        (
            ['gates.cooldown.sensors=["made\\u0000up"]'],
            "gates.cooldown.sensors must not hold a NUL character",
        ),
        (["gates.cooldown.made_up=1"], "unknown config key: gates.cooldown.made_up"),
    ],
    ids=[
        "limit-zero",
        "limit-negative",
        "limit-text",
        "limit-nan",
        "wait-negative",
        "interval-zero",
        "sensors-text",
        "sensors-blank",
        "sensors-nul",
        "unknown-key",
    ],
)
def test_bad_values_are_refused(sets: list[str], message: str) -> None:
    with pytest.raises(Refusal) as caught:
        _load(sets)
    assert caught.value.code == "E_CONFIG"
    assert caught.value.exit_code == 2
    assert caught.value.message == message


def test_settings_built_in_python_keep_the_same_rules() -> None:
    with pytest.raises(ValueError) as blank:
        model.CooldownSettings(sensors=("",))
    assert str(blank.value) == "gates.cooldown.sensors must be a list of texts that are not empty"
    with pytest.raises(ValueError) as cold:
        model.CooldownSettings(below_c=0.0)
    assert str(cold.value) == "CooldownSettings.below_c: expected more than 0, got 0.0"
