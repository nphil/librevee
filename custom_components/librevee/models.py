"""Static facts about the supported Govee LAN lamps."""

from __future__ import annotations

from dataclasses import dataclass, field

ZONES: tuple[str, ...] = ("ripple", "side", "bottom")
ZONE_IDS: dict[str, int] = {"ripple": 1, "side": 2, "bottom": 3}
ZONE_NAMES: dict[str, str] = {"ripple": "Ripple", "side": "Side", "bottom": "Bottom"}

# The lamp itself enforces "at most two of three zones lit" (verified in H60B0 controller 1.00.15
# @ 0x0100B9F4). When two other zones are already on, switching a zone on turns this one off.
ZONE_ON_TURNS_OFF: dict[str, str] = {"ripple": "bottom", "bottom": "ripple", "side": "bottom"}

# H6072 classic single-frame music modes (`33 05 0F`, verified in controller 2.04.10 @ 0x010041C2
# and Govee Home MusicModeV1): name -> (submode code, trailing parameter bytes).
# Submode 4 takes [dynamic_flag, color_en]; the others take [color_en].
_H6072_MUSIC_PARAMS: dict[str, tuple[int, bytes]] = {
    "Energic": (0, b"\x00"),
    "Dynamic": (4, b"\x01\x00"),
    "Calm": (4, b"\x00\x00"),
    "Bounce": (8, b"\x00"),
    "Hopping": (2, b"\x00"),
    "Strike": (6, b"\x00"),
    "Vibrate": (7, b"\x00"),
}
_H6072_MUSIC: tuple[str, ...] = tuple(_H6072_MUSIC_PARAMS)
# H60B0 music modes (`33 05 13 <mode> <sensitivity>`, verified in controller 1.00.15 @ 0x0102C324).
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
    # Opcode byte after `33 05` for music mode (`0x0F` on H6072, `0x13` on H60B0).
    music_opcode: int = 0x13
    music_params: dict[str, tuple[int, bytes]] = field(default_factory=dict)
    # False: seen in research only, never on a real unit. The config flow says so.
    verified: bool = True
    # True: only power, brightness and colour are sent (no scenes, looks, effects, segments,
    # zones or music), because nothing more is known about the device's frames.
    basic: bool = False
    # False: the lamp has no white-temperature mode.
    colour_temp: bool = True
    # True: supports `33 BA 01` hardware Eye Protection / RGB gain scaling (H6072 2.04.10+).
    eye_protection: bool = False

    def music_code(self, mode: str) -> int:
        if mode in self.music_params:
            return self.music_params[mode][0]
        return self.music_modes.index(mode)

    def music_extra(self, mode: str) -> bytes:
        if mode in self.music_params:
            return self.music_params[mode][1]
        return b""


MODELS: dict[str, LampModel] = {
    "H6072": LampModel(
        "H6072", "Lyra floor lamp", 2000, 9000, False, _H6072_MUSIC,
        music_opcode=0x0F, music_params=_H6072_MUSIC_PARAMS,
        eye_protection=True,
    ),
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
        ("switch", "gradient", "gradient"),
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
