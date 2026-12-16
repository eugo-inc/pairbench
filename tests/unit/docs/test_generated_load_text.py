# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""What the page on shared machines says of the load beside a run and of generated load.

Every note the load, the thread teams and the levels of generated load can give is named on
the page; each made-up example is labeled once; and the memory cap and check of the generated
load, which only Linux has, are said to be Linux's only, in the text and in the table of
platforms.
"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from pairbench.model import (
    NOTE_BESIDE_LEVEL_SHORT,
    NOTE_BESIDE_SIGN_FLIPPED,
    NOTE_MOST_ROUNDS_DISTURBED,
    NOTE_TEAM_FULL_WIDTH,
    NOTE_TEAM_PINNED_UNDER_LOAD,
)

PAGE = "docs/method/shared-machines.md"


def _page(repo_root: Path) -> str:
    return (repo_root / PAGE).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "code",
    [
        NOTE_TEAM_FULL_WIDTH,
        NOTE_TEAM_PINNED_UNDER_LOAD,
        NOTE_BESIDE_SIGN_FLIPPED,
        NOTE_BESIDE_LEVEL_SHORT,
        NOTE_MOST_ROUNDS_DISTURBED,
    ],
)
def test_every_note_of_the_load_and_the_levels_is_named(repo_root: Path, code: str) -> None:
    assert f"`{code}`" in _page(repo_root)


def test_each_made_up_example_is_labeled_once(repo_root: Path) -> None:
    paragraphs = [p.strip() for p in _page(repo_root).split("\n\n")]
    for before, after in pairwise(paragraphs):
        if before.endswith("made-up example:"):
            assert after.startswith("```"), after


def test_the_memory_cap_and_check_of_the_generated_load_are_linux_s_only(
    repo_root: Path,
) -> None:
    text = _page(repo_root)
    assert "On Linux, each caps its own memory at its buffer and a margin" in text
    assert "On macOS neither is done" in text
    row = next(line for line in text.splitlines() if line.startswith("| Generated load |"))
    cells = [cell.strip() for cell in row.strip("|").split("|")]
    header = next(line for line in text.splitlines() if line.startswith("| Check | Linux host"))
    columns = [cell.strip() for cell in header.strip("|").split("|")]
    assert cells[columns.index("macOS")] == "runs; no memory cap or check, its cores not left out"
