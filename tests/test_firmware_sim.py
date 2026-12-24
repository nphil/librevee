"""Build the H7131 firmware logic for the host and run its safety scenarios.

The real ``components/librevee_h7131`` source is compiled against small ESPHome
stand-ins (``tests/firmware/esphome_stub.h``) and driven by a simulated control MCU
(``tests/firmware/sim_h7131.cpp``).
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "components" / "librevee_h7131"
FIRMWARE_TESTS = ROOT / "tests" / "firmware"
HEATER_YAML = ROOT / "esphome" / "librevee-h7131.yaml"

# Every ESPHome header the component includes maps onto the single stub header.
STUBBED_HEADERS = (
    "core/component.h",
    "core/defines.h",
    "core/hal.h",
    "core/helpers.h",
    "core/log.h",
    "components/uart/uart.h",
    "components/climate/climate.h",
    "components/switch/switch.h",
    "components/number/number.h",
    "components/sensor/sensor.h",
    "components/binary_sensor/binary_sensor.h",
    "components/text_sensor/text_sensor.h",
    "components/event/event.h",
    "components/api/api_server.h",
    "components/light/light_state.h",
    "components/network/util.h",
)


def _compiler() -> list[str] | None:
    for name in ("g++", "clang++"):
        if shutil.which(name):
            return [name]
    if shutil.which("zig"):
        return ["zig", "c++"]
    return None


def _yaml_rx_buffer() -> int:
    """The RX ring size the shipped YAML gives the heater (build flag and uart option)."""
    text = HEATER_YAML.read_text()
    flag = re.search(r"^\s*-\s*-DLT_SERIAL_BUFFER_SIZE=(\d+)\s*$", text, re.MULTILINE)
    option = re.search(r"^\s*rx_buffer_size:\s*(\d+)\s*$", text, re.MULTILINE)
    assert flag, "librevee-h7131.yaml must set -DLT_SERIAL_BUFFER_SIZE (LibreTiny ignores uart rx_buffer_size)"
    assert option, "librevee-h7131.yaml must set uart rx_buffer_size to match the build flag"
    assert flag.group(1) == option.group(1)
    return int(flag.group(1))


def _build(tmp_path: Path, buffer_bytes: int, *extra: str) -> Path:
    compiler = _compiler()
    if compiler is None:
        pytest.skip("no C++ compiler (g++, clang++ or zig) available")

    for header in STUBBED_HEADERS:
        path = tmp_path / "esphome" / header
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#include "esphome_stub.h"\n')

    binary = tmp_path / "sim_h7131"
    build = subprocess.run(
        [
            *compiler,
            "-std=c++20",
            "-O1",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-DLT_SERIAL_BUFFER_SIZE={buffer_bytes}",
            *extra,
            f"-I{tmp_path}",
            f"-I{FIRMWARE_TESTS}",
            f"-I{COMPONENT}",
            str(FIRMWARE_TESTS / "sim_h7131.cpp"),
            str(COMPONENT / "librevee_h7131.cpp"),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr
    return binary


def _run(binary: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(binary)], capture_output=True, text=True, check=False)


def test_address_guard_scenarios(tmp_path: Path) -> None:
    """Another computer on the device's address (also one that boots later), proxy ARP, mDNS retries."""
    compiler = _compiler()
    if compiler is None:
        pytest.skip("no C++ compiler (g++, clang++ or zig) available")
    binary = tmp_path / "sim_ip_guard"
    build = subprocess.run(
        [
            *compiler,
            "-std=c++20",
            "-O1",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{ROOT / 'components' / 'librevee_ip_guard'}",
            str(FIRMWARE_TESTS / "sim_ip_guard.cpp"),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr
    run = _run(binary)
    assert run.returncode == 0, run.stdout + run.stderr


def test_firmware_safety_scenarios(tmp_path: Path) -> None:
    run = _run(_build(tmp_path, _yaml_rx_buffer()))
    assert run.returncode == 0, run.stdout + run.stderr


def test_rx_scenarios_need_the_interrupt_lock(tmp_path: Path) -> None:
    """Without the InterruptLock around available()+read_byte() the stall scenario must fail."""
    run = _run(_build(tmp_path, _yaml_rx_buffer(), "-DSIM_IGNORE_INTERRUPT_LOCK"))
    assert run.returncode != 0
    assert "[rx stall" in run.stdout, run.stdout


def test_rx_scenarios_need_the_big_buffer(tmp_path: Path) -> None:
    """With LibreTiny's default 256-byte ring the burst scenario must fail."""
    run = _run(_build(tmp_path, 256))
    assert run.returncode != 0
    assert "[rx burst" in run.stdout, run.stdout
