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
    # False: seen in research only, never on a real unit. The config flow says so.
    verified: bool = True
    # True: only power, brightness and colour are sent (no scenes, looks, effects, segments,
    # zones or music), because nothing more is known about the device's frames.
    basic: bool = False
    # False: the lamp has no white-temperature mode.
    colour_temp: bool = True

    def music_code(self, mode: str) -> int:
        return self.music_modes.index(mode)


MODELS: dict[str, LampModel] = {
    "H6072": LampModel("H6072", "Lyra floor lamp", 2000, 9000, False, _H6072_MUSIC),
    "H60B0": LampModel("H60B0", "Uplighter floor lamp", 2700, 6500, True, _H60B0_MUSIC),
    "H6095": LampModel(
        "H6095", "Star Light Projector (Nebula)", 2000, 9000, False, verified=False, basic=True, colour_temp=False
    ),
}


def lamp_entity_specs(model: LampModel) -> list[tuple[str, str, str]]:
    """Every entity a lamp gets: (domain, unique-id key, entity-id suffix).

    The entity id is `<domain>.<device name slug>` plus `_<suffix>`; these are the ids the
    old `govee` integration used, which automations and scripts refer to. Kept next to the
    platforms' keys by a test that compares them with the real entity ids.
    """
    if model.basic:
        return [
            ("light", "light", ""),
            ("binary_sensor", "connected", "connected"),
            ("sensor", "wifi_firmware", "wi_fi_firmware"),
            ("sensor", "controller_firmware", "controller_firmware"),
        ]
    specs = [
        ("light", "light", ""),
        ("select", "scene", "scene"),
        ("select", "diy_scene", "diy_scene"),
        ("select", "snapshot", "snapshot"),
        ("select", "music_mode", "music_mode"),
        ("switch", "music_mode", "music_mode"),
        ("number", "music_sensitivity", "music_sensitivity"),
        ("button", "refresh_scenes", "refresh_scenes"),
        ("binary_sensor", "connected", "connected"),
        ("sensor", "wifi_firmware", "wi_fi_firmware"),
        ("sensor", "controller_firmware", "controller_firmware"),
    ]
    if model.zones:
        for zone in ZONES:
            specs.append(("light", zone, zone))
            specs.append(("switch", f"{zone}_light", f"{zone}_light"))
        specs.append(("number", "ripple_flow", "ripple_flow"))
    return specs
