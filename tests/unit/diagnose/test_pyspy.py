# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The ``pyspy`` instrument: its script, its reader, what the machine allows, how a launch went.

Every test but the last runs without py-spy: the script is run with a
made-up py-spy, and the speedscope documents are written here. One test
runs the real py-spy and skips, saying so, where it is not installed or may
not run; ``PAIRBENCH_REQUIRE_PYSPY=1`` turns that skip into a failure.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pairbench.api import InstrumentedLaunch
from pairbench.diagnose import folded, instruments
from pairbench.diagnose.instruments import HostFacts, PySpy
from pairbench.model import (
    INSTRUMENT_REASONS,
    PYSPY_REASON_WORDS,
    STACK_CHOICES,
    InstrumentRun,
    Note,
)

# A speedscope document as py-spy 0.4.4 writes it with --subprocesses
# --nolineno, made up: the two shells that keep the exit code, the launch's
# own process, and one child process. The process frames hold ids, paths and an
# argument with a ";" in it; the file names are full paths.
OUTER_SHELL_FRAME = 'process 4241:"sh -c run=$1; shift; sh -c "$run" "$0" "$@"; exit "$?""'
SHELL_FRAME = (
    'process 4242:"sh -c "$@"; echo "$?" > "$0" /run/pyspy-rc python3 /srv/someone/bench.py"'
)
MAIN_FRAME = 'process 4243:"python3 /srv/someone/bench.py --token=abc;def"'
CHILD_FRAME = (
    'process 4250:"/srv/someone/.venv/bin/python3 -c from multiprocessing.spawn import x;y"'
)
DOCUMENT: dict[str, Any] = {
    "$schema": "https://www.speedscope.app/file-format-schema.json",
    "shared": {
        "frames": [
            {"name": SHELL_FRAME, "file": "", "line": 0, "col": None},
            {"name": MAIN_FRAME, "file": "", "line": 0, "col": None},
            {"name": "<module>", "file": "/srv/someone/bench.py", "line": 0, "col": None},
            {"name": "spin", "file": "/srv/someone/bench.py", "line": 0, "col": None},
            {"name": "nap;now", "file": "/usr/lib/python3.12/time\nx.py", "line": 0, "col": None},
            {"name": CHILD_FRAME, "file": "", "line": 0, "col": None},
            {"name": "work", "file": "C:\\Users\\someone\\child.py", "line": 0, "col": None},
            {"name": OUTER_SHELL_FRAME, "file": "", "line": 0, "col": None},
        ]
    },
    "profiles": [
        {
            "type": "sampled",
            "name": 'Process 4243 Thread 4243 "MainThread"',
            "unit": "seconds",
            "startValue": 0.0,
            "endValue": 0.05,
            "samples": [[7, 0, 1, 2, 3], [7, 0, 1, 2, 3], [7, 0, 1, 2, 4]],
            "weights": [0.25, 0.01, 0.01],
        },
        {
            "type": "sampled",
            "name": 'Process 4250 Thread 4250 "MainThread"',
            "unit": "seconds",
            "startValue": 0.0,
            "endValue": 0.02,
            "samples": [[7, 0, 1, 5, 6], [7, 0, 1, 5, 6]],
            "weights": [0.01, 0.01],
        },
        {"type": "evented", "name": "not read", "events": []},
    ],
    "exporter": "py-spy@0.4.4",
}
EXPECTED_STACKS = {
    ("<module> (bench.py)", "spin (bench.py)"): 2,
    ("<module> (bench.py)", "nap:now (time x.py)"): 1,
    ("[subprocess]", "work (child.py)"): 2,
}


def test_the_speedscope_file_gives_samples_and_no_host_identity() -> None:
    profile = folded.profile_from_speedscope(json.dumps(DOCUMENT))
    assert profile.instrument == "pyspy"
    assert profile.stacks == EXPECTED_STACKS
    assert profile.samples == 5
    assert profile.leaves == {
        ("spin (bench.py)", None): 2,
        ("nap:now (time x.py)", None): 1,
        ("work (child.py)", None): 2,
    }
    assert profile.objects == {}
    text = folded.folded_text(profile.stacks)
    for leak in ("4241", "4242", "4243", "4250", "/srv", "someone", "token", "abc", "process "):
        assert leak not in text


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"shared": {}, "profiles": []}),
        json.dumps({"shared": {"frames": []}, "profiles": {}}),
        json.dumps({"shared": {"frames": [{"file": "a.py"}]}, "profiles": []}),
        json.dumps({"shared": {"frames": ["x"]}, "profiles": []}),
        json.dumps({"shared": {"frames": []}, "profiles": [{"type": "sampled"}]}),
        json.dumps({"shared": {"frames": []}, "profiles": [{"type": "sampled", "samples": [1]}]}),
        json.dumps({"shared": {"frames": []}, "profiles": [{"type": "sampled", "samples": [[0]]}]}),
        json.dumps(
            {"shared": {"frames": []}, "profiles": [{"type": "sampled", "samples": [[True]]}]}
        ),
    ],
)
def test_a_file_that_is_no_speedscope_document_of_py_spy_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        folded.profile_from_speedscope(text)


def test_a_document_without_samples_gives_an_empty_profile() -> None:
    empty = {"shared": {"frames": []}, "profiles": [{"type": "sampled", "samples": []}]}
    assert folded.profile_from_speedscope(json.dumps(empty)).stacks == {}


# ---------------------------------------------------------------------------
# The command and the files it mounts
# ---------------------------------------------------------------------------


def _elf(path: Path, *, interpreter: bool) -> Path:
    """Write a 64-bit little-endian ELF header with two program headers, one PT_INTERP or not."""
    header = bytearray(64)
    header[:4] = b"\x7fELF"
    header[4], header[5], header[6] = 2, 1, 1
    struct.pack_into("<Q", header, 32, 64)  # e_phoff
    struct.pack_into("<HH", header, 54, 56, 2)  # e_phentsize, e_phnum
    table = bytearray(56 * 2)
    struct.pack_into("<I", table, 0, 1)  # PT_LOAD
    struct.pack_into("<I", table, 56, 3 if interpreter else 6)  # PT_INTERP or PT_PHDR
    path.write_bytes(bytes(header + table))
    return path


def test_only_an_elf_program_without_an_interpreter_counts_as_static(tmp_path: Path) -> None:
    assert instruments.is_static_elf(_elf(tmp_path / "static", interpreter=False)) is True
    assert instruments.is_static_elf(_elf(tmp_path / "dynamic", interpreter=True)) is False
    (tmp_path / "script").write_text("#!/bin/sh\n", encoding="utf-8")
    assert instruments.is_static_elf(tmp_path / "script") is False
    (tmp_path / "short").write_bytes(b"\x7fELF\x02\x01")
    assert instruments.is_static_elf(tmp_path / "short") is False
    assert instruments.is_static_elf(tmp_path / "missing") is False


def test_a_static_py_spy_is_mounted_and_named_in_the_command(tmp_path: Path) -> None:
    program = _elf(tmp_path / "py-spy", interpreter=False)
    spy = PySpy(hz=49, program=str(program))
    assert spy.name == "pyspy"
    assert spy.tool_files == (program,)
    wrapped = spy.wrap(
        ["python3", "bench.py", "$(x)"], out="/out", tools={"py-spy": "/pairbench/tools/py-spy"}
    )
    assert wrapped.argv == (
        "sh",
        "-c",
        instruments.PYSPY_SCRIPT,
        "pairbench-pyspy",
        "/out",
        "49",
        "/pairbench/tools/py-spy",
        "python3",
        "bench.py",
        "$(x)",
    )
    assert wrapped.outputs == ("pyspy.json",)
    assert wrapped.env == {}


def test_a_py_spy_that_is_not_static_is_named_by_its_path_and_not_mounted(tmp_path: Path) -> None:
    program = str(_elf(tmp_path / "py-spy", interpreter=True))
    spy = PySpy(program=program)
    assert spy.tool_files == ()
    assert spy.wrap(["app"], out="/out", tools={}).argv[4:7] == ("/out", "99", program)
    assert PySpy().tool_files == ()
    assert PySpy().wrap(["app"], out="/out", tools={}).argv[4:7] == ("/out", "99", "")


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_a_given_path_that_is_no_program_falls_back_to_the_path(tmp_path: Path) -> None:
    _fake_pyspy(tmp_path / "bin", RUNS_THE_COMMAND)
    path = f"{tmp_path / 'bin'}:/usr/bin:/bin"
    rc = _run_script(tmp_path, "/host/only/py-spy", "sh", "-c", "exit 6", path=path)
    assert rc == 6


def _fake_pyspy(folder: Path, body: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "py-spy"
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# A made-up py-spy that, as the real one, runs the command after "--" and exits
# with zero whatever the command did, writes its output file, and prints its
# tally to its standard output.
RUNS_THE_COMMAND = (
    'while [ "$1" != "--" ]; do\n'
    '  if [ "$1" = "--output" ]; then out=$2; fi\n'
    "  shift\n"
    "done\n"
    "shift\n"
    '"$@"\n'
    'printf "{}" > "$out"\n'
    'echo "py-spy> Wrote speedscope file. Samples: 7 Errors: 0"\n'
    "exit 0\n"
)


def _run_script(out: Path, spy: str, *command: str, path: str = "/usr/bin:/bin") -> int:
    shell = shutil.which("sh") or "/bin/sh"
    argv = (shell, "-c", instruments.PYSPY_SCRIPT, "pairbench-pyspy", str(out), "9", spy, *command)
    return subprocess.run(argv, env={"PATH": path}, check=False).returncode


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("code", [0, 3])
def test_the_script_exits_with_the_code_of_the_command_not_of_py_spy(
    tmp_path: Path, code: int
) -> None:
    spy = _fake_pyspy(tmp_path / "bin", RUNS_THE_COMMAND)
    rc = _run_script(tmp_path, str(spy), "sh", "-c", f"exit {code}")
    assert rc == code
    assert (tmp_path / "pyspy-rc").read_text(encoding="utf-8") == f"{code}\n"
    assert (tmp_path / "pyspy.json").read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_the_script_finds_py_spy_on_the_path_when_none_is_given(tmp_path: Path) -> None:
    _fake_pyspy(tmp_path / "bin", RUNS_THE_COMMAND)
    rc = _run_script(tmp_path, "", "sh", "-c", "exit 5", path=f"{tmp_path / 'bin'}:/usr/bin:/bin")
    assert rc == 5


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_the_script_exits_127_without_py_spy(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    rc = _run_script(tmp_path, "", "sh", "-c", "exit 0", path=str(tmp_path / "empty"))
    assert rc == instruments.EXIT_NOT_FOUND
    assert not (tmp_path / "pyspy-rc").exists()


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_the_script_waits_for_a_command_py_spy_gave_up_on(tmp_path: Path) -> None:
    # As the real py-spy does when no Python process appears within a few
    # seconds: it exits 1 and leaves the command running.
    gives_up = RUNS_THE_COMMAND.replace('"$@"\n', '"$@" &\nsleep 0.5\n').replace(
        "exit 0\n", "echo 'Error: No python processes found' >&2\nexit 1\n"
    )
    spy = _fake_pyspy(tmp_path / "bin", gives_up)
    rc = _run_script(tmp_path, str(spy), "sh", "-c", f"sleep 2; echo done > {tmp_path}/ran; exit 7")
    assert rc == 7
    assert (tmp_path / "ran").read_text(encoding="utf-8") == "done\n"


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize("gave_up", [False, True])
def test_the_script_keeps_the_code_of_a_command_whose_shell_py_spy_ended(
    tmp_path: Path, gave_up: bool
) -> None:
    # As the real py-spy 0.4.4 does once no Python process is left, or when it
    # found none: it ends the process it started, while the command may still
    # be running, and exits with zero, or with 1 when it found none. The
    # script must wait for the command and exit with its code.
    ends_it = RUNS_THE_COMMAND.replace('"$@"\n', '"$@" &\nsleep 0.5\nkill -9 $!\nwait $!\n')
    if gave_up:
        ends_it = ends_it.replace(
            "exit 0\n", "echo 'Error: No python processes found' >&2\nexit 1\n"
        )
    spy = _fake_pyspy(tmp_path / "bin", ends_it)
    done = subprocess.run(
        (
            shutil.which("sh") or "/bin/sh",
            "-c",
            instruments.PYSPY_SCRIPT,
            "pairbench-pyspy",
            str(tmp_path),
            "9",
            str(spy),
            "sh",
            "-c",
            f"sleep 2; echo done > {tmp_path}/ran; exit 6",
        ),
        env={"PATH": "/usr/bin:/bin"},
        check=False,
        timeout=20,
    )
    assert done.returncode == 6
    assert (tmp_path / "pyspy-rc").read_text(encoding="utf-8") == "6\n"
    assert (tmp_path / "ran").read_text(encoding="utf-8") == "done\n"


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_the_script_exits_with_py_spys_code_when_the_command_never_ran(tmp_path: Path) -> None:
    spy = _fake_pyspy(tmp_path / "bin", "echo 'Error: Permission Denied' >&2\nexit 1\n")
    assert _run_script(tmp_path, str(spy), "sh", "-c", "exit 0") == 1


# ---------------------------------------------------------------------------
# What the machine allows
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("facts", "words"),
    [
        (HostFacts(perf=None, ptrace_scope=None, euid=1000, platform="linux"), None),
        (HostFacts(perf=None, ptrace_scope=0, euid=1000, platform="linux"), None),
        (HostFacts(perf=None, ptrace_scope=1, euid=1000, platform="linux"), None),
        (
            HostFacts(perf=None, ptrace_scope=2, euid=1000, capabilities=0, platform="linux"),
            "the kernel setting kernel.yama.ptrace_scope is 2, which forbids it for a process "
            "without the capability CAP_SYS_PTRACE",
        ),
        (
            HostFacts(perf=None, ptrace_scope=2, euid=1000, capabilities=1 << 19, platform="linux"),
            None,
        ),
        (HostFacts(perf=None, ptrace_scope=2, euid=0, capabilities=0, platform="linux"), None),
        (
            HostFacts(perf=None, ptrace_scope=3, euid=0, capabilities=1 << 19, platform="linux"),
            "the kernel setting kernel.yama.ptrace_scope is 3, which forbids it",
        ),
        (
            HostFacts(perf=None, euid=501, platform="darwin"),
            "on macOS py-spy runs only as root",
        ),
        (HostFacts(perf=None, euid=0, platform="darwin"), None),
    ],
)
def test_what_forbids_py_spy_is_named(facts: HostFacts, words: str | None) -> None:
    assert facts.forbidding_pyspy() == words


@pytest.mark.parametrize(
    ("place", "facts", "reason"),
    [
        ("host", HostFacts(perf=None, pyspy=None), "not_installed"),
        (
            "host",
            HostFacts(perf=None, pyspy="/x/py-spy", ptrace_scope=3, platform="linux"),
            "not_permitted",
        ),
        ("host", HostFacts(perf=None, pyspy="/x/py-spy", ptrace_scope=1, platform="linux"), None),
        (
            "host",
            HostFacts(perf=None, pyspy="/x/py-spy", euid=501, platform="darwin"),
            "not_permitted",
        ),
        ("host", HostFacts(perf=None, pyspy="/x/py-spy", euid=0, platform="darwin"), None),
        ("container", HostFacts(perf=None, pyspy=None), None),
        ("container", HostFacts(perf=None, pyspy=None, ptrace_scope=3), None),
        ("unknown", HostFacts(perf=None, pyspy=None), None),
    ],
)
def test_what_is_known_before_a_py_spy_launch(
    place: instruments.Place, facts: HostFacts, reason: str | None
) -> None:
    # Whether perf may count is no reason for py-spy, inside a container or out.
    assert instruments.skip_before_launch("pyspy", place, facts, perf_counters=False) == reason


def test_host_facts_read_py_spy_and_the_yama_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc"
    (proc / "sys" / "kernel" / "yama").mkdir(parents=True)
    (proc / "sys" / "kernel" / "yama" / "ptrace_scope").write_text("2\n", encoding="utf-8")
    (proc / "self").mkdir()
    (proc / "self" / "status").write_text("CapEff:\t0000000000080000\n", encoding="utf-8")
    monkeypatch.setattr(instruments, "PROC", proc)
    monkeypatch.setattr(instruments, "INTERPRETER_FOLDER", tmp_path / "interpreter")
    spy = _fake_pyspy(tmp_path / "bin", "exit 0\n")
    facts = instruments.host_facts({"PATH": str(tmp_path / "bin")})
    assert (facts.pyspy, facts.ptrace_scope, facts.capabilities) == (str(spy), 2, 1 << 19)
    beside = _fake_pyspy(tmp_path / "interpreter", "exit 0\n")
    assert instruments.host_facts({"PATH": str(tmp_path / "bin")}).pyspy == str(beside)
    (proc / "sys" / "kernel" / "yama" / "ptrace_scope").write_text("x\n", encoding="utf-8")
    assert instruments.host_facts({"PATH": ""}).ptrace_scope is None


def test_the_doctor_says_how_to_install_py_spy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(instruments, "PROC", tmp_path / "proc")
    monkeypatch.setattr(instruments, "INTERPRETER_FOLDER", tmp_path / "interpreter")
    (tmp_path / "empty").mkdir()
    report = instruments.doctor_reports({"PATH": str(tmp_path / "empty")})["pyspy"]
    assert report.status == "unavailable"
    assert report.summary == "py-spy is not installed; pip install 'pairbench[pyspy]' installs it"


@pytest.mark.skipif(sys.platform == "darwin", reason="on macOS py-spy needs root, not Yama")
def test_the_doctor_names_the_yama_setting_that_forbids_py_spy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc"
    (proc / "sys" / "kernel" / "yama").mkdir(parents=True)
    (proc / "sys" / "kernel" / "yama" / "ptrace_scope").write_text("3\n", encoding="utf-8")
    monkeypatch.setattr(instruments, "PROC", proc)
    monkeypatch.setattr(instruments, "INTERPRETER_FOLDER", tmp_path / "interpreter")
    _fake_pyspy(tmp_path / "bin", "exit 0\n")
    report = instruments.doctor_reports({"PATH": str(tmp_path / "bin")})["pyspy"]
    assert report.status == "unavailable"
    assert report.summary == (
        "py-spy is installed, but the kernel setting kernel.yama.ptrace_scope is 3, which "
        "forbids it"
    )
    assert report.detail == {
        "setting": "kernel.yama.ptrace_scope",
        "value": 3,
        "capability": "CAP_SYS_PTRACE",
    }


# The facts are given with the platform "darwin", so the macOS branch of the
# report is tested on every system, not only on a macOS runner.
@pytest.mark.parametrize(
    ("euid", "status", "summary", "detail"),
    [
        (
            501,
            "unavailable",
            "py-spy is installed, but on macOS py-spy runs only as root",
            {"user": "root"},
        ),
        (
            0,
            "ok",
            "py-spy is installed and may read the processes it starts; the explain step uses it "
            "only when explain.stack_instrument is pyspy",
            {},
        ),
    ],
)
def test_on_macos_the_doctor_says_py_spy_runs_only_as_root(
    monkeypatch: pytest.MonkeyPatch,
    euid: int,
    status: str,
    summary: str,
    detail: dict[str, str],
) -> None:
    facts = HostFacts(perf=None, pyspy="/x/py-spy", euid=euid, platform="darwin")
    monkeypatch.setattr(instruments, "host_facts", lambda environ=None: facts)
    report = instruments.doctor_reports({"PATH": ""})["pyspy"]
    assert report.status == status
    assert report.summary == summary
    assert report.detail == detail


# ---------------------------------------------------------------------------
# How a launch went
# ---------------------------------------------------------------------------


NO_PYTHON = "Error: No python processes found in process 8 or any of its subprocesses\n"


def _launched(folder: Path, rc: int, files: dict[str, str]) -> InstrumentedLaunch:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return InstrumentedLaunch(rc=rc, artifacts=folder)


@pytest.mark.parametrize(
    ("rc", "files", "place", "judged"),
    [
        (0, {"pyspy.json": "{}"}, "host", ("ok", None)),
        (3, {"pyspy.json": "{}"}, "host", ("failed", "launch_failed")),
        (0, {}, "host", ("failed", "launch_failed")),
        (
            1,
            {"stderr.txt": "Error: Permission Denied: Try running again\n"},
            "host",
            ("skipped", "not_permitted"),
        ),
        (
            0,
            {"stderr.txt": NO_PYTHON},
            "container",
            ("skipped", "no_python_process"),
        ),
        (127, {}, "host", ("skipped", "not_installed")),
        (127, {}, "container", ("skipped", "not_in_image")),
        (127, {"pyspy.json": "{}"}, "container", ("failed", "launch_failed")),
    ],
)
def test_a_py_spy_launch_is_judged_from_its_code_its_output_and_its_messages(
    tmp_path: Path,
    rc: int,
    files: dict[str, str],
    place: instruments.Place,
    judged: tuple[str, str | None],
) -> None:
    launch = _launched(tmp_path / "pyspy", rc, files)
    assert instruments.judge_launch("pyspy", launch, place) == judged


def test_py_spys_tally_is_read_from_its_last_line() -> None:
    text = "py-spy> Samples: 1 Errors: 0\npy-spy> Wrote it. Samples: 38 Errors: 100\n"
    assert instruments.pyspy_tally(text) == (38, 100)
    assert instruments.pyspy_tally("nothing here") is None
    # A line the side printed itself is not py-spy's tally.
    assert instruments.pyspy_tally("Samples: 3 Errors: 2\n") is None
    assert instruments.pyspy_tally(text + "result: Samples: 3 Errors: 2\n") == (38, 100)


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


def test_the_notes_of_py_spy_name_py_spy_and_its_setting() -> None:
    assert set(PYSPY_REASON_WORDS) <= set(INSTRUMENT_REASONS)
    row = InstrumentRun(name="pyspy", side="new", status="skipped", reason="not_permitted")
    assert row.note() == Note(
        code="instrument_skipped",
        message=(
            "instrument pyspy did not run for side new: the system does not permit py-spy to "
            "read the memory of the side's processes: the kernel setting "
            "kernel.yama.ptrace_scope or, on macOS, a user other than root forbids it"
        ),
    )
    other = InstrumentRun(name="pyspy", side="new", status="skipped", reason="no_python_process")
    assert other.note() == Note(
        code="instrument_skipped",
        message=(
            "instrument pyspy did not run for side new: py-spy found no Python process to "
            "sample: the side runs none, its first one started too late for py-spy, which "
            "waits about two seconds, or the system does not permit py-spy to read the memory "
            "of its processes"
        ),
    )
    assert STACK_CHOICES == ("auto", "pyspy")


# ---------------------------------------------------------------------------
# The real py-spy
# ---------------------------------------------------------------------------

# Each process spins for SPIN_S seconds of wall time, not for a number of
# steps: on a busy machine a workload of half a second can end before py-spy
# has found the child, or before it has taken a sample of the parent.
WORKLOAD = """
import multiprocessing
import time

SPIN_S = 3.0


def spin():
    total = 0
    end = time.monotonic() + SPIN_S
    while time.monotonic() < end:
        total += 1
    return total


def burn_in_child():
    spin()


def burn_in_parent():
    spin()


if __name__ == "__main__":
    child = multiprocessing.get_context("spawn").Process(target=burn_in_child)
    child.start()
    burn_in_parent()
    child.join()
    raise SystemExit(4)
"""


def test_the_real_py_spy_samples_the_launch_and_its_children(tmp_path: Path, needs: Any) -> None:
    program = instruments.find_pyspy()
    if program is None:
        needs.pyspy_unmet("needs py-spy: pip install 'pairbench[pyspy]'")
    assert program is not None
    forbidding = instruments.host_facts().forbidding_pyspy()
    if forbidding is not None:
        needs.pyspy_unmet(f"py-spy may not run here: {forbidding}")
    script = tmp_path / "work" / "bench_pyspy.py"
    script.parent.mkdir()
    script.write_text(WORKLOAD, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    wrapped = PySpy(hz=99, program=program).wrap(
        [sys.executable, str(script)], out=str(out), tools={}
    )
    done = subprocess.run(
        wrapped.argv, capture_output=True, text=True, check=False, env=dict(os.environ)
    )
    assert done.returncode == 4, done.stderr
    # py-spy prints its tally to its standard output, where the explain step reads it.
    assert instruments.pyspy_tally(done.stdout) is not None, done.stdout
    profile = folded.profile_from_speedscope((out / "pyspy.json").read_text(encoding="utf-8"))
    frames = {frame for found in profile.stacks for frame in found}
    assert "burn_in_parent (bench_pyspy.py)" in frames
    assert "burn_in_child (bench_pyspy.py)" in frames
    assert folded.SUBPROCESS in frames
    text = folded.folded_text(profile.stacks)
    assert str(tmp_path) not in text
    assert "process " not in text


def test_a_py_spy_flame_graph_says_it_shows_shares_of_samples_not_times() -> None:
    from pairbench.diagnose import flame

    graph = flame.flame_svg(EXPECTED_STACKS, side="new", instrument="pyspy")
    assert "Widths are shares of samples, not measured times." in graph
