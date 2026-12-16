# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Generated load beside the sides: the processes of one level of ``beside.levels``.

A level ``cpu:P`` starts ``model.beside_processes`` processes that each run a loop
that never waits; ``cache:P`` starts as many that each sweep a buffer of their own,
one read and one write per 64-byte line, so they load the caches and the memory as
well as the CPUs. Each process is the Python interpreter that runs pairbench, with
``-I`` and a short program of the standard library given with ``-c``: nothing is
installed or bundled.

The processes never outlive the level that started them, nor pairbench:

* they run in one process group of their own, in the tool's session, which ``stop``
  ends with ``SIGKILL`` and then collects, and ``stop`` runs in a ``finally`` of the
  runner; an interrupt typed at the terminal reaches the tool, which stops them;
* each holds the reading end of a pipe whose writing end only pairbench holds, and
  exits when it reads the end of the pipe, which comes as soon as pairbench exits,
  also when it is killed with ``SIGKILL``;
* on Linux, each caps its own address space at the buffer and a margin
  (``RLIMIT_AS``), and a cache level whose buffers would take more than half of the
  memory the kernel says is available (``proc/meminfo``) is refused before it starts;
  elsewhere neither is done.

They run on the CPUs they are given, ``affinity``: in a run, those pairbench itself was
allowed before it moved its own threads off a pinned set, so that they are not pinned,
as other users' work is not, and share the pinned CPUs with the launches as such work
can. The thread that starts them takes those CPUs while it starts them, and each
process inherits them with every thread it starts.

``cpu_seconds`` reads the processor time the processes used so far, from the
kernel's ``proc/PID/schedstat``, so the run can leave the generated load out of the
load of other work it records.
"""

from __future__ import annotations

import contextlib
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence, Set
from pathlib import Path
from typing import IO, Final

from pairbench.errors import Refusal
from pairbench.model import beside_level_size, beside_processes

# The program each process runs. Its arguments: the kind, the buffer's bytes, the cap
# of its address space in bytes (0 for none).
GENERATOR_PROGRAM: Final = """
import os, sys, threading
kind, size, cap = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
def leave():
    try:
        sys.stdin.buffer.read()
    finally:
        os._exit(0)
threading.Thread(target=leave, daemon=True).start()
if cap:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    except (ImportError, ValueError, OSError):
        pass
if kind == "cache":
    lines = size // 64
    buffer = bytearray(lines * 64)
    view = memoryview(buffer)
    view[0::64] = view[32::64]
    sys.stdout.write("ready\\n")
    sys.stdout.flush()
    while True:
        view[0::64] = view[32::64]
        view[32::64] = view[0::64]
else:
    sys.stdout.write("ready\\n")
    sys.stdout.flush()
    x = 1
    while True:
        x = (x * 1103515245 + 12345) & 0xFFFFFFFF
"""
# The room each process's address space has beyond its buffer: the interpreter itself.
ADDRESS_MARGIN_BYTES: Final = 256 << 20
# How long ``start`` waits for every process to say it is ready.
READY_TIMEOUT_S: Final = 60.0
# How long the run waits after every process is ready before the level's launches start.
SETTLE_S: Final = 0.5
# How long ``stop`` waits to collect each process after it is killed.
REAP_S: Final = 5.0


# The most of the available memory the buffers of one level may take.
MEMORY_SHARE: Final = 0.5


def _text(root: Path, rel: str) -> str | None:
    """The text of a file of the kernel under ``root``, or ``None`` when it cannot be read."""
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None


def _available_bytes(root: Path) -> int | None:
    """The memory the kernel says is available, ``MemAvailable`` of ``proc/meminfo``."""
    for line in (_text(root, "proc/meminfo") or "").splitlines():
        name, _, rest = line.partition(":")
        words = rest.split()
        if name == "MemAvailable" and words and words[0].isdigit():
            return int(words[0]) * 1024
    return None


def _cap_bytes(kind: str, buffer_bytes: int) -> int:
    if sys.platform != "linux":
        return 0
    return (buffer_bytes if kind == "cache" else 0) + ADDRESS_MARGIN_BYTES


def allowed_cpus() -> frozenset[int] | None:
    """The CPUs the calling thread may run on, or ``None`` where the platform cannot say."""
    getter = getattr(os, "sched_getaffinity", None)
    if getter is None:
        return None
    try:
        return frozenset(getter(0))
    except OSError:
        return None


@contextlib.contextmanager
def _on_cpus(cpus: Set[int] | None) -> Iterator[None]:
    """Let the calling thread run on ``cpus`` while the block runs, so that a process it
    starts inherits them; then put it back. Where the platform cannot, or the set is
    refused, nothing changes."""
    getter = getattr(os, "sched_getaffinity", None)
    setter = getattr(os, "sched_setaffinity", None)
    before: frozenset[int] | None = None
    if cpus and getter is not None and setter is not None:
        with contextlib.suppress(OSError):
            now = frozenset(getter(0))
            if now != cpus:
                setter(0, cpus)
                before = now
    try:
        yield
    finally:
        if before is not None and setter is not None:
            with contextlib.suppress(OSError):
                setter(0, before)


class LoadGenerator:
    """The processes of one level of generated load.

    ``level`` is a level of ``beside.levels``, ``cpus`` the CPU count of the
    machine, ``buffer_mib`` each cache process's buffer. ``affinity`` is the CPUs
    the processes run on, ``None`` for those of the thread that starts them.
    ``python`` is the interpreter to start, the one that runs pairbench unless a test
    says another; ``root`` the folder the kernel's files are read under, ``/`` unless
    a test says another.
    """

    def __init__(
        self,
        level: str,
        cpus: int,
        buffer_mib: int,
        *,
        affinity: Set[int] | None = None,
        python: str | None = None,
        root: Path | None = None,
        ready_timeout_s: float = READY_TIMEOUT_S,
    ) -> None:
        self.level = level
        self.kind, _percent = beside_level_size(level)
        self.count = beside_processes(level, cpus)
        self._buffer = buffer_mib << 20
        self.affinity = frozenset(affinity) if affinity else None
        self._python = python or sys.executable
        self._root = root or Path("/")
        self._ready_timeout_s = ready_timeout_s
        self._children: list[subprocess.Popen[bytes]] = []
        self._group: int | None = None

    @property
    def pids(self) -> tuple[int, ...]:
        """The ids of the processes started and not yet stopped."""
        return tuple(child.pid for child in self._children)

    def start(self) -> None:
        """Start the processes and wait until each says it is ready; refuse with
        ``E_BESIDE_FAILED`` when one cannot start or is not ready in time, after
        stopping those already started."""
        if not self._python:
            raise Refusal(
                "E_BESIDE_FAILED",
                "the generated load needs the path of the Python interpreter, which is unknown",
            )
        self._refuse_more_than_memory()
        argv = [
            self._python,
            "-I",
            "-c",
            GENERATOR_PROGRAM,
            self.kind,
            str(self._buffer),
            str(_cap_bytes(self.kind, self._buffer)),
        ]
        try:
            for _ in range(self.count):
                self._spawn(argv)
            self._wait_ready()
        except BaseException:
            self.stop()
            raise
        time.sleep(SETTLE_S)

    def _refuse_more_than_memory(self) -> None:
        """Refuse a cache level whose buffers would take more than ``MEMORY_SHARE`` of the
        memory the kernel says is available, before anything starts; where it cannot be
        read, nothing is refused."""
        if self.kind != "cache":
            return
        available = _available_bytes(self._root)
        wanted = self.count * self._buffer
        if available is not None and wanted > MEMORY_SHARE * available:
            raise Refusal(
                "E_BESIDE_FAILED",
                f"the generated load {self.level} would take {wanted >> 20} MiB of buffers, "
                f"more than {MEMORY_SHARE:.0%} of the {available >> 20} MiB the machine has "
                "available: give it a smaller beside.buffer_mib or a smaller level",
            )

    def _spawn(self, argv: Sequence[str]) -> None:
        # The first process leads a new group in the tool's session, and the others join
        # it: a process may join a group of its own session only. It is born on the CPUs
        # of ``affinity``, which the starting thread takes while it starts it.
        try:
            with _on_cpus(self.affinity):
                child = subprocess.Popen(
                    list(argv),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    process_group=0 if self._group is None else self._group,
                )
        except (OSError, subprocess.SubprocessError) as exc:
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            raise Refusal(
                "E_BESIDE_FAILED",
                f"a process of the generated load {self.level} could not start: {why}",
            ) from exc
        self._children.append(child)
        if self._group is None:
            self._group = child.pid

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + self._ready_timeout_s
        waiting: dict[int, IO[bytes]] = {
            child.stdout.fileno(): child.stdout
            for child in self._children
            if child.stdout is not None
        }
        while waiting:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Refusal(
                    "E_BESIDE_FAILED",
                    f"{len(waiting)} of {self.count} processes of the generated load "
                    f"{self.level} were not ready within {self._ready_timeout_s:g} s",
                )
            ready, _w, _x = select.select(list(waiting), [], [], left)
            for fd in ready:
                line = waiting.pop(fd).readline()
                if line.strip() != b"ready":
                    raise Refusal(
                        "E_BESIDE_FAILED",
                        f"a process of the generated load {self.level} stopped before it was "
                        "ready: it may lack the memory for its buffer (beside.buffer_mib)",
                    )

    def alive(self) -> int:
        """How many of the processes still run."""
        return sum(1 for child in self._children if child.poll() is None)

    def cpu_seconds(self) -> float | None:
        """The processor time the processes used so far, in seconds, or ``None`` when the
        kernel's counts cannot be read for one of them."""
        total = 0
        for pid in self.pids:
            text = _text(self._root, f"proc/{pid}/schedstat")
            first = text.split()[0] if text else ""
            if not first.isdigit():
                return None
            total += int(first)
        return total / 1e9

    def stop(self) -> None:
        """End every process: the group with ``SIGKILL``, then each one, then collect them.
        Safe to call more than once; never raises."""
        group, children = self._group, self._children
        self._group, self._children = None, []
        if group is not None and hasattr(os, "killpg"):
            with contextlib.suppress(OSError):
                os.killpg(group, signal.SIGKILL)
        for child in children:
            with contextlib.suppress(OSError):
                child.kill()
            for stream in (child.stdin, child.stdout):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                child.wait(REAP_S)

    def __enter__(self) -> LoadGenerator:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


__all__ = [
    "ADDRESS_MARGIN_BYTES",
    "GENERATOR_PROGRAM",
    "MEMORY_SHARE",
    "READY_TIMEOUT_S",
    "REAP_S",
    "SETTLE_S",
    "LoadGenerator",
    "allowed_cpus",
]
