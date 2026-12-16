# Librevee — Contributor & Agent Guide

**Librevee** is an extensible, 100% local, zero-cloud platform for liberating Govee smart appliances on Home Assistant without taking hardware apart.

**Resuming lighting work:** read [`docs/HANDOFF.md`](docs/HANDOFF.md) first, then `captures/HANDOFF.md` if present in the original checkout (private, ignored). They distinguish released, deployed, local-only and simulated work. Preserve local edits and private evidence. A build, backup or historical test plan is not authorization to install. No HA restart, release, pairing, live lamp test, firmware write or network change without specific owner approval. The H6072 Lyra is running custom firmware on **both** chips — upgraded ESPHome (`lan_api: stream_only`, LwIP fast-select UDP wake `6.8 ms` median, encrypted `lamp_*` API actions, instant `state_json` push, `pt_reply` read-back, `InterruptLock` + 1024 B RX UART fix, `E3` Patch 2 discovery, 132-LED + dual-white `E0` stream, on-demand `E4` `460800` baud switching, `E5` RF remote events, opt-in `E1`/`E2` mic, `preserve_fallback_on_ota: true` A/B rollback, full 2 MiB Wi-Fi flash backed up) **and** custom FR801xH lighting controller `BootGuard + Patch 2` (`v5` on Bank B, golden stock `2.04.10` `v4` untouched on Bank A); the H60B0 Uplighter remains on stock firmware on both chips.

The **Govee H7131 Smart Space Heater** is the first supported device; the **H6072 and H60B0 floor lamps** are supported over Govee's LAN API (the **H6095** Star Light Projector is in as an untested, power/brightness/colour-only model: `LampModel.verified` / `basic` in `models.py`, [`docs/devices/h6095.md`](docs/devices/h6095.md)). The repository layout is deliberately structured as a multi-device platform so future Govee devices (floor lamps, strip/ambient lights, fans, air purifiers, and additional heaters) plug in cleanly under the same Home Assistant integration, per-model ESPHome external components (`components/librevee_<model>/`), device configs (`esphome/`), firmware tooling (`tools/`), and Lucent UI cards (`custom_components/librevee/www/`).

## Repository Layout

Workspace checkout: `/data/home/librevee`

| Path | Purpose |
| --- | --- |
| `custom_components/librevee/` | Home Assistant integration (`domain: librevee`): in-process local MQTT 3.1/3.1.1 broker (`:18883`), local `/ota` endpoint, device entities, Lovelace card auto-registration, and room sensors for ESPHome heaters (`room_sensor.py`: forwards a chosen HA sensor to the heater's `set_room_temperature` action) |
| `custom_components/librevee/` lamp modules | One config entry per Govee lamp: `lan.py` (UDP discovery, per-lamp paced queue, devStatus polling), `esphome_transport.py` (encrypted `aioesphomeapi` transport with instant `state_json` push, `pt_reply` read-back, direct UDP `4003` fast `razer` bypass, zero port-4002 requirement; selectable per lamp in `LibreveeLampOptionsFlow`), `frames.py` (every 20-byte frame builder, scene and native effect streams included: H6072 opcode `02`, H60B0 `5a`), `models.py` (H6072/H60B0 capabilities), `lamp.py` (last-set state model and all commands), `scenes.py` (catalogue cache), `looks.py` (saved looks), `migration.py` (copy name/area/entity names from the old `govee` integration), `lamp_entity.py` plus lamp branches in `light/switch/sensor/binary_sensor.py` and `select/number/button.py`; services in `services.yaml`; `ai/` (AI looks: rules engine, themes, spec validator, renderer and native effect encoder (`effects/encoder.py`), AI Task, conversation-agent and (advanced) OpenAI-compatible providers, `librevee/ai/*` WebSocket commands), `effects/` (native effect codec, drawing of effects, `librevee/effects/frames` and `librevee/preview/*` WebSocket commands) and `preview.py` (temporary preview with a backend revert; the lamp's mutating methods call `_user_action()` to drop it) and `palettes/` (WLED, Color Hunt and LIFX palette sources, `librevee/palettes/*` commands, palette-to-segments layout); both are set up once in `async_setup` |
| `custom_components/librevee/www/librevee-heater-card.js` | Zero-dependency Lucent-style Lovelace card (`custom:librevee-heater-card`) with auto-discovery for both patched-stock MQTT and ESPHome backends |
| `components/librevee_h7131/` | ESPHome 2026.11+ external component (`librevee_h7131`) implementing the full H7131 MCU UART protocol (`55 10` / `AA 10`), safety interlocks, and Auto staged heat controller |
| `esphome/librevee-h7131.yaml` | Copy-paste-ready ESPHome Device Builder YAML for H7131 (`generic-rtl8720cf-2mb-896k`, custom `ota1`/`ota2` map, 25 kHz PWM RGB night light, physical light button wiring) |
| `components/librevee_lamp/` | ESPHome 2026.11+ external component (`librevee_lamp`) for the H6072 Lyra and H60B0 Uplighter Wi-Fi modules (RTL8720CF / CM; `model:` picks the profile): `lamp_core.h` is the portable core (UART frame codec, report decoders, base64, strict LAN JSON reader, `LanApiMode` (`off`/`stream_only`/`full`), `format_state_json` (incl. patched metadata)/`format_pt_reply_b64`/`build_gradient_frame`, LAN-to-controller translation, per-lamp profiles, H60B0 zones and boot order, the patched-controller `E3` gate with H60B0 32-byte `E0` stream planner, H6072 Patch 2 404-byte 132-LED + dual-white `E0` builder/planner/1..132-point Razer upsampler, `E4` on-demand `BaudManager`, `E5` RF key decoder, `E1`/`E2` microphone, and the optional boot-guard decision logic `BootGuard` + `should_preserve_fallback`), `librevee_lamp.cpp` the ESPHome adapter (stage 1 passive link and boot handshake, stage 2 LwIP fast-select UDP API behind `lan_api`, encrypted API actions incl. `lamp_stream_h6072`/`lamp_stream_stop`, instant `state_json`/`pt_reply`/`rf_event` push, in-place LibreTiny `SerialClass::configure` `E4` baud switching), `flash_backup.cpp` the read-only HTTP flash backup helper, `boot_guard.cpp/.h` the early-start `boot_guard:` component (`preserve_fallback_on_ota: true` A/B rollback across ESPHome OTAs via `OTAGlobalStateListener` + `lt_ota_image_revalidate`); platforms `binary_sensor`, `text_sensor` (incl. `state_json`, `pt_reply`, `boot_guard_status`, `controller_patch`, `rf_event`, `rf_remote_key`), `button`, `switch` (zones, gradient, microphone), `light` (optional standalone ESPHome light), `sensor` (microphone) |
| `esphome/librevee-h6072.yaml` | Copy-paste-ready ESPHome YAML for the H6072 Wi-Fi module (`generic-rtl8720cf-2mb-896k`, hardware-verified `ota1`/`ota2` map `0x00C000`/`0x0EC000+0xE0000`, relocated `kvs 0x1F8000+0x7000` + `tail` partition, verified UART0 on PA14/PA13 at 115200, encrypted `lamp_*` API actions incl. `lamp_stream_h6072`/`lamp_stream_stop`, `probe_patched_controller: true` + optional on-demand `fast_baud: 460800` + `controller_patch`/`rf_event`/opt-in `microphone` entities, `boot_guard` with `preserve_fallback_on_ota: true`, `lan_api` modes `off`/`stream_only`/`full`, diagnostics, and commented optional standalone `light:` + `switch: gradient:`). Live-verified on H6072 hardware (`6.8 ms` median UDP `devStatus`, instant ESPHome API push, full 2 MiB flash backup, native ESPHome OTA). Guide: [`docs/devices/esphome-lamps.md`](docs/devices/esphome-lamps.md#h6072-build) |
| `esphome/librevee-h60b0.yaml` | ESPHome YAML for the H60B0 Uplighter Wi-Fi module (`model: h60b0`: Uplighter boot order, zones, patched-controller probe, `lamp_stream` API actions, `generic-rtl8720cm-4mb-1712k`, inferred `ota1 0x00C000` / `ota2 0x1DC000` map of `0x1AC000`, `kvs 0x3FB000+0x4000` relocated away from the Matter factory data at `0x3F8000`, UART0 on PA14/PA13). `lan_api` off. Built and packaged only; nothing installed. Guide: [`docs/devices/esphome-lamps.md`](docs/devices/esphome-lamps.md#h60b0-build) |
| `tools/patch_h7131.py` | Reproducible binary patcher turning stock H7131 `1.00.29` into local-control `1.00.30` and re-signing all 4 AmebaZ2 HMAC-SHA256 digests + trailing `sum32` |
| `tools/prepare_esphome_ota.py` | AmebaZ2 OTA image inspector & wireless packager for compiled ESPHome/LibreTiny `.ota.bin` images (serial bump, HMAC-SHA256 signing, trailing `sum32`, slot size check; default slot `0xE0000`, `--slot-size` for other boards, e.g. `0x1AC000` for the H60B0) |
| `tools/ota_and_mqtt_server.py` | Standalone temporary HTTP/HTTPS OTA + MQTT 3.1.1 server used during initial wireless flashing; `--sku` (default `H7131`) selects which lamp or heater is offered the image (H6072 Step 0 test in `docs/devices/esphome-lamps.md`) |
| `tools/controller_backup.py` | Read-only Bluetooth flash (`0x06`) and memory/ROM (`0x08`) backup tool for Freqchip Govee light controllers via an ESPHome Bluetooth proxy (`aioesphomeapi`); hard allow-list blocks all write, erase, transfer, reboot and lamp-control commands; supports both plain (H6072) and encrypted (H60B0) OTA links with double-read verification (`tests/test_controller_backup.py`) |
| `tools/controller_patch_h6072.py` | H6072 lighting controller (`2.04.10`) `BootGuard` (PMU direct-reset WDT, RAM fault catcher, 6-boot Bank B→Bank A rollback) + Patch 2 (`E3`, 132-LED + dual-white PSU-capped `E0`, `E2`/`E1` mic, `E4` fast baud, `E5` RF key push, 1% scene brightness floor) binary patcher (`+1,816 B`, verified in `tests/controller_sim/test_h6072_patch.py` and live on H6072 hardware) |
| `tools/controller_ota_h6072.py` | Safety-first H6072 plain BLE (`fe00`) controller OTA uploader over an ESPHome Bluetooth proxy: defaults to `--dry-run`, enforces `--expect-running-version` + `--expect-target-bank` + BootGuard sector check + 5 s on-chip watchdog guard, zero streaming window retries, and 100% pre-reboot `0x06` read-back verification (`+0x80000` alias for Bank A) before `0x09` (`tests/test_controller_ota_h6072.py`) |
| `tools/h6072_local_ota_bridge.py` | Local Amazon Root CA 1 HTTPS (`:443` registration) + TLS MQTT (`:8883` `channelRollback` with QCloud `CONNECT` trailing-bytes drain) + HTTP (`:80` `wifiCheckVersion` + Range OTA) bridge for H6072 wireless Wi-Fi updates (`tests/test_h6072_ota_bridge.py`) |
| `tools/h6072_ble_provision.py` | Controller BLE `0xA1 0x11` Wi-Fi + custom `baseUrl` provisioning sender over an ESPHome Bluetooth proxy (`AA 01` keep-alive until `EE 11` result; defaults to `--dry-run`) |
| `firmware/` | Stock Wi-Fi images of other Govee devices fetched for study (H6072, H60B0; not committed, see `docs/protocol.md` section 6), reference H7131 OTA images (`H7131_SW1.00.29_OTA.bin` stock rollback image and `H7131_SW1.00.30_LOCAL.bin` patched local image) and the locally built H60B0 files (`librevee-h60b0-esphome.ota.bin`, `H60B0_stock_for_esphome_ota.bin`, Matter-wrapped `*.matter.ota.bin`; all git-ignored `.bin`) plus the Step 0 stock re-install files (`H60B0_stock_reinstall_test.*`, `H6072_stock_reinstall_test.ota.bin`) |
| `tests/` | Unit tests for `custom_components/librevee` (`test_protocol.py`, `test_hub.py`, `test_room_sensor.py`, which runs against a real Home Assistant core, and the lamp tests `test_lamp_frames.py`, `test_lan.py`, `test_lamp.py`, `test_lamp_platform.py`, `test_lamp_card_support.py`, plus `test_ai.py`, `test_ai_api.py` (fake OpenAI server) and `test_palettes.py` (fake palette sources) that use the fake UDP lamp in `fake_lamp.py` / `lamp_harness.py`) and the firmware simulations (`test_firmware_sim.py` builds the real `components/librevee_h7131` source against `tests/firmware/esphome_stub.h` and runs `tests/firmware/sim_h7131.cpp` against a simulated MCU; `test_lamp_core.py` builds `components/librevee_lamp/lamp_core.h` with `tests/firmware/sim_lamp_core.cpp` and checks the UART framing, LAN translation, the H60B0 profile (zones, boot orders) and the `E3` gate for the patched-controller commands against frames the integration produces) |
| `assets/` | Source SVG branding (`icon.svg`, `logo.svg`, `logo-dark.svg`); raster PNGs live under `custom_components/librevee/brand/` |
| `docs/` | Deep technical docs (device research, e.g. the H6072 and H60B0 floor lamps, is under [`docs/devices/`](docs/devices/README.md); the ESPHome lamp firmware design, the H6072 build, the H60B0 build and the H60B0 Matter OTA route are [`docs/devices/esphome-lamps.md`](docs/devices/esphome-lamps.md)): [`architecture.md`](docs/architecture.md), [`lamps.md`](docs/lamps.md), [`protocol.md`](docs/protocol.md), [`esphome.md`](docs/esphome.md) |
| `hacs.json` | Home Assistant Community Store / Marketplace metadata |

## Common Commands

### 1. Run Python Unit Tests & Syntax Checks

```bash
cd /data/home/librevee

# Integration, protocol and firmware-safety tests. Needs `homeassistant` and `pytest`
# installed, plus a C++ compiler (g++, clang++ or `zig c++`) for the firmware simulation.
pytest tests/

# Verify ESPHome component Python files and tools compile cleanly
python3 -m py_compile components/librevee_h7131/*.py components/librevee_lamp/*.py tools/prepare_esphome_ota.py tools/patch_h7131.py

# Run built-in OTA packager self-test & inspect local firmware image
python3 tools/prepare_esphome_ota.py --self-test
python3 tools/prepare_esphome_ota.py firmware/H7131_SW1.00.30_LOCAL.bin
```

### 2. Rebuild Patched-Stock H7131 Firmware (`1.00.29` -> `1.00.30`)

```bash
cd /data/home/librevee
python3 tools/patch_h7131.py \
  --stock firmware/H7131_SW1.00.29_OTA.bin \
  --out firmware/H7131_SW1.00.30_LOCAL.bin \
  --mqtt-host govee-local.nateshome.net \
  --mqtt-port 18883 \
  --ota-url http://govee-local.nateshome.net/ota \
  --serial 10030
```

Custom LAN hostnames or ports work as long as `mqtt_host` and `ota_url` are `<= 46` ASCII characters each (null-terminated inside the 47-byte `.rodata` slots).

### 3. Build & Package ESPHome Firmware for Wireless Flash

1. Copy [`esphome/librevee-h7131.yaml`](esphome/librevee-h7131.yaml) into **ESPHome Device Builder**, set your `name` / `friendly_name`, and click **Install -> Manual download -> Modern/Legacy format** (or compile with `esphome compile esphome/librevee-h7131.yaml`).
2. Take the compiled `firmware.ota1.bin` (or `.ota.bin`) and package it with [`tools/prepare_esphome_ota.py`](tools/prepare_esphome_ota.py):
   ```bash
   python3 tools/prepare_esphome_ota.py path/to/firmware.ota1.bin \
     --out firmware/librevee-h7131-esphome.ota.bin \
     --serial 10040
   ```
3. Serve the packaged image over local OTA once (see [`docs/esphome.md`](docs/esphome.md)). After ESPHome boots, all future firmware and component updates happen directly inside ESPHome Device Builder over native Wi-Fi OTA.

### 4. Release & Home Assistant Marketplace Install

1. Bump `"version"` in `custom_components/librevee/manifest.json` and `CARD_VERSION` in `custom_components/librevee/www/librevee-heater-card.js`.
2. Ensure tests pass (`pytest tests/`, `python3 tools/prepare_esphome_ota.py --self-test`, `python3 -m py_compile ...`).
3. Commit, push `main` to `github.com/nphil/librevee`, and tag a GitHub Release (`vX.Y.Z`).
4. In Home Assistant Marketplace (HACS), add `https://github.com/nphil/librevee` as a custom Integration repository, install **Librevee**, restart Home Assistant, and add **Librevee** under **Settings -> Devices & services**.

## Engineering Rules

- **Multi-device scalability:** Keep device-specific ESPHome code isolated under `components/librevee_<model>/` and `esphome/librevee-<model>.yaml`. Share common local MQTT / OTA / UI plumbing in `custom_components/librevee/`.
- **Govee LAN lamps:**
  1. Every lamp frame is built in `frames.py`, nowhere else; unverified frames (music) stay behind one function and are listed in `docs/lamps.md`.
  2. Restoring saved state, setting up, and reloading never send a command to a lamp. Only user actions do.
  3. Per lamp: at least 150 ms between UDP messages and at most 12 frames per `ptReal`; a queued item may only be replaced by a newer one that fully supersedes it (never drop a zone on/off frame).
  4. The H60B0 reports its state unreliably, so its entities are optimistic ("last set", `assumed_state`); zone switches and zone lights read the same state (`LibreveeLamp.zone_is_on`).
  5. Lamp tests run against `tests/fake_lamp.py` on loopback; never point a test at a real lamp.
- **H7131 MCU safety invariants (non-negotiable):**
  1. Never send `01 00` (OFF) to an MCU that is certainly already off (it restarts the fan cooldown). OFF may only be skipped when a fresh status confirms "not running"; a wrongly skipped OFF is far worse than a redundant one.
  2. Never let an MCU boot target of `0` overwrite ESPHome's restored target temperature. Only the target is restored at boot; mode and action always come from the MCU.
  3. Enforce `control_inhibited = (F2[13] & 0x1D) != 0` (Overheat `0x01` | Tip-Over `0x04` | NTC Fault `0x08` | Safety Guard `0x10`) and refuse heating commands while active, when requested and again when a queued frame is about to be sent.
  4. Report `F2[13] & 0x02` (`auto_shutdown_24h`) separately — do NOT block an explicit user restart (matches stock firmware).
  5. Treat `F2[13] & 0x80` as a `panel_interaction` event, never as a fault.
  6. Always enforce `>= 150 ms` spacing between UART TX frames and a `10 s` partial-tail reset on RX.
  7. Never fire-and-forget a safety command. Power OFF stays pending (blocking all heat) and is repeated until the MCU reports "not running"; the Auto heat gear is reconciled against the gear the MCU reports; a requested mode is re-sent until reported. OFF and "stop heating" (`09 00`) bypass the TX queue.
  8. Heat needs a fresh status frame (`F1`/`F2` within the MCU timeout; other traffic does not count). Without one: refuse power-on and heat modes, send `09 00` blind, still send a requested OFF.
  9. Auto must fail to gear `0`: no fresh onboard temperature (even with an external sensor), onboard `>= target + 8 °C`, safety fault, or pending OFF. An external room sensor is ignored until it reports again when Home Assistant is disconnected or it stayed silent during 30 min of continuous heating; the integration therefore forwards only real changes of the linked room sensor, never a keep-alive.
  10. Overheat or tip-over while running also switches the heater off; nothing turns it back on by itself. `on_shutdown` (reboot, and `ota.on_begin` in the YAML before a firmware transfer blocks the loop) delivers a pending OFF and never leaves an Auto heat gear latched. Nothing at boot may change the heater's state except cutting a leftover Auto gear.
  11. Every change to `components/librevee_h7131` must keep `pytest tests/test_firmware_sim.py` green, add a scenario for any new heat-related path, and compile with `esphome compile` before release.
  12. Never send an `F2` frame to the MCU. A zero-length `F2` is not an acknowledgement: it switches the heater off (found on hardware 2026-12-14; it made the heater go off seconds after every power-on).
  13. Send `09 00` before every power ON, and give no Auto heat gear while another mode is requested but not confirmed: the MCU keeps its last Auto gear while off and wakes up in the mode it was last used in.
  14. The simulated MCU in `tests/firmware/` must behave like the real one. When the heater shows behaviour the simulation lacks, add it to the simulation first (see "Observed on the Real Heater" in `docs/protocol.md`).
- **H6072 lamp firmware (`components/librevee_lamp`, live-verified on H6072 hardware):** keep `pytest tests/test_lamp_core.py tests/test_esphome_lamp_transport.py` green and compile `esphome/librevee-h6072.yaml` (both default and standalone `light:` enabled) plus `esphome/librevee-h60b0.yaml` before any release. Stage 1 sends the controller only the documented boot reads/replies (`81`, `82`, `A8`, answers to `C8`/`CA`/`CC`/`CE`/`CF`/`13`); provisioning, reset, upload and cloud requests are never acknowledged; no wake GPIO is ever driven; payloads are never logged unless `log_payloads` is set for a bench capture. `lan_api` defaults to `off` (`stream_only` allows UDP discovery/status/Razer while rejecting unauthenticated UDP writes; `full` enables full Govee LAN compatibility) and uses LwIP `socket_loop_monitored` for fast wake; every write is range-checked before it becomes a controller frame. Details: [`docs/devices/esphome-lamps.md`](docs/devices/esphome-lamps.md#h6072-build).
- **H60B0 firmware (`esphome/librevee-h60b0.yaml`, `model: h60b0`, built, not installed):** keep `pytest tests/test_lamp_core.py` green and compile both yamls before any release. The Uplighter profile (2700–6500 K, ≤ 9 razer points, own boot order, zones with the two-of-three rule) is in `lamp_core.h`. **Never send an `E0`–`E7` command to a controller that has not answered `E3` with protocol ≥ 2** (`PatchGate`; every `E` builder refuses otherwise; only the empty `E3` probe goes out, and only with `probe_patched_controller`); direct frames stay ≤ 50 per second with a lease ≤ the controller's cap and end with a lease-0 frame; the microphone is asked for only while its switch is on. `lan_api` is off in the yaml until the boot order has been seen on a lamp. Never move its `kvs` onto `0x3F8000–0x3FFFFF` as LibreTiny's board default does (Matter factory data and GID copies live there); never use ESPHome's own OTA on it until the declared `ota1`/`ota2` addresses have been checked against the partition table in a flash backup. A Matter wrapper needs the lamp's real VID/PID (read from the commissioned node); never serve the `PLACEHOLDER` file. Build, entities and open questions: [`docs/devices/esphome-lamps.md`](docs/devices/esphome-lamps.md#h60b0-build); route, gates and rollback: [`docs/devices/esphome-lamps.md`](docs/devices/esphome-lamps.md#h60b0-matter-ota-route).
- **Boot guard (`boot_guard:` in `librevee_lamp`, enabled by default in `esphome/librevee-h6072.yaml`, default OFF in `esphome/librevee-h60b0.yaml`):** during normal boots it writes only inside the running OTA slot by clearing bits: its boot-log sector (the slot's last 4 KB) and the one image-type byte at slot `+0xE8`. When `preserve_fallback_on_ota: true` is set, on `OTA_COMPLETED` (after verifying ROM boot-table geometry, serial-selecting bootloader, and `new_serial > current_serial`) it calls `lt_ota_image_revalidate(loaded)` on the *just-replaced* slot's header sector so A/B rollback survives across future ESPHome OTAs. Never touches low flash, boot/calibration area, kvs or anything at or above `0x3AC000` (H60B0). It must do nothing (status `INERT`) whenever the ROM boot table, the YAML slot offsets, the update window and the image layout do not all agree, or when the other slot is not a valid fallback. Keep `max_failed_boots` above ESPHome safe mode's 10. Changes to it need the fake-flash tests in `tests/test_lamp_core.py` (every write is checked for stray bytes, bit-clear only, and power loss at each write). Do not enable it on an unverified board (such as H60B0) without the owner's approval and the checks in `docs/devices/esphome-lamps.md` ("Boot guard").
- **Patched-stock (MQTT) heat rules:** assume Auto Stop is on until the heater reports otherwise; never let a target-temperature or Auto Stop change start heating from fan-only mode; entities stay unavailable after a reconnect until the heater reports again.
- **AmebaZ2 OTA invariants:**
  1. Never exceed `0xE0000` (917,504 bytes) for an H7131 OTA slot (`OTA1 = 0x00C000+0xE0000`, `OTA2 = 0x0EC000+0xE0000`). The packager's limit stays `0xE0000` unless another board passes `--slot-size` explicitly (H60B0: `0x1AC000`).
  2. Always recompute `ota_signature` (`0x0000..0x0020`) **before** sub-image 0's HMAC (`0x0000..hash0`), because sub-image 0 hashes over the key block.
  3. Always verify the trailing 4-byte LE additive checksum (`sum(buf[:-4]) & 0xFFFFFFFF`) for Govee's `HAL_Ota_DoChecksum`.
- **ESPHome 2026.11+ APIs:** Use `ClimateTraits::add_feature_flags(...)` (not removed `set_supports_*` shims), `event.new_event(..., event_types=...)`, and `logger: baud_rate: 0` on RTL8720CF so logs never corrupt UART0 (`PA14`/`PA13`).
- **Keep docs current:** Any protocol, entity, wiring, or workflow change must update `README.md`, `AGENTS.md`, and the matching `docs/*.md` file in the same change.
