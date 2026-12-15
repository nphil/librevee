"""Select platform for Govee LAN lamps (scenes, saved looks, music mode)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .lamp import LibreveeLamp
from .lamp_entity import LampEntity
from .looks import KIND_DIY, KIND_SNAPSHOT

NONE_OPTION = "None"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the lamp selects (the heater has none)."""
    lamp = entry.runtime_data
    if not isinstance(lamp, LibreveeLamp) or lamp.model.basic:
        return
    async_add_entities(
        [
            LampSceneSelect(lamp),
            LampLookSelect(lamp, KIND_DIY, "diy_scene", "DIY Scene"),
            LampLookSelect(lamp, KIND_SNAPSHOT, "snapshot", "Snapshot"),
            LampMusicSelect(lamp),
        ]
    )


class _EffectSelect(LampEntity, SelectEntity):
    """Select of one kind of look. "None" forgets the look and re-sends colour and brightness."""

    _attr_assumed_state = True
    kind: str

    @property
    def _names(self) -> list[str]:
        raise NotImplementedError

    @property
    def options(self) -> list[str]:
        return [NONE_OPTION, *self._names]

    @property
    def current_option(self) -> str:
        active = self.lamp.state.active
        if active and active["kind"] == self.kind and active["name"] in self._names:
            return active["name"]
        return NONE_OPTION

    async def _apply(self, name: str) -> None:
        raise NotImplementedError

    async def async_select_option(self, option: str) -> None:
        if option == NONE_OPTION:
            active = self.lamp.state.active
            if active and active["kind"] == self.kind:
                await self.lamp.async_clear_effect()
            return
        await self._apply(option)


class LampSceneSelect(_EffectSelect):
    """Govee's built-in scenes, from the cached catalogue."""

    kind = "scene"
    _attr_icon = "mdi:palette"
    _unrecorded_attributes = frozenset({"categories", "icons"})

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "scene", "Scene")

    @property
    def _names(self) -> list[str]:
        return self.lamp.catalogue.names

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "categories": self.lamp.catalogue.categories,
            # Picture URLs from the cached catalogue ({scene name: url}); nothing is fetched here.
            "icons": {s.name: s.icon for s in self.lamp.catalogue.scenes if s.icon},
        }

    async def _apply(self, name: str) -> None:
        await self.lamp.async_apply_scene(name)


def _tile_colours(lamp: LibreveeLamp, frames: list[bytes]) -> list[list[int]]:
    """The first picture of a saved look: its segment colours, at most 8 spread over the bar."""
    from .effects.items import frames_loop

    shown = frames_loop(lamp, frames).frames[0]
    step = max(1, len(shown) // 8)
    return [list(c) for c in shown[::step][:8]]


class LampLookSelect(_EffectSelect):
    """Looks saved with `librevee.save_look` (the "DIY Scene" and "Snapshot" selects)."""

    _attr_icon = "mdi:image-filter-vintage"

    def __init__(self, lamp: LibreveeLamp, kind: str, key: str, name: str) -> None:
        super().__init__(lamp, key, name)
        self.kind = kind
        self._previews: dict[str, tuple[bytes, list[list[int]]]] = {}

    @property
    def _names(self) -> list[str]:
        return self.lamp.looks.names(self.lamp.device_id, self.kind)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """`previews`: {look name: up to 8 [r, g, b]}, what the light card draws on the look's tile."""
        lamp = self.lamp
        out: dict[str, list[list[int]]] = {}
        for name in self._names:
            frames = lamp.looks.frames(lamp.device_id, self.kind, name)
            key = None if frames is None else b"".join(frames)
            if key is None:
                continue
            cached = self._previews.get(name)
            if cached is None or cached[0] != key:
                cached = self._previews[name] = (key, _tile_colours(lamp, frames))
            out[name] = cached[1]
        self._previews = {n: v for n, v in self._previews.items() if n in out}
        return {"previews": out}

    async def _apply(self, name: str) -> None:
        await self.lamp.async_apply_look(self.kind, name)


class LampMusicSelect(LampEntity, SelectEntity):
    """Music effect. Picking one starts music mode (frame not yet verified on hardware)."""

    _attr_assumed_state = True
    _attr_icon = "mdi:music"

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "music_mode", "Music Mode")
        self._attr_options = list(lamp.model.music_modes)

    @property
    def current_option(self) -> str | None:
        return self.lamp.state.music_mode

    async def async_select_option(self, option: str) -> None:
        await self.lamp.async_set_music(mode=option)
