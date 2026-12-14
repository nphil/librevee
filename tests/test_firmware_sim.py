"""Build the H7131 firmware logic for the host and run its safety scenarios.

The real ``components/librevee_h7131`` source is compiled against small ESPHome
stand-ins (``tests/firmware/esphome_stub.h``) and driven by a simulated control MCU
(``tests/firmware/sim_h7131.cpp``).
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "components" / "librevee_h7131"
FIRMWARE_TESTS = ROOT / "tests" / "firmware"

# Every ESPHome header the component includes maps onto the single stub header.
STUBBED_HEADERS = (
    "core/component.h",
    "core/defines.h",
    "core/hal.h",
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
)


def _compiler() -> list[str] | None:
    for name in ("g++", "clang++"):
        if shutil.which(name):
            return [name]
    if shutil.which("zig"):
        return ["zig", "c++"]
    return None


def test_firmware_safety_scenarios(tmp_path: Path) -> None:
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

    run = subprocess.run([str(binary)], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
