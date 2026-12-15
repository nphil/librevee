# Librevee lighting handoff

**Checkpoint: 15 December 2026.** Both floor lamps work locally in Home Assistant (HA) on their **original firmware**. Both replacement Wi-Fi builds compile. Neither has run on a lamp. The blocker is **recovery after a failed boot without opening the lamp**, not fitting the software into the chip. Keep the working LAN integration in service.

On the original checkout, also read `captures/HANDOFF.md` (private, intentionally not in Git). It records the installed versions, entity names, migration checks, design preferences, backup fingerprints, open checks and the deferred Home Assistant batch. The next firmware session's brief is `captures/next-session-firmware-study-prompt.md`. On a fresh clone, do not infer what is installed from the manifest, or expect the private captures, compiled images or local edits to be present.

## What exists where

| Layer | Established | Boundary |
|---|---|---|
| HA integration | One entry per lamp, local discovery and commands, reconnect by device identity, scenes, saved looks, segments, zone lights, preview and AI/palette services | The H7131 heater hub is separate. No lamp depends on its MQTT broker or update server. |
| H6072 Lyra | Stock LAN control, segmented bar, scenes and native effects. Wi-Fi: Realtek RTL8720CF. | Official controller image `2.04.10` obtained (2026-12-15); its header matches the Uplighter's Freqchip format. Not disassembled. No flash backup of the lamp. |
| H60B0 Uplighter | Stock LAN control of ripple projector, eight-position side ring and white downlight. Wi-Fi: RTL8720CM. Light controller: Freqchip FR801xH family. | Controller flash and boot ROM backed up locally. **Not** a Wi-Fi backup or a demonstrated restore. No custom firmware installed on either chip. |
| H6095 Star Light Projector Nebula | Experimental discovery, basic light, connectivity and firmware sensors, simplified card in source | Never tested on hardware. No scene, segment, music, AI or preview controls. See [first test](devices/h6095.md#first-test-when-it-is-online). |
| H7131 heater | Separate supported patched-stock and ESPHome paths | See [heater guide](esphome.md). Its successful wireless migration does not validate a lamp installation. Preserve the [heater interlocks](../AGENTS.md). |

### Release boundaries

- **v0.4.0** (`9d92aa1`): first lamp integration, card, AI looks, palettes, temporary previews and native effects.
- **v0.4.1** (`a6b63a1`): Uplighter redraw, zone-state and card/backend corrections. The card uses the integration version in its resource URL. Check the loaded integration, downloaded package and browser resource separately.
- **v0.4.2**: sticky preview and selection-glow styling (`339079a`) and experimental H6095 support with its basic card (`c42deca`, `a1f051b`). Firmware research is separate from HA releases.
- **v0.4.3**: card titles carry the room, an off lamp's brightness reads "Off", the docked mini preview survives the card being re-attached, and the heater room-sensor push at Home Assistant start runs on the event loop (it raised a thread-safety error on every restart before).
- **Firmware checkpoints**: Lyra component and simulator `a75b5b3`, `83e5cb7`; initial Uplighter build and Matter study `b10e093`; offline stock re-install study `067ff39`; controller simulator milestones `65ccc41`, `a4c9a95`, `2f771ac`; Uplighter Wi-Fi profile (zones, own boot order, `E3`-gated direct frames and microphone) `085af48`. The packaged Uplighter image was built from the local checkout before that commit; rebuild from `085af48` before comparing.

## Working behaviour to preserve

**LAN and state.** The card calls HA; HA sends paced local commands. One shared listener, one queue per lamp, at least 150 ms between ordinary messages and up to 12 frames per batch. Never coalesce away a power or zone change. Startup, reload and state restoration must not replay commands. The Lyra reports basic state. The Uplighter's controls are mostly **last set**, not live measurements. A reported colour is not proof of a physical brightness change. [Entities, command semantics and gaps](lamps.md) · [device observations](devices/README.md).

**Lamp behaviour.** The Lyra editor counts down from the top. The Uplighter ring counts clockwise from the top. At most two Uplighter zones operate together. Side + bottom is a valid pair; avoid accidentally switching on the projector. The bottom is **2700–6500 K white only**, not RGB. Whole-lamp brightness and white temperature follow lit zones; keep the settings of unlit zones. Which zone the hardware drops for every possible third-zone request still needs observation.

**Effects.** Built-in scenes and native custom animations play on the controller, not in a browser timer. Verified examples include Lyra Sunrise, Uplighter Aurora, a multi-message Carnival, a saved Uplighter snapshot, Lyra colour steps, blue ring/ripples and a visible pulse. The native encoder supports flow, breathe, twinkle, chase and step. Only some model/motion combinations have visual confirmation. Music commands, exact transition timing and all segment brightness combinations are not proven. [Effect format](devices/effect-format.md) · [AI and preview contracts](ai-effects.md).

**Preview and editing.** Preview temporarily changes the real lamp for 20 seconds by default. Keep commits the choice; Stop restores the original state, including off. A replacement preview retains the original snapshot. A manual change wins over a pending revert. The HA timer survives closing the browser. Moving artwork is an approximation, not a sensor feed. Keep the preview visible without covering controls; selections should illuminate the drawing without rectangular overlays. Do not depend on third-party cards for core functionality.

**AI and community.** Built-in rules work without a model. Prefer HA AI Task or a dedicated HA conversation agent **without device control**. A model proposes a constrained look, not device commands. Photo colours are extracted locally; HA conversation/AI Task providers do not receive the photo. WLED gradients, experimental Color Hunt and bundled LIFX themes feed the lamp's own motions. These are not downloadable Govee community animations. LAN control and cached scenes work offline; refreshing remote catalogues or using a remote provider needs connectivity. See [palette sources](palette-sources.md). Taste learning, automatic suggestions and a community account feed are not shipped.

## Firmware evidence and stop conditions

Each lamp has two independent computers. The **Wi-Fi module** talks to HA and relays requests over a serial link. The **lighting controller** owns LED playback, buttons, Bluetooth and, on the Uplighter, the motor. Replacing Wi-Fi alone does not add controller features. Replacing either is unnecessary for normal local control.

### Wi-Fi: built, not installed

| Target | Stock Wi-Fi | ESPHome package | Configured size limit | Wireless delivery hypothesis |
|---|---|---:|---:|---|
| [H6072](devices/esphome-lamps.md#h6072-build) | 2.06.02 | 579,524 bytes | 917,504 bytes | Similar image family to the heater. The actual lamp's update environment, boot selection and recovery remain unknown. |
| [H60B0](devices/esphome-lamps.md#h60b0-matter-ota-route) | 1.06.24 | 596,612 bytes (local profile) | 1,753,088 bytes | Stock code contains a Matter update client. No live proof of custom-image acceptance, successful boot or rollback. |

The local builds used ESPHome 2026.11.3 and LibreTiny 1.14.0. Both passed packaging size and integrity checks. Slot limits are **build assumptions**, not measured partitions. The shared component handles model-specific startup and serial reports; the LAN command server is off by default. Default startup can still send queries. Listening only on the serial link does not imply zero flash writes.

1. **No complete Wi-Fi backup for either lamp.** Vendor updates omit boot metadata, device identity, calibration and other per-unit storage. The ESPHome backup helper requires ESPHome to have booted already; it cannot protect data overwritten at first boot. Both preference-store locations are unverified. Protect the Uplighter's unique Matter data.
2. **No independent recovery demonstrated.** **Established offline** (reference bootloader, LibreTiny source): the boot stage takes slot validity and serials from a ROM table, picks the higher valid serial (tie: slot 2), has no boot counter and no fallback, and a failed image check ends in a watchdog-reset loop on the same slot; an ESPHome OTA invalidates the slot it ran from. **Inferred, not proven:** that the lamps' own bootloaders behave the same (never read); that the ROM honours a zeroed image-type byte at `+0xE8` (the basis of the optional, default-off [boot guard](devices/esphome-lamps.md#boot-guard), which is built and host-tested but never run on a lamp); that stock runs normally with its other slot invalidated. The guard cannot help a crash before it runs, a bad header or hash, or anything after a second ESPHome OTA. Application safe mode and a packaged stock image cannot rescue an application that never starts. The [installation gates](devices/esphome-lamps.md#installation-gates-and-rollback) remain closed.
3. **The proposed stock re-install is a real write**, not a harmless connectivity test or a recovery proof. The files are offline studies only. Never serve a placeholder Matter package. The identifiers are invented and one wrapper contains an obsolete build. Do not assume a successful standard update would establish custom firmware compatibility.

### Lighting controller: offline research only

The Uplighter's 1 MiB flash backup was read twice in matching chunks through an existing HA Bluetooth proxy. The active image matches the captured 1.00.15 application apart from its version counter. The other bank contains an older image. The saved boot ROM enabled offline boot-selection tests. **An intact previous image does not guarantee automatic recovery** if the selected application crashes or loses Bluetooth. No verified safe temporary execution area or independent wireless recovery was established. Do not treat earlier experimental proposals as deployment instructions.

The [controller study](devices/custom-controller-firmware.md) describes a simulator and experimental direct lighting, ripple and microphone level/peak/beat support. The Wi-Fi profile must detect a compatible controller before enabling extensions. Keep the microphone opt-in and off by default, preserve output limits and stop stale streams promptly. **50 frames/s is a design ceiling**, not a measured result. Neither this work nor the [hardware survey](devices/unused-hardware.md) establishes safe extra downlight power, a temperature sensor or finer ring segmentation.

## Next decisions, in order

1. **Preserve the working setup.** Check the private handoff, separate unfinished changes from tested work and reconcile versions. Do not restart HA, release, pair, change the network, activate a lamp or write firmware on the strength of this document. Get explicit approval for each live operation. No disassembly of the installed lamps.
2. **HA improvements: one batch, after the firmware study (owner's order, 2026-12-15).** The AI provider is selected and 0.4.3 is installed. Left for that batch: (a) owner-present checks on the lamps: music mode, twinkle/chase/step motions, Lyra segment count and segment brightness/white, which Uplighter zone drops on a third, the `dining_lamp_sunset` script, Apple Home and LumaTV; (b) agent-only: card review in light/custom themes, ring zoom and exit, a running preview, reduced motion, offline look; the projector's basic controls when one is available; (c) optional: taste learning and suggested looks, and measuring grow light at the leaves and energy use before changing placement or schedule.
3. **Recovery: decided 2026-12-15, no spare lamp.** The owner has no spare and will not buy one, so the [boot guard](devices/esphome-lamps.md#boot-guard) cannot be proven by a forced crash loop on recoverable hardware, and both lamps are in daily use. Consequence: **no custom Wi-Fi or controller firmware goes onto either lamp** unless evidence appears that needs no test write: manufacturer-supported recovery that works before the application starts, the lamps' own boot code (not the reference bootloader) showing how a slot is judged valid, or authoritative board maps. Offline research of those may continue; pairing for Matter metadata is still a separate decision. Until then keep stock and improve the LAN integration.
4. **Lyra evidence: image obtained 2026-12-15.** The official controller image `2.04.10` came from Govee's account-gated `ble/check` with the owner's login (asked as `2.04.09`, since the current version gets no offer). Header checks match the Uplighter's Freqchip format and the checksum is valid ([controller study §2](devices/custom-controller-firmware.md#2-which-chip-each-lamp-uses)). Next, offline only: disassemble it for LED count, the update service and the bank layout. Still no flash backup of the lamp (a separate approval), and the recovery decision in item 3 still applies. Do not infer features from the Uplighter.
5. **Pursue lower-risk improvements.** Validate native motions, white/segment controls, gradient support, scene fidelity and music settings against observed behaviour. For plants, measure light at the leaves and energy use before changing placement or schedule; keep factory current, thermal and two-zone limits. For faster animations prefer local playback over continuous network writes.
6. **Performance only after recovery and install approval.** Stock Lyra baseline over routed Wi-Fi: 60 status requests, median 57 ms, 90th percentile 152 ms, worst 449 ms, no loss. Streaming at 30/45 frames/s showed occasional judder. Power saving is a hypothesis, not a diagnosis. Compare the same workload on the intended main network, verify the driver setting, measure timing and evaluate a small playback buffer. Targets: 90th percentile under 20 ms and smooth 50 frames/s. No new-firmware measurements exist.

## How to verify without hardware

From the repository root, use a Home Assistant Python environment with pytest. Run only the group relevant to a change. Tests must use loopback or simulation, never the household lamps.

| Area | Checks |
|---|---|
| Commands, discovery, migration and entities | `pytest tests/test_lamp_frames.py tests/test_lan.py tests/test_lamp.py tests/test_lamp_platform.py tests/test_lamp_review.py` |
| Card and preview | `pytest tests/test_card_contract.py tests/test_lamp_card_support.py tests/test_preview.py` plus `node --check custom_components/librevee/www/librevee-light-card.js`; these do not replace visual review |
| Effects, AI and palettes | `pytest tests/test_effects.py tests/test_native_effects.py tests/test_ai.py tests/test_ai_api.py tests/test_ai_conversation.py tests/test_palettes.py` |
| Wi-Fi component | `pytest tests/test_lamp_core.py` with a C++ compiler; compare both local YAML builds before release. The recorded run passed 19 tests. |
| Uplighter controller | `pytest -rs tests/controller_sim` in the simulator environment; private fixtures and emulator libraries required. The earlier milestone passed 71 tests; **skips are not passes**, and subsequent local edits are not covered by that result. |

Update this checkpoint when hardware evidence, release status or a blocking decision changes. Keep installation-specific observations in the private companion. Do not publish device dumps, app data, credentials, network captures or personalised firmware.
