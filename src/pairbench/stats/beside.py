# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The comparisons of a run with generated load, each level beside the one without it.

Each level's capture is analyzed on its own, as a run of its own is: its own twins,
floors and correction. ``beside_summary`` lays the primary comparisons of every
level beside those of the level without generated load and marks each change of
direction; it decides no verdict. A direction is an outcome of ``better``,
``worse``, ``higher`` or ``lower``; a cell is ``flipped`` when it and the level
without load both have one and they are opposite.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Final

from pairbench.model import (
    BESIDE_IDLE,
    DIR_BESIDE,
    FILE_RESULTS,
    NOTE_BESIDE_SIGN_FLIPPED,
    BesideCell,
    BesideChange,
    BesideLevel,
    BesideRow,
    BesideSummary,
    Comparison,
    Note,
    Results,
    beside_folder,
)

# The direction of each outcome that has one, and its opposite.
DIRECTIONS: Final[Mapping[str, str]] = {
    "better": "worse",
    "worse": "better",
    "higher": "lower",
    "lower": "higher",
}


def change(idle: str | None, loaded: str | None) -> BesideChange:
    """How the direction of an outcome under load stands to its direction without load."""
    had = idle in DIRECTIONS
    has = loaded in DIRECTIONS
    if had and has:
        return "kept" if idle == loaded else "flipped"
    if had:
        return "lost"
    if has:
        return "appeared"
    return "none"


def level_results_file(level: str) -> str:
    """Where a level's results are, as a name in the run folder."""
    return f"{DIR_BESIDE}/{beside_folder(level)}/{FILE_RESULTS}"


def _key(c: Comparison) -> tuple[str, str, str]:
    return c.subject, c.baseline, c.case


def _cell(level: str, found: Comparison | None, idle: Comparison | None) -> BesideCell:
    if found is None:
        return BesideCell(level=level, ratio=None, outcome=None, reason=None, change=None)
    moved = None if idle is None else change(idle.outcome, found.outcome)
    return BesideCell(
        level=level, ratio=found.ratio, outcome=found.outcome, reason=found.reason, change=moved
    )


def beside_summary(
    idle: Results,
    levels: Sequence[tuple[str, Results | None]],
    *,
    processes: Mapping[str, int],
    buffer_mib: int,
) -> BesideSummary:
    """Lay every level's primary comparisons beside those without generated load.

    ``levels`` holds each level of ``beside.levels`` with its results, ``None`` for
    a level whose capture could not be analyzed; ``processes`` the processes each
    level ran.
    """
    tables: dict[str, dict[tuple[str, str, str], Comparison]] = {
        level: {_key(c): c for c in results.comparisons if c.primary}
        for level, results in levels
        if results is not None
    }
    rows: list[BesideRow] = []
    flipped = 0
    for base in (c for c in idle.comparisons if c.primary):
        cells = [_cell(BESIDE_IDLE, base, None)]
        for level, _results in levels:
            cell = _cell(level, tables.get(level, {}).get(_key(base)), base)
            flipped += cell.change == "flipped"
            cells.append(cell)
        rows.append(
            BesideRow(
                subject=base.subject, baseline=base.baseline, case=base.case, cells=tuple(cells)
            )
        )
    out = [
        BesideLevel(
            level=BESIDE_IDLE,
            processes=0,
            rounds=idle.plan.rounds_completed,
            load=idle.machine_state.load,
            results=FILE_RESULTS,
        )
    ]
    for level, results in levels:
        out.append(
            BesideLevel(
                level=level,
                processes=processes.get(level, 0),
                rounds=results.plan.rounds_completed if results is not None else 0,
                load=results.machine_state.load if results is not None else None,
                results=level_results_file(level) if results is not None else None,
            )
        )
    return BesideSummary(
        levels=tuple(out), buffer_mib=buffer_mib, rows=tuple(rows), flipped=flipped
    )


def flip_notes(summary: BesideSummary) -> list[Note]:
    """One note when a comparison's direction under generated load is opposite to the one
    without it, naming each such case and level."""
    named = [
        f"{row.case} of {row.subject} against {row.baseline} at {cell.level}"
        for row in summary.rows
        for cell in row.cells
        if cell.change == "flipped"
    ]
    if not named:
        return []
    return [
        Note(
            code=NOTE_BESIDE_SIGN_FLIPPED,
            message="the direction of a verdict turns around under generated load: "
            f"{'; '.join(named)}; the result without load does not hold beside such load",
        )
    ]


def with_beside(results: Results, summary: BesideSummary) -> Results:
    """The results without generated load, with the summary of every level and its notes."""
    return dataclasses.replace(
        results, beside=summary, notes=(*results.notes, *flip_notes(summary))
    )


__all__ = [
    "DIRECTIONS",
    "beside_summary",
    "change",
    "flip_notes",
    "level_results_file",
    "with_beside",
]
