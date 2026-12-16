# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The thread team of one launch: how many threads it ran, where they may run, how long
they waited for a CPU, and the variables that shape it.

A side tells the sampler where its launch runs (``api.LaunchWatch``): the id of
each process it starts on this machine, or the file a container engine writes the
container's id to. A thread of the sampler then reads, about once a second after
a quicker start, every thread of the launch's processes and their descendants, or
every thread of the container's control group:

* ``proc/TID/status``, the CPUs the thread may run on (``Cpus_allowed_list``);
* ``proc/TID/schedstat``, the nanoseconds it ran and the nanoseconds it was ready
  to run but waited for a CPU.

It reads nothing else while the launch runs, and only files of the kernel: no
program is started. The first process's environment, ``proc/PID/environ``, gives
the thread-shaping variables (``model.is_thread_variable``) when it can be read;
otherwise those the side says its launch starts with, an image's own variables and
the launch settings', stand in, else those of the launch settings. For a container,
the processor time its control group used so far (``cpu.stat``) is read every tenth
of a second, so the run can estimate the container's own load, which its engine does
not report. ``stop`` returns the team record the runner keeps in the launch's witness,
and never raises: a launch whose processes could not be read gives a record with no
sample.

The counts are samples: a thread that lives between two samples is not seen, and
the wait of a thread is its count at the last sample that read it, so the sum is
a lower bound.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from pairbench.gates.platform import Root, parse_cpu_list
from pairbench.model import thread_env

# Seconds from the start of a launch to its first samples; then one sample a second.
TEAM_FIRST_SAMPLES_S: Final[tuple[float, ...]] = (0.05, 0.15, 0.3, 0.5)
TEAM_POLL_S: Final = 1.0
# The most processes and threads one sample reads.
MAX_PROCESSES: Final = 4096
MAX_THREADS: Final = 16384
# A thread counts as busy between two samples when it ran, or waited to run, at least this
# share of the time between them.
BUSY_SHARE: Final = 0.5
# Seconds between two reads of a container's processor time, between two samples: its
# group is gone once the container ends, so the last read is at most this old.
CPU_TICK_S: Final = 0.1
# How long ``stop`` waits for the sampling thread.
JOIN_S: Final = 5.0
# Where the unified control-group tree is mounted, relative to the root.
CGROUP_ROOT: Final = "sys/fs/cgroup"


def read_schedstat(text: str | None) -> tuple[int, int] | None:
    """The nanoseconds a thread ran and waited to run, from ``proc/TID/schedstat``."""
    if text is None:
        return None
    parts = text.split()
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    return int(parts[0]), int(parts[1])


def read_allowed(text: str | None) -> frozenset[int] | None:
    """The CPUs a thread may run on, from the ``Cpus_allowed_list`` line of its status."""
    if text is None:
        return None
    for line in text.splitlines():
        if line.startswith("Cpus_allowed_list:"):
            try:
                return parse_cpu_list(line.partition(":")[2])
            except ValueError:
                return None
    return None


def read_environ(data: str | None) -> dict[str, str] | None:
    """The variables of a process's environment, from ``proc/PID/environ``."""
    if data is None:
        return None
    out: dict[str, str] = {}
    for entry in data.split("\0"):
        name, sep, value = entry.partition("=")
        if sep and name:
            out[name] = value
    return out


def cgroup_path(text: str | None) -> str | None:
    """The path of a process's control group in the unified tree, from ``proc/PID/cgroup``."""
    if text is None:
        return None
    for line in text.splitlines():
        if line.startswith("0::"):
            path = line[3:].strip()
            return path or None
    return None


def in_container(path: str | None, ident: str) -> bool:
    """Whether the control group ``path`` is the container ``ident``'s own, or one inside it.

    The container's own group is a part of the path named exactly ``docker-ID.scope`` or
    ``libpod-ID.scope``, as the engines name it under systemd, or ``libpod-ID`` or ``ID``,
    as they name it in a tree of their own (cgroupfs). A group of the engine's monitor,
    which podman names after the container too (``libpod-conmon-ID.scope``, or a group
    ``conmon``), never is.
    """
    if not path or not ident:
        return False
    parts = path.split("/")
    if any("conmon" in part for part in parts):
        return False
    own = {f"docker-{ident}.scope", f"libpod-{ident}.scope", f"libpod-{ident}", ident}
    return any(part in own for part in parts)


class TeamSampler:
    """Samples the thread team of one launch (``api.LaunchWatch``).

    ``settings_env`` is the environment the launch settings give the side; its
    thread-shaping variables stand in when the launch's own environment cannot be
    read. ``cpus_set`` is the CPU set the launch settings pin the side to, or
    ``None``. With ``poll`` false no thread is started and ``sample`` is called by
    the caller, as the tests do.
    """

    def __init__(
        self,
        *,
        root: Root,
        settings_env: Mapping[str, str],
        cpus_set: str | None,
        clock: Callable[[], float] = time.monotonic,
        poll: bool = True,
        first_samples_s: Sequence[float] = TEAM_FIRST_SAMPLES_S,
        poll_s: float = TEAM_POLL_S,
    ) -> None:
        self._root = root
        self._settings_env = thread_env(settings_env)
        self._cpus_set = cpus_set
        self._clock = clock
        self._guard = threading.Lock()
        self._roots: list[int] = []
        self._id_file: Path | None = None
        self._container_id: str | None = None
        self._cgroup: str | None = None
        self._env: dict[str, str] | None = None
        self._side_env: dict[str, str] | None = None
        self._samples = 0
        self._threads = 0
        self._cpus: int | None = None
        self._pinned = 0
        self._pinned_cpus = 0
        self._busy: int | None = None
        self._last: dict[int, tuple[float, int, int]] = {}
        self._waits: dict[int, int] = {}
        self._waits_read = False
        self._cpu_s: float | None = None
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self._record: dict[str, Any] | None = None
        if poll:
            self._thread = threading.Thread(
                target=self._loop,
                args=(tuple(first_samples_s), poll_s),
                name="pairbench-team",
                daemon=True,
            )
            self._thread.start()

    # -- api.LaunchWatch --------------------------------------------------

    def process(self, pid: int) -> None:
        """Note a process the launch started on this machine. It stores the id only."""
        with self._guard:
            self._roots.append(pid)

    def container_id_file(self, path: Path) -> None:
        """Note the file the container engine writes the launch's container id to."""
        with self._guard:
            self._id_file = path

    def environment(self, env: Mapping[str, str]) -> None:
        """Note the environment the side says its launch starts with. It stands in for the
        launch settings' when the launch's own process cannot be read."""
        with self._guard:
            self._side_env = thread_env(env)

    # -- sampling ---------------------------------------------------------

    def _loop(self, first: tuple[float, ...], poll_s: float) -> None:
        """Sample at the times of ``first``, then every ``poll_s``; between two samples,
        read the processor time of a container's control group every ``CPU_TICK_S``."""
        start = self._clock()
        due = list(first)
        last = due[-1] if due else 0.0
        while True:
            at = due[0] if due else last + poll_s
            while True:
                left = at - (self._clock() - start)
                if left <= 0:
                    break
                if self._halt.wait(min(left, CPU_TICK_S)):
                    return
                self.read_cpu()
            if due:
                due.pop(0)
            last = at
            self._safe_sample()

    def read_cpu(self) -> None:
        """Read the processor time a container's control group used so far, once its group
        is known; a time that cannot be read leaves the last one read. Never raises."""
        if self._cgroup is None:
            return
        text = self._root.text(f"{CGROUP_ROOT}{self._cgroup}/cpu.stat")
        for line in (text or "").splitlines():
            name, _, value = line.partition(" ")
            if name == "usage_usec" and value.strip().isdigit():
                self._cpu_s = int(value) / 1e6
                return

    def _safe_sample(self) -> None:
        try:
            self.sample()
        except Exception:
            return

    def _descendants(self, roots: Sequence[int]) -> list[int]:
        """The processes ``roots`` and their descendants, from each thread's ``children``."""
        seen: list[int] = []
        queue = list(roots)
        while queue and len(seen) < MAX_PROCESSES:
            pid = queue.pop(0)
            if pid in seen:
                continue
            tasks = self._root.names(f"proc/{pid}/task")
            if tasks is None:
                continue
            seen.append(pid)
            for tid in tasks:
                text = self._root.text(f"proc/{pid}/task/{tid}/children")
                if text:
                    queue.extend(int(word) for word in text.split() if word.isdigit())
        return seen

    def _threads_of(self, pids: Sequence[int]) -> list[int]:
        tids: list[int] = []
        for pid in pids:
            for name in self._root.names(f"proc/{pid}/task") or ():
                if name.isdigit():
                    tids.append(int(name))
        return tids[:MAX_THREADS]

    def _find_container(self) -> None:
        """Find the control group of the launch's container once its id is written: that of
        the first process in the container's own group (``in_container``)."""
        with self._guard:
            id_file = self._id_file
        if id_file is None or self._cgroup is not None:
            return
        if self._container_id is None:
            try:
                text = id_file.read_text(encoding="utf-8").strip()
            except OSError:
                return
            if not text or not all(c in "0123456789abcdef" for c in text):
                return
            self._container_id = text
        for name in self._root.names("proc") or ():
            if not name.isdigit():
                continue
            path = cgroup_path(self._root.text(f"proc/{name}/cgroup"))
            if path is not None and in_container(path, self._container_id):
                self._cgroup = path
                with self._guard:
                    self._roots.append(int(name))
                return

    def _launch_threads(self) -> list[int]:
        self._find_container()
        if self._cgroup is not None:
            text = self._root.text(f"{CGROUP_ROOT}{self._cgroup}/cgroup.threads")
            if text is not None:
                return [int(w) for w in text.split() if w.isdigit()][:MAX_THREADS]
        with self._guard:
            roots = list(self._roots)
        return self._threads_of(self._descendants(roots))

    def _read_env(self) -> None:
        if self._env is not None:
            return
        with self._guard:
            roots = list(self._roots)
        for pid in roots:
            env = read_environ(self._root.text(f"proc/{pid}/environ"))
            if env is not None:
                self._env = thread_env(env)
                return

    def sample(self) -> None:
        """Read the launch's threads once."""
        tids = self._launch_threads()
        if not tids:
            return
        self._read_env()
        now = self._clock()
        allowed: list[frozenset[int]] = []
        busy = 0
        compared = False
        for tid in tids:
            cpus = read_allowed(self._root.text(f"proc/{tid}/status"))
            times = read_schedstat(self._root.text(f"proc/{tid}/schedstat"))
            if cpus is None and times is None:
                continue
            if cpus is not None:
                allowed.append(cpus)
            if times is None:
                continue
            ran, waited = times
            self._waits[tid] = waited
            self._waits_read = True
            before = self._last.get(tid)
            if before is not None and now > before[0]:
                compared = True
                # Busy: it ran, or was ready to run and waited for a CPU, for at least
                # the share of the time between the two samples; a team that load keeps
                # waiting still counts at its full width.
                wanted = (ran - before[1]) + (waited - before[2])
                if wanted >= BUSY_SHARE * (now - before[0]) * 1e9:
                    busy += 1
            self._last[tid] = (now, ran, waited)
        seen = max(len(allowed), sum(1 for t in tids if t in self._last))
        if seen == 0:
            return
        self._samples += 1
        self.read_cpu()
        if compared:
            self._busy = max(self._busy or 0, busy)
        if seen >= self._threads:
            self._threads = seen
            union: set[int] = set()
            for cpus in allowed:
                union |= cpus
            single = [next(iter(cpus)) for cpus in allowed if len(cpus) == 1]
            self._cpus = len(union) if union else None
            self._pinned = len(single)
            self._pinned_cpus = len(set(single))

    def stop(self) -> dict[str, Any]:
        """Stop sampling and return the launch's team record. Never raises.

        A second call returns the first answer.
        """
        if self._record is not None:
            return self._record
        self._halt.set()
        if self._thread is not None:
            self._thread.join(JOIN_S)
        record: dict[str, Any] = {"samples": self._samples, "cpus_set": self._cpus_set}
        if self._samples:
            record.update(
                threads=self._threads,
                busy_threads=self._busy,
                cpus=self._cpus,
                pinned_threads=self._pinned,
                pinned_cpus=self._pinned_cpus,
                run_queue_wait_s=(
                    round(sum(self._waits.values()) / 1e9, 6) if self._waits_read else None
                ),
            )
        if self._cpu_s is not None:
            record["cpu_s"] = round(self._cpu_s, 6)
        if self._env is not None:
            record.update(env=self._env, env_source="process")
        elif self._side_env is not None:
            record.update(env=self._side_env, env_source="image")
        else:
            record.update(env=self._settings_env, env_source="settings")
        self._record = record
        return record


__all__ = [
    "BUSY_SHARE",
    "CGROUP_ROOT",
    "CPU_TICK_S",
    "MAX_PROCESSES",
    "MAX_THREADS",
    "TEAM_FIRST_SAMPLES_S",
    "TEAM_POLL_S",
    "TeamSampler",
    "cgroup_path",
    "in_container",
    "read_allowed",
    "read_environ",
    "read_schedstat",
]
