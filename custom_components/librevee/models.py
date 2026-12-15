"""Static facts about the supported Govee LAN lamps."""

from __future__ import annotations

from dataclasses import dataclass, field

ZONES: tuple[str, ...] = ("ripple", "side", "bottom")
ZONE_IDS: dict[str, int] = {"ripple": 1, "side": 2, "bottom": 3}
ZONE_NAMES: dict[str, str] = {"ripple": "Ripple", "side": "Side", "bottom": "Bottom"}

# The lamp itself enforces "at most two of three zones lit". Switching a zone on turns this one off.
ZONE_ON_TURNS_OFF: dict[str, str] = {"ripple": "bottom", "bottom": "ripple", "side": "bottom"}

# Developer API option values. UNVERIFIED as protocol codes for `33 05 13 <mode>`.
_H6072_MUSIC = (
    "Energic", "Dynamic", "Calm", "Bounce", "Hopping", "Strike", "Vibrate",
    "Skittles", "Torch", "CandyCrush", "Fusion", "Luminous", "Separation",
)
_H60B0_MUSIC = (
    "DIY", "Stippling", "Hopping", "Flowing Light", "Luminous", "Sprouting", "Rhythm", "Shiny",
)


@dataclass(frozen=True)
class LampModel:
    sku: str
    label: str
    min_kelvin: int
    max_kelvin: int
    zones: bool
    music_modes: tuple[str, ...] = field(default_factory=tuple)

    def music_code(self, mode: str) -> int:
        return self.music_modes.index(mode)


MODELS: dict[str, LampModel] = {
    "H6072": LampModel("H6072", "Lyra floor lamp", 2000, 9000, False, _H6072_MUSIC),
    "H60B0": LampModel("H60B0", "Uplighter floor lamp", 2700, 6500, True, _H60B0_MUSIC),
}
