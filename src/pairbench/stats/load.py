# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The load beside a run: how busy other work kept the machine, and each side's thread team.

Both are read from what the runner recorded with every launch, never from the
machine the analysis runs on:

* the busy-core witness of each launch, and the machine's CPU count in the
  capture's machine record, give ``MachineLoad``;
* the team record a launch's witness holds under ``team`` gives ``TeamSummary``.

The notes say when a side's team is as wide as the CPUs it may use, when such a
team is pinned one thread to each CPU while other work kept the machine busy, and
when more than half of the rounds were disturbed while a primary case still has a
direction. None of them changes a verdict.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

from pairbench.model import (
    NOTE_MOST_ROUNDS_DISTURBED,
    NOTE_TEAM_FULL_WIDTH,
    NOTE_TEAM_PINNED_UNDER_LOAD,
    THREAD_COUNT_NAMES,
    WITNESS_BUSY_CORES,
    Capture,
    Comparison,
    LoadLabel,
    MachineLoad,
    Note,
    TeamEnvSource,
    TeamSummary,
    shown_thread_env,
)

# The key of a launch's witness that holds its team record, and the key that holds the
# cores the generated load used during the launch.
TEAM_KEY: Final = "team"
BESIDE_CORES_KEY: Final = "beside_cores"
# The key of a launch's witness that holds the busy cores of other work with a
# container's own load left out, estimated from its control group's processor time.
ESTIMATE_KEY: Final = "busy_cores_estimate"
# The quiet check's threshold of busy cores, when the recorded config does not give one.
DEFAULT_QUIET_CORES: Final = 1.0
# The threshold of a disturbed round, when the lineup does not give one.
DEFAULT_FLAG_CORES: Final = 2.0
# How many decimals a figure of cores keeps.
CORES_DECIMALS: Final = 2


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _median_int(values: Sequence[int]) -> int:
    """The median of whole numbers, the lower of the two middle ones for an even count."""
    ordered = sorted(values)
    return ordered[(len(ordered) - 1) // 2]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _whole(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _quiet_cores(capture: Capture) -> float:
    gates = capture.header.config.get("gates")
    quiet = gates.get("quiet") if isinstance(gates, Mapping) else None
    value = _number(quiet.get("max_busy_cores")) if isinstance(quiet, Mapping) else None
    return DEFAULT_QUIET_CORES if value is None else value


def _flag_cores(capture: Capture) -> float:
    lineup = capture.lineup
    if lineup is None or lineup.discard_thresholds is None:
        return DEFAULT_FLAG_CORES
    return lineup.discard_thresholds.max_busy_cores


def _kept_launches(capture: Capture, rounds: int) -> list[Any]:
    return [x for x in capture.round_launches() if x.round <= rounds]


def machine_load(captures: Sequence[Capture], rounds: Sequence[int]) -> MachineLoad | None:
    """How busy other work kept the machine in the rounds analyzed, or ``None``.

    ``rounds`` holds, per capture, how many of its rounds the analysis kept. The
    answer is ``None`` unless every capture records the machine's CPU count, as
    captures of releases before it do not. A round's figure is the most busy cores
    of other work any of its launches saw; a launch whose witness failed gives
    none, and one whose witness counts its own load in makes the figure an upper
    bound, unless the run estimated that load from its container's processor time
    (``ESTIMATE_KEY``): the estimate stands in, and the load says it is estimated. The
    thresholds are those of the first capture.
    """
    if not captures or len(rounds) != len(captures):
        return None
    counts = [c.machine.cpu_count if c.machine is not None else None for c in captures]
    if any(count is None for count in counts):
        return None
    figures: list[float] = []
    generated: list[float] = []
    upper = False
    estimated = False
    over = 0
    unjudged = 0
    flag = _flag_cores(captures[0])
    for capture, kept in zip(captures, rounds, strict=True):
        # Per round: each launch's figure, whether it is an upper bound, and whether the
        # witness gave it with the launch's own load out, as a disturbed round is judged.
        by_round: dict[int, list[tuple[float, bool, bool]]] = {}
        for launch in _kept_launches(capture, kept):
            witness = launch.witness
            value = _number(witness.get(WITNESS_BUSY_CORES))
            if value is not None:
                held = WITNESS_BUSY_CORES in (witness.get("includes_launch") or ())
                exact = not held
                guess = _number(witness.get(ESTIMATE_KEY)) if held else None
                if guess is not None:
                    value, held = guess, False
                    estimated = True
                by_round.setdefault(launch.round, []).append((value, held, exact))
            used = _number(witness.get(BESIDE_CORES_KEY))
            if used is not None:
                generated.append(used)
        for seen in by_round.values():
            figures.append(max(value for value, _held, _exact in seen))
            upper = upper or any(held for _value, held, _exact in seen)
            if any(value > flag and exact for value, _held, exact in seen):
                over += 1
            if not any(exact for _value, _held, exact in seen):
                unjudged += 1
    quiet = _quiet_cores(captures[0])
    median = round(_median(figures), CORES_DECIMALS) if figures else None
    label: LoadLabel
    if median is None:
        label = "unknown"
    elif median <= quiet:
        label = "quiet"
    elif not upper:
        label = "loaded"
    else:
        label = "unknown"
    cpus = max(count for count in counts if count is not None)
    return MachineLoad(
        cpus=cpus,
        rounds=len(figures),
        median=median,
        max=round(max(figures), CORES_DECIMALS) if figures else None,
        label=label,
        upper_bound=upper,
        quiet_cores=quiet,
        flag_cores=flag,
        rounds_over=over,
        rounds_unjudged=unjudged,
        estimated=estimated,
        generated=round(_median(generated), CORES_DECIMALS) if generated else None,
    )


def _team_records(capture: Capture, rounds: int) -> dict[str, list[Mapping[str, Any]]]:
    """The team records of each side's launches and its twin's, by the side's name."""
    sources = {side.name: side.source or side.name for side in capture.sides}
    roles = {side.name: side.role for side in capture.sides}
    out: dict[str, list[Mapping[str, Any]]] = {}
    for launch in _kept_launches(capture, rounds):
        if roles.get(launch.name) == "control":
            continue
        team = launch.witness.get(TEAM_KEY)
        if not isinstance(team, Mapping):
            continue
        out.setdefault(sources.get(launch.name, launch.name), []).append(team)
    return out


def _shows_thread_values(capture: Capture) -> bool:
    report = capture.header.config.get("report")
    return isinstance(report, Mapping) and report.get("include_thread_env") is True


def _team_of(
    name: str, records: Sequence[Mapping[str, Any]], *, values: bool = False
) -> TeamSummary:
    seen = [r for r in records if (_whole(r.get("samples")) or 0) > 0]

    def medians(key: str) -> int | None:
        values = [v for v in (_whole(r.get(key)) for r in seen) if v is not None]
        return _median_int(values) if values else None

    waits = [v for v in (_number(r.get("run_queue_wait_s")) for r in seen) if v is not None]
    pinned_one_each = [
        r
        for r in seen
        if (_whole(r.get("pinned_threads")) or 0) >= 2
        and _whole(r.get("pinned_cpus")) == _whole(r.get("pinned_threads"))
    ]
    env: Mapping[str, Any] = {}
    source: TeamEnvSource = "none"
    rank = {"none": 0, "settings": 1, "image": 2, "process": 3}
    for record in records:
        given = record.get("env")
        named = record.get("env_source")
        if isinstance(given, Mapping) and named in rank and rank[named] > rank[source]:
            env, source = given, named
    text = {str(k): str(v) for k, v in env.items()}
    asked = [
        int(value)
        for name, value in text.items()
        if name in THREAD_COUNT_NAMES and value.strip().isdecimal() and int(value) > 0
    ]
    cpus_set = next(
        (r["cpus_set"] for r in records if isinstance(r.get("cpus_set"), str) and r["cpus_set"]),
        None,
    )
    return TeamSummary(
        name=name,
        launches=len(seen),
        threads=medians("threads"),
        busy_threads=medians("busy_threads"),
        cpus=medians("cpus"),
        pinned_threads=medians("pinned_threads"),
        one_per_cpu=bool(seen) and 2 * len(pinned_one_each) > len(seen),
        run_queue_wait_s=round(_median(waits), 6) if waits else None,
        cpus_set=cpus_set,
        asked_threads=max(asked) if asked else None,
        variables=shown_thread_env(text, values=values),
        variables_source=source,
    )


def team_summaries(
    captures: Sequence[Capture], rounds: Sequence[int]
) -> tuple[TeamSummary, ...] | None:
    """The thread team of each side, in the order of the first capture's sides, or ``None``.

    ``None`` when no launch of the rounds analyzed holds a team record. The values of the
    thread-shaping variables are shown only when the first capture's config sets
    ``report.include_thread_env``.
    """
    records: dict[str, list[Mapping[str, Any]]] = {}
    for capture, kept in zip(captures, rounds, strict=True):
        for name, found in _team_records(capture, kept).items():
            records.setdefault(name, []).extend(found)
    if not records:
        return None
    order = [s.name for s in captures[0].sides if s.role in ("subject", "baseline")]
    names = [n for n in order if n in records] + sorted(n for n in records if n not in order)
    values = _shows_thread_values(captures[0])
    return tuple(_team_of(name, records[name], values=values) for name in names)


def team_width(team: TeamSummary) -> int | None:
    """How many threads the side ran at once: the busy threads when two samples gave them,
    else the largest team size its thread-shaping variables ask for, else ``None``."""
    if team.busy_threads is not None:
        return team.busy_threads
    return team.asked_threads


def _cores(value: float) -> str:
    return f"{value:.{CORES_DECIMALS}g}" if value < 10 else f"{value:.0f}"


def team_notes(teams: Sequence[TeamSummary] | None, load: MachineLoad | None) -> list[Note]:
    """The notes on teams as wide as their CPUs, and on such teams pinned one per CPU under load.

    A team is as wide as its CPUs when ``team_width`` is at least the CPUs its
    threads may use (or, unknown, the machine's CPUs); a team pinned one thread to each
    CPU may use only the CPUs it is pinned to, whatever its unbound helper threads may
    use. Such a pinned team, while the median of other work was above the quiet
    threshold, gets the louder note instead. A side that ran one thread at a time never
    gets the plain note: as wide as one CPU, it has no thread of its own to wait for.
    """
    notes: list[Note] = []
    loaded = load is not None and load.median is not None and load.median > load.quiet_cores
    for team in teams or ():
        width = team_width(team)
        usable = team.cpus if team.cpus else (load.cpus if load is not None else None)
        if team.one_per_cpu and team.pinned_threads:
            usable = team.pinned_threads
        if width is None or usable is None or width < usable:
            continue
        if team.one_per_cpu and loaded and load is not None and load.median is not None:
            notes.append(
                Note(
                    code=NOTE_TEAM_PINNED_UNDER_LOAD,
                    message=f"side {team.name} pinned its team of {width} threads one to each "
                    f"of its {usable} CPUs while other work kept a median of "
                    f"{_cores(load.median)} of {load.cpus} CPUs busy: a pinned thread cannot "
                    "move off a busy CPU and the whole team waits for it, so this side's "
                    "figures hold only at this load; leave CPUs free, or do not pin the team",
                )
            )
            continue
        if width < 2:
            # One thread at a time is no team: it cannot wait for a thread of its own.
            continue
        notes.append(
            Note(
                code=NOTE_TEAM_FULL_WIDTH,
                message=f"side {team.name} ran a team of {width} threads on the {usable} CPUs "
                "it may use: any other work on those CPUs slows the whole team, so its "
                "figures depend on the load beside it; give the team fewer threads than CPUs, "
                "or report the load with the result",
            )
        )
    return notes


def disturbed_note(busy: bool, comparisons: Sequence[Comparison]) -> list[Note]:
    """One note when more than half of the rounds were disturbed and a primary case has a
    direction: the verdicts were not checked without the disturbed rounds."""
    directed = [
        c for c in comparisons if c.primary and c.outcome in ("better", "worse", "higher", "lower")
    ]
    if not busy or not directed:
        return []
    return [
        Note(
            code=NOTE_MOST_ROUNDS_DISTURBED,
            message="more than half of the rounds were disturbed, so the verdicts could not "
            f"be checked without them; {len(directed)} primary "
            f"{'case keeps' if len(directed) == 1 else 'cases keep'} a direction measured "
            "beside that load: read it as holding at that load only",
        )
    ]


__all__ = [
    "BESIDE_CORES_KEY",
    "ESTIMATE_KEY",
    "TEAM_KEY",
    "disturbed_note",
    "machine_load",
    "team_notes",
    "team_summaries",
    "team_width",
]
