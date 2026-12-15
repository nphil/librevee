"""Scene catalogue: Govee's public per-model list, cached in `.storage`, usable offline."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .frames import scene_frames

_LOGGER = logging.getLogger(__name__)

CATALOGUE_URL = "https://app2.govee.com/appsku/v1/light-effect-libraries"
APP_VERSION = "7.8.10"
STORE_VERSION = 1


@dataclass(frozen=True)
class Scene:
    name: str
    category: str
    code: int
    param: str  # base64 `scenceParam`, may be empty
    icon: str = ""  # URL of Govee's picture for the scene; only ever read from the cache

    def frames(self) -> list[bytes]:
        return scene_frames(self.param, self.code)


def parse_catalogue(payload: dict[str, Any]) -> list[Scene]:
    """Turn the library response into scenes; duplicate names get the category appended."""
    scenes: list[Scene] = []
    seen: set[str] = set()
    for category in (payload.get("data") or {}).get("categories") or []:
        cat_name = str(category.get("categoryName") or "")
        for scene in category.get("scenes") or []:
            name = str(scene.get("sceneName") or "").strip()
            effects = scene.get("lightEffects") or []
            effect = effects[0] if effects else {}
            code = effect.get("sceneCode") or scene.get("sceneCode")
            if not name or not code:
                continue
            unique = name
            if unique in seen:
                unique = f"{name} ({cat_name})" if cat_name else name
            n = 2
            while unique in seen:
                unique = f"{name} ({n})"
                n += 1
            seen.add(unique)
            icons = scene.get("iconUrls") or []
            scenes.append(
                Scene(
                    unique,
                    cat_name,
                    int(code),
                    str(effect.get("scenceParam") or ""),
                    str(icons[0]) if icons and isinstance(icons[0], str) else "",
                )
            )
    return scenes


class SceneCatalogue:
    """Scenes of one SKU. Loaded from the cache; only `async_refresh` uses the internet."""

    def __init__(self, hass: HomeAssistant, sku: str) -> None:
        self._hass = hass
        self.sku = sku
        self._store: Store[dict[str, Any]] = Store(
            hass, STORE_VERSION, f"librevee.scenes_{sku.lower()}"
        )
        self.scenes: list[Scene] = []
        self._by_name: dict[str, Scene] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if data:
            self._set(
                [
                    Scene(
                        s["name"],
                        s.get("category", ""),
                        int(s["code"]),
                        s.get("param", ""),
                        s.get("icon", ""),
                    )
                    for s in data.get("scenes", [])
                ]
            )

    def _set(self, scenes: list[Scene]) -> None:
        self.scenes = scenes
        self._by_name = {s.name: s for s in scenes}

    @property
    def names(self) -> list[str]:
        return [s.name for s in self.scenes]

    @property
    def categories(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {}
        for scene in self.scenes:
            grouped.setdefault(scene.category, []).append(scene.name)
        return grouped

    def get(self, name: str) -> Scene | None:
        return self._by_name.get(name)

    async def _download(self) -> dict[str, Any]:
        session = async_get_clientsession(self._hass)
        async with session.get(
            CATALOGUE_URL,
            params={"sku": self.sku},
            headers={"AppVersion": APP_VERSION},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            resp.raise_for_status()
            return await resp.json(content_type=None)

    async def async_refresh(self) -> int:
        """Re-download the catalogue. On any failure the cache is kept and the error raised."""
        scenes = parse_catalogue(await self._download())
        if not scenes:
            raise ValueError(f"Govee returned no scenes for {self.sku}")
        self._set(scenes)
        await self._store.async_save(
            {
                "scenes": [
                    {
                        "name": s.name,
                        "category": s.category,
                        "code": s.code,
                        "param": s.param,
                        "icon": s.icon,
                    }
                    for s in scenes
                ]
            }
        )
        return len(scenes)
