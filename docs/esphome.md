# Librevee ESPHome Guide (Govee H7131)

This guide walks through compiling [`esphome/librevee-h7131.yaml`](../esphome/librevee-h7131.yaml) in **ESPHome Device Builder**, packaging the compiled binary with [`tools/prepare_esphome_ota.py`](../tools/prepare_esphome_ota.py), flashing your Govee H7131 **wirelessly with zero disassembly**, and keeping it updated over Wi-Fi afterwards.

> Both floor lamps have their own live-verified ESPHome builds using the `librevee_lamp` component: **H6072 Lyra** ([`esphome/librevee-h6072.yaml`](../esphome/librevee-h6072.yaml), `0xE0000` slots) and **H60B0 Uplighter** ([`esphome/librevee-h60b0.yaml`](../esphome/librevee-h60b0.yaml), `model: h60b0`, verified `0x1D0000` slots, `--slot-size 0x1D0000`). See [`docs/devices/esphome-lamps.md`](devices/esphome-lamps.md) for the lamp builds, flash maps, local OTA bridges, and A/B rollback details.

---

## 1. Compile in ESPHome Device Builder

1. Open **ESPHome Device Builder** in Home Assistant and click **+ New Device -> Continue -> Skip this step**.
2. Name the device (e.g. `librevee-h7131`), choose any board temporarily, then click **Edit** and replace the entire YAML with [`esphome/librevee-h7131.yaml`](../esphome/librevee-h7131.yaml).
3. Adjust the top `substitutions:` block if you want a custom device name or friendly name:
   ```yaml
   substitutions:
     name: librevee-h7131
     friendly_name: "Space Heater"
   ```
   Make sure `wifi_ssid`, `wifi_password` and `api_encryption_key` exist in your ESPHome `secrets.yaml` (generate a key with `openssl rand -base64 32`). The key encrypts both the Home Assistant API and wireless firmware updates, so nobody else on your network can switch the heater on or reflash it. The **H7131** YAML still ships an **open** fallback hotspot (no password) as the emergency way back in; anyone in range can join it and open the captive portal while the heater has lost your Wi-Fi. This is unchanged and flagged: add `password: !secret fallback_ap_password` under `ap:` if you want it protected.
4. *(Optional, after install)* To make Auto regulate to a room temperature sensor in Home Assistant instead of the heater's own sensor (which reads several degrees warm while heating), pick it under **Room temperature sensor** in the Librevee card's settings. See [Room temperature sensor](#room-temperature-sensor).
5. Click **Install -> Manual download** and download **Application Image** (`image_firmware_is.0x00C000.bin`).
   - On LibreTiny `1.14.0` + ESPHome `2026.11.3`, `image_firmware_is.0x00C000.bin` is **already** a complete AmebaZ2 OTA image signed with the public default HMAC-SHA256 key, trailing `sum32` checksum, and a LibreTiny timestamp serial (`> 10030`). Run `tools/prepare_esphome_ota.py` on it to verify all hashes/size/checksum (and extract `md5[8:24]`).

> **Flash map & UART0 pin-mux note (hardware-verified):** `esphome/librevee-h7131.yaml` overrides `board_flash.ota1: "0x00C000+0xE0000"`, `board_flash.ota2: "0x0EC000+0xE0000"`, and sets `build_flags: ["-DPIN_SERIAL0_TX=14u", "-DPIN_SERIAL0_RX=13u"]`. On `generic-rtl8720cf-2mb-896k`, UART0 has two alternate pin pairs (`PA11/PA12` and `PA14/PA13`), so LibreTiny leaves `PIN_SERIAL0_TX`/`PIN_SERIAL0_RX` unbound unless explicitly set; without those flags, ESPHome's UART component fails with `SoftwareSerial is not implemented for this chip`.

---

## 2. Package the Compiled Binary for Wireless Govee OTA

A fresh LibreTiny `.ota1.bin` needs three adjustments before Govee's OTA downloader and AmebaZ2 dual-slot bootloader will accept it:

1. **Slot size check:** Must fit within `0xE0000` (917,504 bytes) including Govee's 4-byte trailing checksum.
2. **Serial bump (`0x00F4`):** Must exceed the currently installed slot's `ImageHeader.serial` (`10029` on stock `1.00.29`, `10030` on patched stock `1.00.30`). Default target is `10040` (`1.00.40`).
3. **Signatures & checksum:** Recomputes `ota_signature` and every sub-image's HMAC-SHA256 using the public Realtek AmebaZ2 key, then attaches the trailing 4-byte LE additive checksum (`HAL_Ota_DoChecksum`).

Run [`tools/prepare_esphome_ota.py`](../tools/prepare_esphome_ota.py):

```bash
cd /data/home/librevee
python3 tools/prepare_esphome_ota.py path/to/firmware.ota1.bin \
  --out firmware/librevee-h7131-esphome.ota.bin \
  --serial 10040
```

Expected output confirms every check passed:

```text
Image: firmware/librevee-h7131-esphome.ota.bin
  Size:              ... bytes / 0x0E0000 -> OK (... bytes free)
  ImageHeader.serial:10040 (0x00002738, Govee ver 1.00.40)
  ota_signature:     OK
  Sub-images (...):  ... -> OK
  Trailing sum32:    present ... -> OK
  Govee OTA md5[8:24]: <16-hex-chars>
  Govee OTA ready:   YES
```

You can also inspect any existing `.bin` without modifying it by omitting `--out`:

```bash
python3 tools/prepare_esphome_ota.py firmware/H7131_SW1.00.30_LOCAL.bin
```

---

## 3. Flash Wirelessly (Zero Disassembly)

### Path A: Upgrading from Patched Stock (`1.00.30`)

Your heater already polls `http://govee-local.nateshome.net/ota` at boot — no `app.govee.com` override is needed!

1. Temporarily point `govee-local.nateshome.net` to the LAN IP of the machine running the flasher (e.g. `192.168.1.75`) — or stage the image directly via Librevee's `/ota` endpoint.
2. Start `tools/ota_and_mqtt_server.py` (`--bind-ip` is required: the LAN IPv4 of the machine running it; there is no default) offering `1.00.40` specifically to `1.00.30`:
   ```bash
   python3 tools/ota_and_mqtt_server.py \
     --bind-ip 192.168.1.75 \
     --fw firmware/librevee-h7131-esphome.ota.bin \
     --require-soft 1.00.30 \
     --version-soft 1.00.40
   ```
3. Power-cycle the heater (unplug 5 seconds, plug back in).
4. Wait ~15–20 seconds for `OTA DOWNLOAD COMPLETE` and reboot. The top-panel Wi-Fi LED turns solid ON as ESPHome connects to Wi-Fi.
5. Stop the flasher and restore `govee-local.nateshome.net` (or remove it if you have no remaining patched-stock heaters).

### Path B: Flashing Directly from Stock (`1.00.29`)

1. Start `tools/ota_and_mqtt_server.py --bind-ip <LAN_IP> --fw firmware/librevee-h7131-esphome.ota.bin`.
2. Add a **temporary** DNS override on your router pointing `app.govee.com` (and `device.govee.com` if needed) to `<LAN_IP>`.
3. Power-cycle the heater and watch for `OTA DOWNLOAD COMPLETE`.
4. **Immediately** stop the flasher and delete the temporary `app.govee.com` / `device.govee.com` DNS overrides!

### Adopt in Home Assistant

Home Assistant auto-discovers the ESPHome device within seconds:

1. Go to **Settings -> Devices & services -> Discovered -> ESPHome -> Configure**.
2. Assign the device to its room/area.
3. Add or point `custom:librevee-heater-card` at `climate.<your_heater>` — every ESPHome entity is auto-discovered automatically. The card (`1.0.0`) is one screen: heater drawing and room temperature, status line, run mode or power row, a "Keep room at" stepper, heat level, an "On today" bar and tiles for Swing, Night light, Child lock and Timer; the gear opens one settings sheet (heater, safety checks, room sensor, connection). An optional `thermostat:` block links an `input_select` (Auto / On / Off) and an `input_number` (target) that your own room-thermostat automation uses; see the README. Layout checks: `tests/card_harness/heater.html` with `node tests/card_harness/qa-heater.mjs`.

---

### Room temperature sensor

The heater's own sensor sits in its warm air and reads about 5 °F above the room while heating, so Auto stops early. Any Home Assistant temperature sensor can stand in for it:

1. The YAML defines an API action, `set_room_temperature` (°C, `NaN` = none), and a `Room Temperature` template sensor that holds the last value; the climate uses it as `external_temperature_sensor`.
2. In the Librevee card's settings, **Room temperature sensor** links a Home Assistant sensor to the heater. The link is a heater setting kept by the Librevee integration (`.storage/librevee.room_sensors`, WebSocket commands `librevee/room_sensor/get` and `librevee/room_sensor/set`, admin only), not card config: it applies at once, on every dashboard.
3. The integration (`custom_components/librevee/room_sensor.py`) sends every new reading of that sensor, converted to °C, and sends it again whenever the heater reconnects. An unavailable reading, or removing the link, sends `NaN`, and the heater goes back to its own sensor. There is no keep-alive, so the firmware can still notice a sensor that stopped reporting.

The firmware's own rules still apply (see [Safety behavior](#safety-behavior)): the room value is ignored while Home Assistant is not connected or after 30 min of heating without a new reading, and the onboard sensor still cuts heat at target + 8 °C. Only heaters running this ESPHome firmware can use a room sensor; the stock Govee firmware always uses its own.

## 4. Future ESPHome & Librevee Updates

Once ESPHome is running on the H7131, you **never** need `prepare_esphome_ota.py` or temporary DNS again:

- `esphome/librevee-h7131.yaml` loads `librevee_h7131` via `external_components` from `https://github.com/nphil/librevee` (`ref: main`, `refresh: 1d`). For a heater in daily use, pin `ref:` to a heater release tag (for example `heater-fw-2026.12.24d`) instead: the heater then only runs firmware that was released on purpose, and changing the tag forces a fresh download (with `ref: main` a rebuild within a day can silently reuse the cached older component).
- `api: reboot_timeout: 0s`: ESPHome's default restarts the device every 15 minutes while no Home Assistant client is connected. On the heater each such restart pauses Auto heat for about a minute (the Auto gear is cut at shutdown and at boot); manual modes are not changed. With `0s` the heater keeps running on its own sensor during a Home Assistant or router outage (a fixed heat level goes on in Auto after 10 min, see [Safety behavior](#safety-behavior)). The `Uptime` diagnostic sensor shows any unexpected restart.
- Serial receive hardening: the heater YAML sets `rx_buffer_size: 1024` under `uart:` **and** the build flag `-DLT_SERIAL_BUFFER_SIZE=1024` (both are needed: the first sizes ESPHome's ring, the second the LibreTiny serial ring that the hardware interrupt fills), and the component reads the ring under an `InterruptLock`. Keep all of them in your own Device Builder copy, otherwise a main-loop stall of ~270 ms can drop heater frames, including a fault report.
- `wifi: power_save_mode: none` is explicit in the YAML; keep it in your copy.
- `librevee_ip_guard:` (list it under `external_components: components:` too) gives up an address another computer also uses, keeps the heater findable over mDNS, and ends the wait for a router that is still booting after 8 s. Without it that wait restarts the heater's Wi-Fi chip every 10 s, and after ten such restarts ESPHome's safe mode runs without the heater component. During the 8 s the main loop stands still: the heater keeps its state, its panel buttons work, and a pending OFF is repeated right after. Details: [network guard](devices/esphome-lamps.md#network-guard-librevee_ip_guard).
- Native `ota: - platform: esphome` writes updates directly to the inactive RTL8720CF slot (`OTA1` ↔ `OTA2`) over Wi-Fi.
- Click **Update -> Wirelessly** in **ESPHome Device Builder** whenever a new ESPHome or Librevee release arrives, with the heater off.
- Heaters running ESPHome do not use the Librevee hub's local MQTT broker or `/ota` route: switch both off in the Librevee hub options (they are on by default, for heaters on patched stock firmware).

---

## 5. Complete Hardware & Entity Feature Matrix

### Climate (`climate.<name>`)

| Capability | Behavior |
| --- | --- |
| Modes | `off`, `heat` (manual Low/Med/High), `heat_cool` (Auto thermostat), `fan_only` |
| Fan Modes | `low` (MCU mode 1), `medium` (mode 2), `high` (mode 3), `auto` (mode 5). Selecting a fan mode also powers the heater on. Changing only the target temperature or swing never does. |
| Swing Modes | `off`, `horizontal` (oscillation) |
| Target Temp | `5.0–30.0 °C` (`41–86 °F`), `0.5 °C` step, restored across reboots (ignores MCU boot-zero `0`). Mode and action are never restored: they always come from the MCU. |
| Temperature Source | The room sensor chosen in the card settings (see [Room temperature sensor](#room-temperature-sensor)), otherwise the onboard NTC thermistor. `current_temperature` is the one Auto uses. |
| Action Reporting | `off`, `fan`, `heating`, `idle` |

### Staged Auto Mode Controller (`CMD 0x09`)

When running in `heat_cool` (Auto) mode, `librevee_h7131` modulates the MCU's 4-step heat output (`0`=idle, `1`=Low, `2`=Medium, `3`=High) based on `delta = target_c - effective_temp_c`:

| Profile (`auto_response_profile`) | Low (`1`) | Medium (`2`) | High (`3`) |
| --- | --- | --- | --- |
| `gentle` | `>= +hysteresis` | `>= +1.2 °C` | `>= +2.5 °C` |
| `balanced` *(default)* | `>= +hysteresis` | `>= +0.8 °C` | `>= +1.8 °C` |
| `fast` | `>= +hysteresis` | `>= +0.4 °C` | `>= +1.0 °C` |

- Default `auto_hysteresis`: `0.5 °C` (stops heating once `delta <= -hysteresis / 2`).
- Default `auto_stage_hold`: `30s` minimum dwell before a heat gear is raised or changed (prevents relay/PTC chatter). Stopping (gear `0`) is never delayed.
- The controller compares the gear it wants with the gear the MCU reports every 2 s and re-sends until they match, so a lost frame cannot leave a heat gear running.

### Safety behavior

The control MCU keeps its own hardware protections (thermal cutoff, tip-over switch, 24 h shutdown). On top of that, `librevee_h7131` is built so that every failure ends with less heat, never more:

| Situation | What the firmware does |
| --- | --- |
| Power OFF requested | OFF goes out ahead of everything else, cancels queued power-on / mode / gear frames, blocks all heat while pending, and is repeated on a timer (1 s apart, then 5 s, up to 6 times; a new OFF request starts over) until the MCU confirms "not running" with its echo of the OFF or a status frame that is newer than the OFF. It is skipped only when a fresh status confirms the heater is already off (a repeated OFF restarts the fan cooldown). Right after an ON was sent, "not running" is not trusted until the heater has had time to start. |
| No status frame (`F1`/`F2`) for 3× `status_interval` (min 15 s), or none yet since boot | Power-on and heat modes are refused, "stop heating" (`09 00`) is sent blind, and an OFF request is still sent. Heartbeat or temperature replies alone do not count as status. |
| Safety fault (`F2[13] & 0x1D`) | Power-on, heat modes and Auto heat gears are refused, also for frames that were already queued. |
| Overheat or tip-over while running | The heater is also switched off and stays off until someone turns it on again. |
| Auto: onboard temperature missing or older than the MCU timeout | Gear `0`, even when an external room sensor is configured. |
| Auto: onboard sensor `>= target + 8 °C` | Gear `0`, whatever the external room sensor says (wrong or misplaced sensor). |
| Auto: external room sensor with Home Assistant disconnected, or silent while asking for heat for 30 min (pauses forced by the `+ 8 °C` limit count) | The room sensor is ignored until it reports a new value; the onboard sensor regulates meanwhile. |
| Low, Medium or High while Home Assistant has been disconnected for 10 min | The heater goes on in Auto: it holds its own target on its own sensor instead of heating without a thermostat until the 24 h cut-off. It stays in Auto afterwards. A level chosen at the panel during the outage, fan-only and off are left alone. |
| Requested mode not shown by a status frame that arrived after the mode frame | The mode frame is re-sent up to 3 times within a few seconds; a repeat is dropped as soon as a key is pressed at the panel or the status goes stale. Fan-only can always be selected on a running heater, also during a fault. |
| Reboot or firmware update (OTA, restart, safe mode) | Before a firmware transfer starts (`ota.on_begin` in the YAML) and again before the reboot, a power OFF that is not confirmed yet is delivered; otherwise an Auto heat gear is set to `0` and re-established afterwards. After an unexpected reset, a leftover Auto gear is cut until the controller is back in charge. On the real heater every update that started while it was running ended with it switched off (cause not traced): switch it on again after an update. |
| Mains power cut | The control MCU starts again switched off, with the level on High, swing off and its 24 h counter reset; nothing turns the heater on by itself. The target, the night light and the linked room sensor are restored. Home Assistant sees `unavailable` in between, so an automation that waits for `on` to `off` misses it (see the [thermostat advice](../README.md#optional-use-the-card-as-the-face-of-your-own-room-thermostat)). Seen on hardware on 2026-12-24: back in Home Assistant about 8 s after power returned. |
| Power-on, in any mode | `09 00` goes out before `01 01`, because the MCU keeps its last Auto heat gear while off and wakes up in the mode it was last used in. No Auto heat gear is given while another mode is requested but not confirmed. |
| Mode requested together with a power-on | The mode frame is held until 300 ms after the `01 01` frame, because the MCU ignores a mode frame that arrives while it is still starting. An OFF or a fault during the wait still goes out at once and the held mode frame is then dropped like any heat frame. |

`status_interval` is limited to `1s–30s` and `tx_spacing` to `150ms–300ms`, because fault detection, temperature freshness and the delivery of safety frames depend on them.

These rules are exercised by a host simulation of the real component source against a fake MCU (`tests/firmware/`, run by `pytest tests/test_firmware_sim.py`). The fake MCU behaves the way the real one was traced on 2026-12-14 ([`protocol.md`](protocol.md#observed-on-the-real-heater-mcu-10002-2026-12-14)); on that heater, power on/off, quick on-then-off, Low/High, fan-only, Auto start/stop/resume and OFF during Auto were also run by hand.

**Tracing the heater link:** set `logger: level: VERBOSE` and every UART frame is logged with its payload (`UART TX cmd=0x01 len=1 [01]`). Go back to `INFO` afterwards.

### Responsiveness

What happens between a tap in Home Assistant and the heater, with the delays that are not ours:

- Home Assistant's command arrives on the API socket and wakes the main loop at once (ESPHome's fast socket select on LibreTiny); the heater component sees it within one loop pass (at most 16 ms, about 8 ms on average).
- An idle TX queue sends the first frame in that same pass, as long as 150 ms have passed since the last frame. Power-on is the exception on purpose: `09 00` first, then `01 01` 150 ms later, then (see below) the mode 300 ms after the ON.
- Commands go ahead of queued heartbeat and poll frames, so a tap waits at most one 150 ms slot, not behind a poll cycle.
- An `F2` push from the MCU (panel button, mode change) is parsed and published in the same loop pass; it does not wait for the 5 s poll. A command is not followed by an extra poll: the MCU echoes `01`, `02` and `09` and pushes its new state itself. A new target is held on the Wi-Fi module (stock `1.00.29` never sends `0x15` and the MCU ignores it) and published to Home Assistant straight away.
- `publish_state` runs once per real change, never on a timer. At `logger: level: INFO` the per-frame log calls are compiled out, so logging costs nothing; `VERBOSE` for tracing costs time on a 9600 baud link, go back to `INFO` afterwards.
- `wifi: power_save_mode: none` is set explicitly (it is already the default on this chip; the lamps set it too, and it protects against a future default change).

Measured in the host simulation (`sim_h7131 latency`, median [worst case] over 39 positions in the poll cycle, ms after the call). The simulated MCU delays (echo 100 ms, status 300 ms, deaf 250 ms after an ON) are assumptions based on the 2026-12-14 trace, so read these as relative, not as stopwatch values:

| Action | Heater told (before → after) | Home Assistant told (before → after) |
| --- | --- | --- |
| Power on + mode | 310 [720] → 460 [600] for the mode frame, which now lands the first time | 1220 [1630] → 570 [750] |
| Fan / mode change | 10 [420] → 10 [150] | 120 [530] → 120 [320] |
| Target temperature | n/a (`0x15` no longer sent) | never until something else changed → 0 |
| Off | 10 [150] → 10 [150] (unchanged) | 120 [320] → 120 [320] (unchanged) |

### The Heater's Own Buttons and Lights

| At the heater | What happens |
| --- | --- |
| Light button, one press | Night light on or off; off and on again keeps its colour or effect (`resume_effect: true`) |
| Light button, two quick presses | The next look of `light_button_looks`: a colour, an effect, or both. The brightness stays |
| Light button, three quick presses | Night mode: the panel, the Wi-Fi light and the night light go dark |
| Any button during night mode | Ends night mode; the night light comes back as it was. The button does nothing else |
| Wi-Fi light | On: connected. Blinking: no Wi-Fi, or Home Assistant was connected and has been gone for a minute. Dark: night mode |
| Other buttons | Handled by the control MCU; mode, swing, timer and child lock show up in Home Assistant within a second |

- Presses less than 0.7 s apart belong together. Each press acts at once, so a double press on a lit night light dips briefly before the next look appears.
- Night mode is the `Display Sleep` switch, so Home Assistant and the card can start and end it too. A night light switched on during night mode stays on.
- The red power LED stays lit in night mode. The control MCU drives it by itself and no known command reaches it.
- Press-and-hold is not possible: the MCU sends the same single message for a tap and for a key held for seconds ([`protocol.md`](protocol.md#observed-on-the-real-heater-mcu-10002-2026-12-14)).
- Without `light_button_looks` the light button only sends its event; older configurations that toggle the light in `on_event` keep working.

### All Entities Exposed by `librevee-h7131.yaml`

| Domain | Entity Name | Source / Behavior |
| --- | --- | --- |
| `climate` | *(primary device)* | Full thermostat + fan + swing control |
| `switch` | `Child Lock` | Bidirectional `CMD 0x05` / `F2[3] bit 7` |
| `switch` | `Display Sleep` | Night mode, see [The heater's own buttons and lights](#the-heaters-own-buttons-and-lights). Bidirectional `CMD 0x07` / `F2[3] bit 5` |
| `switch` | `Oscillation` | Bidirectional `CMD 0x03` / `F2[3] bit 6` |
| `number` | `Shutdown Timer` | Bidirectional `0..1440 min` (`CMD 0x04` / `F2[5..6]`) |
| `sensor` | `Temperature` | Onboard NTC (`CMD 0x16`), °C converted from centi-°F (`1400..11300`, `0xFFFF` filtered) |
| `sensor` | `Room Temperature` | The room reading Auto regulates to, set by the `set_room_temperature` action; unknown when no room sensor is chosen |
| `sensor` | `24h Cutoff Remaining` | Minutes until 24h hardware auto-shutdown (`F2[11..12]`) |
| `sensor` | `Warnings Bitmask` | Raw diagnostic `F2[13]` value |
| `binary_sensor` | `MCU Connected` | Connectivity heartbeat/frame freshness |
| `binary_sensor` | `Appliance Running` | Live running state (`F2[0]`) |
| `binary_sensor` | `Display Temporarily Awake` | Temporary touch-wake flag (`F2[3] bit 4`) |
| `binary_sensor` | `Display` | Derived template: `running && (!display_sleep || temp_awake)` |
| `binary_sensor` | `Overheat` | `F2[13] bit 0` (`0x01`, inhibits heating) |
| `binary_sensor` | `Tip Over` | `F2[13] bit 2` (`0x04`, inhibits heating) |
| `binary_sensor` | `Sensor Fault` | `F2[13] bit 3` (`0x08`, inhibits heating) |
| `binary_sensor` | `24h Auto Shutdown` | `F2[13] bit 1` (`0x02`, informational — does NOT block user restart) |
| `binary_sensor` | `Safety Guard Flag` | `F2[13] bit 4` (`0x10`, inhibits heating) |
| `binary_sensor` | `Control Inhibited` | Derived safety interlock `(F2[13] & 0x1D) != 0` |
| `text_sensor` | `MCU Firmware Version` | Queried via `CMD 0xF7` (`0x01`) |
| `text_sensor` | `Night Light Custom` *(diagnostic)* | Active custom night-light spec (`<motion>\|<speed>\|#rrggbb,...`) published by `set_night_light_custom` |
| `text_sensor` | `Flash Backup Status` *(optional diagnostic)* | Status/SHA-256 of the read-only HTTP 2 MiB flash backup (enabled when `flash_backup:` is uncommented) |
| `button` | `Start Flash Backup` *(optional diagnostic)* | Opens the token-gated read-only HTTP flash backup window (`GET /flash.bin?token=...`, default port `8099`, 10 min) |
| `event` | `Panel Interaction` | Fires `"pressed"` on `F2[13] bit 7` (`0x80`) |
| `event` | `Light Button` | `pressed`, `double_pressed`, `triple_pressed`; what they do on the heater itself is set by `light_button_looks` |
| `light` | `Night Light` | Single-zone RGB PWM (`PA2`/`PA11`/`PA3`, 2 kHz) through the `librevee_h7131` light platform: linear brightness, visible from 1 %, and the stock firmware's power limit; with 60 fps `Custom` (1–8 colour stops, 5 motions: `blend`/`breathe`/`pulse`/`flicker`/`step`, speed `1..100` via encrypted `set_night_light_custom` action) and `Heater Glow` (heat-level / fan / idle / fault status glow), 50 fps `Ember Glow`, `Rainbow`, `Ocean`, `Sunset`, plus `Pulse`, `Random`, `Candle`. Supports direct low-latency `DDP` streaming (`UDP :4048`, 1 RGB pixel, `0xFA`/`0xFB` JSON discovery, LwIP fast-select wake, 2.5 s idle lease, automatic hand-back on user light changes and synchronous restore on OTA/shutdown — never touches the heater MCU UART). |
