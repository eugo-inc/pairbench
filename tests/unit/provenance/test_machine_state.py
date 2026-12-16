# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026, Eugo, Inc.
"""The machine's state and its temperature, read from a made-up system tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from pairbench.api import Temperature
from pairbench.provenance import (
    STATE_KEYS,
    MachineFacts,
    Platform,
    bracketed_choice,
    kernel_parameters,
    millidegrees,
    node_count,
    state_changes,
)

LINUX = Platform(
    system="Linux", machine="x86_64", release="0.0.0-made-up", mac_version="", processor=""
)
MAC = Platform(system="Darwin", machine="arm64", release="0.0.0", mac_version="10.99", processor="")

CPU = "sys/devices/system/cpu"
# A made-up host name and root device on the kernel command line; neither may be kept.
MADE_UP_HOST = "made-up-host"
MADE_UP_UUID = "00000000-1111-2222-3333-444444444444"
CMDLINE = (
    f"BOOT_IMAGE=/boot/made-up-kernel root=UUID={MADE_UP_UUID} ro quiet "
    f"hostname={MADE_UP_HOST} ip=192.0.2.7::192.0.2.1:255.255.255.0 "
    "isolcpus=2-3 nohz-full=2-3 mitigations=off nosmt intel_pstate=disable "
    'console="ttyS0 115200" transparent_hugepage=never\n'
)
CPUINFO = """\
processor\t: 0
model name\t: Made Up CPU 9000
microcode\t: 0xab
processor\t: 1
model name\t: Made Up CPU 9000
microcode\t: 0xab
"""

FULL_TREE: dict[str, str] = {
    f"{CPU}/cpufreq/policy0/scaling_driver": "made_up_freq\n",
    f"{CPU}/cpufreq/policy0/scaling_governor": "performance\n",
    f"{CPU}/cpufreq/policy4/scaling_driver": "made_up_freq\n",
    f"{CPU}/cpufreq/policy4/scaling_governor": "powersave\n",
    f"{CPU}/cpufreq/boost": "1\n",
    f"{CPU}/smt/control": "on\n",
    f"{CPU}/vulnerabilities/spectre_v2": "Mitigation: Made-up retpolines\n",
    f"{CPU}/vulnerabilities/meltdown": "Not affected\n",
    "proc/cpuinfo": CPUINFO,
    "proc/sys/kernel/osrelease": "9.9.9-made-up\n",
    "proc/cmdline": CMDLINE,
    "sys/kernel/mm/transparent_hugepage/enabled": "always [madvise] never\n",
    "sys/kernel/mm/transparent_hugepage/defrag": "[always] defer madvise never\n",
    "sys/devices/system/node/online": "0-1\n",
    "sys/firmware/acpi/platform_profile": "balanced\n",
}

FULL_STATE = {
    "cpufreq_driver": "made_up_freq",
    "cpufreq_governor": "performance,powersave",
    "boost": "on",
    "smt": "on",
    "microcode": "0xab",
    "kernel_release": "9.9.9-made-up",
    "kernel_cmdline": (
        "isolcpus=2-3 nohz-full=2-3 mitigations=off nosmt intel_pstate=disable "
        "transparent_hugepage=never"
    ),
    "thp_enabled": "madvise",
    "thp_defrag": "always",
    "numa_nodes": "2",
    "platform_profile": "balanced",
    "vulnerability.meltdown": "Not affected",
    "vulnerability.spectre_v2": "Mitigation: Made-up retpolines",
}


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _facts(root: Path, system: Platform = LINUX) -> MachineFacts:
    return MachineFacts(root=root, run=lambda argv: None, which=lambda name: None, system=system)


def test_every_setting_is_read_from_its_file(tmp_path: Path) -> None:
    state = _facts(_tree(tmp_path, FULL_TREE)).machine_state()
    assert state == FULL_STATE
    assert list(state)[: len(STATE_KEYS)] == list(STATE_KEYS)


def test_the_state_keeps_no_host_name_device_id_path_or_address(tmp_path: Path) -> None:
    state = _facts(_tree(tmp_path, FULL_TREE)).machine_state()
    text = " ".join(state.values())
    for secret in (MADE_UP_HOST, MADE_UP_UUID, "/boot", "192.0.2.7", "ttyS0", str(tmp_path)):
        assert secret not in text


def test_a_machine_with_none_of_the_files_reads_unknown_and_does_not_fail(tmp_path: Path) -> None:
    state = _facts(tmp_path).machine_state()
    assert state == {**dict.fromkeys(STATE_KEYS, "unknown"), "vulnerabilities": "unknown"}


def test_a_command_line_with_no_timing_parameter_is_empty_not_unknown(tmp_path: Path) -> None:
    state = _facts(_tree(tmp_path, {"proc/cmdline": "ro quiet splash\n"})).machine_state()
    assert state["kernel_cmdline"] == ""


@pytest.mark.parametrize(
    ("files", "boost"),
    [
        ({f"{CPU}/cpufreq/boost": "0\n"}, "off"),
        ({f"{CPU}/intel_pstate/no_turbo": "0\n"}, "on"),
        ({f"{CPU}/intel_pstate/no_turbo": "1\n"}, "off"),
        ({f"{CPU}/cpufreq/boost": "1\n", f"{CPU}/intel_pstate/no_turbo": "1\n"}, "on"),
        (
            {
                f"{CPU}/cpufreq/policy0/boost": "1\n",
                f"{CPU}/cpufreq/policy1/boost": "0\n",
            },
            "on,off",
        ),
        ({}, "unknown"),
    ],
)
def test_boost_is_read_from_the_first_switch_the_machine_has(
    tmp_path: Path, files: dict[str, str], boost: str
) -> None:
    assert _facts(_tree(tmp_path, files)).machine_state()["boost"] == boost


def test_policies_are_read_in_number_order(tmp_path: Path) -> None:
    files = {
        f"{CPU}/cpufreq/policy10/scaling_governor": "schedutil\n",
        f"{CPU}/cpufreq/policy2/scaling_governor": "performance\n",
    }
    assert _facts(_tree(tmp_path, files)).machine_state()["cpufreq_governor"] == (
        "performance,schedutil"
    )


def test_microcode_falls_back_to_the_first_cpu_folder(tmp_path: Path) -> None:
    files = {f"{CPU}/cpu0/microcode/version": "0x12\n"}
    assert _facts(_tree(tmp_path, files)).machine_state()["microcode"] == "0x12"


def test_another_system_reads_its_release_and_nothing_else(tmp_path: Path) -> None:
    state = _facts(_tree(tmp_path, FULL_TREE), MAC).machine_state()
    assert state == {
        **dict.fromkeys(STATE_KEYS, "unknown"),
        "kernel_release": "0.0.0",
        "vulnerabilities": "unknown",
    }


def test_a_long_value_is_cut_and_kept_on_one_line(tmp_path: Path) -> None:
    files = {f"{CPU}/vulnerabilities/made_up": "Mitigation:  " + "x" * 500 + "\nsecond line\n"}
    value = _facts(_tree(tmp_path, files)).machine_state()["vulnerability.made_up"]
    assert value == ("Mitigation: " + "x" * 500)[:400]


def test_kernel_parameters_keep_only_the_named_ones_in_order() -> None:
    assert kernel_parameters('a=1 skew_tick=1 b="x y" rcu-nocbs=4 idle=poll') == (
        "skew_tick=1 rcu-nocbs=4 idle=poll"
    )
    assert kernel_parameters("") == ""


@pytest.mark.parametrize(
    ("text", "choice"),
    [("always [madvise] never", "madvise"), ("never", "never"), ("[ always ] x", "always")],
)
def test_bracketed_choice(text: str, choice: str) -> None:
    assert bracketed_choice(text) == choice


@pytest.mark.parametrize(("text", "count"), [("0", 1), ("0-3", 4), ("0,2-3", 3), ("", 0)])
def test_node_count(text: str, count: int) -> None:
    assert node_count(text) == count


@pytest.mark.parametrize("text", ["a", "3-1", "0-", "-1"])
def test_node_count_of_a_list_it_cannot_read(text: str) -> None:
    assert node_count(text) is None


def test_the_changes_between_two_readings_are_named_in_order() -> None:
    start = {"cpufreq_governor": "powersave", "boost": "on", "kernel_cmdline": ""}
    end = {"cpufreq_governor": "performance", "boost": "on", "kernel_cmdline": "x", "smt": "off"}
    assert state_changes(start, end) == [
        "cpufreq_governor powersave -> performance",
        "kernel_cmdline empty -> x",
        "smt absent -> off",
    ]
    assert state_changes(start, dict(start)) == []


# ---------------------------------------------------------------------------
# The temperature
# ---------------------------------------------------------------------------

SENSORS: dict[str, str] = {
    "sys/class/thermal/thermal_zone0/type": "made_up_package\n",
    "sys/class/thermal/thermal_zone0/temp": "61500\n",
    "sys/class/thermal/thermal_zone1/type": "made_up_board\n",
    "sys/class/thermal/thermal_zone1/temp": "45000\n",
    # A zone that reports nothing usable and one far outside the range.
    "sys/class/thermal/thermal_zone2/type": "made_up_off\n",
    "sys/class/thermal/thermal_zone2/temp": "n/a\n",
    "sys/class/thermal/thermal_zone3/type": "made_up_broken\n",
    "sys/class/thermal/thermal_zone3/temp": "255000\n",
    "sys/class/hwmon/hwmon0/name": "made_up_chip\n",
    "sys/class/hwmon/hwmon0/temp1_input": "72250\n",
    "sys/class/hwmon/hwmon0/temp1_label": "Package\n",
    "sys/class/hwmon/hwmon0/temp2_input": "50000\n",
    "sys/class/hwmon/hwmon1/name": "made_up_disk\n",
    "sys/class/hwmon/hwmon1/temp1_input": "-5000\n",
}


def test_the_highest_reading_of_every_sensor_counts(tmp_path: Path) -> None:
    found = _facts(_tree(tmp_path, SENSORS)).temperature()
    assert found == Temperature(
        celsius=72.25,
        sensor="made_up_chip Package",
        read=(
            "made_up_board",
            "made_up_chip",
            "made_up_chip Package",
            "made_up_disk",
            "made_up_package",
        ),
    )


@pytest.mark.parametrize(
    ("sensors", "found"),
    [
        (
            ("made_up_package",),
            Temperature(celsius=61.5, sensor="made_up_package", read=("made_up_package",)),
        ),
        (
            ("made_up_board", "made_up_disk"),
            Temperature(
                celsius=45.0, sensor="made_up_board", read=("made_up_board", "made_up_disk")
            ),
        ),
        (
            ("made_up_chip",),
            Temperature(
                celsius=72.25,
                sensor="made_up_chip Package",
                read=("made_up_chip", "made_up_chip Package"),
            ),
        ),
        (
            ("made_up_disk",),
            Temperature(celsius=-5.0, sensor="made_up_disk", read=("made_up_disk",)),
        ),
        (("made_up_broken",), None),
        (("no_such_sensor",), None),
    ],
)
def test_named_sensors_are_the_only_ones_read(
    tmp_path: Path, sensors: tuple[str, ...], found: Temperature | None
) -> None:
    assert _facts(_tree(tmp_path, SENSORS)).temperature(sensors) == found


def test_two_sensors_of_one_name_are_each_named_once(tmp_path: Path) -> None:
    tree = {
        "sys/class/thermal/thermal_zone0/type": "made_up_acpi\n",
        "sys/class/thermal/thermal_zone0/temp": "40000\n",
        "sys/class/thermal/thermal_zone1/type": "made_up_acpi\n",
        "sys/class/thermal/thermal_zone1/temp": "42000\n",
    }
    found = _facts(_tree(tmp_path, tree)).temperature()
    assert found == Temperature(
        celsius=42.0, sensor="made_up_acpi", read=("made_up_acpi", "made_up_acpi")
    )


def test_a_machine_without_sensors_has_no_temperature(tmp_path: Path) -> None:
    assert _facts(tmp_path).temperature() is None


@pytest.mark.parametrize(
    ("text", "celsius"),
    [("45000", 45.0), ("-40000", -40.0), ("150000", 150.0), ("150001", None), ("4.5", None)],
)
def test_millidegrees(text: str, celsius: float | None) -> None:
    assert millidegrees(text) == celsius
