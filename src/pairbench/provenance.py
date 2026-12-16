# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""Machine and tool facts.

``facts()`` makes the ``api.Facts`` service of a run. It looks at nothing when
it is made.

``MachineFacts.machine_record`` gives the ``machine`` record of a capture.
It holds only what a results document may show and what describes no single
machine: the operating system's name and version, the CPU architecture, the
CPU model string, the model and driver version of each selected GPU, the
container engine's name and version, whether the run is inside a container
or an automated pipeline, and the ``node_type`` the user set. The runner adds
the CPU identity, the cache domains and the CPUs the tool moved to. No fact
kept here holds the host name, a user name, a home or working folder, a
machine id, a serial number, a device id or a network address, and no value
of the environment is read beyond the variables named below. The facts a
results document shows are ``MachineRecord.summary()`` together with the GPU
and engine facts; there is no second reduction here.

Where each fact comes from:

* operating system: on Linux, ``NAME`` and ``VERSION_ID`` of
  ``/etc/os-release`` (or ``/usr/lib/os-release``); on macOS, ``macOS`` and
  the product version; elsewhere the system name and release;
* CPU model: on Linux, the first of the ``/proc/cpuinfo`` keys
  ``model name``, ``Hardware``, ``cpu model`` and ``cpu``, or the CPU
  implementer and part codes that 64-bit Arm machines list there; on macOS,
  ``sysctl -n machdep.cpu.brand_string``; no other key of the file is read;
* GPUs: ``nvidia-smi --query-gpu=index,name,driver_version
  --format=csv,noheader`` for the selected GPUs, and nothing when no GPU is
  selected (query fields from the nvidia-smi documentation,
  https://docs.nvidia.com/deploy/nvidia-smi/index.html, and the
  ``--help-query-gpu`` list in the pynvml repository at release 11.5.3,
  https://github.com/gpuopenanalytics/pynvml/blob/11.5.3/help_query_gpu.txt);
* container engine: the engine ``auto`` would pick among docker and podman on
  ``PATH`` (``api.find_engine``), and the version its ``--version`` prints;
* inside a container: the files ``/.dockerenv`` or ``/run/.containerenv``,
  the variable ``container`` or ``KUBERNETES_SERVICE_HOST``, or a docker,
  kubepods, containerd, libpod or lxc part in ``/proc/self/cgroup``; a file
  that cannot be looked at counts as absent;
* automated pipeline: ``api.is_ci``.

``MachineFacts.machine_state`` reads the settings that change timing, on
Linux, each under its name in ``STATE_KEYS``; elsewhere each is ``unknown``
but the kernel release, which is the system's release:

* ``cpufreq_driver``, ``cpufreq_governor``: ``scaling_driver`` and
  ``scaling_governor`` of each ``policyN`` folder under
  ``/sys/devices/system/cpu/cpufreq``, each value once, in policy order;
* ``boost``: ``on`` or ``off`` from ``cpufreq/boost``, else from
  ``intel_pstate/no_turbo`` (inverted), else from each policy's ``boost``;
* ``smt``: ``/sys/devices/system/cpu/smt/control``;
* ``microcode``: the ``microcode`` key of ``/proc/cpuinfo``, each value once,
  else ``cpu0/microcode/version``;
* ``kernel_release``: ``/proc/sys/kernel/osrelease``;
* ``kernel_cmdline``: only the parameters of ``/proc/cmdline`` that
  ``KERNEL_PARAMETERS`` names, in their order, so that no root device, address
  or path on the line is kept; empty when it holds none of them;
* ``thp_enabled``, ``thp_defrag``: the choice in brackets of ``enabled`` and
  ``defrag`` under ``/sys/kernel/mm/transparent_hugepage``;
* ``numa_nodes``: how many nodes ``/sys/devices/system/node/online`` lists;
* ``platform_profile``: ``/sys/firmware/acpi/platform_profile``;
* ``vulnerability.NAME``: the line of each file under
  ``/sys/devices/system/cpu/vulnerabilities``, or the one key
  ``vulnerabilities`` when that folder cannot be listed.

A value that cannot be read is ``unknown``; nothing here raises for it. The
formats are the ones the Linux kernel documents
(https://docs.kernel.org/admin-guide/pm/cpufreq.html,
https://docs.kernel.org/admin-guide/hw-vuln/index.html,
https://docs.kernel.org/admin-guide/mm/transhuge.html,
https://docs.kernel.org/admin-guide/kernel-parameters.html).

``MachineFacts.temperature`` reads ``temp`` of each
``/sys/class/thermal/thermal_zoneN`` (named by its ``type``) and each
``tempN_input`` of each ``/sys/class/hwmon/hwmonN`` (named by its ``name`` and
the input's ``tempN_label``), in millidegrees Celsius
(https://docs.kernel.org/driver-api/thermal/sysfs-api.html,
https://docs.kernel.org/hwmon/sysfs-interface.html). A reading outside
``TEMPERATURE_RANGE_C`` is taken as no reading. The highest one counts.

``MachineFacts.tools`` lists the external programs pairbench can use and
whether each is on ``PATH``, with the version its ``--version`` prints. The
empty command ``true`` is looked for and not asked for a version. No path of
a program is kept.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from pairbench.api import ENGINES, Temperature, ToolFact, find_engine, is_ci
from pairbench.model import CpuRecord, EngineInfo, GpuInfo, MachineRecord

# How long one call of an external program may take.
COMMAND_TIMEOUT_S: Final = 10.0

UNKNOWN: Final = "unknown"
EMPTY_COMMAND: Final = "true"

# The external programs ``tools`` looks for, in the order they are listed.
TOOLS: Final[tuple[str, ...]] = (
    "docker",
    "podman",
    "nvidia-smi",
    "nsys",
    "ncu",
    "perf",
    "hyperfine",
    "conda",
    EMPTY_COMMAND,
)

GPU_QUERY: Final = "index,name,driver_version"
CPUINFO_MODEL_KEYS: Final[tuple[str, ...]] = ("model name", "hardware", "cpu model", "cpu")
CONTAINER_FILES: Final[tuple[str, ...]] = (".dockerenv", "run/.containerenv")
CONTAINER_VARIABLES: Final[tuple[str, ...]] = ("container", "KUBERNETES_SERVICE_HOST")

# The settings ``machine_state`` reads, in the order it lists them.
STATE_KEYS: Final[tuple[str, ...]] = (
    "cpufreq_driver",
    "cpufreq_governor",
    "boost",
    "smt",
    "microcode",
    "kernel_release",
    "kernel_cmdline",
    "thp_enabled",
    "thp_defrag",
    "numa_nodes",
    "platform_profile",
)
# The key of each CPU vulnerability line, and the one key when none can be listed.
STATE_VULNERABILITY_PREFIX: Final = "vulnerability."
STATE_VULNERABILITIES: Final = "vulnerabilities"
# The longest value kept; a longer one is cut.
STATE_TEXT_MAX: Final = 400

# The kernel parameters ``machine_state`` keeps: those that change scheduling,
# interrupts, frequency, idle states, memory, timers or speculation
# mitigations. The kernel reads ``-`` and ``_`` alike in a parameter's name.
KERNEL_PARAMETERS: Final[frozenset[str]] = frozenset(
    {
        "amd_iommu",
        "amd_pstate",
        "audit",
        "clocksource",
        "cpufreq.default_governor",
        "cpufreq.off",
        "cpuidle.governor",
        "cpuidle.off",
        "default_hugepagesz",
        "gather_data_sampling",
        "hugepages",
        "hugepagesz",
        "idle",
        "init_on_alloc",
        "init_on_free",
        "intel_idle.max_cstate",
        "intel_iommu",
        "intel_pstate",
        "iommu",
        "iommu.passthrough",
        "iommu.strict",
        "irqaffinity",
        "isolcpus",
        "kpti",
        "l1tf",
        "maxcpus",
        "mds",
        "mitigations",
        "mmio_stale_data",
        "nmi_watchdog",
        "nohz",
        "nohz_full",
        "nopti",
        "nosmt",
        "nosoftlockup",
        "nospectre_v1",
        "nospectre_v2",
        "nowatchdog",
        "nr_cpus",
        "numa",
        "numa_balancing",
        "page_alloc.shuffle",
        "preempt",
        "processor.max_cstate",
        "pti",
        "rcu_nocb_poll",
        "rcu_nocbs",
        "rcupdate.rcu_expedited",
        "reg_file_data_sampling",
        "retbleed",
        "skew_tick",
        "spec_rstack_overflow",
        "spec_store_bypass_disable",
        "spectre_bhi",
        "spectre_v2",
        "spectre_v2_user",
        "srbds",
        "ssbd",
        "threadirqs",
        "transparent_hugepage",
        "tsc",
        "tsx",
        "tsx_async_abort",
        "workqueue.power_efficient",
    }
)

# Readings outside this range, in degrees Celsius, are taken as no reading.
TEMPERATURE_RANGE_C: Final = (-40.0, 150.0)
# The longest sensor name kept.
SENSOR_NAME_MAX: Final = 64

CPU_DIR: Final = "sys/devices/system/cpu"
THP_DIR: Final = "sys/kernel/mm/transparent_hugepage"

_VERSION = re.compile(r"\d+(?:\.\d+)+")
_STATE_NAME = re.compile(r"[a-z0-9_]+")
_TEMP_INPUT = re.compile(r"temp(\d+)_input")
_NODE_RANGE = re.compile(r"(\d+)(?:-(\d+))?")
_CGROUP_CONTAINER = re.compile(r"(^|[/:])(docker|kubepods|containerd|libpod|lxc)([/.:-]|$)")

Run = Callable[[Sequence[str]], str | None]
Which = Callable[[str], str | None]


def run_command(argv: Sequence[str]) -> str | None:
    """Run a short command and return what it printed, or ``None`` when it failed."""
    try:
        done = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout or done.stderr


@dataclass(frozen=True)
class Platform:
    """What the interpreter reports about the system; tests pass made-up values."""

    system: str = field(default_factory=platform.system)
    machine: str = field(default_factory=platform.machine)
    release: str = field(default_factory=platform.release)
    mac_version: str = field(default_factory=lambda: platform.mac_ver()[0])
    processor: str = field(default_factory=platform.processor)


def version_of(text: str | None) -> str | None:
    """Return the first version number in a program's output, such as ``27.3.1``."""
    if not text:
        return None
    found = _VERSION.search(text)
    return found.group(0) if found else None


def _clean(text: str) -> str:
    """Keep one line of printable text, with runs of white space made one space."""
    return " ".join("".join(c for c in text if c.isprintable()).split())


def _key_values(text: str, separator: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        key, sep, value = line.partition(separator)
        if sep:
            pairs.append((key.strip(), value.strip()))
    return pairs


def state_text(text: str) -> str:
    """Return a value as ``machine_state`` keeps it: one clean line, cut to ``STATE_TEXT_MAX``."""
    return _clean(text)[:STATE_TEXT_MAX]


def bracketed_choice(text: str) -> str:
    """Return the choice in brackets of a line such as ``always [madvise] never``, or the line."""
    found = re.search(r"\[([^\]]*)\]", text)
    return state_text(found.group(1) if found else text)


def _command_line_words(text: str) -> Iterator[str]:
    """Split a kernel command line into its words; double quotes keep spaces in one word."""
    word: list[str] = []
    quoted = False
    for char in text:
        if char == '"':
            quoted = not quoted
            word.append(char)
        elif char.isspace() and not quoted:
            if word:
                yield "".join(word)
                word = []
        else:
            word.append(char)
    if word:
        yield "".join(word)


def kernel_parameters(text: str) -> str:
    """Return the parameters of a kernel command line that ``KERNEL_PARAMETERS`` names.

    They keep their order and their values, separated by one space; every
    other word of the line is left out. The text is empty when none is named.
    """
    kept: list[str] = []
    for word in _command_line_words(text):
        name = word.split("=", 1)[0].replace("-", "_")
        if name in KERNEL_PARAMETERS:
            kept.append(state_text(word))
    return " ".join(kept)


def node_count(text: str) -> int | None:
    """Return how many nodes a list such as ``0-1,3`` names, or ``None`` when it is not one."""
    text = text.strip()
    if not text:
        return 0
    count = 0
    for part in text.split(","):
        found = _NODE_RANGE.fullmatch(part.strip())
        if found is None:
            return None
        first = int(found.group(1))
        last = int(found.group(2)) if found.group(2) is not None else first
        if last < first:
            return None
        count += last - first + 1
    return count


def _distinct(values: Iterable[str | None]) -> str:
    """Each value read once, in order, joined by commas; ``unknown`` when none was read."""
    seen = dict.fromkeys(state_text(value) for value in values if value is not None)
    return ",".join(seen) if seen else UNKNOWN


def _on_off(text: str, on: str) -> str:
    """``on`` when the switch reads ``on``, ``off`` when it reads the other of 0 and 1."""
    value = text.strip()
    if value == on:
        return "on"
    if value in ("0", "1"):
        return "off"
    return state_text(value) or UNKNOWN


def millidegrees(text: str | None) -> float | None:
    """Read a temperature in millidegrees Celsius; ``None`` when it is not one or out of range."""
    if text is None:
        return None
    value = text.strip()
    digits = value[1:] if value.startswith("-") else value
    if not (digits.isascii() and digits.isdigit()):
        return None
    celsius = int(value) / 1000
    low, high = TEMPERATURE_RANGE_C
    return celsius if low <= celsius <= high else None


def state_changes(start: Mapping[str, str], end: Mapping[str, str]) -> list[str]:
    """Name each setting whose value differs between two readings: ``name before -> after``.

    The names come in the order the readings list them. A name only one
    reading holds shows ``absent`` for the other, and an empty value shows
    ``empty``.
    """

    def shown(value: str | None) -> str:
        if value is None:
            return "absent"
        return value if value else "empty"

    changed: list[str] = []
    for key in dict.fromkeys([*start, *end]):
        before, after = start.get(key), end.get(key)
        if before != after:
            changed.append(f"{key} {shown(before)} -> {shown(after)}")
    return changed


def os_release_name(text: str) -> str | None:
    """Return ``NAME VERSION_ID`` from the text of an os-release file."""
    values: dict[str, str] = {}
    for key, value in _key_values(text, "="):
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    name = _clean(values.get("NAME", ""))
    version = _clean(values.get("VERSION_ID", ""))
    if not name:
        return None
    return f"{name} {version}" if version else name


def cpuinfo_model(text: str) -> str | None:
    """Return the CPU model string from the text of ``/proc/cpuinfo``."""
    values: dict[str, str] = {}
    for key, value in _key_values(text, ":"):
        values.setdefault(key.lower(), value)
    for key in CPUINFO_MODEL_KEYS:
        value = _clean(values.get(key, ""))
        if value:
            return value
    implementer = _clean(values.get("cpu implementer", ""))
    part = _clean(values.get("cpu part", ""))
    if implementer and part:
        return f"CPU implementer {implementer} part {part}"
    return None


def parse_gpus(text: str) -> tuple[GpuInfo, ...]:
    """Read the lines of the GPU query: ``index, name, driver version``, in index order."""
    found: list[tuple[int, GpuInfo]] = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3 or not (parts[0].isascii() and parts[0].isdigit()):
            continue
        name = _clean(", ".join(parts[1:-1]))
        driver = _clean(parts[-1])
        if name and driver:
            found.append((int(parts[0]), GpuInfo(model=name, driver=driver)))
    return tuple(info for _, info in sorted(found, key=lambda pair: pair[0]))


class MachineFacts:
    """The ``api.Facts`` service: machine and tool facts.

    ``root`` is the folder the system files are read under, ``run`` runs a
    short command and returns its output, ``which`` finds a program on
    ``PATH``. Tests pass made-up ones, so nothing of the machine is read.
    """

    def __init__(
        self,
        *,
        root: Path = Path("/"),
        run: Run | None = None,
        which: Which | None = None,
        system: Platform | None = None,
    ) -> None:
        self._root = root
        self._run = run or run_command
        self._which = which or shutil.which
        self._platform = system

    def _system(self) -> Platform:
        return self._platform or Platform()

    def _read(self, relative: str) -> str | None:
        try:
            return (self._root / relative).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def os_name(self) -> str:
        """Return the operating system's name and version."""
        system = self._system()
        if system.system == "Linux":
            for relative in ("etc/os-release", "usr/lib/os-release"):
                text = self._read(relative)
                name = os_release_name(text) if text is not None else None
                if name:
                    return name
            return "Linux"
        if system.system == "Darwin":
            version = _clean(system.mac_version)
            return f"macOS {version}" if version else "macOS"
        name = _clean(f"{system.system} {system.release}")
        return name or UNKNOWN

    def arch(self) -> str:
        """Return the CPU architecture."""
        return _clean(self._system().machine) or UNKNOWN

    def cpu_model(self) -> str:
        """Return the CPU model string."""
        system = self._system()
        if system.system == "Linux":
            text = self._read("proc/cpuinfo")
            model = cpuinfo_model(text) if text is not None else None
            if model:
                return model
        elif system.system == "Darwin":
            out = self._run(["sysctl", "-n", "machdep.cpu.brand_string"])
            if out and _clean(out):
                return _clean(out)
        return _clean(system.processor) or UNKNOWN

    def gpus(self, gpus: str | None) -> tuple[GpuInfo, ...]:
        """Return the model and driver version of each selected GPU."""
        if gpus is None or not self._which("nvidia-smi"):
            return ()
        argv = ["nvidia-smi", f"--query-gpu={GPU_QUERY}", "--format=csv,noheader"]
        if gpus.strip() != "all":
            argv += ["-i", ",".join(part.strip() for part in gpus.split(","))]
        out = self._run(argv)
        return parse_gpus(out) if out else ()

    def engine(self, environ: Mapping[str, str]) -> EngineInfo | None:
        """Return the container engine ``auto`` would pick, with its version."""
        found = [name for name in ENGINES if self._which(name)]
        name = find_engine("auto", found, environ)
        if name is None:
            return None
        return EngineInfo(name=name, version=version_of(self._run([name, "--version"])) or UNKNOWN)

    def _exists(self, relative: str) -> bool:
        """Say whether a file exists; a path that cannot be looked at counts as absent."""
        try:
            return (self._root / relative).exists()
        except OSError:
            return False

    def in_container(self, environ: Mapping[str, str]) -> bool:
        """Say whether this process runs inside a container."""
        if any(self._exists(relative) for relative in CONTAINER_FILES):
            return True
        if any(environ.get(name, "").strip() for name in CONTAINER_VARIABLES):
            return True
        cgroup = self._read("proc/self/cgroup") or ""
        return any(_CGROUP_CONTAINER.search(line) for line in cgroup.splitlines())

    def machine_record(
        self, *, gpus: str | None, node_type: str | None, environ: Mapping[str, str]
    ) -> MachineRecord:
        """Return the ``machine`` record of a capture, without the CPU identity."""
        return MachineRecord(
            os=self.os_name(),
            arch=self.arch(),
            cpu=CpuRecord(model=self.cpu_model()),
            gpu=self.gpus(gpus),
            engine=self.engine(environ),
            in_container=self.in_container(environ),
            ci=is_ci(environ),
            node_type=node_type,
        )

    def _line(self, relative: str) -> str | None:
        """The first line of a file, stripped, or ``None`` when it cannot be read."""
        text = self._read(relative)
        if text is None:
            return None
        lines = text.strip().splitlines()
        return lines[0].strip() if lines else ""

    def _names(self, relative: str) -> list[str] | None:
        """The names in a folder, sorted, or ``None`` when it cannot be listed."""
        try:
            return sorted(os.listdir(self._root / relative))
        except (OSError, ValueError):
            return None

    def _text(self, relative: str) -> str:
        line = self._line(relative)
        return UNKNOWN if line is None else state_text(line)

    def _policies(self) -> list[str]:
        names = self._names(f"{CPU_DIR}/cpufreq") or []
        found = [name for name in names if name.startswith("policy") and name[6:].isdigit()]
        return sorted(found, key=lambda name: int(name[6:]))

    def _per_policy(self, policies: Sequence[str], leaf: str) -> str:
        return _distinct(self._line(f"{CPU_DIR}/cpufreq/{policy}/{leaf}") for policy in policies)

    def _boost(self, policies: Sequence[str]) -> str:
        line = self._line(f"{CPU_DIR}/cpufreq/boost")
        if line is not None:
            return _on_off(line, on="1")
        line = self._line(f"{CPU_DIR}/intel_pstate/no_turbo")
        if line is not None:
            return _on_off(line, on="0")
        lines = (self._line(f"{CPU_DIR}/cpufreq/{policy}/boost") for policy in policies)
        return _distinct(_on_off(line, on="1") for line in lines if line is not None)

    def _microcode(self) -> str:
        text = self._read("proc/cpuinfo")
        found = [v for k, v in _key_values(text or "", ":") if k.lower() == "microcode"]
        if not found:
            line = self._line(f"{CPU_DIR}/cpu0/microcode/version")
            if line:
                found.append(line)
        return _distinct(found)

    def machine_state(self) -> dict[str, str]:
        """Return the settings of the machine that change timing (see the module's text)."""
        system = self._system()
        if system.system != "Linux":
            state = dict.fromkeys(STATE_KEYS, UNKNOWN)
            state["kernel_release"] = state_text(system.release) or UNKNOWN
            state[STATE_VULNERABILITIES] = UNKNOWN
            return state
        policies = self._policies()
        cmdline = self._read("proc/cmdline")
        nodes = self._line("sys/devices/system/node/online")
        count = node_count(nodes) if nodes is not None else None
        choices = {key: self._line(f"{THP_DIR}/{key}") for key in ("enabled", "defrag")}
        state = {
            "cpufreq_driver": self._per_policy(policies, "scaling_driver"),
            "cpufreq_governor": self._per_policy(policies, "scaling_governor"),
            "boost": self._boost(policies),
            "smt": self._text(f"{CPU_DIR}/smt/control"),
            "microcode": self._microcode(),
            "kernel_release": self._text("proc/sys/kernel/osrelease"),
            "kernel_cmdline": UNKNOWN if cmdline is None else kernel_parameters(cmdline),
            "thp_enabled": UNKNOWN
            if choices["enabled"] is None
            else bracketed_choice(choices["enabled"]),
            "thp_defrag": UNKNOWN
            if choices["defrag"] is None
            else bracketed_choice(choices["defrag"]),
            "numa_nodes": UNKNOWN if count is None else str(count),
            "platform_profile": self._text("sys/firmware/acpi/platform_profile"),
        }
        names = self._names(f"{CPU_DIR}/vulnerabilities")
        if names is None:
            state[STATE_VULNERABILITIES] = UNKNOWN
            return state
        for name in names:
            if _STATE_NAME.fullmatch(name):
                key = f"{STATE_VULNERABILITY_PREFIX}{name}"
                state[key] = self._text(f"{CPU_DIR}/vulnerabilities/{name}")
        return state

    def _readings(self) -> Iterator[tuple[str, float]]:
        """Each temperature reading: the sensor's name and degrees Celsius."""
        for zone in self._names("sys/class/thermal") or []:
            if not (zone.startswith("thermal_zone") and zone[12:].isdigit()):
                continue
            kind = _clean(self._line(f"sys/class/thermal/{zone}/type") or "")
            celsius = millidegrees(self._line(f"sys/class/thermal/{zone}/temp"))
            if kind and celsius is not None:
                yield kind[:SENSOR_NAME_MAX], celsius
        for chip in self._names("sys/class/hwmon") or []:
            if not (chip.startswith("hwmon") and chip[5:].isdigit()):
                continue
            base = f"sys/class/hwmon/{chip}"
            name = _clean(self._line(f"{base}/name") or "")
            if not name:
                continue
            for entry in self._names(base) or []:
                found = _TEMP_INPUT.fullmatch(entry)
                if found is None:
                    continue
                celsius = millidegrees(self._line(f"{base}/{entry}"))
                if celsius is None:
                    continue
                label = _clean(self._line(f"{base}/temp{found.group(1)}_label") or "")
                yield (f"{name} {label}" if label else name)[:SENSOR_NAME_MAX], celsius

    def temperature(self, sensors: Sequence[str] = ()) -> Temperature | None:
        """Return the highest reading of the named sensors, of all when none is named.

        A sensor is named by its whole name or, for a hardware monitor, by the
        monitor's name alone. The reading names every sensor read. ``None``
        when no sensor can be read.
        """
        wanted = {name.strip() for name in sensors}
        best: tuple[float, str] | None = None
        read: list[str] = []
        for name, celsius in self._readings():
            if wanted and name not in wanted and name.split(" ", 1)[0] not in wanted:
                continue
            read.append(name)
            if best is None or celsius > best[0]:
                best = (celsius, name)
        if best is None:
            return None
        return Temperature(celsius=best[0], sensor=best[1], read=tuple(sorted(read)))

    def tool(self, name: str) -> ToolFact:
        """Say whether one external program is on ``PATH``, and its version."""
        if not self._which(name):
            return ToolFact(name=name, found=False, note="not found on PATH")
        if name == EMPTY_COMMAND:
            return ToolFact(name=name, found=True, note="the empty command; no version is read")
        version = version_of(self._run([name, "--version"]))
        if version is None:
            return ToolFact(name=name, found=True, note="its version could not be read")
        return ToolFact(name=name, found=True, version=version)

    def tools(self) -> list[ToolFact]:
        """List the external programs looked for and which were found."""
        return [self.tool(name) for name in TOOLS]


def facts() -> MachineFacts:
    """Make the machine and tool facts of a run (``pairbench.api.MakeFacts``)."""
    return MachineFacts()
