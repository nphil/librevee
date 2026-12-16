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
        self.assertIn('const CARD_VERSION = "0.6.0";', CARD)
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

    def test_patched_h60b0_uplighter_and_unlocked_explorer_contract(self) -> None:
        """Patched H60B0 exposes motor, 3-zone stream, power budget, button events, and both lamps get Try unlocked features."""
        # Strict gate on patched H60B0 (zero change on stock H60B0)
        self.assertIn("Boolean(isUpl && a.controller_patched && Number(a.controller_num_pixels) === 8)", CARD)
        # Motor & power budget services wired
        self.assertIn('_call("librevee", "set_motor"', CARD)
        self.assertIn('_call("librevee", "set_power_budget"', CARD)
        for mode in ("stock", "forward", "reverse", "pendulum"):
            self.assertIn(f'["{mode}",', CARD)
        for cue in ("Ultra-slow drift", "Standard", "Fast"):
            self.assertIn(cue, CARD)
        # Custom firmware drawer on H60B0: pill, button press event, power budget safety note
        self.assertIn("Custom Uplighter · 2% floor · 5-ch ripple", CARD)
        self.assertIn("librevee_button", CARD)
        self.assertIn("3-zone power budget", CARD)
        self.assertIn("Default 100% (stock 24 W).", CARD)
        # 3-zone white blend sliders
        self.assertIn("Ripple projector white", CARD)
        self.assertIn("Bottom downlight white", CARD)
        # 1-tap Try unlocked features explorer for both patched H6072 and patched H60B0
        self.assertIn("Try unlocked features", CARD)
        for preset_name in (
            "Single-LED comet",
            "Aurora + warm white",
            "Fireplace embers",
            "Midnight rain",
            "Sound-reactive bar",
            "1% night-light",
            "Ultra-slow reverse",
            "Pendulum nebula",
            "RGB + white ripple",
            "All 3 zones cozy",
            "Sound-reactive ceiling",
            "2% night-light drift",
        ):
            self.assertIn(f'name: "{preset_name}"', CARD)

    def test_patched_h60b0_stream_and_touch_regressions(self) -> None:
        """Regression checks for active stream ring colors, power-budget drag hold, sound preset error path, live motor sync, and bottom CCT stream edits."""
        # 1. Active H60B0 stream derives 8 ring colors from stream stops across stage, studio strip, seg edits and rearrange
        self.assertIn("  _uplRingCols(v) {", CARD)
        self.assertIn("sampleHdStops(stops, n > 1 ? i / denom : 0.5, smooth)", CARD)
        stage_block = CARD[CARD.index("  _paintStage(v) {") : CARD.index("  _willTurnOff(key, zones) {")]
        self.assertIn("const ringCols = this._uplRingCols(v);", stage_block)
        self.assertIn("ringCols.forEach((col, i) => set(`--c${i}`, cssRgb(col.rgb)));", stage_block)
        seg_col_block = CARD[CARD.index("  _segColour(rgb, kelvin) {") : CARD.index("  _segBrightness(pct) {")]
        self.assertIn("const baseCols = this._uplRingCols(this._v);", seg_col_block)
        paint_seg_block = CARD[CARD.index("  _paintSegments(pairs) {") : CARD.index("  _targetSegments() {")]
        self.assertIn("const baseCols = this._uplRingCols(this._v);", paint_seg_block)
        rearrange_block = CARD[CARD.index("  _rearrange(kind) {") : CARD.index("  _toggleSeg(i) {")]
        self.assertIn("const segCols = this._uplRingCols(this._v);", rearrange_block)
        # 2. Power budget slider sets optimistic hold on `input` (not just `change`) so touch drags never snap back
        rt_in_block = CARD[CARD.index("  _onRoutineInput(inp, committed = false) {") : CARD.index("  async _sendPowerBudget(")]
        self.assertIn("this._rtBudgetOpt = { val: pct, until: Date.now() + 1500 };", rt_in_block)
        # 3. Sound-reactive unlocked preset resets UI on !micOk and re-checks offline after await
        unlock_block = CARD[CARD.index("  async _playUnlockedPreset(id) {") : CARD.index("  // A tile per theme:")]
        self.assertIn("if (this._v) this._update();", unlock_block)
        self.assertIn("if (!this._v || this._v.offline) return;", unlock_block)
        # 4. Hydrating Studio from active stream prefers live v.motorMode/motorFreq/motorOscS
        hydrate_block = CARD[CARD.index("  _hdHydrate(raw, markDirty = false") : CARD.index("  _uplStreamSource(v) {")]
        self.assertIn("const useLiveMotor = !markDirty && Boolean(v?.isHdUpl && v.supportsMotor", hydrate_block)
        # 5. Studio Bottom layer CCT edits update stream warm_white/cold_white without killing stream, and _animFrame reflects whiteBlend in glowB
        layer_col_block = CARD[CARD.index("  _layerColour(rgb, kelvin) {") : CARD.index("  _segEidCall(extra) {")]
        self.assertIn('if (this._layer === "bottom" && kelvin != null)', layer_col_block)
        self.assertIn("this._hdApplyThrottled();", layer_col_block)
        anim_block = CARD[CARD.index("  _animFrame(k) {") : CARD.index("  _editLook(kind, name) {")]
        self.assertIn("const botWash = wb ? hdWhiteBlendWash(wb.warm, wb.cold) : null;", anim_block)
        self.assertIn("glowB = cssRgb(botWash.rgb, 0.34 * downStrength(botBri));", anim_block)



