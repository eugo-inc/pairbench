# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Each level of generated load laid beside the level without it, and the reports that show it.

The results of each level come from synthetic captures of the self-test whose values are chosen
so that the verdicts are known: ``new`` twice as slow without load, twice as fast at one level,
and tied with ``old`` at another.
"""

from __future__ import annotations

import dataclasses

import pytest

from pairbench.api import ReportOptions
from pairbench.model import (
    NOTE_BESIDE_SIGN_FLIPPED,
    STRICT,
    BesideCell,
    MachineLoad,
    Results,
)
from pairbench.report import beside_table, load_fact
from pairbench.report.markdown import markdown_text
from pairbench.report.terminal import terminal_text
from pairbench.stats.analyze import analyze_captures
from pairbench.stats.beside import beside_summary, change, flip_notes, with_beside
from pairbench.stats.selftest import synthetic_capture


def _twinned(side: float, entry: str, round_: int) -> float:
    if entry.endswith("~same"):
        return side * (1.01 if round_ % 2 else 0.99)
    return side


def slower(entry: str, case: str, round_: int, u: float) -> float:
    return _twinned(2.0 if entry.startswith("new") else 1.0, entry, round_)


def faster(entry: str, case: str, round_: int, u: float) -> float:
    return _twinned(0.5 if entry.startswith("new") else 1.0, entry, round_)


def tied(entry: str, case: str, round_: int, u: float) -> float:
    lean = 1.001 if round_ % 2 else 0.999
    return _twinned(lean if entry.startswith("new") else 1.0, entry, round_)


def results(value: object, ident: str) -> Results:
    cap = synthetic_capture(value, capture_id=ident)  # type: ignore[arg-type]
    return analyze_captures((cap,), rule=STRICT)


@pytest.mark.parametrize(
    ("idle", "loaded", "moved"),
    [
        ("worse", "better", "flipped"),
        ("better", "better", "kept"),
        ("lower", "higher", "flipped"),
        ("worse", "tie", "lost"),
        ("unresolved", "better", "appeared"),
        ("tie", "no_verdict", "none"),
        (None, "better", "appeared"),
    ],
)
def test_the_change_of_a_direction_under_load(
    idle: str | None, loaded: str | None, moved: str
) -> None:
    assert change(idle, loaded) == moved


def _summary() -> Results:
    idle = results(slower, "idle-doc")
    levels = [("cpu:25", results(faster, "cpu-doc")), ("cache:50", results(tied, "cache-doc"))]
    summary = beside_summary(idle, levels, processes={"cpu:25": 4, "cache:50": 8}, buffer_mib=64)
    return with_beside(idle, summary)


def test_every_level_is_laid_beside_the_level_without_load() -> None:
    got = _summary()
    summary = got.beside
    assert summary is not None
    assert [
        (level.level, level.processes, level.rounds, level.results) for level in summary.levels
    ] == [
        ("idle", 0, 16, "results.json"),
        ("cpu:25", 4, 16, "beside/cpu-25/results.json"),
        ("cache:50", 8, 16, "beside/cache-50/results.json"),
    ]
    (row,) = summary.rows
    assert (row.subject, row.baseline, row.case) == ("new", "old", "matmul")
    assert [(c.level, c.outcome, c.change) for c in row.cells] == [
        ("idle", "worse", None),
        ("cpu:25", "better", "flipped"),
        ("cache:50", "tie", "lost"),
    ]
    assert [c.ratio for c in row.cells] == [2.0, 0.5, 1.0]
    assert summary.flipped == 1
    assert [n.code for n in got.notes] == [NOTE_BESIDE_SIGN_FLIPPED]
    assert got.notes[0].message == (
        "the direction of a verdict turns around under generated load: matmul of new against "
        "old at cpu:25; the result without load does not hold beside such load"
    )
    # The verdicts and the exit code stay those of the level without load.
    assert got.comparisons == results(slower, "idle-doc").comparisons


def test_a_level_without_results_shows_no_figure() -> None:
    idle = results(slower, "idle-doc")
    summary = beside_summary(idle, [("cpu:25", None)], processes={}, buffer_mib=64)
    assert summary.levels[1].results is None
    assert summary.rows[0].cells[1] == BesideCell(
        level="cpu:25", ratio=None, outcome=None, reason=None, change=None
    )
    assert flip_notes(summary) == []


def test_the_reports_show_each_level_beside_the_level_without_load() -> None:
    got = _summary()
    table = beside_table(got)
    assert table is not None
    assert table.header == ("case", "pair", "idle", "cpu:25", "cache:50")
    assert table.rows == (
        (
            "matmul",
            "new vs old",
            "2.00x slower SLOWER",
            "2.00x faster FASTER (FLIPPED)",
            "1.00x TIE (direction lost)",
        ),
    )
    text = terminal_text(got, ReportOptions())
    assert "Beside generated load" in text
    assert "2.00x faster FASTER (FLIPPED)" in text
    assert (
        "cpu:25: 4 processes, each always running (25% of the CPUs), 16 rounds. Load: not recorded."
    ) in text
    assert "cache:50: 8 processes, each sweeping a buffer of 64 MiB (50% of the CPUs)" in text
    assert "## Beside generated load" in markdown_text(got, ReportOptions())


def test_the_load_is_one_sentence_beside_each_verdict_table() -> None:
    load = MachineLoad(
        cpus=16,
        rounds=12,
        median=0.12,
        max=0.4,
        label="quiet",
        upper_bound=False,
        quiet_cores=1.0,
        flag_cores=2.0,
        rounds_over=0,
        rounds_unjudged=0,
        estimated=False,
    )
    assert load_fact(load) == (
        "Load: quiet, other work kept a median of 0.1 and at most 0.4 of 16 CPUs busy over 12 "
        "rounds; no round above 2.0."
    )
    loaded = dataclasses.replace(load, median=2.3, max=5.7, label="loaded", rounds_over=7)
    assert load_fact(loaded) == (
        "Load: LOADED, other work kept a median of 2.3 and at most 5.7 of 16 CPUs busy over 12 "
        "rounds; 7 of 12 rounds above 2.0 (disturbed)."
    )
    held = dataclasses.replace(
        load, median=3.0, max=3.0, label="unknown", upper_bound=True, rounds_unjudged=12
    )
    assert load_fact(held) == (
        "Load: not known, other work kept a median of 3.0 and at most 3.0 of 16 CPUs busy over "
        "12 rounds, counting a side's own load in where it reports no CPU time of its own, so at "
        "most that (pin a CPU set with --cpus to leave it out); 12 of 12 rounds could not be "
        "judged against 2.0, as the witness counted a side's own load in."
    )
    some = dataclasses.replace(load, rounds_unjudged=3)
    assert load_fact(some) == (
        "Load: quiet, other work kept a median of 0.1 and at most 0.4 of 16 CPUs busy over 12 "
        "rounds; no round above 2.0; 3 of 12 rounds could not be judged against 2.0, as the "
        "witness counted a side's own load in."
    )
    beside = dataclasses.replace(load, generated=4.0)
    assert load_fact(beside) == (
        "Load: quiet, other work kept a median of 0.1 and at most 0.4 of 16 CPUs busy over 12 "
        "rounds, beside the generated load's median of 4.0 more; no round above 2.0."
    )
    assert load_fact(None) is None
    got = dataclasses.replace(
        _summary(),
        machine_state=dataclasses.replace(_summary().machine_state, load=load),
    )
    lines = terminal_text(got, ReportOptions()).splitlines()
    title = lines.index("new against old (baseline)")
    assert lines[title + 1] == load_fact(load)
    assert lines[title + 2].startswith("Noise floor from the twins: new ")
    assert lines[title + 2].endswith(
        "the largest over the primary cases; a gap counts as a difference only when it is wider "
        "than the bar, the floors of both sides added together."
    )


def test_each_side_s_thread_team_is_one_sentence() -> None:
    from pairbench.model import TeamSummary
    from pairbench.report import team_fact

    seen = TeamSummary(
        name="new",
        launches=24,
        threads=17,
        busy_threads=16,
        cpus=16,
        pinned_threads=16,
        one_per_cpu=True,
        run_queue_wait_s=0.31,
        cpus_set="0-15",
        asked_threads=16,
        variables={"OMP_NUM_THREADS": "16", "OMP_PROC_BIND": "close"},
        variables_source="process",
    )
    assert team_fact(seen) == (
        "Team of new: 17 threads, 16 busy at once, allowed on 16 CPUs, 16 pinned one to each "
        "CPU; launch set 0-15; at least 0.31 s waiting for a CPU per launch; OMP_NUM_THREADS=16 "
        "OMP_PROC_BIND=close; 24 launches seen."
    )
    unseen = dataclasses.replace(
        seen,
        launches=0,
        threads=None,
        busy_threads=None,
        cpus=None,
        pinned_threads=None,
        one_per_cpu=False,
        run_queue_wait_s=None,
        cpus_set=None,
        variables={"OMP_NUM_THREADS": "<hidden>"},
        variables_source="settings",
    )
    assert team_fact(unseen) == (
        "Team of new: not seen in any launch; not pinned; OMP_NUM_THREADS=<hidden>, from the "
        "launch settings."
    )
    bare = dataclasses.replace(
        unseen, variables={}, variables_source="process", launches=1, threads=1
    )
    image = dataclasses.replace(unseen, variables_source="image")
    assert team_fact(image) == (
        "Team of new: not seen in any launch; not pinned; OMP_NUM_THREADS=<hidden>, from the "
        "image and the launch settings."
    )
    assert team_fact(bare) == (
        "Team of new: 1 thread; not pinned; no thread variable set; 1 launch seen."
    )
