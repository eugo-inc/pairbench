# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Running an experiment: the one module that composes sides, drivers, checks and energy.

``run_experiment`` checks the experiment, resolves every side, lays out the
plan, runs the machine checks, takes the locks, runs the warm-up launches,
measures the cost of a launch, runs every row of the plan and writes the
capture as it goes. It reaches side kinds, drivers and machine checks through
the registry and the services of ``RunServices``, and imports none of their
modules, except the function of the machine checks that words the notes for
a failed witness probe.

``look_up_sides`` runs the checks of the plan command. ``open_explain`` opens
the untimed launches of the explain step. ``record_profiles`` runs one
untimed launch per side under a GPU profiler.

While a launch runs, nothing is written to the capture and nothing is
printed: a note that arrives during a launch is held and given out after it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pairbench import registry
from pairbench.api import (
    ARTIFACT_STDOUT,
    DEFAULT_SEED,
    GROUP_DRIVERS,
    GROUP_GATES,
    GROUP_SIDE_KINDS,
    CaseNames,
    CpuFacts,
    Driver,
    DriverContext,
    Endpoint,
    EnergyReading,
    ExplainSession,
    GateContext,
    Instrument,
    InstrumentedCommand,
    InstrumentedLaunch,
    LaunchNote,
    LaunchOutcome,
    LaunchPhase,
    LaunchRequest,
    LockSet,
    MachineChecks,
    Notify,
    PowerSampler,
    PreparedRun,
    ProfiledCommand,
    Profiler,
    ReportsToolVersion,
    ResolvedSide,
    RunServices,
    Sample,
    SideContext,
    SideLookup,
    Temperature,
    Window,
    case_of,
    clock_cases,
    combine_runs,
    control_samples,
    default_services,
    env_pad,
    gate_line,
    is_ci,
    missing_resource_cases,
    no_notes,
    note_line,
    recorded_command_line,
    refuse_reserved_cases,
    resource_samples,
    run_folders,
    shown_cases,
    uncombined_cases,
    work_factor_env,
)
from pairbench.beside import LoadGenerator, allowed_cpus
from pairbench.capture.reader import JsonlReader
from pairbench.capture.writer import CaptureWriter
from pairbench.errors import EXIT_SIDE, Refusal, lone_surrogate, surrogate_place
from pairbench.gates.discard import witness_notes
from pairbench.gates.platform import Root, all_selected, format_cpu_list, parse_cpu_list
from pairbench.gates.team import TeamSampler
from pairbench.model import (
    BESIDE_IDLE,
    BUILTIN_GATES,
    CASE_KEY_BYTES,
    DIR_ARTIFACTS,
    DIR_BESIDE,
    DIR_PROFILES,
    DIR_RUNS,
    EMPTY_COMMAND,
    FILE_CAPTURE,
    FILE_PLAN,
    KIND_CMD,
    KIND_CONDA,
    KIND_FILE,
    KIND_IMAGE,
    KIND_PYTHON,
    KIND_SERVE,
    KIND_VENV,
    NOTE_BESIDE_LEVEL_SHORT,
    NOTE_CONTROL_CANNOT_REPEAT,
    NOTE_CONTROL_CASE_MISSING,
    NOTE_COOLDOWN_NO_SENSOR,
    NOTE_COOLDOWN_NOT_REACHED,
    NOTE_COOLDOWN_SENSOR_LOST,
    NOTE_DECLARED_IDENTICAL,
    NOTE_END_CHECK_FAILED,
    NOTE_HIDDEN_DIFFERENCE,
    NOTE_LAUNCH_COST_NOT_MEASURED,
    NOTE_MACHINE_STATE_CHANGED,
    NOTE_MACHINE_STATE_UNREAD,
    NOTE_NEW_CASE,
    NOTE_RESOURCE_FIGURE_MISSING,
    NOTE_TOOL_ON_PINNED_CPUS,
    NOTE_TOOL_VERSION_UNTESTED,
    NOTE_UNBALANCED,
    NOTE_UNDERPOWERED,
    NOTE_UNPINNED_MIXED_CORES,
    NOTE_WITNESS_UNDECIDED,
    OUTPUTS_MAX_BYTES,
    READINESS_GATES,
    REDACTED,
    SEED_DRIVER,
    SEED_ENV_PAD,
    WITNESS_BUSY_CORES,
    WORKLOAD_PLACEHOLDER,
    Capture,
    Case,
    CaseKeyRecord,
    CaseNamesRecord,
    CasesRecord,
    Cooldown,
    CpuGroup,
    End,
    EndStatus,
    Experiment,
    GateRecord,
    GateSettings,
    Header,
    Launch,
    LaunchCost,
    LaunchSettings,
    Lineup,
    LoadSettings,
    MachineRecord,
    MachineStateRecord,
    Note,
    Observation,
    Plan,
    PlanRow,
    RoundWitness,
    Side,
    Witness,
    beside_folder,
    capture_line,
    case_has_suffix,
    case_matches,
    case_unsuffixed,
    env_pad_length,
    file_names,
    hashed_workload,
    hidden_difference,
    launch_cost_side,
    public_case,
    public_command,
    safe_file_name,
    side_setup,
    undecided,
)
from pairbench.plan import build_plan
from pairbench.provenance import state_changes
from pairbench.sides.base import OpenFolder, make_owner_only, open_private, working_folder_sha256
from pairbench.stats.load import BESIDE_CORES_KEY, ESTIMATE_KEY, TEAM_KEY
from pairbench.stats.outputs import launch_outputs

# The kinds of side whose launches share the machine's folders, so ``launch.fresh_dirs``
# gives them new empty ones; an image or serving side starts a new container each launch.
FRESH_DIR_KINDS: frozenset[str] = frozenset({KIND_CMD, KIND_PYTHON, KIND_VENV, KIND_CONDA})
# The folder of a launch's artifacts that holds its fresh folders while it runs.
FRESH_FOLDER = "fresh"


def _fresh_env(artifacts: Path, names: Sequence[str], run: int) -> dict[str, str]:
    """Make one new empty folder per name for one run of a launch; return the variables."""
    env: dict[str, str] = {}
    for name in names:
        folder = artifacts / FRESH_FOLDER / str(run) / name
        folder.mkdir(parents=True, exist_ok=False)
        env[name] = os.path.abspath(folder)
    return env


def _remove_fresh(artifacts: Path) -> None:
    """Remove the fresh folders of a launch, giving its owner the permissions the launch took
    away, also on a folder the owner may not read; a link is removed, never followed. Nothing
    is raised: a part that cannot be removed stays."""
    root = artifacts / FRESH_FOLDER
    if root.is_symlink() or not root.exists():
        with contextlib.suppress(OSError):
            root.unlink()
        return
    tried: set[str] = set()

    def remove(top: str) -> None:
        if sys.version_info >= (3, 12):
            shutil.rmtree(top, onexc=retry)
        else:
            shutil.rmtree(top, onerror=retry)

    def retry(_function: Callable[..., Any], path: str, _error: Any) -> None:
        # The step that failed may be one that takes more than a path, such as opening a
        # folder, so the path is removed again here rather than by the step itself.
        try:
            with contextlib.suppress(OSError):
                os.chmod(os.path.dirname(path), stat.S_IRWXU)
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode):
                os.unlink(path)
            elif path not in tried:
                tried.add(path)
                os.chmod(path, stat.S_IRWXU)
                remove(path)
        except Exception:  # a part that cannot be removed stays; the launch goes on
            return

    remove(os.fspath(root))


def _outputs_of(artifacts: Path, source: Literal["stdout", "marked"]) -> tuple[str | None, str]:
    """The outputs of a launch as its record keeps them: the text, or ``None`` when larger than
    ``OUTPUTS_MAX_BYTES``, and the SHA-256 of their bytes. No standard output reads as empty."""
    try:
        stdout = (artifacts / ARTIFACT_STDOUT).read_bytes()
    except FileNotFoundError:
        stdout = b""
    data = launch_outputs(stdout, source)
    text = data.decode("utf-8", errors="replace") if len(data) <= OUTPUTS_MAX_BYTES else None
    return text, hashlib.sha256(data).hexdigest()


LAUNCH_COST_FOLDER = "cost"
"""The folder under the artifacts of a run that holds the empty launches."""

GPU_PROFILERS = ("nsys", "ncu")
"""The profilers ``record_profiles`` serves."""

NOT_IN_IMAGE_RC = 127
"""The exit code of a command that is not found: what a container engine gives when the
program that replaces an image's entrypoint is not in the image."""


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _folder_time() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _new_run_id() -> str:
    return uuid.uuid4().hex[:12]


# ---------------------------------------------------------------------------
# Loud notes
# ---------------------------------------------------------------------------


class _Notes:
    """The loud notes of a run: a line on standard error and a note record each.

    Notes given before the capture is open are printed at once and written
    when it opens. While a launch runs they are held, and printed and written
    after it. ``once`` gives a note a single time per run for its key. A note is
    written once into its capture, even when an interrupt stops its write after
    the line is out: the flush that follows sees the line and goes on.
    """

    def __init__(self) -> None:
        self._writer: CaptureWriter | None = None
        self._route: Callable[[], CaptureWriter | None] | None = None
        self._unprinted: list[Note] = []
        self._unwritten: list[Note] = []
        self._holding = 0
        self._given: set[tuple[str, str]] = set()
        # The note being written, its capture and the length of the file before its write.
        self._at: tuple[Note, CaptureWriter, int] | None = None
        self.notes: list[Note] = []

    def __call__(self, code: str, message: str) -> None:
        note = Note(code=code, message=message)
        self.notes.append(note)
        self._unprinted.append(note)
        self._unwritten.append(note)
        self.flush()

    def once(self, code: str, message: str, key: str | None = None) -> None:
        """Give a note unless one with the same code and key was given in this run."""
        marker = (code, key if key is not None else message)
        if marker in self._given:
            return
        self._given.add(marker)
        self(code, message)

    def attach(
        self, writer: CaptureWriter, route: Callable[[], CaptureWriter | None] | None = None
    ) -> None:
        """Write the notes given so far, and every later one, into this capture.

        ``route``, when given, names the capture each later note goes into when it is
        written: with generated load beside the sides, the capture of the level that
        runs, so a note of a launch at a level stays with that level's rounds.
        """
        self._writer = writer
        self._route = route
        self.flush()

    def flush(self) -> None:
        """Print and write what is not yet out, unless a launch is running."""
        if self._holding:
            return
        for note in self._unprinted:
            print(note_line(note.code, note.message), file=sys.stderr)
        self._unprinted.clear()
        writer = self._writer if self._route is None else (self._route() or self._writer)
        if writer is not None and writer.open:
            while self._unwritten:
                self._write_once(writer, self._unwritten[0])
                del self._unwritten[0]

    def _write_once(self, writer: CaptureWriter, note: Note) -> None:
        """Write a note, unless an earlier write of it that an interrupt stopped wrote its line."""
        at = self._at
        line = capture_line(note.to_json())
        if at is not None and at[0] is note and _holds(at[1].path, at[2], line):
            return
        self._at = (note, writer, writer.path.stat().st_size)
        writer.write(note)

    @contextlib.contextmanager
    def hold(self) -> Iterator[None]:
        """Hold every note until the outermost such block ends."""
        self._holding += 1
        try:
            yield
        finally:
            self._holding -= 1
            self.flush()


# ---------------------------------------------------------------------------
# Checks that need no launch
# ---------------------------------------------------------------------------


def _argv_of(side: Side) -> tuple[str, ...]:
    argv = side.spec.get("argv", ())
    return tuple(str(a) for a in argv) if isinstance(argv, list | tuple) else ()


def _static_checks(experiment: Experiment) -> None:
    """Refuse what can be refused without resolving a side."""
    for side in experiment.sides:
        registry.side_kind(side.kind)
        own = side.spec.get("format") if side.kind == KIND_FILE else None
        if isinstance(own, str) and own:
            registry.driver(own)
    _driver_fits_sides(experiment, registry.driver(experiment.driver))
    if experiment.workload:
        for side in experiment.sides:
            if side.kind == KIND_CMD and WORKLOAD_PLACEHOLDER not in _argv_of(side):
                raise Refusal(
                    "E_USAGE",
                    f"side {side.name!r} runs its own command line and a shared workload is "
                    f"given as well: add {WORKLOAD_PLACEHOLDER} to its command where the "
                    "workload goes",
                )
    if experiment.launch.allow_identical:
        return
    seen: dict[str, str] = {}
    for side in experiment.sides:
        key = repr(
            (side.kind, sorted(side.spec.items()), experiment.launch.for_side(side).to_json())
        )
        if key in seen:
            raise Refusal(
                "E_SAME_SIDE",
                f"sides {seen[key]!r} and {side.name!r} declare the same kind, spec and launch "
                "settings; give --allow-identical to compare a side with itself",
            )
        seen[key] = side.name


def _load_drivers() -> list[str]:
    """The names of the drivers that send load to a serving side, sorted."""
    found = []
    for name in registry.names(GROUP_DRIVERS):
        try:
            if registry.driver(name).where == "client":
                found.append(name)
        except Refusal:
            continue
    return sorted(found)


def _driver_fits_sides(experiment: Experiment, driver: Driver) -> None:
    """Refuse a driver that cannot measure the sides it is given, before any side resolves.

    A serving side is measured by a driver that sends it load; the built-in
    kinds that run a command are measured by a driver that runs inside them.
    A side kind of a plug-in may serve, so a load driver is not refused for
    it. A file side is read by its own format and is not checked here. The
    built-in load drivers need at least one load level; a load driver of a
    plug-in may not use levels, so it is not refused for having none.
    """
    client = driver.where == "client"
    launched = [s for s in experiment.sides if s.kind != KIND_FILE]
    for side in launched:
        if side.kind == KIND_SERVE and not client:
            raise Refusal(
                "E_USAGE",
                f"side {side.name!r} is a serving side and the driver {driver.name!r} sends it "
                f"no load; set workload.driver to a load driver: {', '.join(_load_drivers())}",
            )
        never_serves = side.kind != KIND_SERVE and registry.is_builtin(GROUP_SIDE_KINDS, side.kind)
        if client and never_serves:
            raise Refusal(
                "E_USAGE",
                f"the driver {driver.name!r} sends load to a serving side, and side "
                f"{side.name!r} is a {side.kind} side, which is not a server",
            )
    builtin = registry.is_builtin(GROUP_DRIVERS, driver.name)
    if client and builtin and launched and not experiment.load.levels:
        raise Refusal(
            "E_CONFIG",
            f"the {driver.name} driver runs one load level after another; "
            "workload.levels lists none",
        )


def hidden_difference_message(first: str, second: str) -> str:
    """The note that two sides with one fingerprint differ only in a value the results hide."""
    return (
        f"sides {first!r} and {second!r} have the same fingerprint and differ only in a value "
        "the results hide; they are compared as two sides, and the results do not show the "
        "value"
    )


def working_folder_message(first: str, second: str) -> str:
    """The note that two sides with one fingerprint run in two working folders."""
    return (
        f"sides {first!r} and {second!r} have the same fingerprint and run in two working "
        "folders; they are compared as two sides, and the results do not show the folders"
    )


def declared_identical_message(first: str, second: str) -> str:
    """The note that two sides that are one side are compared because that was allowed."""
    return (
        f"sides {first!r} and {second!r} have the same fingerprint, run in the same working "
        "folder and differ in nothing else; they are compared because identical sides were "
        "allowed"
    )


def _working_folders(experiment: Experiment) -> dict[str, str | None]:
    """The hash of each side's working folder, by side name; see ``working_folder_sha256``."""
    return {
        side.name: working_folder_sha256(side, experiment.launch.for_side(side))
        for side in experiment.sides
    }


def _same_fingerprints(
    experiment: Experiment,
    fingerprints: Mapping[str, str],
    note: Notify,
    folders: Mapping[str, str | None],
) -> None:
    """Refuse two sides with one fingerprint, unless their working folder or a hidden value differs.

    Two sides with one fingerprint whose working folders differ
    (``folders``, compared as a yes or no) are compared, with one note per
    pair that names both sides and never a folder. So are sides whose
    recorded specs differ in more than a credential's value
    (``hidden_difference``), with a note that never names the value. Sides
    in one working folder that differ at most in a credential's value, or
    not at all, are one side: ``E_SAME_SIDE``, unless identical sides are
    allowed, when they are compared with a note that says so.
    """
    config = experiment.to_json()
    seen: dict[str, list[str]] = {}
    apart: list[tuple[str, str]] = []
    for name, fingerprint in fingerprints.items():
        if not fingerprint:
            continue
        for other in seen.get(fingerprint, []):
            if folders.get(other) != folders.get(name):
                apart.append((NOTE_HIDDEN_DIFFERENCE, working_folder_message(other, name)))
            elif hidden_difference(side_setup(config, other), side_setup(config, name)):
                apart.append((NOTE_HIDDEN_DIFFERENCE, hidden_difference_message(other, name)))
            elif experiment.launch.allow_identical:
                apart.append((NOTE_DECLARED_IDENTICAL, declared_identical_message(other, name)))
            else:
                raise Refusal(
                    "E_SAME_SIDE",
                    f"sides {other!r} and {name!r} have the same fingerprint; give "
                    "--allow-identical to compare a side with itself",
                )
        seen.setdefault(fingerprint, []).append(name)
    for code, message in apart:
        note(code, message)


def _side_context(
    experiment: Experiment,
    side: Side,
    *,
    run_id: str,
    environ: Mapping[str, str],
    note: Notify,
    services: RunServices | None,
    launch_folders: Path | None = None,
    recorded: Sequence[Side] = (),
) -> SideContext:
    """The context a side is resolved with.

    A GPU selection the side gives itself that names a GPU the machine does
    not have is refused naming the side, as its own CPU set is. ``recorded``
    are the image sides as already resolved or looked up, whose image's
    entrypoint the shared workload's hash is read after
    (``pairbench.model.hashed_workload``).
    """
    settings = experiment.launch.for_side(side)
    try:
        gpu = services.checks.gpu_probe(settings.gpus) if services is not None else None
    except Refusal as refusal:
        if settings.gpus == experiment.launch.gpus:
            raise
        raise Refusal(
            refusal.code,
            f"side {side.name}: {refusal.message}",
            exit_code=refusal.exit_code,
            detail={**refusal.detail, "side": side.name},
        ) from None
    workload = experiment.workload
    return SideContext(
        run_id=run_id,
        settings=settings,
        workload=workload,
        driver=experiment.driver,
        environ=environ,
        gpu=gpu,
        mode=experiment.gates.mode,
        note=note,
        launch_folders=launch_folders,
        workload_hashed=(
            tuple(hashed_workload(workload, experiment.sides, recorded)) if workload else None
        ),
    )


def _records_head(side: Side, experiment: Experiment) -> bool:
    """Say whether a side records the program its image runs the shared workload behind.

    That is an image side with no ``entrypoint`` and no ``args`` of its own,
    given a workload (``pairbench.sides.container.image_head``).
    """
    return (
        side.kind == KIND_IMAGE
        and bool(experiment.workload)
        and not side.spec.get("entrypoint")
        and not side.spec.get("args")
    )


def _heads_first(experiment: Experiment) -> list[Side]:
    """Return the sides in the order they are resolved: those that record a head first.

    So the hash of every other side's command is taken after what their
    images run before the shared workload, as the shown command reads it.
    """
    sides = list(experiment.sides)
    return [
        *(s for s in sides if _records_head(s, experiment)),
        *(s for s in sides if not _records_head(s, experiment)),
    ]


def _resolve(
    experiment: Experiment,
    *,
    run_id: str,
    environ: Mapping[str, str],
    note: Notify,
    services: RunServices | None,
    only: Sequence[str] | None = None,
    launch_folders: Path | None = None,
    recorded: Sequence[Side] | None = None,
) -> dict[str, ResolvedSide]:
    """Resolve the sides, closing the ones already resolved when one is refused.

    The image sides that record what their image runs before the shared
    workload are resolved first, and the other sides' commands are hashed
    after it (``_side_context``); ``recorded``, the sides a capture records,
    stands for them when given. The sides come back in their own order.
    """
    resolved: dict[str, ResolvedSide] = {}
    heads: list[Side] = list(recorded or ())
    try:
        for side in _heads_first(experiment):
            if only is not None and side.name not in only:
                continue
            ctx = _side_context(
                experiment,
                side,
                run_id=run_id,
                environ=environ,
                note=note,
                services=services,
                launch_folders=launch_folders,
                recorded=heads,
            )
            one = registry.side_kind(side.kind).resolve(side, ctx)
            resolved[side.name] = one
            if recorded is None and _records_head(side, experiment):
                heads.append(one.side)
    except BaseException:
        _close_all(resolved)
        raise
    return {s.name: resolved[s.name] for s in experiment.sides if s.name in resolved}


def _close_all(resolved: Mapping[str, ResolvedSide]) -> None:
    for one in resolved.values():
        with contextlib.suppress(Exception):
            one.close()


def _launch(
    resolved: ResolvedSide, request: LaunchRequest, *, within: OpenFolder | None = None
) -> LaunchOutcome:
    """Launch ``request`` on ``resolved``; then keep what it left in its folder to its owner.

    The files the launch's own programs wrote there, such as a tool's export
    or a profiler's report, lose the group's and others' permissions once the
    launch has ended, whether it ended well or not. The timed launches of a
    run do the same after their witness and energy reading stop. ``within``,
    the run folder held open, is where that pass starts, so a folder between
    the two that is replaced by a link leads it nowhere.
    """
    try:
        return resolved.launch(request)
    finally:
        make_owner_only(request.artifacts, within=within)


def _check_twins(resolved: Mapping[str, ResolvedSide], twinned: Sequence[str]) -> None:
    """Refuse a twin whose fingerprint differs from its side's, as the run starts."""
    for name in twinned:
        side = resolved[name].side
        if side.twin().fingerprint != side.fingerprint:
            raise Refusal(
                "E_TWIN_DRIFT",
                f"the twin of side {name!r} has another fingerprint than the side",
                exit_code=EXIT_SIDE,
            )


def look_up_sides(
    experiment: Experiment, *, environ: Mapping[str, str] | None = None
) -> dict[str, SideLookup]:
    """Run the checks of the plan command and look up every side without changing anything.

    The look-ups come back by side name in the order of the sides; twins are
    left out. Nothing is started, pulled, created or locked.
    """
    if any(s.kind == KIND_FILE for s in experiment.sides):
        raise Refusal(
            "E_USAGE",
            "sides that are result files are compared with pairbench compare, not planned or run",
        )
    _static_checks(experiment)
    env = dict(os.environ if environ is None else environ)
    note: Notify = _print_note
    looked: dict[str, SideLookup] = {}
    heads: list[Side] = []
    for side in _heads_first(experiment):
        ctx = _side_context(
            experiment, side, run_id="", environ=env, note=note, services=None, recorded=heads
        )
        looked[side.name] = registry.side_kind(side.kind).look_up(side, ctx)
        if _records_head(side, experiment) and looked[side.name].identity:
            heads.append(side.with_identity(looked[side.name].identity, ""))
    found = {s.name: looked[s.name] for s in experiment.sides}
    folders = _working_folders(experiment)
    _same_fingerprints(
        experiment, {name: f.fingerprint for name, f in found.items()}, note, folders
    )
    return found


def _print_note(code: str, message: str) -> None:
    print(note_line(code, message), file=sys.stderr)


# ---------------------------------------------------------------------------
# The run folder
# ---------------------------------------------------------------------------


def _run_folder(out: Path | None, run_id: str) -> Path:
    if out is None:
        folder = Path.cwd() / DIR_RUNS / f"{_folder_time()}-{run_id}"
        _can_be_made(folder)
        return folder
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise Refusal("E_USAGE", f"the run folder {out.name} must be empty or absent")
    _can_be_made(out)
    return out


def _can_be_made(folder: Path) -> None:
    """Refuse a run folder that cannot be made, before any side is resolved.

    The nearest folder that exists on its path must be a folder this user may
    write into. A message names only the last part of each path.
    """
    if folder.is_dir():
        return
    parent = folder.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    why = (
        f"{parent.name or parent} is not a folder"
        if not parent.is_dir()
        else f"{parent.name or parent} does not let this user write into it"
        if not os.access(parent, os.W_OK | os.X_OK)
        else None
    )
    if why is not None:
        raise Refusal("E_USAGE", f"the run folder {folder.name} cannot be made: {why}")


def _make_run_folder(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Refusal(
            "E_USAGE", f"the run folder {folder.name} cannot be made: {exc.strerror}"
        ) from None


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


class _ControlStopped(Exception):
    """A launch of the positive control failed because its side cannot run two commands."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclasses.dataclass
class _Measured:
    """What one launch gave: its record, the cases read, and the launch's own outcome.

    ``notes`` are the notes the side handed back about the launch, which the
    rounds give once the round is complete.
    """

    launch: Launch
    samples: list[Sample]
    driver_samples: list[Sample]
    default: list[str]
    seconds: float
    witness: Witness
    notes: tuple[LaunchNote, ...] = ()


def _energy_samples(reading: EnergyReading, *, control: bool) -> list[Sample]:
    """Return the energy cases of a launch as the power reading gives them.

    For the positive control only the windows whose label no other window of
    the launch carries are kept: under ``repeat`` the load of a serving side
    runs twice, so each load step has two windows of one label, and a case
    is recorded once per launch. The window of the whole launch is the one
    interval around both runs and is kept.
    """
    if not control:
        return reading.samples()
    labels = Counter(w.label for w in reading.windows)
    kept = tuple(w for w in reading.windows if labels[w.label] == 1)
    return dataclasses.replace(reading, windows=kept).samples()


# The kinds of side whose processes run on the host and inherit the tool's environment.
HOST_KINDS = (KIND_CMD, KIND_PYTHON, KIND_VENV, KIND_CONDA)
# Whether the kernel gives the counts the thread-team sampler reads.
TEAM_PLATFORM = sys.platform.startswith("linux")


def own_load_left_out(witness: Witness, team: Mapping[str, Any], seconds: float) -> float | None:
    """The busy cores of other work with a container's own load left out, or ``None``.

    Where the busy-core witness counts a launch's own load in, because its side reports
    no CPU time of its own, the processor time the team sampler read from the
    container's control group gives an estimate: the witness's count less that time
    over the launch. The group's last read is at most ``gates.team.CPU_TICK_S`` old,
    so the estimate is a little high. It is kept beside the witness for the load the
    reports print, and decides nothing.
    """
    used = team.get("cpu_s")
    if (
        WITNESS_BUSY_CORES not in witness.includes_launch
        or witness.busy_cores is None
        or not isinstance(used, int | float)
        or seconds <= 0
    ):
        return None
    return round(max(0.0, witness.busy_cores - float(used) / seconds), 4)


def less_generated(witness: Witness, cores: float, cache_cores: float) -> Witness:
    """The witness with the generated load left out of the load of other work: ``cores``
    out of the busy cores, ``cache_cores`` out of the busy cores on the CPUs sharing a
    cache with the pinned set (``generated_left_out``). The load a run starts beside its
    sides is not the load of others."""

    def less(value: float | None, by: float) -> float | None:
        return None if value is None else round(max(0.0, value - by), 4)

    return dataclasses.replace(
        witness,
        busy_cores=less(witness.busy_cores, cores),
        busy_cores_cache=less(witness.busy_cores_cache, cache_cores),
    )


def generated_left_out(
    cores: float,
    *,
    pinned: str | None,
    allowed: frozenset[int],
    domains: Sequence[str],
) -> tuple[float, float]:
    """The cores of the generated load to leave out of the busy cores of other work, and
    out of the busy cores on the CPUs sharing a cache with the pinned set.

    ``cores`` is what the generated load used over the launch, ``pinned`` the launch's
    pinned set, ``allowed`` the CPUs the generated load may use, and ``domains`` the
    last-level cache domains the machine record lists.

    All of the cores come out of the busy cores of other work. Unpinned, the witness
    counts the whole machine, so that is exact. Pinned, it counts the CPUs outside the
    set only, and the generated load, which is not pinned, may also run on the set; the
    kernel puts it mostly on the CPUs the launch leaves idle, outside the set, and what
    ran on the set comes out all the same: the load of other work can then read low by
    that much, never high.

    Out of the cache witness, which counts the pinned CPUs and those sharing a last-level
    cache with them, comes a share of the cores: the share of the CPUs of ``allowed``
    that lie in those caches, as the generated load is taken to spread evenly over the
    CPUs it may use. Where the domains are not known, the set stands for its caches.
    """
    if not pinned:
        return cores, cores
    try:
        pinned_set = parse_cpu_list(pinned)
        sharing = set(pinned_set)
        for text in domains:
            domain = parse_cpu_list(text)
            if domain & pinned_set:
                sharing |= domain
    except ValueError:
        return cores, cores
    if not allowed:
        return cores, cores
    share = len(allowed & sharing) / len(allowed)
    return cores, round(cores * share, 4)


class _Run:
    """The state of one run while it runs."""

    def __init__(
        self,
        experiment: Experiment,
        services: RunServices,
        run_id: str,
        run_dir: Path,
        resolved: Mapping[str, ResolvedSide],
        notes: _Notes,
        environ: Mapping[str, str],
    ) -> None:
        self.experiment = experiment
        self.services = services
        self.run_id = run_id
        self.run_dir = run_dir
        self.resolved = resolved
        self.notes = notes
        self.environ = environ
        self.driver: Driver = registry.driver(experiment.driver)
        self.writer: CaptureWriter | None = None
        self.seq = 0
        self.rounds_completed = 0
        self.known: dict[str, Case] = {}
        # The name each case id is shown by, kept for the whole capture, with the run's own
        # random key for the marks of names whose cut dropped words.
        self.case_names = CaseNames(secrets.token_bytes(CASE_KEY_BYTES))
        self.discovered = False
        self.round_witnesses: list[RoundWitness] = []
        self.locks: LockSet | None = None
        # The idle power of each GPU selection, measured before warm-up.
        self.idle_power_w: dict[str, float | None] = {}
        self.machine: MachineRecord | None = None
        # The hash of each side's working folder, recorded on its entries.
        self.folders: dict[str, str | None] = {}
        # The run folder, held open from when it is made until the run ends; the
        # owner-only pass after each launch starts from it.
        self.held: OpenFolder | None = None
        # With generated load beside the sides: the capture of each level, the level
        # whose launches are written now, the witnesses of each level's rounds, and the
        # generated load that runs now.
        self.writers: dict[str, CaptureWriter] = {}
        self.level: str = BESIDE_IDLE
        self.level_witnesses: dict[str, list[RoundWitness]] = {}
        self.generator: LoadGenerator | None = None
        # The CPUs the tool's thread had before it moved off the pinned sets, where the
        # platform says: the generated load runs on them.
        self.home_cpus: frozenset[int] | None = None
        # The machine's state read at the start; ``None`` until it is recorded, and in a
        # run whose sides are result files.
        self.state_start: dict[str, str] | None = None
        # The cool-down wait before each round, in round order, and the sensors the first
        # wait read.
        self.cooldowns: list[Cooldown] = []
        self.cooldown_sensors: tuple[str, ...] | None = None
        # The steps before the end record, each marked when it has finished, so an end
        # after an interrupt does only what is missing: the note on rounds that started
        # warm, and the comparison of the machine's state at the start and the end. The
        # state at the end is kept once read, so that end writes the same record, with
        # where its line goes in each capture.
        self.warm_noted = False
        self.state_end: dict[str, str] | None = None
        self.state_end_at: dict[CaptureWriter, int] = {}
        # The settings that changed between the start and the end, once compared.
        self.state_changed: list[str] | None = None
        self.state_compared = False

    def entry(self, name: str) -> Side:
        """The resolved side ``name`` as the capture records it, with its working folder."""
        side = self.resolved[name].side
        return dataclasses.replace(side, workdir_sha256=self.folders.get(name))

    # -- records ----------------------------------------------------------

    def write(self, record: Any) -> None:
        """Write a record. With generated load beside the sides, a launch and its
        observations go into the capture of the level that runs now, and every other
        record into the capture of every level."""
        for writer in self._captures(record):
            writer.write(record)

    def write_once(self, record: Any, at: dict[CaptureWriter, int]) -> None:
        """Write a record into each of its captures that does not hold it yet.

        ``at`` keeps, per capture, the length of the file before the record's
        first write: the capture holds the record when its line is there. So an
        end after an interrupt that writes the record again leaves one line of
        it in a capture the interrupted write reached, even when the interrupt
        came after the line was written: the file says, not a mark set after
        the write.
        """
        line = capture_line(record.to_json())
        for writer in self._captures(record):
            if writer not in at:
                at[writer] = writer.path.stat().st_size
            if not _holds(writer.path, at[writer], line):
                writer.write(record)

    def holds(self, record: Any, at: Mapping[CaptureWriter, int]) -> bool:
        """Whether each capture of a record holds it where ``write_once`` began its write."""
        line = capture_line(record.to_json())
        return all(w in at and _holds(w.path, at[w], line) for w in self._captures(record))

    def _captures(self, record: Any) -> list[CaptureWriter]:
        if self.writers and not isinstance(record, Launch | Observation):
            return [each for each in self.writers.values() if each.open]
        writer: CaptureWriter | None = self.writers.get(self.level, self.writer)
        assert writer is not None
        return [writer]

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def artifacts(self, seq: int, name: str) -> Path:
        folder = self.run_dir / DIR_ARTIFACTS / f"{seq:04d}-{safe_file_name(name)}"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    # -- cases ------------------------------------------------------------

    def record_cases(
        self, samples: Sequence[Sample], default: Sequence[str], *, discovering: bool
    ) -> list[Case]:
        """Record the cases first seen in these samples; return the ones that are new."""
        new: list[Case] = []
        for sample in samples:
            if sample.case in self.known:
                continue
            late = not discovering
            case = case_of(sample, self.experiment.cases, default, late=late)
            self.known[sample.case] = case
            new.append(case)
            if late and not case.id.startswith("res/"):
                self.notes(
                    NOTE_NEW_CASE,
                    f"case {case.id!r} was first seen after warm-up; it is recorded as secondary",
                )
        return new

    def primary_of(self, samples: Sequence[Sample], default: Sequence[str]) -> frozenset[str]:
        return frozenset(
            s.case for s in samples if case_of(s, self.experiment.cases, default).primary
        )

    # -- one launch -------------------------------------------------------

    def context(
        self, entry: Side, seq: int, phase: LaunchPhase, round_: int, artifacts: Path
    ) -> DriverContext:
        resolved = self.resolved[entry.source]
        return DriverContext(
            run_id=self.run_id,
            seq=seq,
            phase=phase,
            round=round_,
            name=entry.name,
            side=entry,
            artifacts=artifacts,
            artifacts_in_side=resolved.artifacts_in_side(artifacts),
            settings=self.experiment.load,
            seed=DEFAULT_SEED,
            note=self.notes,
            launch=self.experiment.launch.for_side(entry),
            case_names=self.case_names,
        )

    def witness_notes(self, name: str, round_: int, witness: Witness) -> None:
        """Give the loud notes of one measured launch's witness.

        One note per witness whose probe failed, and one note per run for the
        first launch the busy-core witness could not judge.
        """
        for code, message in witness_notes(name, round_, witness):
            self.notes(code, message)
        if undecided(witness, self.experiment.gates.discard):
            self.notes.once(
                NOTE_WITNESS_UNDECIDED,
                f"the busy-core witness could not judge the launch of {name} in round "
                f"{round_}: the side reports no CPU time of its own, and the busy cores counted "
                "with its own load in were above the threshold; the launch does not mark its "
                "round as disturbed, and later launches like it are counted in the results; pin "
                "a CPU set with --cpus for the full witness",
                key="undecided",
            )

    def pad(self, phase: str, round_: int) -> tuple[dict[str, str], int | None]:
        if not self.experiment.run.vary_env_size:
            return {}, None
        length = env_pad_length(DEFAULT_SEED, round_) if phase == "round" else 0
        return env_pad(length), length

    def measure(self, entry: Side, phase: LaunchPhase, round_: int, pos: int | None) -> _Measured:
        """Run one launch of a lineup entry or of the positive control and read its cases."""
        experiment = self.experiment
        resolved = self.resolved[entry.source]
        settings = experiment.launch.for_side(entry)
        control = entry.role == "control"
        repeat = control and experiment.controls.positive_via == "repeat"
        seq = self.next_seq()
        artifacts = self.artifacts(seq, entry.name)
        ctx = self.context(entry, seq, phase, round_, artifacts)
        pad, pad_length = self.pad(phase, round_)
        extra = {**pad, **(work_factor_env() if control and not repeat else {})}
        fresh = settings.fresh_dirs if entry.kind in FRESH_DIR_KINDS else ()
        extra_second = dict(extra)
        team: TeamSampler | None = None
        try:
            if fresh:
                extra = {**extra, **_fresh_env(artifacts, fresh, 1)}
                if repeat:
                    extra_second = {**extra_second, **_fresh_env(artifacts, fresh, 2)}
            command = list(resolved.command or ())
            driver = self.driver_for(entry)
            client = driver.where == "client"
            file_side = entry.kind == KIND_FILE

            runs: list[DriverContext] = [ctx]
            if repeat:
                first, second = run_folders(artifacts, ctx.artifacts_in_side)
                runs = []
                for host, inside in (first, second):
                    host.mkdir(parents=True, exist_ok=True)
                    runs.append(dataclasses.replace(ctx, artifacts=host, artifacts_in_side=inside))

            load: _Load | None = None
            argv: tuple[str, ...] | None = None
            env: dict[str, str] = dict(extra)
            second_run: PreparedRun | None = None
            if file_side:
                env = {}
            elif client:
                load = _Load(driver, runs, list(experiment.workload or ()))
            else:
                prepared = [driver.prepare(run, list(command)) for run in runs]
                argv = prepared[0].argv or None
                env = {**prepared[0].env, **extra}
                if repeat:
                    second_run = PreparedRun(
                        argv=prepared[1].argv or None, env={**prepared[1].env, **extra_second}
                    )
            team = self.team_sampler(entry, phase, settings, env)
            request = LaunchRequest(
                run_id=self.run_id,
                seq=seq,
                phase=phase,
                round=round_,
                pos=pos,
                name=entry.name,
                artifacts=artifacts,
                argv=argv,
                env=env,
                load=load,
                second=second_run,
                watch=team,
            )

            generated = self.generated_cpu()
            sampler = (
                None
                if file_side
                else self.services.checks.start_witness(settings.cpus, settings.gpus)
            )
            power = None if file_side else self.start_power(settings.gpus)
        except BaseException:
            # A step before the launch failed: its fresh folders go as they do after it,
            # and the team's sampler stops.
            if team is not None:
                team.stop()
            if fresh:
                with contextlib.suppress(Exception):
                    _remove_fresh(artifacts)
            raise
        start = time.monotonic()
        try:
            with self.notes.hold():
                outcome = resolved.launch(request)
                end = time.monotonic()
        except BaseException:
            end = time.monotonic()
            if team is not None:
                team.stop()
            if sampler is not None:
                with contextlib.suppress(Exception):
                    sampler.stop(None)
            with contextlib.suppress(Exception):
                self.stop_power(power, start, end, load, settings.gpus)
            if fresh:
                with contextlib.suppress(Exception):
                    _remove_fresh(artifacts)
            make_owner_only(artifacts, within=self.held)
            raise
        own_cpu = outcome.cpu_s
        if load is not None and own_cpu is not None:
            own_cpu += load.cpu_s
        try:
            witness = (
                Witness()
                if sampler is None
                else sampler.stop(own_cpu, outcome.pid, outcome.second_pid)
            )
            generated_cores = self.generated_cores(generated)
            team_record = team.stop() if team is not None else None
            reading = self.stop_power(power, start, end, load, settings.gpus)
        finally:
            # The fresh folders go after the witness and the energy reading stop, so
            # neither counts their removal, and before anything reads the folder.
            if fresh:
                _remove_fresh(artifacts)
            # After the witness and the energy reading stop, so neither counts
            # it, and also when one of them fails to stop.
            make_owner_only(artifacts, within=self.held)
        if reading is not None:
            witness = reading.witness(witness)
        if generated_cores is not None:
            witness = less_generated(witness, *self.generated_left_out(generated_cores, settings))
        if phase != "warmup":
            self.witness_notes(entry.name, round_, witness)
        timed_out = outcome.timed_out
        witness_json = witness.to_json()
        if team_record is not None:
            witness_json[TEAM_KEY] = team_record
            estimate = own_load_left_out(witness, team_record, end - start)
            if estimate is not None:
                witness_json[ESTIMATE_KEY] = estimate
        if generated_cores is not None:
            witness_json[BESIDE_CORES_KEY] = generated_cores
        record = Launch(
            seq=seq,
            phase="warmup" if phase == "warmup" else "round",
            round=round_,
            pos=pos,
            name=entry.name,
            rc=outcome.rc,
            timing=dict(outcome.timing),
            witness=witness_json,
            energy=reading.to_json() if reading is not None else None,
            runs=2 if repeat else 1,
            env_pad=pad_length,
            timed_out=timed_out,
        )
        if outcome.rc != 0 or timed_out or (load is not None and load.failed):
            self.write(record)
            if repeat and outcome.cannot_repeat and not timed_out:
                raise _ControlStopped(outcome.cannot_repeat)
            why = "ran into its timeout" if outcome.timed_out else f"exited with {outcome.rc}"
            if load is not None and load.failed:
                why = load.failed
            which = (
                f"the warm-up launch of {entry.name!r}"
                if phase == "warmup"
                else f"the launch of {entry.name!r} in round {round_}"
            )
            raise Refusal(
                "E_LAUNCH_FAILED",
                f"{which} {why}",
                detail={"name": entry.name, "round": round_, "rc": outcome.rc},
            )
        try:
            done = [
                dataclasses.replace(
                    run,
                    timing=dict(outcome.timing),
                    rc=outcome.rc,
                    energy=reading,
                    endpoint=load.endpoint if load is not None else None,
                    result_file=outcome.result_file,
                )
                for run in runs
            ]
            where = f"side {entry.name!r}"
            read = [
                shown_cases(
                    driver, driver.read(run, run.artifacts), where, self.case_names, entry.name
                )
                for run in done
            ]
            for one in read:
                refuse_reserved_cases(one)
            if repeat:
                driver_samples = combine_runs(read[0], read[1], clock=clock_cases(driver))
            elif control:
                driver_samples = control_samples(read[0])
            else:
                driver_samples = list(read[0])
            if _results_follow():
                _refuse_read_text_not_utf8(driver_samples, where)
            version = self.tool_version(driver, done[0], where)
        except Refusal:
            self.write(record)
            raise
        if version is not None:
            record = dataclasses.replace(record, tool_version=version)
        keeps_outputs = not control and not file_side and entry.kind != KIND_SERVE
        if experiment.outputs.on and phase == "round" and keeps_outputs:
            text, sha256 = _outputs_of(artifacts, experiment.outputs.source)
            record = dataclasses.replace(record, outputs=text, outputs_sha256=sha256)
        if repeat:
            for case in uncombined_cases(read[0], read[1]):
                self.notes.once(
                    NOTE_CONTROL_CASE_MISSING,
                    f"case {case!r} came from only one of the two runs of the positive control "
                    "and has no value for it",
                    key=case,
                )
        samples = list(driver_samples)
        if control:
            samples += control_samples(outcome.samples)
        else:
            samples += list(outcome.samples)
            if outcome.result_file is None:
                resources = resource_samples(outcome, load.seconds if load is not None else None)
                for case in missing_resource_cases(resources):
                    self.notes.once(
                        NOTE_RESOURCE_FIGURE_MISSING,
                        f"the resource figure {case!r} is not reported by this kind of side",
                        key=case,
                    )
                samples += resources
        if reading is not None:
            samples += _energy_samples(reading, control=control)
            for code, message in reading.notes:
                self.notes(code, message)
        default = driver.default_primary(list(driver_samples)) if driver_samples else []
        return _Measured(
            launch=record,
            samples=samples,
            driver_samples=driver_samples,
            default=default,
            seconds=end - start,
            witness=witness,
            notes=outcome.notes,
        )

    def team_sampler(
        self, entry: Side, phase: LaunchPhase, settings: LaunchSettings, env: Mapping[str, str]
    ) -> TeamSampler | None:
        """The sampler of a measured launch's thread team, or ``None``.

        It watches the launches of the rounds of every kind of side but result files
        and serving sides, on a platform whose kernel gives the counts it reads.
        """
        if phase != "round" or entry.kind in (KIND_FILE, KIND_SERVE) or not TEAM_PLATFORM:
            return None
        given: dict[str, str] = {}
        if entry.kind in HOST_KINDS:
            given.update(self.environ)
        given.update(
            {name: self.environ[name] for name in settings.env_pass if name in self.environ}
        )
        given.update(settings.env)
        given.update(env)
        return TeamSampler(root=Root(), settings_env=given, cpus_set=settings.cpus)

    def generated_cpu(self) -> tuple[float, float] | None:
        """The clock and the processor time of the generated load that runs now, or ``None``."""
        generator = self.generator
        if generator is None:
            return None
        used = generator.cpu_seconds()
        return None if used is None else (time.monotonic(), used)

    def generated_cores(self, before: tuple[float, float] | None) -> float | None:
        """The cores the generated load used since ``before``, or ``None`` when none runs
        or its time cannot be read."""
        after = self.generated_cpu()
        if before is None or after is None or after[0] <= before[0]:
            return None
        return round(max(0.0, after[1] - before[1]) / (after[0] - before[0]), 4)

    def generated_left_out(self, cores: float, settings: LaunchSettings) -> tuple[float, float]:
        """The cores of the generated load to leave out of the busy cores of other work and
        out of the cache witness of a launch with ``settings`` (``generated_left_out``):
        the generated load may use the CPUs the tool had before it moved, or, where those
        are not known, every CPU of the machine."""
        machine = self.machine
        allowed = self.home_cpus
        if not allowed:
            count = (machine.cpu_count if machine is not None else None) or 0
            allowed = frozenset(range(count))
        domains = machine.cpu.cache_domains if machine is not None else ()
        return generated_left_out(cores, pinned=settings.cpus, allowed=allowed, domains=domains)

    def driver_for(self, entry: Side) -> Driver:
        """The driver that reads a launch: a file side's own format when it names one."""
        own = entry.spec.get("format") if entry.kind == KIND_FILE else None
        return registry.driver(own) if isinstance(own, str) and own else self.driver

    def tool_version(self, driver: Driver, ctx: DriverContext, where: str) -> str | None:
        """Return the version of the tool a launch ran, or ``None`` when the driver reads none.

        In a run whose results follow (``_results_follow``), a version that holds a lone
        surrogate is refused with ``E_LAUNCH_FAILED``, as the results show it and UTF-8 text
        cannot hold one; so is a tool name that holds one where the note of an untested
        version would show it. The message shows either as the results show a case id
        (``_shown_surrogate``).
        """
        if not isinstance(driver, ReportsToolVersion):
            return None
        found = driver.tool_version(ctx, ctx.artifacts)
        if found is None:
            return None
        checked = _results_follow()
        if checked and lone_surrogate(found.version) is not None:
            shown = _shown_surrogate(found.version).removeprefix(":")
            raise Refusal("E_LAUNCH_FAILED", f"{where}: the tool version{shown}")
        if not found.tested:
            if checked and lone_surrogate(found.tool) is not None:
                shown = _shown_surrogate(found.tool).removeprefix(":")
                raise Refusal("E_LAUNCH_FAILED", f"{where}: the tool name{shown}")
            self.notes.once(
                NOTE_TOOL_VERSION_UNTESTED,
                f"{found.tool} {found.version} is a major version this driver was not tested with",
                key=found.tool,
            )
        return found.version

    def start_power(self, gpus: str | None) -> PowerSampler | None:
        energy = self.experiment.energy
        if not energy.enabled:
            return None
        return self.services.meter.start(gpus or "all", energy)

    def stop_power(
        self,
        power: PowerSampler | None,
        start: float,
        end: float,
        load: _Load | None,
        gpus: str | None = None,
    ) -> EnergyReading | None:
        """Stop the power sampler; a reading without an idle power gets that of its GPUs."""
        if power is None:
            return None
        windows = [Window(label="", start_s=start, end_s=end)]
        if load is not None:
            windows += load.windows
        reading = power.stop(windows)
        idle = self.idle_power_w.get(gpus or "all")
        if reading.idle_power_w is None and idle is not None:
            reading = dataclasses.replace(reading, idle_power_w=idle)
        return reading

    def write_measured(self, measured: _Measured) -> None:
        """Write a measured launch with its observations.

        The names given since the last measured launch was written come first,
        in a ``case_names`` record, so a launch that is read but never written
        loses none of the names a later launch is read with; the run's key
        comes before the first of them that carries a mark.
        """
        record = measured.launch
        key, new = self.case_names.take_new()
        if key is not None:
            self.write(CaseKeyRecord(key=key))
        if new:
            self.write(CaseNamesRecord(names=new))
        self.write(record)
        for sample in measured.samples:
            self.write(
                Observation(
                    seq=record.seq,
                    round=record.round,
                    pos=record.pos,
                    name=record.name,
                    case=sample.case,
                    value=sample.value,
                    n_inner=sample.n_inner,
                    reducer=sample.reducer,
                )
            )


def _results_follow() -> bool:
    """Say whether results follow the run: a run started under a recorded command line
    (``api.command_line``, as the command line runs it) has its results written. A call of
    the Python API records none and writes no results; its capture writes a lone surrogate
    as a JSON escape, and only what then writes results refuses it (``results_text``)."""
    return bool(recorded_command_line())


def _refuse_read_text_not_utf8(samples: Sequence[Sample], where: str) -> None:
    """Refuse a case, metric or unit a launch records that holds a lone surrogate, in a run
    whose results follow (``_results_follow``).

    ``samples`` are the samples recorded for the launch: what the driver read, with the cases
    the positive control does not record left out (a case only one of its two runs gave, or a
    case whose ``better`` is ``none``); a note names the first kind, escaped. The capture and the
    results hold each case as the results show it, with its paths cut to their last part
    (``shown_cases``), and its metric and unit as read; UTF-8 text cannot hold a lone
    surrogate. Only what a recorded sample holds is looked at, so a text the driver did not
    read into one, a case that is not recorded, or a folder its case id names and the cut
    leaves out, is no reason to refuse.
    The message quotes the case as the results show it, escaped, never the id as read, and a
    metric or a unit as the results show a case id (``_shown_surrogate``).
    """
    for sample in samples:
        said = lone_surrogate(sample.case)
        if said is not None:
            raise Refusal("E_LAUNCH_FAILED", f"{where}: the case {said}")
        for what, text in (("metric", sample.metric), ("unit", sample.unit)):
            if lone_surrogate(text) is not None:
                raise Refusal(
                    "E_LAUNCH_FAILED",
                    f"{where}: the {what} of case {sample.case!r}{_shown_surrogate(text)}",
                )


def _shown_surrogate(text: str) -> str:
    """Return the end of a message on a text with a lone surrogate, the text shown as the
    results show a case id (``public_case``): its secret forms hidden and its paths cut, then
    escaped, at most 40 characters on each side of the surrogate. When the cut leaves the
    surrogate out, the end shows no text."""
    said = lone_surrogate(public_case(text))
    if said is None:
        return " holds a lone surrogate, which is not UTF-8 text"
    return f": {said}"


class _Load:
    """The load callback of a serving launch: runs a client driver's steps on the host.

    Each run's steps run in order beside the server, one energy window each.
    With two runs (the positive control under ``repeat``) the load runs twice
    against the one server start, each run into its own folder. A step still
    running at the endpoint's deadline is stopped with every process it
    started, and no later step starts.
    """

    def __init__(self, driver: Driver, runs: Sequence[DriverContext], argv: list[str]) -> None:
        self.driver = driver
        self.runs = list(runs)
        self.argv = argv
        self.windows: list[Window] = []
        self.cpu_s = 0.0
        self.seconds = 0.0
        self.endpoint: Endpoint | None = None
        self.failed: str | None = None
        self.timed_out = False

    def __call__(self, endpoint: Endpoint) -> None:
        self.endpoint = endpoint
        started = time.monotonic()
        before = _children_cpu_s()
        for run in self.runs:
            ctx = dataclasses.replace(run, endpoint=endpoint)
            invocation = self.driver.prepare(ctx, list(self.argv))
            for index, step in enumerate(invocation.steps):
                start = time.monotonic()
                rc = _run_step(step.argv, step.env, run.artifacts, index, endpoint.deadline)
                self.windows.append(Window(label=step.label, start_s=start, end_s=time.monotonic()))
                if rc is None:
                    self.failed = "ran into its timeout during the load"
                    self.timed_out = True
                    break
                if rc != 0:
                    self.failed = f"ran a load step that exited with {rc}"
                    break
            if self.failed:
                break
        self.cpu_s = max(0.0, _children_cpu_s() - before)
        self.seconds = time.monotonic() - started


def _children_cpu_s() -> float:
    try:
        import resource
    except ImportError:
        return 0.0
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return float(usage.ru_utime + usage.ru_stime)


def _run_step(
    argv: Sequence[str],
    env: Mapping[str, str],
    folder: Path,
    index: int,
    deadline: float | None = None,
) -> int | None:
    """Run one load step; return its exit status, or ``None`` when it ran into ``deadline``.

    The step runs in a session of its own. When it is still running at
    ``deadline`` (a ``time.monotonic()`` value), or the wait for it is
    interrupted, every process of that session is killed. When it exits,
    every process it started that still runs in its session is killed too.
    """
    with (
        open_private(folder / f"load-{index}.stdout.txt") as out,
        open_private(folder / f"load-{index}.stderr.txt") as err,
    ):
        if deadline is not None and time.monotonic() >= deadline:
            return None
        try:
            process = subprocess.Popen(
                list(argv),
                env={**os.environ, **env},
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
        except OSError:
            return 127
        try:
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            rc = process.wait(timeout=left)
        except subprocess.TimeoutExpired:
            _kill_step(process)
            return None
        except BaseException:
            _kill_step(process)
            raise
        _kill_session(process.pid)
        return rc


def _kill_session(pid: int) -> None:
    """Kill every process still running in the session whose first process is ``pid``.

    While any process of the session runs, its id stays taken, so this also
    reaches what a step left behind after the step's own exit was collected.
    """
    if hasattr(os, "killpg"):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


def _kill_step(process: subprocess.Popen[bytes]) -> None:
    """Kill a load step and every process still running in its session, then collect it."""
    _kill_session(process.pid)
    with contextlib.suppress(OSError):
        process.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5.0)


# ---------------------------------------------------------------------------
# The steps of a run
# ---------------------------------------------------------------------------


def _pinned_sets(experiment: Experiment) -> list[str | None]:
    """The CPU set each side runs on, the shared one first, each set once."""
    sets: list[str | None] = [experiment.launch.cpus]
    for side in experiment.sides:
        cpus = experiment.launch.for_side(side).cpus
        if cpus not in sets:
            sets.append(cpus)
    return sets


def _check_own_cpus(
    checks: MachineChecks, launch: LaunchSettings, sides: Sequence[Side], *, allow_mixed: bool
) -> list[CpuFacts]:
    """Check the CPU set each side gives itself as the shared set is checked.

    A set that mixes core types is refused with ``E_CPUS_MIXED_TYPES`` unless
    ``allow_mixed``, and a set that cannot be pinned with
    ``E_PIN_UNSUPPORTED``; the refusal names the side. A side on the shared
    set is not checked again. Returns the facts of each set checked.
    """
    found: list[CpuFacts] = []
    for side in sides:
        cpus = launch.for_side(side).cpus
        if cpus is None or cpus == launch.cpus:
            continue
        try:
            found.append(checks.cpu_facts(cpus, allow_mixed=allow_mixed))
        except Refusal as refusal:
            raise Refusal(
                refusal.code,
                f"side {side.name}: {refusal.message}",
                exit_code=refusal.exit_code,
                detail={**refusal.detail, "side": side.name},
            ) from None
    return found


def _described(facts: Sequence[CpuFacts]) -> tuple[tuple[CpuGroup, ...], tuple[str, ...]]:
    """The CPUs of several sets as one description: each core type once, each domain once.

    A core type's CPUs are those it has in any of the sets, and its maximum
    frequency the highest of them; core types and cache domains keep the
    order they are first met in.
    """
    if len(facts) == 1:
        return facts[0].identity, facts[0].cache_domains
    members: dict[str, set[int]] = {}
    khz: dict[str, int] = {}
    for one in facts:
        for group in one.identity:
            members.setdefault(group.key, set()).update(parse_cpu_list(group.cpus))
            khz[group.key] = max(khz.get(group.key, 0), group.max_khz)
    identity = tuple(
        CpuGroup(cpus=format_cpu_list(cpus), key=key, max_khz=khz[key])
        for key, cpus in members.items()
    )
    domains = tuple(dict.fromkeys(d for one in facts for d in one.cache_domains))
    return identity, domains


def _side_settings(experiment: Experiment) -> dict[str, LaunchSettings]:
    """The launch settings of each side that launches, overrides merged in, by name."""
    return {
        side.name: experiment.launch.for_side(side)
        for side in experiment.sides
        if side.kind != KIND_FILE
    }


# The note of a run whose sides launch with more than one container engine.
NOTE_ENGINES_DIFFER = "engines_differ"


def _machine(run: _Run) -> MachineRecord:
    experiment = run.experiment
    checks = run.services.checks
    launch = experiment.launch
    allow_mixed = experiment.gates.allow_mixed_core_types
    facts = checks.cpu_facts(launch.cpus, allow_mixed=allow_mixed)
    launched = [s for s in experiment.sides if s.kind != KIND_FILE]
    own = _check_own_cpus(checks, launch, launched, allow_mixed=allow_mixed)
    settings = _side_settings(experiment)
    # The record describes the CPUs of every set a side runs on: the shared
    # set (the machine when it is unpinned) when a side runs on it, and each
    # side's own set.
    on_shared = not launched or any(s.cpus == launch.cpus for s in settings.values())
    identity, domains = _described([facts, *own] if on_shared else own)
    if facts.mixed and any(launch.for_side(s).cpus is None for s in launched):
        run.notes(
            NOTE_UNPINNED_MIXED_CORES,
            "a side runs on no pinned CPU set and this machine has more than one core type; "
            "a launch may run on either type (pin one type with --cpus)",
        )
    pinned = [cpus for cpus in _pinned_sets(experiment) if cpus is not None]
    # Where the tool ran before it moves: the generated load beside the sides runs there.
    run.home_cpus = allowed_cpus()
    tool = checks.leave_pinned(",".join(pinned) if pinned else None)
    if tool.reason in ("none_left", "unsupported"):
        why = (
            "no CPU is left outside the pinned set"
            if tool.reason == "none_left"
            else "this platform does not let the tool choose its CPUs"
        )
        run.notes(NOTE_TOOL_ON_PINNED_CPUS, f"the tool runs on the pinned CPUs: {why}")
    gpus = all_selected(s.gpus for s in settings.values()) if launched else launch.gpus
    record = run.services.facts.machine_record(
        gpus=gpus, node_type=experiment.run.node_type, environ=run.environ
    )
    cpu = dataclasses.replace(record.cpu, identity=identity, cache_domains=domains)
    # The engine the sides launch with, which ``--engine`` chose; the machine's
    # own look-up names the engine ``auto`` would pick, kept for a run whose
    # sides use none.
    engines = {name: r.engine for name, r in run.resolved.items() if r.engine is not None}
    engine = next(iter(engines.values()), None)
    if engine is not None and len(set(engines.values())) > 1:
        # The record holds one engine; the note names the engine of each side.
        each = ", ".join(f"{name} with {e.name} {e.version}" for name, e in engines.items())
        run.notes(
            NOTE_ENGINES_DIFFER,
            f"the sides launch with more than one container engine: {each}; the machine "
            f"record names only the first, {engine.name} {engine.version}",
        )
    if engine is None:
        engine = record.engine
    return dataclasses.replace(
        record, cpu=cpu, tool_cpus=tool.cpus, engine=engine, cpu_count=os.cpu_count()
    )


def _gates(run: _Run, phase: str) -> None:
    experiment = run.experiment
    gates = experiment.gates
    if gates.mode == "off":
        return
    machine = run.machine
    ctx = GateContext(
        mode=gates.mode,
        gates=gates,
        launch=experiment.launch,
        phase="recheck" if phase == "recheck" else "before",
        environ=run.environ,
        in_container=machine.in_container if machine is not None else False,
        ci=machine.ci if machine is not None else is_ci(run.environ),
        note=run.notes,
        sides=_side_settings(experiment),
    )
    names = gate_order(gates, registry.names(GROUP_GATES))
    records: list[GateRecord] = []
    for name in names:
        record = registry.gate(name).check(ctx)
        run.write(record)
        records.append(record)
        if record.status != "pass":
            print(gate_line(record), file=sys.stderr)
    if gates.mode != "enforce":
        return
    failed = [r.name for r in records if r.status == "fail"]
    if failed:
        hint = _quiet_hint(gates, failed)
        raise Refusal("E_GATE_FAILED", f"machine check failed: {', '.join(failed)}{hint}")
    unable = [r.name for r in records if r.status != "pass"]
    if unable:
        raise Refusal(
            "E_GATE_UNAVAILABLE", f"machine check could not run fully: {', '.join(unable)}"
        )


def gate_order(gates: GateSettings, known: Sequence[str]) -> list[str]:
    """The checks a run runs, in order.

    The CPU and quiet checks, then each readiness check whose key is set, in
    the order of ``READINESS_GATES``, then the neighbor census, then each
    plug-in check. A readiness check that is off is not run.
    """
    cut = BUILTIN_GATES.index("quiet") + 1
    built_in = {*BUILTIN_GATES, *READINESS_GATES}
    plugins = [name for name in known if name not in built_in]
    return [*BUILTIN_GATES[:cut], *gates.readiness, *BUILTIN_GATES[cut:], *plugins]


def _quiet_hint(gates: GateSettings, failed: Sequence[str]) -> str:
    """What to change when the quiet check failed: wait for quiet, or say what quiet is."""
    if "quiet" not in failed:
        return ""
    if gates.wait_quiet:
        return (
            "; gates.quiet.max_wait_s sets how long --wait-quiet waits, and gates.quiet.* "
            "set what counts as quiet"
        )
    return (
        "; --wait-quiet waits for a quiet machine before the run, and gates.quiet.* "
        "set what counts as quiet"
    )


def _warm_up(run: _Run) -> dict[str, float]:
    """Run the warm-up launches; return each side's launch time."""
    times: dict[str, float] = {}
    primaries: dict[str, frozenset[str]] = {}
    for side in run.experiment.sides:
        entry = run.resolved[side.name].side
        for _ in range(run.experiment.run.warmups):
            with run.notes.hold():
                measured = run.measure(entry, "warmup", 0, None)
                run.record_cases(measured.samples, measured.default, discovering=True)
                run.write_measured(measured)
            times[side.name] = measured.seconds
            primaries[side.name] = run.primary_of(measured.driver_samples, measured.default)
    if primaries:
        _cases_known(run, primaries)
        run.discovered = True
    return times


# How many case ids a refusal lists before it says how many more there are.
SHOWN_CASES = 20


def _cases_known(run: _Run, primaries: Mapping[str, frozenset[str]]) -> None:
    """Check the cases once they are first known: the sides agree, and every pattern matches.

    A pattern of ``cases.primary`` that matches no case is refused with
    ``E_USAGE``, naming the pattern, with the secrets a case id may hold
    hidden as ``public_case`` hides them, and the cases there are: a misspelled
    pattern would otherwise leave nothing to judge, and a run with nothing to
    judge cannot fail. So is a pattern that matches only cases that are never
    primary, a resource case or a case whose ``better`` is ``none``, naming
    the cases it matched and the cases that can be primary. With no pattern
    and no primary case, a loud note says the run tests no case.
    """
    _cases_agree(primaries)
    ids = sorted(run.known)
    judged = [case for case in ids if run.known[case].primary]
    for pattern in run.experiment.cases.primary:
        matched = [case for case in ids if case_matches(case, (pattern,))]
        if not matched:
            raise Refusal(
                "E_USAGE",
                f"the primary case pattern {public_case(pattern)!r} matches no case of this run; "
                f"its cases are: {_listed(ids)}{_mark_hint(pattern)}",
            )
        if not any(case in judged for case in matched):
            raise Refusal(
                "E_USAGE",
                f"the primary case pattern {public_case(pattern)!r} matches only cases that "
                "describe and do not judge, which are never primary (a resource case under "
                f"'res/', or a case whose better is none): {_listed(matched)}; the cases that "
                "can be primary are: "
                f"{_listed([case for case in ids if run.known[case].better != 'none'])}",
            )
    if not judged:
        _no_case_primary(run, ids)


# The note of a run whose cases hold no primary case.
NOTE_NO_CASE_PRIMARY = "no_case_primary"


def _no_case_primary(run: _Run, ids: Sequence[str]) -> None:
    """Say loudly that no case is primary: the run tests no case and cannot fail on one.

    The cases that have a better side and are not primary are named, for
    ``--case`` to choose from.
    """
    message = (
        "no case of this run is primary, so no case is tested and no --fail-on outcome can "
        "match; a resource case under 'res/' and a case whose better is none are never primary"
    )
    can = [case for case in ids if run.known[case].better != "none"]
    if can:
        message += f"; --case makes a case primary, among: {_listed(can)}"
    run.notes.once(NOTE_NO_CASE_PRIMARY, message)


def _listed(ids: Sequence[str]) -> str:
    """The case ids of a refusal: the first ``SHOWN_CASES``, then how many more there are."""
    shown = ", ".join(repr(case) for case in ids[:SHOWN_CASES])
    more = len(ids) - SHOWN_CASES
    return (shown or "none") + (f", and {more} more" if more > 0 else "")


def _mark_hint(pattern: str) -> str:
    """The end of a refusal of a pattern that holds the mark a run adds to a name, else ``""``."""
    if not case_has_suffix(pattern):
        return ""
    return (
        "; the mark ' +' and eight hex digits at the end of a name is made with each run's own "
        "key, so a name from another run's results matches no case here: give the name without "
        "its mark"
    )


def _cases_agree(primaries: Mapping[str, frozenset[str]]) -> None:
    sets = set(primaries.values())
    if len(sets) > 1:
        shown = "; ".join(f"{n}: {', '.join(sorted(c)) or 'none'}" for n, c in primaries.items())
        every = [set(one) for one in sets]
        differ = set().union(*every) - every[0].intersection(*every[1:])
        marked = [case for case in differ if case_has_suffix(case)]
        hint = (
            "; names that differ only in the mark ' +' and eight hex digits come from ids whose "
            "paths run over different words; if such names are one case, a folder whose name "
            "holds a space gives such words, and the sides' folders differ that way"
            if any(
                case_unsuffixed(case) in (other, case_unsuffixed(other))
                for case in marked
                for other in differ
                if other != case
            )
            else ""
        )
        raise Refusal(
            "E_CASES_DIFFER",
            f"the sides produce different sets of primary cases: {shown}{hint}",
            detail={"primary": {n: sorted(c) for n, c in primaries.items()}},
        )


def _launch_cost(run: _Run) -> None:
    experiment = run.experiment
    count = experiment.launch_cost.launches
    side = launch_cost_side([run.resolved[s.name].side for s in experiment.sides])
    if side is None or count <= 0:
        return
    found = shutil.which(EMPTY_COMMAND)
    if found is None:
        run.notes(
            NOTE_LAUNCH_COST_NOT_MEASURED,
            f"the empty command {EMPTY_COMMAND!r} was not found, so the cost of a launch "
            "was not measured",
        )
        return
    resolved = run.resolved[side.name]
    times: list[float] = []
    for index in range(1, count + 1):
        folder = run.run_dir / DIR_ARTIFACTS / LAUNCH_COST_FOLDER / f"{index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        request = LaunchRequest(
            run_id=run.run_id,
            seq=0,
            phase="cost",
            round=0,
            pos=None,
            name=side.name,
            artifacts=folder,
            argv=(found,),
            env=env_pad(0) if experiment.run.vary_env_size else {},
        )
        with run.notes.hold():
            outcome = _launch(resolved, request, within=run.held)
        seconds = outcome.timing.get("run_s")
        if outcome.rc != 0 or seconds is None:
            run.notes(
                NOTE_LAUNCH_COST_NOT_MEASURED,
                f"an empty launch of {EMPTY_COMMAND!r} did not run cleanly, so the cost of a "
                "launch was not measured",
            )
            return
        times.append(float(seconds))
    run.write(LaunchCost.of(EMPTY_COMMAND, times))


def _control_entry(run: _Run) -> Side | None:
    experiment = run.experiment
    control = experiment.control()
    if control is None:
        return None
    baseline = run.resolved[experiment.baseline]
    if experiment.controls.positive_via == "repeat":
        reason = baseline.cannot_repeat
        if reason:
            run.notes(
                NOTE_CONTROL_CANNOT_REPEAT,
                f"the positive control does not run: {experiment.baseline!r} cannot run two "
                f"commands in one start ({reason})",
            )
            return None
    return run.entry(experiment.baseline).control()


def _without_control(experiment: Experiment) -> Experiment:
    return dataclasses.replace(
        experiment, controls=dataclasses.replace(experiment.controls, positive="off")
    )


def _rounds(run: _Run, plan: Plan, control: Side | None) -> None:
    experiment = run.experiment
    entries: dict[str, Side] = {}
    for side in experiment.sides:
        entry = run.resolved[side.name].side
        entries[entry.name] = entry
        if side.name in experiment.twinned():
            twin = entry.twin()
            entries[twin.name] = twin
    if control is not None:
        entries[control.name] = control
    first_round: list[Case] = []
    primaries: dict[str, frozenset[str]] = {}
    by_round: dict[int, list[PlanRow]] = {}
    for row in plan.rows:
        by_round.setdefault(row.round, []).append(row)
    stopped = False
    for round_, rows in by_round.items():
        _cool_down(run, round_)
        # The notes of the round's launches, given once the round is complete.
        held: list[tuple[Side, LaunchNote]] = []
        for level in level_order(experiment.beside.levels, round_):
            stopped = _level_rows(
                run, level, round_, rows, entries, held, stopped, first_round, primaries
            )
        if not run.discovered:
            run.write(CasesRecord(cases=tuple(first_round)))
            run.discovered = True
            _cases_known(run, primaries)
        _launch_notes(run, held)
        run.rounds_completed = round_


def level_order(levels: Sequence[str], round_: int) -> list[str]:
    """The order the levels of generated load run in, in one round: the level without it
    and each level of ``levels``, turned by one place each round, and reversed in every
    second cycle of as many rounds as there are levels, so each level runs in each place,
    and before and after each other level, equally often. Without levels, the level
    without generated load alone."""
    if not levels:
        return [BESIDE_IDLE]
    base = [BESIDE_IDLE, *levels]
    turn = (round_ - 1) % len(base)
    order = base[turn:] + base[:turn]
    return order[::-1] if (round_ - 1) // len(base) % 2 else order


def _level_rows(
    run: _Run,
    level: str,
    round_: int,
    rows: Sequence[PlanRow],
    entries: Mapping[str, Side],
    held: list[tuple[Side, LaunchNote]],
    stopped: bool,
    first_round: list[Case],
    primaries: dict[str, frozenset[str]],
) -> bool:
    """Run one round's launches at one level, with its generated load running beside
    them; return whether the positive control has stopped."""
    experiment = run.experiment
    run.level = level
    generator: LoadGenerator | None = None
    if level != BESIDE_IDLE:
        cpus = (run.machine.cpu_count if run.machine is not None else None) or os.cpu_count() or 1
        generator = LoadGenerator(level, cpus, experiment.beside.buffer_mib, affinity=run.home_cpus)
    try:
        if generator is not None:
            generator.start()
            run.generator = generator
        stopped = _rows(run, round_, rows, entries, held, stopped, first_round, primaries)
        if generator is not None and generator.alive() < generator.count:
            run.notes.once(
                NOTE_BESIDE_LEVEL_SHORT,
                f"the generated load {level} lost {generator.count - generator.alive()} of its "
                f"{generator.count} processes during round {round_}: the level ran with less "
                "load than it asks for",
                key=level,
            )
    finally:
        run.generator = None
        if generator is not None:
            generator.stop()
        run.level = BESIDE_IDLE
    return stopped


def _rows(
    run: _Run,
    round_: int,
    rows: Sequence[PlanRow],
    entries: Mapping[str, Side],
    held: list[tuple[Side, LaunchNote]],
    stopped: bool,
    first_round: list[Case],
    primaries: dict[str, frozenset[str]],
) -> bool:
    """Run one round's launches at the level that runs now; return whether the positive
    control has stopped."""
    experiment = run.experiment
    for row in rows:
        entry = entries[row.name]
        if stopped and entry.role == "control":
            continue
        with run.notes.hold():
            try:
                measured = run.measure(entry, "round", round_, row.pos)
            except _ControlStopped as refused:
                run.notes(
                    NOTE_CONTROL_CANNOT_REPEAT,
                    f"the positive control stops: its launch in round {round_} failed "
                    f"because {experiment.baseline!r} cannot run two commands in one start "
                    f"({refused.reason}); the measured rounds go on without it",
                )
                stopped = True
                continue
            discovering = not run.discovered
            new = run.record_cases(measured.samples, measured.default, discovering=discovering)
            if discovering:
                first_round += new
                if entry.role in ("subject", "baseline"):
                    primaries[entry.name] = run.primary_of(
                        measured.driver_samples, measured.default
                    )
            elif new:
                run.write(CasesRecord(cases=tuple(new)))
            run.write_measured(measured)
        held += [(entry, note) for note in measured.notes]
        witnesses = run.level_witnesses.get(run.level, run.round_witnesses)
        witnesses.append(RoundWitness(round=round_, name=entry.name, witness=measured.witness))
    return stopped


def _launch_notes(run: _Run, held: Sequence[tuple[Side, LaunchNote]]) -> None:
    """Give the notes a complete round's launches handed back, once per entry and code.

    The results hold what the subject, the baseline and their twins measured,
    and of the positive control only its primary cases: a note of the control
    is given only when a case it speaks for is primary.
    """
    for entry, note in held:
        if entry.role == "control" and not any(
            case in run.known and run.known[case].primary for case in note.cases
        ):
            continue
        run.notes.once(note.code, note.message, key=entry.name)


def _identify_again(run: _Run) -> None:
    for name, resolved in run.resolved.items():
        now = dict(resolved.identify())
        if now != dict(resolved.side.identity):
            raise Refusal(
                "E_SIDE_CHANGED",
                f"the identity of side {name!r} changed during the run",
                detail={"side": name},
            )


def _file_rounds(run: _Run) -> None:
    experiment = run.experiment
    counts = {n: r.rounds_available for n, r in run.resolved.items()}
    if len(set(counts.values())) != 1 or None in counts.values():
        shown = ", ".join(f"{n}: {c}" for n, c in counts.items())
        raise Refusal("E_USAGE", f"the sides hold different numbers of result files: {shown}")
    rounds = next(iter(counts.values())) or 0
    run.write(Lineup(names=tuple(s.name for s in experiment.sides), rounds=rounds, schedule=None))
    first_round: list[Case] = []
    primaries: dict[str, frozenset[str]] = {}
    for round_ in range(1, rounds + 1):
        for side in experiment.sides:
            entry = run.resolved[side.name].side
            with run.notes.hold():
                measured = run.measure(entry, "round", round_, None)
                new = run.record_cases(
                    measured.samples, measured.default, discovering=not run.discovered
                )
                if not run.discovered:
                    first_round += new
                    primaries[entry.name] = run.primary_of(
                        measured.driver_samples, measured.default
                    )
                elif new:
                    run.write(CasesRecord(cases=tuple(new)))
                run.write_measured(measured)
        if not run.discovered:
            run.write(CasesRecord(cases=tuple(first_round)))
            run.discovered = True
            _cases_known(run, primaries)
        run.rounds_completed = round_


def _primary_count(run: _Run) -> int | None:
    count = sum(1 for case in run.known.values() if case.primary)
    return count or None


def _launched(run: _Run) -> None:
    """Everything between the open capture and the end record."""
    experiment = run.experiment
    if any(s.kind == KIND_FILE for s in experiment.sides):
        _file_rounds(run)
        _identify_again(run)
        return
    _gates(run, "before")
    locks = experiment.gates.locks
    if locks:
        run.locks = run.services.checks.acquire_locks(locks, experiment.gates.lock_timeout_s)
    _gates(run, "recheck")
    if experiment.energy.enabled:
        # One idle stretch for each GPU selection a side runs on.
        for settings in _side_settings(experiment).values():
            gpus = settings.gpus or "all"
            if gpus not in run.idle_power_w:
                run.idle_power_w[gpus] = run.services.meter.idle_power_w(gpus, experiment.energy)
    times = _warm_up(run)
    _launch_cost(run)
    control = _control_entry(run)
    planned = experiment if control is not None else _without_control(experiment)
    launch_s = times if times else None
    plan = build_plan(planned, primary_cases=_primary_count(run), launch_s=launch_s)
    _stamps(run, planned, plan, launch_s)
    if control is not None:
        run.write(control)
    run.write(
        Lineup(
            names=plan.lineup,
            control=control.name if control is not None else None,
            rounds=plan.rounds_planned,
            cases=tuple(run.known.values()),
            discard_thresholds=experiment.gates.discard,
        )
    )
    (run.run_dir / FILE_PLAN).write_text(plan.to_tsv(), encoding="utf-8")
    _rounds(run, plan, control)
    _identify_again(run)


def _stamps(
    run: _Run, planned: Experiment, plan: Plan, launch_s: Mapping[str, float] | None
) -> None:
    """Stamp a plan that is not balanced, and one with fewer rounds than a verdict needs."""
    if not plan.is_balanced():
        run.notes(
            NOTE_UNBALANCED,
            f"{plan.rounds_planned} rounds are not balanced for this lineup: some pair of "
            "entries does not run in each order equally often",
        )
    if not planned.run.allow_underpowered:
        return
    strict = dataclasses.replace(
        planned, run=dataclasses.replace(planned.run, allow_underpowered=False)
    )
    try:
        build_plan(strict, primary_cases=_primary_count(run), launch_s=launch_s)
    except Refusal as refusal:
        if refusal.code != "E_TOO_FEW_ROUNDS":
            raise
        detail = refusal.detail or {}
        run.notes(
            NOTE_UNDERPOWERED,
            f"{detail.get('rounds_planned', plan.rounds_planned)} rounds are planned and a "
            f"verdict needs at least {detail.get('rounds_needed', '?')}; every verdict is "
            "NO VERDICT (too_few_rounds)",
        )


def _discard_sha256(run: _Run, witnesses: Sequence[RoundWitness] | None = None) -> str | None:
    try:
        return run.services.checks.set_aside(
            run.experiment.gates.discard,
            run.round_witnesses if witnesses is None else witnesses,
        ).sha256
    except Exception:
        return None


def _end(run: _Run, status: EndStatus) -> End | None:
    writer = run.writer
    if writer is None or not writer.open:
        return None
    if status == "complete":
        _before_end(run)
    else:
        # The run ends here after an interrupt or a failure, and its own refusal follows. A
        # second interrupt during the steps before the end record leaves them, with a note
        # when the end state is not yet recorded and compared, and an error in a step's own
        # note is left too: the end record is still written, and the refusal is the run's.
        with contextlib.suppress(Exception, KeyboardInterrupt):
            try:
                _before_end(run)
            except KeyboardInterrupt as interrupt:
                if run.state_start is not None and not run.state_compared:
                    _end_state_failed(run, interrupt)
    run.notes.flush()
    for level, other in run.writers.items():
        if other is writer or not other.open:
            continue
        with contextlib.suppress(Exception):
            other.end(
                status,
                run.rounds_completed,
                discard_sha256=_discard_sha256(run, run.level_witnesses.get(level, [])),
                finished_at=_utc_now(),
            )
    return writer.end(
        status,
        run.rounds_completed,
        discard_sha256=_discard_sha256(run),
        finished_at=_utc_now(),
    )


def _before_end(run: _Run) -> None:
    """The note on rounds that started warm, and the machine's state at the end.

    Each step is marked done when it has finished, so when an interrupt stops
    one, the end that follows does only what is still missing; each note is
    given once, and the end state is recorded once: a capture that holds its
    line, wherever an interrupt stopped the write, does not get it again. An
    error in a step gives the note ``end_check_failed`` and leaves the other
    steps to run.
    """
    if not run.warm_noted:
        try:
            _cooldown_note(run)
        except Exception as error:
            run.notes(
                NOTE_END_CHECK_FAILED,
                "the note on rounds that started at or above the cool-down limit could not be "
                f"made ({type(error).__name__}); the capture holds each round's wait",
            )
        run.warm_noted = True
    if run.state_start is None or run.state_compared:
        return
    try:
        if run.state_end is None:
            run.state_end = dict(run.services.facts.machine_state())
        run.write_once(MachineStateRecord(when="end", values=run.state_end), run.state_end_at)
        if run.state_changed is None:
            run.state_changed = state_changes(run.state_start, run.state_end)
        _state_change_note(run, run.state_changed)
    except Exception as error:
        _end_state_failed(run, error)
    run.state_compared = True


def _end_state_failed(run: _Run, error: BaseException) -> None:
    """Close the step of the machine's state at the end that an error or an interrupt stopped.

    When the comparison had finished, its note, given once, says what it found. Else the
    note ``end_check_failed`` names the step that did not finish: the read, the line in
    each capture, or the comparison.
    """
    run.state_compared = True
    if run.state_changed is not None:
        _state_change_note(run, run.state_changed)
        return
    if run.state_end is None:
        step = "read"
    else:
        try:
            held = run.holds(MachineStateRecord(when="end", values=run.state_end), run.state_end_at)
        except OSError:
            held = False
        step = "compared" if held else "recorded"
    run.notes(
        NOTE_END_CHECK_FAILED,
        f"the machine's settings at the end could not be {step} ({type(error).__name__}), "
        "so a change of them during the run would not show",
    )


def _holds(path: Path, offset: int, line: bytes) -> bool:
    """Whether the file at ``path`` holds ``line`` at ``offset``."""
    with path.open("rb") as file:
        file.seek(offset)
        return file.read(len(line)) == line


def _start_state(run: _Run) -> None:
    """Read the machine's state before the machine checks and the first launch, and record it.

    A read that fails gives the note ``machine_state_unread``, and the run goes on with
    the state recorded neither at the start nor at the end.
    """
    try:
        values = dict(run.services.facts.machine_state())
    except Exception as error:
        run.notes(
            NOTE_MACHINE_STATE_UNREAD,
            f"the machine's settings at the start could not be read ({type(error).__name__}), "
            "so a change of them during the run would not show",
        )
        return
    run.write(MachineStateRecord(when="start", values=values))
    run.state_start = values


def _state_change_note(run: _Run, changed: Sequence[str]) -> None:
    """Say loudly which of the machine's settings changed between the start and the end."""
    if changed:
        run.notes.once(
            NOTE_MACHINE_STATE_CHANGED,
            f"the machine's settings changed during the run: {'; '.join(changed)}; launches "
            "before and after the change ran under different settings",
            key=NOTE_MACHINE_STATE_CHANGED,
        )


# How the cool-down wait reads the time and waits; the tests replace them.
_clock: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep


def _cool_down(run: _Run, round_: int) -> None:
    """Wait before a round until the machine is cooler than the set limit, for at most the cap.

    It reads only temperatures, never a measured value, and waits once per
    round, before the round's first launch: without generated load every
    launch of the round starts after the same wait, and with ``beside.levels``
    the round's later levels start after the levels before them, with no wait
    of their own. The wait is recorded, in the capture of every level, whether
    or not the limit was reached.
    """
    gates = run.experiment.gates
    settings = gates.cooldown
    limit = settings.below_c
    if limit is None or gates.mode == "off":
        return
    start = _clock()
    first = last = reading = run.services.facts.temperature(settings.sensors)
    if first is not None:
        _sensors_lost(run, round_, first)
    # A reading that fails during the wait, or that misses a sensor the first reading of
    # the wait had, counts as not cool enough: the wait goes on.
    while first is not None and not _cool(reading, first, limit):
        left = settings.max_wait_s - (_clock() - start)
        if left <= 0:
            break
        _sleep(min(settings.interval_s, left))
        reading = run.services.facts.temperature(settings.sensors)
        if reading is not None and _whole(reading, first):
            last = reading
    record = Cooldown(
        round=round_,
        below_c=limit,
        waited_s=round(max(0.0, _clock() - start), 3),
        reached=first is not None and _cool(reading, first, limit),
        before_c=None if first is None else first.celsius,
        after_c=None if last is None else last.celsius,
        sensor=None if last is None else last.sensor,
    )
    run.write(record)
    run.cooldowns.append(record)
    if first is None:
        named = f" named in gates.cooldown.sensors ({', '.join(settings.sensors)})"
        run.notes.once(
            NOTE_COOLDOWN_NO_SENSOR,
            f"no temperature sensor{named if settings.sensors else ''} could be read, so "
            f"round {round_} started without the cool-down wait",
            key=NOTE_COOLDOWN_NO_SENSOR,
        )


def _whole(reading: Temperature, first: Temperature) -> bool:
    """Whether a reading came from every sensor the first reading of the wait came from."""
    return not Counter(first.read) - Counter(reading.read)


def _cool(reading: Temperature | None, first: Temperature, limit: float) -> bool:
    """Whether a reading of every sensor of the wait is below the limit."""
    return reading is not None and _whole(reading, first) and reading.celsius < limit


def _sensors_lost(run: _Run, round_: int, first: Temperature) -> None:
    """Say once when a wait begins without a sensor the first wait of the run read."""
    if run.cooldown_sensors is None:
        run.cooldown_sensors = first.read
        return
    lost = sorted(Counter(run.cooldown_sensors) - Counter(first.read))
    if not lost:
        return
    named = f"sensor {lost[0]}" if len(lost) == 1 else f"sensors {', '.join(lost)}"
    run.notes.once(
        NOTE_COOLDOWN_SENSOR_LOST,
        f"the {named} could not be read when the cool-down wait of round {round_} began, so "
        "that wait, and any later one without it, read only the other sensors",
        key=NOTE_COOLDOWN_SENSOR_LOST,
    )


def _cooldown_note(run: _Run) -> None:
    """Say how many rounds started at or above the cool-down limit once the wait ran out."""
    missed = [c for c in run.cooldowns if c.after_c is not None and not c.reached]
    if not missed:
        return
    settings = run.experiment.gates.cooldown
    first = missed[0]
    run.notes.once(
        NOTE_COOLDOWN_NOT_REACHED,
        f"{len(missed)} of {len(run.cooldowns)} rounds started at or above the cool-down limit "
        f"of {first.below_c:g} C after the longest wait, {settings.max_wait_s:g} s; the first "
        f"was round {first.round}, at {first.after_c:g} C on the sensor {first.sensor}; the "
        "capture holds each round's wait",
        key=NOTE_COOLDOWN_NOT_REACHED,
    )


def _with_run_dir(refusal: Refusal, run_dir: Path) -> Refusal:
    refusal.detail["run_dir"] = str(run_dir)
    return refusal


def run_experiment(
    experiment: Experiment, *, out: Path | None = None, services: RunServices | None = None
) -> Capture:
    """Run an experiment, write its capture and plan, and return the capture read back.

    ``out`` names the run folder; without it the folder is the one the
    experiment's run settings name, or a new folder under ``pairbench-runs``.
    A refusal raised once the capture is open names the run folder in
    ``refusal.detail["run_dir"]``; the capture then ends with ``failed``, or
    with ``interrupted`` for an interrupt, which becomes ``E_INTERRUPTED``.
    However the run ends, the tool's own threads go back to the CPUs they
    ran on before the run moved them off the pinned set.
    """
    environ = dict(os.environ)
    notes = _Notes()
    run_id = _new_run_id()
    _static_checks(experiment)
    if out is None and experiment.run.out:
        out = Path(experiment.run.out)
    run_dir = _run_folder(out, run_id)
    file_sides = any(s.kind == KIND_FILE for s in experiment.sides)
    if file_sides:
        experiment = dataclasses.replace(
            experiment, run=dataclasses.replace(experiment.run, same_vs_same="off")
        )
    services = services if services is not None else default_services()
    try:
        resolved = _resolve(
            experiment,
            run_id=run_id,
            environ=environ,
            note=notes,
            services=services,
            launch_folders=run_dir / DIR_ARTIFACTS,
        )
    except KeyboardInterrupt:
        raise Refusal("E_INTERRUPTED", "the run was interrupted") from None
    run = _Run(experiment, services, run_id, run_dir, resolved, notes, environ)
    try:
        return _carry_out(run, file_sides=file_sides)
    finally:
        with contextlib.suppress(Exception):
            services.checks.restore_cpus()


def _carry_out(run: _Run, *, file_sides: bool) -> Capture:
    """Check, plan and run the resolved sides; write the capture and read it back."""
    experiment = run.experiment
    resolved = run.resolved
    run_dir = run.run_dir
    try:
        run.folders = _working_folders(experiment)
        _same_fingerprints(
            experiment,
            {n: r.side.fingerprint for n, r in resolved.items()},
            run.notes,
            run.folders,
        )
        _check_twins(resolved, experiment.twinned())
        if not file_sides:
            build_plan(experiment)
        run.machine = _machine(run)
        if _results_follow():
            _refuse_text_not_utf8(run)
        _make_run_folder(run_dir)
        run.held = OpenFolder(run_dir)
        run.writer = CaptureWriter(run_dir / FILE_CAPTURE)
        _open_levels(run)
    except KeyboardInterrupt:
        _let_go(run)
        raise Refusal("E_INTERRUPTED", "the run was interrupted") from None
    except BaseException:
        _let_go(run)
        raise
    try:
        _open(run)
        _launched(run)
        _end(run, "complete")
    except KeyboardInterrupt:
        _end(run, "interrupted")
        raise _with_run_dir(Refusal("E_INTERRUPTED", "the run was interrupted"), run_dir) from None
    except Refusal as refusal:
        _end(run, "failed")
        raise _with_run_dir(refusal, run_dir) from None
    except Exception as exc:
        _end(run, "failed")
        raise _with_run_dir(
            Refusal("E_INTERNAL", f"the run stopped on an unexpected error: {exc}"), run_dir
        ) from exc
    finally:
        for other in run.writers.values():
            if other is not run.writer:
                with contextlib.suppress(Exception):
                    other.close()
        if run.writer is not None:
            run.writer.close()
        if run.locks is not None:
            with contextlib.suppress(Exception):
                run.locks.release()
        _let_go(run)
    (capture,) = JsonlReader().read(run_dir / FILE_CAPTURE)
    return capture


def _recorded_sides(run: _Run) -> list[Side]:
    """The side records of the capture, in the order it holds them: each side, and its twin
    after it when it has one."""
    twinned = set(run.experiment.twinned())
    out: list[Side] = []
    for side in run.experiment.sides:
        entry = run.entry(side.name)
        out.append(entry)
        if side.name in twinned:
            out.append(entry.twin())
    return out


def _shown_command(argv: Sequence[str], config: Mapping[str, Any], sides: Sequence[Side]) -> str:
    """The command as the results show it, or the empty text where none is shown."""
    report = config.get("report")
    include = isinstance(report, Mapping) and report.get("include_image_refs") is True
    try:
        shown = public_command(argv, include_image_refs=include, config=config, sides=sides)
    except Exception:  # the analysis then shows no command either
        return ""
    return shown or ""


def _refuse_text_not_utf8(run: _Run) -> None:
    """Refuse, before the run folder is made, a text the results would show that is not
    UTF-8 text, in a run whose results follow (``_results_follow``).

    On a system that decodes its names and arguments as UTF-8, a byte that is not UTF-8 in
    an argument, a variable or a name comes in as a lone surrogate. The capture writes it as
    a JSON escape and reads it back; the results, which are UTF-8 text, cannot hold it. Only
    what the results show is checked: the command as ``public_command`` shows it, the setting
    ``run.node_type``, and each side as ``Side.for_results`` shows it. A text the results hide
    or cut away, such as a ``--side`` spec, a ``--set`` value of another setting or a folder of
    a path, runs. A refusal names the place and never the text: ``E_USAGE`` for the command
    line and the setting, ``E_SIDE_UNIDENTIFIED`` for what a side reports of itself.
    """
    argv = recorded_command_line()
    config = run.experiment.to_json()
    sides = _recorded_sides(run)
    shown = _shown_command(argv, config, sides)
    if surrogate_place(shown) is not None:
        count = _surrogates(shown)
        for number, item in enumerate(argv):
            if surrogate_place(item) is None:
                continue
            cleaned = [*argv[:number], _without_surrogates(item), *argv[number + 1 :]]
            if _surrogates(_shown_command(cleaned, config, sides)) < count:
                raise Refusal(
                    "E_USAGE",
                    f"argument {number} of the command line is not UTF-8 text, which the "
                    "results are",
                )
        raise Refusal("E_USAGE", "the command line is not UTF-8 text, which the results are")
    if surrogate_place(run.experiment.run.node_type or "") is not None:
        raise Refusal(
            "E_USAGE", "the setting run.node_type is not UTF-8 text, which the results are"
        )
    report = config.get("report")
    include = isinstance(report, Mapping) and report.get("include_image_refs") is True
    for side in sides:
        try:
            public = side.for_results(include_image_ref=include).to_json()
        except Exception:  # the analysis then leaves the side out
            continue
        place = surrogate_place(public)
        if place is not None:
            raise Refusal(
                "E_SIDE_UNIDENTIFIED",
                f"side {side.name!r}: {place} of what the results show of it is not UTF-8 "
                "text, which the results are",
            )


def _surrogates(text: str) -> int:
    return sum(1 for c in text if "\ud800" <= c <= "\udfff")


def _without_surrogates(text: str) -> str:
    return "".join("?" if "\ud800" <= c <= "\udfff" else c for c in text)


def _let_go(run: _Run) -> None:
    """Close the resolved sides and the run folder held open."""
    _close_all(run.resolved)
    if run.held is not None:
        with contextlib.suppress(OSError):
            run.held.close()


def _open_levels(run: _Run) -> None:
    """With generated load beside the sides, open the capture of each level: the run's own
    capture holds the level without it, and ``beside/LEVEL/capture.jsonl`` each other."""
    levels = run.experiment.beside.levels
    if not levels:
        return
    assert run.writer is not None
    run.writers = {BESIDE_IDLE: run.writer}
    run.level_witnesses = {BESIDE_IDLE: run.round_witnesses}
    for level in levels:
        folder = run.run_dir / DIR_BESIDE / beside_folder(level)
        folder.mkdir(parents=True, exist_ok=True)
        run.writers[level] = CaptureWriter(folder / FILE_CAPTURE)
        run.level_witnesses[level] = []


def _open(run: _Run) -> None:
    experiment = run.experiment
    assert run.writer is not None and run.machine is not None
    header = Header(
        capture_id=run.run_id,
        started_at=_utc_now(),
        argv=recorded_command_line(),
        config=experiment.to_json(),
        seeds={
            SEED_DRIVER: DEFAULT_SEED,
            **({SEED_ENV_PAD: DEFAULT_SEED} if experiment.run.vary_env_size else {}),
        },
    )
    if run.writers:
        for level, writer in run.writers.items():
            # Each level's capture has an id of its own, so its rounds are never taken for
            # those of another level.
            own = run.run_id if level == BESIDE_IDLE else f"{run.run_id}-{beside_folder(level)}"
            writer.write(dataclasses.replace(header, capture_id=own, beside=level))
    else:
        run.write(header)
    run.write(run.machine)
    if not any(s.kind == KIND_FILE for s in experiment.sides):
        _start_state(run)
    for entry in _recorded_sides(run):
        run.write(entry)
    if run.writers:
        run.notes.attach(run.writer, lambda: run.writers.get(run.level, run.writer))
    else:
        run.notes.attach(run.writer)


# ---------------------------------------------------------------------------
# The explain step
# ---------------------------------------------------------------------------


class _ExplainSession:
    """The explain launches of one run; see ``api.ExplainSession``."""

    def __init__(
        self,
        experiment: Experiment,
        *,
        run_id: str,
        fingerprints: Mapping[str, str],
        note: Notify,
        services: RunServices,
        locks: LockSet | None,
    ) -> None:
        self.experiment = experiment
        self.run_id = run_id
        self.fingerprints = dict(fingerprints)
        self.note = note
        self.services = services
        self.locks = locks
        self.resolved: dict[str, ResolvedSide] = {}
        self.driver: Driver | None = None
        self.seq = 0
        self.heads: list[Side] | None = None

    def _heads(self) -> list[Side]:
        """The image sides that record a head, as resolved here or looked up, for the hashes.

        The run resolved them before its other sides and hashed those sides'
        commands after what the images run (``_resolve``), so a side resolved
        here alone is hashed the same way and keeps its fingerprint. A side
        that cannot be looked up gives nothing; the fingerprint then tells.
        """
        if self.heads is None:
            self.heads = []
            for side in self.experiment.sides:
                if not _records_head(side, self.experiment):
                    continue
                if side.name in self.resolved:
                    self.heads.append(self.resolved[side.name].side)
                    continue
                ctx = _side_context(
                    self.experiment,
                    side,
                    run_id=self.run_id,
                    environ=dict(os.environ),
                    note=self.note,
                    services=self.services,
                )
                with contextlib.suppress(Refusal):
                    lookup = registry.side_kind(side.kind).look_up(side, ctx)
                    if lookup.identity:
                        self.heads.append(side.with_identity(lookup.identity, ""))
        return self.heads

    def _side(self, name: str) -> ResolvedSide:
        if name in self.resolved:
            return self.resolved[name]
        side = self.experiment.side(name) if _is_side(self.experiment, name) else None
        if side is None:
            raise Refusal(
                "E_USAGE",
                f"{name!r} is no subject or baseline of this run; twins and the positive "
                "control are never launched for the explain step",
            )
        recorded = self.fingerprints.get(name)
        if not recorded:
            raise Refusal("E_USAGE", f"the results record no fingerprint for side {name!r}")
        ctx = _side_context(
            self.experiment,
            side,
            run_id=self.run_id,
            environ=dict(os.environ),
            note=self.note,
            services=self.services,
            recorded=() if _records_head(side, self.experiment) else self._heads(),
        )
        resolved = registry.side_kind(side.kind).resolve(side, ctx)
        if resolved.side.fingerprint != recorded:
            with contextlib.suppress(Exception):
                resolved.close()
            raise Refusal(
                "E_SIDE_CHANGED",
                f"side {name!r} is not the side the results record: its fingerprint differs",
                detail={"side": name},
            )
        self.resolved[name] = resolved
        return resolved

    def command(self, side: str) -> tuple[str, ...] | None:
        """The command a launch of the side runs; for an image, its whole command line."""
        resolved = self._side(side)
        whole = getattr(resolved, "whole_command", None)
        return tuple(whole) if whole is not None else resolved.command

    def launch(self, side: str, instrument: Instrument, artifacts: Path) -> InstrumentedLaunch:
        resolved = self._side(side)
        experiment = self.experiment
        if self.driver is None:
            self.driver = registry.driver(experiment.driver)
        driver = self.driver
        self.seq += 1
        artifacts.mkdir(parents=True, exist_ok=True)
        inside = resolved.artifacts_in_side(artifacts)
        tools = {path.name: resolved.tool_file_in_side(path) for path in instrument.tool_files}
        pad = env_pad(0) if experiment.run.vary_env_size else {}
        entry = resolved.side
        ctx = DriverContext(
            run_id=self.run_id,
            seq=self.seq,
            phase="explain",
            round=0,
            name=entry.name,
            side=entry,
            artifacts=artifacts,
            artifacts_in_side=inside,
            settings=_highest_level(experiment),
            seed=DEFAULT_SEED,
            note=self.note,
            launch=experiment.launch.for_side(entry),
        )
        load: _Load | None = None
        wrap_server: Callable[[Sequence[str]], InstrumentedCommand] | None = None
        argv: tuple[str, ...] | None = None
        env: dict[str, str] = dict(pad)
        outputs: tuple[str, ...] = ()
        server: list[InstrumentedCommand] = []
        if driver.where == "client":
            load = _Load(driver, [ctx], list(experiment.workload or ()))

            def _wrap(command: Sequence[str]) -> InstrumentedCommand:
                wrapped = instrument.wrap(command, out=inside, tools=tools)
                server.append(wrapped)
                return wrapped

            wrap_server = _wrap
        else:
            command = resolved.command
            image = entry.kind == KIND_IMAGE
            if command is None and not image:
                raise Refusal(
                    "E_ENGINE_UNSUPPORTED",
                    f"side {side!r} has no command to put an instrument in front of",
                )
            invocation = driver.prepare(ctx, list(command or ()))
            if image:
                # The image's whole command line (entrypoint and command) goes
                # under the instrument, which then runs inside the container.
                argv = invocation.argv or None
                env = {**invocation.env, **pad}

                def _wrap_whole(whole: Sequence[str]) -> InstrumentedCommand:
                    wrapped = instrument.wrap(whole, out=inside, tools=tools)
                    server.append(wrapped)
                    return wrapped

                wrap_server = _wrap_whole
            else:
                wrapped = instrument.wrap(invocation.argv, out=inside, tools=tools)
                argv = wrapped.argv
                env = {**invocation.env, **wrapped.env, **pad}
                outputs = wrapped.outputs
        request = LaunchRequest(
            run_id=self.run_id,
            seq=self.seq,
            phase="explain",
            round=0,
            pos=None,
            name=entry.name,
            artifacts=artifacts,
            argv=argv,
            env=env,
            load=load,
            tool_files=instrument.tool_files,
            wrap_server=wrap_server,
        )
        # The launch folder is held open from before the launch, so the pass
        # after it narrows the files of this folder, wherever it is moved,
        # and never those of a folder a link put in its way names.
        held = OpenFolder(artifacts)
        try:
            outcome = _launch(resolved, request, within=held)
        finally:
            held.close()
        if server:
            outputs = server[-1].outputs
        return InstrumentedLaunch(
            rc=outcome.rc,
            artifacts=artifacts,
            outputs=tuple(artifacts / name for name in outputs),
            timed_out=outcome.timed_out or (load is not None and load.timed_out),
        )

    def close(self) -> None:
        _close_all(self.resolved)
        self.resolved.clear()
        if self.locks is not None:
            with contextlib.suppress(Exception):
                self.locks.release()
            self.locks = None


def _is_side(experiment: Experiment, name: str) -> bool:
    return any(s.name == name for s in experiment.sides)


def _highest_level(experiment: Experiment) -> LoadSettings:
    load = experiment.load
    if not load.levels:
        return load
    return dataclasses.replace(load, levels=(max(load.levels),))


def open_explain(
    experiment: Experiment,
    *,
    run_id: str,
    fingerprints: Mapping[str, str],
    note: Notify = no_notes,
    services: RunServices | None = None,
) -> ExplainSession:
    """Open the explain launches of a run, holding the run's locks until the session closes."""
    services = services if services is not None else default_services()
    gates = experiment.gates
    locks = (
        services.checks.acquire_locks(gates.locks, gates.lock_timeout_s) if gates.locks else None
    )
    return _ExplainSession(
        experiment,
        run_id=run_id,
        fingerprints=fingerprints,
        note=note,
        services=services,
        locks=locks,
    )


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


def _has_redacted(value: Any) -> bool:
    if isinstance(value, str):
        return value == REDACTED
    if isinstance(value, Mapping):
        return any(_has_redacted(v) for v in value.values())
    if isinstance(value, list | tuple):
        return any(_has_redacted(v) for v in value)
    return False


def _profile_whole(
    profiler: Profiler, inside: str, profiled: list[ProfiledCommand]
) -> Callable[[Sequence[str]], InstrumentedCommand]:
    """Return the wrap an image side hands its whole command line to; it keeps each result."""

    def wrap(whole: Sequence[str]) -> InstrumentedCommand:
        wrapped = profiler.wrap(whole, inside)
        profiled.append(wrapped)
        return InstrumentedCommand(argv=wrapped.argv)

    return wrap


def _output_in_folder(output: str, inside: str) -> str | None:
    """Return a profiler's output as a path inside the launch folder, or ``None``.

    A profiler names its outputs under the folder as the launch sees it
    (``inside``, a host path or a path in a container) or relative to that
    folder; an output anywhere else is not the launch's.
    """
    path = PurePosixPath(output)
    if path.is_absolute():
        try:
            path = path.relative_to(PurePosixPath(inside))
        except ValueError:
            return None
    if not path.parts or ".." in path.parts:
        return None
    return str(path)


def _one_case(case: str, ids: Sequence[str]) -> str:
    """Return the case id of the run that ``case`` names, or refuse with ``E_USAGE``.

    ``case`` names the id equal to it, or else the one id whose form without
    the mark a run adds to a name whose cut dropped words (``case_suffix``) is
    equal to it: the mark is made with each run's own key, so the name a
    reader carries from other results may hold another run's mark or none.
    """
    if case in ids:
        return case
    alike = sorted({one for one in ids if case_has_suffix(one) and case_unsuffixed(one) == case})
    if len(alike) == 1:
        return alike[0]
    if alike:
        raise Refusal(
            "E_USAGE",
            f"the case {case!r} names {len(alike)} cases of the run: "
            + ", ".join(repr(one) for one in alike)
            + "; give one of them",
        )
    raise Refusal("E_USAGE", f"the run has no case {case!r}")


def record_profiles(
    run_dir: Path,
    *,
    tool: str,
    case: str | None = None,
    side: str | None = None,
    services: RunServices | None = None,
) -> tuple[str, ...]:
    """Run one untimed launch per side under a GPU profiler; return the files it wrote.

    The paths are relative to the run folder, under ``profiles/<side>/``,
    where ``<side>`` is the side's name as ``model.file_names`` writes it.
    """
    if tool not in GPU_PROFILERS:
        raise Refusal("E_USAGE", f"the profiler is one of {', '.join(GPU_PROFILERS)}, not {tool!r}")
    (capture,) = JsonlReader().read(run_dir / FILE_CAPTURE)
    config = capture.header.config
    if _has_redacted(config):
        raise Refusal(
            "E_USAGE",
            "the recorded config holds redacted values, so the sides cannot be launched again "
            "as they ran; run the experiment again with the profile in mind",
        )
    experiment = Experiment.from_json(config)
    if case is not None:
        _one_case(case, [c.id for c in capture.cases])
    names = [s.name for s in experiment.sides]
    if side is not None:
        if side not in names:
            raise Refusal("E_USAGE", f"the run has no side {side!r}")
        names = [side]
    services = services if services is not None else default_services()
    profiler = services.profiler(tool)
    # An image side runs the profiler inside its container, from the image;
    # only a side that runs on this machine needs it installed here.
    on_host = any(s.name in names and s.kind != KIND_IMAGE for s in experiment.sides)
    if on_host and profiler.find() is None:
        raise Refusal("E_PROFILER_MISSING", f"the profiler {tool} is not installed")
    if profiler.licence_note:
        print(profiler.licence_note, file=sys.stderr)
    gates = experiment.gates
    locks = (
        services.checks.acquire_locks(gates.locks, gates.lock_timeout_s) if gates.locks else None
    )
    resolved: dict[str, ResolvedSide] = {}
    written: list[str] = []
    held = OpenFolder(run_dir)
    try:
        resolved = _resolve(
            experiment,
            run_id=capture.capture_id,
            environ=dict(os.environ),
            note=_print_note,
            services=services,
            only=names,
            recorded=capture.sides,
        )
        driver = registry.driver(experiment.driver)
        folders = file_names(s.name for s in experiment.sides)
        for seq, name in enumerate(names, start=1):
            one = resolved[name]
            folder = run_dir / DIR_PROFILES / folders[name]
            folder.mkdir(parents=True, exist_ok=True)
            inside = one.artifacts_in_side(folder)
            ctx = DriverContext(
                run_id=capture.capture_id,
                seq=seq,
                phase="profile",
                round=0,
                name=name,
                side=one.side,
                artifacts=folder,
                artifacts_in_side=inside,
                settings=experiment.load,
                note=_print_note,
                launch=experiment.launch.for_side(one.side),
            )
            command = one.command
            image = one.side.kind == KIND_IMAGE
            if command is None and not image:
                raise Refusal(
                    "E_ENGINE_UNSUPPORTED",
                    f"side {name!r} has no command to put a profiler in front of",
                )
            invocation = driver.prepare(ctx, list(command or ()))
            profiled: list[ProfiledCommand] = []
            wrap_whole: Callable[[Sequence[str]], InstrumentedCommand] | None = None
            if image:
                # The image's whole command line (entrypoint and command) goes
                # under the profiler, which then runs inside the container.
                wrap_whole = _profile_whole(profiler, inside, profiled)
                argv: tuple[str, ...] | None = invocation.argv or None
            else:
                profiled.append(profiler.wrap(invocation.argv, inside))
                argv = profiled[0].argv
            outcome = _launch(
                one,
                LaunchRequest(
                    run_id=capture.capture_id,
                    seq=seq,
                    phase="profile",
                    round=0,
                    pos=None,
                    name=name,
                    artifacts=folder,
                    argv=argv,
                    env=dict(invocation.env),
                    wrap_server=wrap_whole,
                ),
                within=held,
            )
            found: list[str] = []
            for output in profiled[-1].outputs if profiled else ():
                relative = _output_in_folder(output, inside)
                if relative is not None and (folder / relative).exists():
                    found.append(str(Path(DIR_PROFILES) / folders[name] / relative))
            if image and outcome.rc == NOT_IN_IMAGE_RC and not outcome.timed_out and not found:
                raise Refusal(
                    "E_PROFILER_MISSING",
                    f"{tool} is not in the image of side {name!r}: the profiler runs inside "
                    "the container, so the image must hold it on its PATH",
                    detail={"side": name, "profiler": tool},
                )
            if outcome.rc != 0 or outcome.timed_out:
                raise Refusal(
                    "E_LAUNCH_FAILED",
                    f"the profiled launch of {name!r} exited with {outcome.rc}",
                )
            written.extend(found)
    finally:
        _close_all(resolved)
        held.close()
        if locks is not None:
            with contextlib.suppress(Exception):
                locks.release()
    return tuple(written)


__all__: Sequence[str] = (
    "look_up_sides",
    "open_explain",
    "record_profiles",
    "run_experiment",
)
