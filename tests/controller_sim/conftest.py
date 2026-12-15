"""Fixtures for the light-controller simulator tests.

The stock controller image is not in the repository (captures/ is git-ignored); the tests skip
cleanly when it is missing. Run from the repository root:

    pytest tests/controller_sim
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
STOCK_PATH = ROOT / "captures/h60b0-ble-ota-2026-12-14/GoveeHomeHard_H60B0_3.05.01_1.00.15"

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

try:
    import unicorn  # noqa: F401
    import keystone  # noqa: F401
    _MISSING = ""
except ImportError as exc:  # pragma: no cover
    _MISSING = f"simulator needs unicorn and keystone-engine ({exc})"


@pytest.fixture(scope="session")
def stock_image() -> bytes:
    if _MISSING:
        pytest.skip(_MISSING)
    if not STOCK_PATH.exists():
        pytest.skip(f"stock controller image not present: {STOCK_PATH.relative_to(ROOT)}")
    return STOCK_PATH.read_bytes()


@pytest.fixture(scope="session")
def patched_image(stock_image: bytes) -> bytes:
    import controller_patch

    return controller_patch.patch_image(stock_image)


def make_lamp(image: bytes):
    """A LampSim with the LED library running, the light actor stubbed and the UART registered."""
    from controller_sim.harness import LampSim

    sim = LampSim(image)
    sim.boot_led()
    sim.posts = sim.stub_light_runtime()
    sim.sent = sim.record_sent_frames()
    sim.register_uart()
    return sim


@pytest.fixture
def stock_lamp(stock_image):
    return make_lamp(stock_image)


@pytest.fixture
def patched_lamp(patched_image):
    return make_lamp(patched_image)
