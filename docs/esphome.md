# Librevee ESPHome Guide (Govee H7131)

This guide walks through compiling [`esphome/librevee-h7131.yaml`](../esphome/librevee-h7131.yaml) in **ESPHome Device Builder**, packaging the compiled binary with [`tools/prepare_esphome_ota.py`](../tools/prepare_esphome_ota.py), flashing your Govee H7131 **wirelessly with zero disassembly**, and keeping it updated over Wi-Fi afterwards.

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
   Make sure `wifi_ssid` and `wifi_password` exist in your ESPHome `secrets.yaml`.
4. *(Optional)* To drive Auto mode from a dedicated room temperature sensor in Home Assistant (instead of the heater's onboard thermistor right next to the heating element), uncomment the `homeassistant` sensor and `external_temperature_sensor:` line in the YAML. If that room sensor ever goes unavailable, `librevee_h7131` automatically falls back to the onboard thermistor.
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
2. Start `tools/ota_and_mqtt_server.py` offering `1.00.40` specifically to `1.00.30`:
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
3. Add or point `custom:librevee-heater-card` at `climate.<your_heater>` — every ESPHome entity is auto-discovered automatically.

---

## 4. Future ESPHome & Librevee Updates

Once ESPHome is running on the H7131, you **never** need `prepare_esphome_ota.py` or temporary DNS again:

- `esphome/librevee-h7131.yaml` loads `librevee_h7131` via `external_components` from `https://github.com/nphil/librevee` (`ref: main`, `refresh: 1d`).
- Native `ota: - platform: esphome` writes updates directly to the inactive RTL8720CF slot (`OTA1` ↔ `OTA2`) over Wi-Fi.
- Click **Update -> Wirelessly** in **ESPHome Device Builder** whenever a new ESPHome or Librevee release arrives.

---

## 5. Complete Hardware & Entity Feature Matrix

### Climate (`climate.<name>`)

| Capability | Behavior |
| --- | --- |
| Modes | `off`, `heat` (manual Low/Med/High), `heat_cool` (Auto thermostat), `fan_only` |
| Fan Modes | `low` (MCU mode 1), `medium` (mode 2), `high` (mode 3), `auto` (mode 5) |
| Swing Modes | `off`, `horizontal` (oscillation) |
| Target Temp | `5.0–30.0 °C` (`41–86 °F`), `0.5 °C` step, restored across reboots (ignores MCU boot-zero `0`) |
| Temperature Source | Optional external HA sensor with automatic fallback to onboard NTC thermistor |
| Action Reporting | `off`, `fan`, `heating`, `idle` |

### Staged Auto Mode Controller (`CMD 0x09`)

When running in `heat_cool` (Auto) mode, `librevee_h7131` modulates the MCU's 4-step heat output (`0`=idle, `1`=Low, `2`=Medium, `3`=High) based on `delta = target_c - effective_temp_c`:

| Profile (`auto_response_profile`) | Low (`1`) | Medium (`2`) | High (`3`) |
| --- | --- | --- | --- |
| `gentle` | `>= +hysteresis` | `>= +1.2 °C` | `>= +2.5 °C` |
| `balanced` *(default)* | `>= +hysteresis` | `>= +0.8 °C` | `>= +1.8 °C` |
| `fast` | `>= +hysteresis` | `>= +0.4 °C` | `>= +1.0 °C` |

- Default `auto_hysteresis`: `0.5 °C` (stops heating once `delta <= -hysteresis / 2`).
- Default `auto_stage_hold`: `30s` minimum dwell between gear changes (prevents relay/PTC chatter; safety faults cut to `0` immediately).

### All Entities Exposed by `librevee-h7131.yaml`

| Domain | Entity Name | Source / Behavior |
| --- | --- | --- |
| `climate` | *(primary device)* | Full thermostat + fan + swing control |
| `switch` | `Child Lock` | Bidirectional `CMD 0x05` / `F2[3] bit 7` |
| `switch` | `Display Sleep` | Bidirectional `CMD 0x07` / `F2[3] bit 5` |
| `switch` | `Oscillation` | Bidirectional `CMD 0x03` / `F2[3] bit 6` |
| `number` | `Shutdown Timer` | Bidirectional `0..1440 min` (`CMD 0x04` / `F2[5..6]`) |
| `sensor` | `Temperature` | Onboard NTC (`CMD 0x16`), °C converted from centi-°F (`1400..11300`, `0xFFFF` filtered) |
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
| `event` | `Panel Interaction` | Fires `"pressed"` on `F2[13] bit 7` (`0x80`) |
| `event` | `Light Button` | Fires `"pressed"` on `F2[4] != 0`; locally toggles `Night Light` |
| `light` | `Night Light` | 25 kHz RGB PWM (`PA2`/`PA11`/`PA3`) with `Pulse`, `Random`, and `Ember Glow` effects |
