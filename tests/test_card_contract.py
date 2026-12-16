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
                if hasattr(obj, "_ws_command"):
                    known.add(str(obj._ws_command))
                    continue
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

    def test_patch2_custom_firmware_drawer_contract(self) -> None:
        """Patched controller controls stay inside Routines & lamp settings and stay hidden on stock."""
        self.assertIn('const CARD_VERSION = "0.5.0";', CARD)
        self.assertIn("Boolean(a.controller_patched)", CARD)
        self.assertIn("isPatched && (hasMic || hasRf)", CARD)
        self.assertIn('_call("librevee", "set_microphone"', CARD)
        self.assertIn("librevee_rf_remote", CARD)
        self.assertIn("Object.hasOwn(RF_KEY_LABELS,", CARD)
        self.assertIn(".ll-toggle-row > div { min-width: 0; }", CARD)
        # Optimistic mic revert: `_call` clears `_rtMicOpt` before `_render(true)`, and `_toggleMic`
        # re-syncs from `this._v` rather than mutating a stale local `fw` reference.
        call_block = CARD[CARD.index("  _call(domain, service, data) {") : CARD.index("  _zoneLightEid(")]
        self.assertIn("this._rtMicOpt = null;", call_block)
        self.assertLess(call_block.index("this._rtMicOpt = null;"), call_block.index("this._render(true);"))
        mic_block = CARD[CARD.index("  async _toggleMic() {") : CARD.index("  _updateMusic(")]
        self.assertIn("if (this._v) this._updateRoutines(this._v);", mic_block)
        self.assertNotIn("fw.micEnabled = !next;", mic_block)
        # Peak marker offset avoids clipping at 100%
        self.assertIn("calc(${pkNum.toFixed(1)}% - ${((2 * pkNum) / 100).toFixed(2)}px)", CARD)
        # Every RF key decoded by lamp_core.h has a friendly label in the card
        for key in (
            "power",
            "brightness_up",
            "brightness_down",
            "cooler",
            "warmer",
            "color_cycle",
            "music_cycle",
        ):
            self.assertIn(f"{key}:", CARD)

    def test_hd_132_led_studio_and_stream_contract(self) -> None:
        """Patched 132-LED lamps expose the HD Studio, Gradient Stop Bar, 12 motions, White blend and stream WS."""
        from custom_components.librevee.stream_engine import HD_MOTIONS

        # Gated strictly on controller_patched && controller_num_pixels === 132 (zero change on stock)
        self.assertIn("Boolean(a.controller_patched && Number(a.controller_num_pixels) === 132)", CARD)
        # All 3 stream WS commands plus palettes/apply are wired
        for cmd in (
            "librevee/stream/apply",
            "librevee/stream/save",
            "librevee/stream/stop",
            "librevee/palettes/apply",
        ):
            self.assertIn(f'type: "{cmd}"', CARD)
        # Every backend HD motion is offered in the card
        for motion in HD_MOTIONS:
            self.assertIn(f'["{motion}",', CARD)
        # Gradient Stop Bar: pointer capture, keyboard slider semantics, Smooth/Crisp, Reverse/Space/Remove
        self.assertIn('role", "slider"', CARD)
        self.assertIn("setPointerCapture", CARD)
        self.assertIn("ArrowLeft", CARD)
        self.assertIn("ArrowRight", CARD)
        self.assertIn('data-act="hd-smooth"', CARD)
        self.assertIn('data-act="hd-reverse"', CARD)
        self.assertIn('data-act="hd-space"', CARD)
        self.assertIn('data-act="hd-remove"', CARD)
        # Inline mic notice for Sound motion + White blend sliders + AI stream_spec handoff
        self.assertIn("Hardware mic is off", CARD)
        self.assertIn('data-act="hd-mic-on"', CARD)
        self.assertIn('label: "Warm white"', CARD)
        self.assertIn('label: "Cool white"', CARD)
        self.assertIn("renderObj.engine === \"stream\" && renderObj.stream_spec", CARD)
        # Stream items accepted by backend ITEM schema
        ITEM({"type": "stream", "name": "Test", "spec": {"stops": [{"pos": 0, "color": [255, 0, 0]}]}})

