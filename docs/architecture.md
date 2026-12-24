# Librevee Architecture

Librevee is designed as an extensible **multi-device local Govee platform** for Home Assistant. The **Govee H7131 Smart Space Heater** is the first supported appliance, and every layer of the repository is structured so additional Govee Wi-Fi devices (floor lamps, ambient lights, fans, air purifiers, and other heaters) plug in without rewriting shared infrastructure.

```
/data/home/librevee/
├── custom_components/librevee/        # HA integration: heater hub plus independent per-lamp LAN entries
│   ├── www/librevee-heater-card.js    # Discovers MQTT or ESPHome entities
│   └── www/librevee-light-card.js     # Local lamp controls, effects and previews
├── components/                       # librevee_h7131 and shared live-verified librevee_lamp
├── esphome/librevee-<model>.yaml      # Ready-to-use ESPHome Device Builder YAML per model
├── tools/                             # Reproducible firmware patchers, AmebaZ2 OTA packager, BLE/Wi-Fi bridges
└── firmware/                          # Reference stock rollback and patched-stock OTA binaries
```

---

## Lamp Platform (Stock LAN + Dual-Chip Custom Firmware)

The [lamp integration](lamps.md) supports both **stock Govee LAN control** (UDP `:4003`/`:4002`, zero flashing required) and **encrypted ESPHome transport** (`esphome_transport.py`, Noise-encrypted TCP `:6053` + fast UDP `:4003` streaming bypass) on the **H6072 Lyra** and **H60B0 Uplighter**. For the full 4-chip hardware map (Realtek Wi-Fi ESPHome + Freqchip FR801xH `BootGuard + Patch 2` lighting controllers), `E0`–`E7` wire protocol, A/B rollback design, wireless flashers, and code map, see the [**Lamp Firmware & Platform Architecture Guide**](devices/lamp-firmware-architecture.md) and the [lighting handoff](HANDOFF.md). A LAN-only model (such as the experimental H6095) does not need a new ESPHome component, firmware packager, or heater hub entry.

## Two Local Firmware Paths for the H7131

Every H7131 can run on one of two completely cloud-free firmware stacks, and you can transition wirelessly from **Option A** to **Option B** with zero disassembly.

### Option A: Patched-Stock Local MQTT (`1.00.30`)

```
H7131 (RTL8720CF, SW 1.00.30)
   ├── Plain TCP MQTT 3.1.1 ──► govee-local.nateshome.net:18883 ──► HA Librevee Hub
   └── HTTP POST /ota       ──► http://govee-local.nateshome.net/ota ──► HA Librevee OTA View
                                                                          │
                                                                          ▼
                                                              Home Assistant Entities
                                                              (climate, switch, light,
                                                               sensor, binary_sensor)
                                                                          │
                                                                          ▼
                                                              custom:librevee-heater-card
```

1. **Minimal binary patch (`tools/patch_h7131.py`):** Applies 7 surgical patches to stock `1.00.29` (bumps `ImageHeader.serial` to `10030`, disables TLS on Tencent qcloud MQTT, redirects MQTT host/port to `govee-local.nateshome.net:18883`, and redirects OTA checks to `http://govee-local.nateshome.net/ota`), then re-signs all 4 AmebaZ2 HMAC-SHA256 digests and Govee's trailing `sum32`.
2. **In-process HA MQTT broker (`custom_components/librevee/hub.py`):** Runs inside Home Assistant on TCP `:18883` with zero external broker dependencies. It transparently handles Tencent qcloud's 12-byte `CONNECT` remaining-length under-count quirk, extracts each heater's topic hash (`GD/<hash>` command topic, `GA/<hash>` telemetry topic), and translates `0x33`/`0x3A`/`0xAA` 20-byte `ptReal` frames into native Home Assistant entities. Entities are unavailable until the heater has reported in its current session, so a reconnect never shows (or acts on) stale state. Commands that would start heating by surprise are refused: the stock protocol only carries the target temperature and Auto Stop inside an Auto-mode command, so changing either while the heater runs fan-only raises an error instead (Auto Stop also while it runs Low/Medium/High), and Auto Stop is assumed on until the heater reports otherwise. The broker has **no passwords** and the heater id is public on the LAN, so it is hardened only partly: a live session (the heater spoke within the last 150 s, the same limit as the client timeout) is refused to a client from a different IP address, while the same address reconnects as before; at most **16** devices (id length ≤ 64) are tracked, so a LAN host cannot create unlimited entities; `POST /ota` accepts a body of at most 16 KiB (`413` above). An attacker who connects first, or after 150 s of heater silence, is still accepted: keep the broker port on your trusted LAN.
3. **In-process HA `/ota` endpoint (`LibreveeOtaView` & `LibreveeOtaFileView`):** Answers `POST /ota` with `needUpdate: false` during normal operation so the heater never reaches Govee cloud servers. When you stage a local firmware (such as an ESPHome `.ota.bin` or a stock rollback image), `/ota` and `/ota/firmware/{filename}` serve it cleanly with HTTP `Range` support.

### Option B: Full Open-Source ESPHome (`librevee_h7131`)

```
H7131 (RTL8720CF, ESPHome + LibreTiny)
   ├── UART0 (PA14 TX / PA13 RX, 9600 8N1) ◄──► H7131 Control MCU (55 10 / AA 10 protocol)
   ├── Hardware PWM 25 kHz (PA2/PA11/PA3)  ───► Built-in RGB Night Light
   └── Native Encrypted ESPHome API        ◄──► Home Assistant ESPHome Integration
                                                       │
                                                       ▼
                                           Home Assistant Entities
                                           (climate, switches, shutdown_timer,
                                            sensors, fault flags, events, light)
                                                       │
                                                       ▼
                                           custom:librevee-heater-card
```

1. **Direct MCU control:** `components/librevee_h7131` speaks the native `55 10`/`AA 10` serial protocol directly to the heater's safety/power MCU, unlocking hardware capabilities hidden by Govee's cloud layer:
   - Bidirectional shutdown timer (`0..1440` min) and 24-hour auto-shutdown cutoff remaining.
   - Night mode (the `Display Sleep` switch): panel, Wi-Fi light and night light dark until any button is pressed; temporary-awake detection and derived `Display` active sensor.
   - Granular safety fault flags (`overheat`, `tip_over`, `sensor_fault`, `auto_shutdown_24h`, `safety_guard_flag`) plus derived `control_inhibited` interlock (`0x1D`).
   - The light button's single, double and triple press, handled on the heater itself (night light, next look, night mode), and `light_button` / `panel_interaction` events for Home Assistant.
   - Staged Auto heat output (`0x09`) driven by the room temperature sensor chosen in the card settings, which the integration forwards through the `set_room_temperature` ESPHome action (`custom_components/librevee/room_sensor.py`), with automatic fallback to the onboard NTC thermistor.
   - Fail-safe command handling (confirmed power OFF, status-freshness and temperature-validity checks); see [`esphome.md`](esphome.md#safety-behavior).
2. **Wireless transition via AmebaZ2 dual-slot OTA:** Because the RTL8720CF keeps two equal 896 KiB slots (`OTA1` at `0x00C000`, `OTA2` at `0x0EC000`), `tools/prepare_esphome_ota.py` stamps `ImageHeader.serial = 10040` (`> 10030`), re-signs the AmebaZ2 HMAC-SHA256 chain, and appends Govee's trailing `sum32`. The existing firmware downloads ESPHome into the inactive slot, verifies all checksums, and reboots directly into ESPHome.
3. **Zero-maintenance future updates:** Once ESPHome is running, `esphome/librevee-h7131.yaml` uses `external_components` (`https://github.com/nphil/librevee@main`) and native `ota: platform: esphome`. All future framework and component updates happen wirelessly inside **ESPHome Device Builder**.

---

## Govee LAN Lamps (H6072, H60B0, H6095)

Lamps use a third path that needs no firmware change: Govee's LAN API over UDP, one config entry per lamp, handled by the same `librevee` integration.

```
HA (LibreveeLamp) ──UDP 4003 (JSON: turn / brightness / colorwc / ptReal)──► lamp
        ▲   ◄── UDP 4002 (scan and devStatus replies) ── lamp
        └── multicast 239.255.255.250:4001 scan (+ unicast to known IPs)
```

`lan.py` owns the sockets and the per-lamp paced queue; `frames.py` builds the 20-byte `ptReal` frames; `lamp.py` holds the last-set state model and every command; entity platforms are thin readers of that model (`lamp_entity.py` base). `entry.runtime_data` is a `LibreveeLamp` for lamp entries (a `LibreveeHub` for the heater entry), and each platform branches on that. See [`lamps.md`](lamps.md).

The integration has three kinds of config entry: the heater hub, one entry per lamp, and an optional singleton "Librevee AI" (`data: {ai: true}`, settings in options). Two objects exist from `async_setup` whatever entries are present: `AiManager` (`hass.data["librevee_ai"]`) and `PaletteManager` (`hass.data["librevee_palettes"]`); they back the `librevee/ai/*` and `librevee/palettes/*` WebSocket commands and render through the lamp's own commands and `frames.py`. Each `LibreveeLamp` owns a `LampPreview` (`preview.py`): a preview snapshots the lamp's state, plays an item and reverts on a Home Assistant timer, on stop, or at shutdown; every manual lamp command ends it without reverting. `effects/` holds the effect codec, the approximate drawing of effects and the `librevee/effects/frames` and `librevee/preview/*` commands. See [`ai-effects.md`](ai-effects.md) and [`palette-sources.md`](palette-sources.md). Every `librevee/*` WebSocket command checks the calling user's permission on the lamp's light entity (read for `ai/themes`, `effects/frames`, `stream/sync_status`; control for everything that changes a lamp, including `preview/*`, `stream/*`, `ai/apply|save|revert`, and the lamps named in a palette apply) and answers `unauthorized` otherwise; the sync services check the same. The WLED palette list (a few hundred kB) is read in chunks up to a 2 MB cap. A photo used for colours (`ai/generate` with an image) is refused before decoding above 8 MiB or above 24 megapixels (header width × height).

---

## Dual-Backend Card Auto-Discovery

The Librevee integration registers `/librevee/librevee-heater-card.js` automatically in Home Assistant's Lovelace storage resources (version-busted with `?v=<manifest version>`).

`custom:librevee-heater-card` (version `1.0.0`, one-screen layout with the settings behind a gear; optional `thermostat:` block linking your own Auto/On/Off `input_select` and target `input_number`, see the README) only needs a single `entity: climate.<heater>` entry. Its layout and the thermostat link are checked with the harness in `tests/card_harness/` (`heater.html`, `qa-heater.mjs`). At render time it inspects the Home Assistant entity registry / sibling entity IDs sharing the same device and automatically binds every available feature:

| Role | Option A (Patched Stock MQTT) | Option B (ESPHome `librevee_h7131`) |
| --- | --- | --- |
| Primary thermostat | `climate.<heater>` | `climate.<heater>` |
| Temperature | `sensor.<heater>_temperature` | `sensor.<heater>_temperature` |
| Oscillation | `switch.<heater>_oscillation` | `switch.<heater>_oscillation` |
| Child Lock | `switch.<heater>_child_lock` | `switch.<heater>_child_lock` |
| Auto Stop | `switch.<heater>_auto_stop` | *(handled natively by Auto controller)* |
| Display Sleep | *(not exposed on stock MQTT)* | `switch.<heater>_display_sleep` |
| Display Active | *(inferred)* | `binary_sensor.<heater>_display` |
| RGB Night Light | `light.<heater>_night_light` | `light.<heater>_night_light` |
| Shutdown Timer | *(not exposed on stock MQTT)* | `number.<heater>_shutdown_timer` |
| 24h Cutoff Remaining | *(not exposed on stock MQTT)* | `sensor.<heater>_24h_cutoff_remaining` |
| Safety Faults & Interlock | *(not exposed on stock MQTT)* | `overheat`, `tip_over`, `sensor_fault`, `24h_auto_shutdown`, `control_inhibited` |
| Connectivity | `binary_sensor.<heater>_connected` | `binary_sensor.<heater>_mcu_connected` |
| Firmware Version | `sensor.<heater>_firmware_version` | `text_sensor.<heater>_mcu_firmware_version` |

Migrating a heater from Option A to Option B requires **no dashboard rewrite** — point the card at the new ESPHome climate entity (or reuse the same entity ID) and the extra ESPHome controls appear automatically.

---

## Multi-Device Extension Pattern

To add a new Govee appliance (for example, a floor lamp `H6076` or fan `H7102`):

1. **ESPHome component:** Add `components/librevee_<model>/` and `esphome/librevee-<model>.yaml` following `components/librevee_h7131/`.
2. **Firmware tooling:** Add any model-specific patch script under `tools/` reusing the shared AmebaZ2 HMAC/checksum helpers in `tools/prepare_esphome_ota.py` (or the chip family's equivalent).
3. **Home Assistant integration:** For a LAN-API device like the lamps, add a `LampModel` in `models.py`, any new frame builders in `frames.py`, and tests against `tests/fake_lamp.py`. Otherwise add the SKU's `0x33`/`0x3A`/`0xAA` frame definitions to `custom_components/librevee/protocol.py` and dispatch by `device.sku` in `custom_components/librevee/` platforms — the shared local MQTT broker (`:18883`) and `/ota` server already support multiple simultaneous devices.
4. **Lucent card:** Drop additional cards alongside `librevee-heater-card.js` in `custom_components/librevee/www/` and register them in `custom_components/librevee/__init__.py`.

---

## Post-Flash Cleanup Checklist

Temporary flashing uses a local DNS override (`app.govee.com` / `device.govee.com`) and `tools/ota_and_mqtt_server.py`. Always verify every item below once your heater is online in Home Assistant:

- [ ] `tools/ota_and_mqtt_server.py` is stopped and not left running in the background.
- [ ] Temporary DNS overrides for `app.govee.com` and `device.govee.com` are deleted from your router.
- [ ] `app.govee.com` resolves normally to public internet again.
- [ ] For **Option A**, only the permanent internal DNS record (`govee-local.nateshome.net` -> Home Assistant IP) remains.
- [ ] For **Option B**, even `govee-local.nateshome.net` is no longer needed once no patched-stock devices remain on your LAN.
