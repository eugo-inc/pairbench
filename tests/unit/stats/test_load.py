# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The load beside a run and each side's thread team, as the analysis reads them from what the
runner recorded with every launch.

Captures come from the seeded generator of the self-test, with the CPU count, the busy-core
witnesses and the team records of their launches set to made-up values.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from pairbench.errors import Refusal
from pairbench.model import (
    NOTE_MOST_ROUNDS_DISTURBED,
    NOTE_TEAM_FULL_WIDTH,
    NOTE_TEAM_PINNED_UNDER_LOAD,
    STRICT,
    THREAD_VALUE_HIDDEN,
    Capture,
    Header,
    MachineLoad,
    Results,
    TeamSummary,
    shown_thread_value,
)
from pairbench.results import load_schema
from pairbench.results.figures import figures_of
from pairbench.stats.analyze import analyze_captures, pool_refusals
from pairbench.stats.load import team_width
from pairbench.stats.selftest import synthetic_capture

CPUS = 16


def known(entry: str, case: str, round_: int, u: float) -> float:
    """``new`` reads twice ``old``; a twin is 1 percent above and below its side in turn."""
    shared = 1.0 + round_ / 64
    side = 2.0 * shared if entry.startswith("new") else shared
    if entry.endswith("~same"):
        return side * (1.01 if round_ % 2 else 0.99)
    return side


def jittered(entry: str, case: str, round_: int, u: float) -> float:
    """``known`` with a small seeded jitter, so that captures of two seeds differ."""
    return known(entry, case, round_, u) * (1.0 + u / 1000)


Witnesses = Callable[[str, int], Mapping[str, Any]]


def capture(
    witness: Witnesses | None = None, *, cpus: int | None = CPUS, **options: Any
) -> Capture:
    """A synthetic capture whose round launches hold the witness ``witness(name, round)``."""
    options.setdefault("capture_id", "synthetic-load")
    cap = synthetic_capture(options.pop("value", known), **options)
    machine = cap.machine
    assert machine is not None
    launches = tuple(
        dataclasses.replace(x, witness=dict(witness(x.name, x.round)))
        if witness is not None and x.phase == "round"
        else x
        for x in cap.launches
    )
    return dataclasses.replace(
        cap, machine=dataclasses.replace(machine, cpu_count=cpus), launches=launches
    )


def analyze(*captures: Capture) -> Results:
    return analyze_captures(captures, rule=STRICT)


def busy(value: float, **more: Any) -> Witnesses:
    return lambda _name, _round: {"busy_cores": value, **more}


# ---------------------------------------------------------------------------
# The load beside a run
# ---------------------------------------------------------------------------


def test_the_load_is_the_median_and_the_most_busy_cores_of_the_rounds() -> None:
    # Round r: its launches see r tenths of a core, and its old~same launch one tenth more.
    def witness(name: str, round_: int) -> dict[str, Any]:
        extra = 0.1 if name == "old~same" else 0.0
        return {"busy_cores": round(round_ / 10 + extra, 4)}

    got = analyze(capture(witness)).machine_state.load
    # Each round's figure is its most: (r + 1) tenths, so 0.2 to 1.7 over 16 rounds.
    assert got == MachineLoad(
        cpus=CPUS,
        rounds=16,
        median=0.95,
        max=1.7,
        label="quiet",
        upper_bound=False,
        quiet_cores=1.0,
        flag_cores=2.0,
        rounds_over=0,
        rounds_unjudged=0,
        estimated=False,
    )


def test_a_machine_kept_busy_by_other_work_is_loaded_and_its_rounds_counted() -> None:
    got = analyze(capture(busy(3.0))).machine_state.load
    assert got is not None
    assert (got.median, got.max, got.label, got.rounds_over) == (3.0, 3.0, "loaded", 16)


def test_a_count_with_the_launch_in_it_is_an_upper_bound_that_cannot_say_loaded() -> None:
    held = busy(3.0, includes_launch=["busy_cores"])
    got = analyze(capture(held)).machine_state.load
    assert got is not None
    assert (got.label, got.upper_bound, got.rounds_over, got.rounds_unjudged) == (
        "unknown",
        True,
        0,
        16,
    )
    quiet = busy(0.5, includes_launch=["busy_cores"])
    low = analyze(capture(quiet)).machine_state.load
    assert low is not None
    assert (low.label, low.upper_bound) == ("quiet", True)


def test_a_failed_witness_gives_its_round_no_figure() -> None:
    def witness(name: str, round_: int) -> dict[str, Any]:
        if round_ <= 4:
            return {"busy_cores": None, "failed": ["busy_cores"]}
        return {"busy_cores": 0.25}

    got = analyze(capture(witness)).machine_state.load
    assert got is not None
    assert (got.rounds, got.median, got.max) == (12, 0.25, 0.25)


def test_the_generated_load_is_shown_apart_from_other_work() -> None:
    got = analyze(capture(busy(0.5, beside_cores=4.0))).machine_state.load
    assert got is not None
    assert (got.median, got.generated, got.label) == (0.5, 4.0, "quiet")


def test_the_quiet_threshold_is_the_recorded_one() -> None:
    cap = capture(busy(0.75))
    config = {"gates": {"quiet": {"max_busy_cores": 0.5}}}
    cap = dataclasses.replace(cap, header=dataclasses.replace(cap.header, config=config))
    got = analyze(cap).machine_state.load
    assert got is not None
    assert (got.quiet_cores, got.label) == (0.5, "loaded")


def test_a_capture_without_a_cpu_count_has_no_load_and_its_document_no_key() -> None:
    got = analyze(capture(busy(0.5), cpus=None))
    assert got.machine_state.load is None
    assert "load" not in got.to_json()["machine_state"]
    assert "teams" not in got.to_json()


def test_the_load_is_in_the_document_its_schema_and_its_figures() -> None:
    jsonschema = pytest.importorskip("jsonschema", reason="needs the jsonschema package")
    got = analyze(capture(busy(2.5)))
    body = got.to_json()
    jsonschema.validate(json.loads(json.dumps(body)), load_schema("results"))
    assert body["machine_state"]["load"]["median"] == 2.5
    figures = figures_of(got)
    assert {k: figures[k].text for k in figures if k.startswith("load.")} == {
        "load.label": "loaded",
        "load.cpus": "16",
        "load.median": "2.5",
        "load.max": "2.5",
    }


# ---------------------------------------------------------------------------
# Thread teams
# ---------------------------------------------------------------------------


def team(**values: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "samples": 3,
        "cpus_set": None,
        "threads": 17,
        "busy_threads": 16,
        "cpus": CPUS,
        "pinned_threads": 0,
        "pinned_cpus": 0,
        "run_queue_wait_s": 0.25,
        "env": {"OMP_NUM_THREADS": "16", "HOME": "/markerhome-a"},
        "env_source": "process",
    }
    record.update(values)
    return record


def teams(new: Mapping[str, Any], old: Mapping[str, Any], cores: float = 0.0) -> Witnesses:
    def witness(name: str, _round: int) -> dict[str, Any]:
        record = new if name.startswith("new") else old
        return {"busy_cores": cores, "team": dict(record)}

    return witness


def test_each_side_s_team_is_summed_up_with_its_twin_s_launches() -> None:
    small = team(threads=2, busy_threads=1, env={}, run_queue_wait_s=0.0)
    got = analyze(capture(teams(team(), small)))
    assert got.teams == (
        TeamSummary(
            name="new",
            launches=32,
            threads=17,
            busy_threads=16,
            cpus=CPUS,
            pinned_threads=0,
            one_per_cpu=False,
            run_queue_wait_s=0.25,
            cpus_set=None,
            asked_threads=16,
            variables={"OMP_NUM_THREADS": "<hidden>"},
            variables_source="process",
        ),
        TeamSummary(
            name="old",
            launches=32,
            threads=2,
            busy_threads=1,
            cpus=CPUS,
            pinned_threads=0,
            one_per_cpu=False,
            run_queue_wait_s=0.0,
            cpus_set=None,
            asked_threads=None,
            variables={},
            variables_source="process",
        ),
    )
    assert [n.code for n in got.notes] == [NOTE_TEAM_FULL_WIDTH]
    assert got.notes[0].message.startswith("side new ran a team of 16 threads on the 16 CPUs")


def test_a_team_pinned_one_to_each_cpu_under_load_gets_the_loud_note() -> None:
    pinned = team(pinned_threads=16, pinned_cpus=16)
    # Above the quiet threshold of 1 core, under the disturbed threshold of 2.
    got = analyze(capture(teams(pinned, team(busy_threads=4), cores=1.5)))
    assert got.teams is not None and got.teams[0].one_per_cpu is True
    assert [n.code for n in got.notes] == [NOTE_TEAM_PINNED_UNDER_LOAD]
    assert "pinned its team of 16 threads one to each of its 16 CPUs" in got.notes[0].message
    assert "a median of 1.5 of 16 CPUs busy" in got.notes[0].message


def test_a_pinned_full_width_team_on_a_quiet_machine_gets_the_plain_note() -> None:
    pinned = team(pinned_threads=16, pinned_cpus=16)
    got = analyze(capture(teams(pinned, team(busy_threads=4), cores=0.25)))
    assert [n.code for n in got.notes] == [NOTE_TEAM_FULL_WIDTH]


def test_a_single_thread_on_the_one_cpu_it_is_pinned_to_gets_no_note() -> None:
    # A side of one thread pinned to one CPU runs as many threads as its CPUs, but a team of
    # one cannot slow itself down: no note, on a quiet machine or a loaded one.
    single = team(
        threads=1, busy_threads=1, cpus=1, cpus_set="3", pinned_threads=1, pinned_cpus=1, env={}
    )
    for cores in (0.25, 1.5):
        got = analyze(capture(teams(single, team(threads=2, busy_threads=1, env={}), cores)))
        assert got.teams is not None and team_width(got.teams[0]) == 1
        assert got.teams[0].cpus == 1
        assert got.notes == ()
    # Two threads on two CPUs still get it.
    pair = team(threads=2, busy_threads=2, cpus=2, cpus_set="2-3", env={})
    got = analyze(capture(teams(pair, team(threads=2, busy_threads=1, env={}))))
    assert [n.code for n in got.notes] == [NOTE_TEAM_FULL_WIDTH]


def test_a_team_unseen_in_every_launch_is_read_from_its_variables() -> None:
    unseen = {"samples": 0, "cpus_set": "0-3", "env": {"OMP_NUM_THREADS": "4"}}
    got = analyze(capture(teams(dict(unseen, env_source="settings"), team(busy_threads=1))))
    assert got.teams is not None
    first = got.teams[0]
    assert (first.launches, first.threads, first.cpus_set, first.variables_source) == (
        0,
        None,
        "0-3",
        "settings",
    )
    # The values are not shown, but the team size they ask for is counted: 4 of the 16
    # CPUs of the machine is not full width.
    assert (first.variables, first.asked_threads) == ({"OMP_NUM_THREADS": "<hidden>"}, 4)
    assert team_width(first) == 4
    assert NOTE_TEAM_FULL_WIDTH not in [n.code for n in got.notes]


def test_the_values_of_the_thread_variables_show_only_when_asked_for() -> None:
    cap = capture(teams(team(env={"OMP_NUM_THREADS": "16", "OMP_PLACES": "/markerhome-a"}), team()))
    config = {"report": {"include_thread_env": True}}
    shown = dataclasses.replace(cap, header=dataclasses.replace(cap.header, config=config))
    got = analyze(shown)
    assert got.teams is not None
    assert got.teams[0].variables == {"OMP_NUM_THREADS": "16", "OMP_PLACES": THREAD_VALUE_HIDDEN}
    hidden = analyze(cap)
    assert hidden.teams is not None
    assert hidden.teams[0].variables == {
        "OMP_NUM_THREADS": THREAD_VALUE_HIDDEN,
        "OMP_PLACES": THREAD_VALUE_HIDDEN,
    }
    unseen = {"samples": 0, "cpus_set": "0-3", "env": {"OMP_NUM_THREADS": "4"}}
    asked = capture(teams(dict(unseen, env_source="settings"), team(busy_threads=1)))
    asked = dataclasses.replace(asked, header=dataclasses.replace(asked.header, config=config))
    got = analyze(asked)
    assert got.teams is not None and team_width(got.teams[0]) == 4


def test_a_team_record_is_kept_out_of_the_results_where_no_launch_holds_one() -> None:
    got = analyze(capture(busy(0.0)))
    assert got.teams is None


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("16", "16"),
        ("close,spread", "close,spread"),
        ("{0}:8:2", "{0}:8:2"),
        ("{5},{6},{7}", "{5},{6},{7}"),
        ("granularity=fine,compact,1,0", "granularity=fine,compact,1,0"),
        ("1s,8c,2t", "1s,8c,2t"),
        ("markerenvvalue-a", THREAD_VALUE_HIDDEN),
        ("/markerhome-a/x", THREAD_VALUE_HIDDEN),
        ("", THREAD_VALUE_HIDDEN),
    ],
)
def test_a_thread_variable_shows_only_numbers_lists_and_known_words(value: str, shown: str) -> None:
    assert shown_thread_value(value) == shown


# ---------------------------------------------------------------------------
# Most rounds disturbed
# ---------------------------------------------------------------------------


def test_a_direction_kept_with_most_rounds_disturbed_gets_the_note() -> None:
    got = analyze(capture(None, disturbed=range(1, 10)))
    assert got.machine_state.status == "busy"
    assert got.comparison("matmul").outcome == "worse"
    assert [n.code for n in got.notes] == [NOTE_MOST_ROUNDS_DISTURBED]
    assert got.notes[0].message == (
        "more than half of the rounds were disturbed, so the verdicts could not be checked "
        "without them; 1 primary case keeps a direction measured beside that load: read it as "
        "holding at that load only"
    )


def test_a_few_disturbed_rounds_give_no_such_note() -> None:
    got = analyze(capture(None, disturbed=(3,)))
    assert NOTE_MOST_ROUNDS_DISTURBED not in [n.code for n in got.notes]


# ---------------------------------------------------------------------------
# Pools of different levels
# ---------------------------------------------------------------------------


def _at(level: str | None, seed: int) -> Capture:
    cap = capture(busy(0.0), seed=seed, value=jittered, capture_id=f"level-{seed}")
    header: Header = dataclasses.replace(cap.header, beside=level)
    return dataclasses.replace(cap, header=header)


def test_captures_of_different_levels_of_generated_load_are_not_pooled() -> None:
    idle = _at(None, 1)
    loaded = _at("cpu:25", 2)
    with pytest.raises(Refusal) as caught:
        analyze(idle, loaded)
    assert (caught.value.code, caught.value.exit_code) == ("E_POOL_BESIDE", 6)
    assert caught.value.message == (
        "the captures ran beside different levels of generated load: cpu:25, idle"
    )
    assert [r.code for r in pool_refusals([idle, loaded])] == ["E_POOL_BESIDE"]


def test_captures_without_load_pool_with_the_idle_level_of_a_run_with_it() -> None:
    plain = _at(None, 1)
    idle = _at("idle", 2)
    assert pool_refusals([plain, idle]) == []


def test_an_image_side_s_own_load_estimated_from_its_container_stands_in() -> None:
    held = busy(9.0, includes_launch=["busy_cores"], busy_cores_estimate=1.5)
    got = analyze(capture(held)).machine_state.load
    assert got is not None
    assert (got.median, got.label, got.upper_bound, got.estimated) == (1.5, "loaded", False, True)
    # An estimate decides no disturbed round: the witness counted the launch in.
    assert (got.rounds_over, got.rounds_unjudged) == (0, 16)


def test_a_pinned_team_is_judged_by_the_cpus_it_is_pinned_to() -> None:
    # Four threads pinned one to each of four CPUs; an unbound helper lets the team as a
    # whole run on all 16, but the pinned four cannot move.
    pinned = team(busy_threads=4, cpus=16, pinned_threads=4, pinned_cpus=4)
    got = analyze(capture(teams(pinned, team(busy_threads=1), cores=1.5)))
    assert [n.code for n in got.notes] == [NOTE_TEAM_PINNED_UNDER_LOAD]
    assert "pinned its team of 4 threads one to each of its 4 CPUs" in got.notes[0].message


def test_the_image_s_variables_rank_above_the_settings_and_below_the_process() -> None:
    image = team(env={"OMP_NUM_THREADS": "8"}, env_source="image")
    settings = team(env={"OMP_NUM_THREADS": "2"}, env_source="settings")

    def witness(name: str, round_: int) -> dict[str, Any]:
        record = image if round_ % 2 else settings
        return {"busy_cores": 0.0, "team": dict(record if name.startswith("new") else team())}

    got = analyze(capture(witness))
    assert got.teams is not None
    assert (got.teams[0].variables_source, got.teams[0].asked_threads) == ("image", 8)
