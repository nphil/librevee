"""The light card (`www/librevee-light-card.js`) and the backend agree on names. Static: the card's
text is read, nothing is run in a browser."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

import voluptuous as vol

from custom_components.librevee import models
from custom_components.librevee.effects.ws_api import ITEM, ws_frames, ws_preview_start
from custom_components.librevee.palettes.ws_api import ws_search

CARD = (Path(__file__).parents[1] / "custom_components/librevee/www/librevee-light-card.js").read_text()
LIGHT = (Path(__file__).parents[1] / "custom_components/librevee/light.py").read_text()


def _schema(handler) -> dict:
    return handler._ws_schema.schema if hasattr(handler._ws_schema, "schema") else handler._ws_schema


class CardContractTest(unittest.TestCase):
    def test_ws_commands_exist(self) -> None:
        from custom_components.librevee.ai import ws_api as ai
        from custom_components.librevee.effects import ws_api as fx
        from custom_components.librevee.palettes import ws_api as pal

        known = set()
        for mod in (ai, fx, pal):
            for obj in vars(mod).values():
                schema = getattr(obj, "_ws_schema", None)
                if schema is not None and hasattr(schema, "schema"):
                    known.add(str(schema.schema[next(k for k in schema.schema if str(k) == "type")]))
        used = set(re.findall(r'type: "(librevee/[a-z_/]+)"', CARD)) | {f"librevee/preview/{c}" for c in ("start", "keep", "stop")}
        self.assertFalse(used - known, used - known)

    def test_services_exist_and_take_what_the_card_sends(self) -> None:
        for service in sorted(set(re.findall(r'_call\("librevee", "(\w+)"', CARD)) | {"rename_look", "delete_look"}):
            self.assertIn(f'"{service}": {{', LIGHT, service)
        self.assertEqual(set(re.findall(r'hass\.services\?\.librevee\?\.(\w+)', CARD)), {"set_segments", "save_look"})

    def test_role_candidates_are_real_entities(self) -> None:
        card = {(d, s) for d, s in re.findall(r'\["(select|switch|number|button|binary_sensor|light)", "(\w+)"', CARD[: CARD.index("const ROLE_ALIASES")])}
        real = {(d, suffix) for d, _k, suffix in models.lamp_entity_specs(models.MODELS["H60B0"])}
        self.assertFalse(card - real, card - real)

    def test_preview_and_frames_items_pass_the_schema(self) -> None:
        item = _schema(ws_frames)[vol.Required("item")]
        self.assertIs(item, ITEM)
        for sent in (
            {"type": "scene", "name": "Sunset"},
            {"type": "look", "name": "Mine", "kind": "snapshot"},
            {"type": "palette", "name": "P", "colors": ["#ff0000", "#0000ff"], "layout": "smooth"},
            {"type": "spec", "spec": {"name": "x"}},
        ):
            ITEM(sent)
        self.assertEqual(_schema(ws_preview_start)[vol.Required("item")], ITEM)

    def test_palette_search_pages_count_from_zero(self) -> None:
        page = next(k for k in _schema(ws_search) if str(k) == "page")
        self.assertEqual(page.default(), 0)
        self.assertIn("page: c.page - 1", CARD)  # the card counts from 1

    def test_card_does_not_send_its_own_look_kind(self) -> None:
        self.assertIn('kind === "snap" ? { ...item, kind: "snapshot" }', CARD)

    def test_basic_model_card_only_sends_what_the_integration_allows(self) -> None:
        """The H6095 is a basic model: the card builds no tabs for it and sends only light services."""
        self.assertTrue(models.MODELS["H6095"].basic)
        self.assertRegex(CARD, r'h6095: \{[^}]*basic: true')
        build = CARD[CARD.index("  _buildBasic() {") : CARD.index("  _build() {")]
        self.assertNotIn("data-tab", build)
        self.assertNotIn('"librevee"', build)
        self.assertNotIn("librevee/", build)
        self.assertIn("this._updateBasic()", CARD)  # `_update` hands basic models to their own updater

