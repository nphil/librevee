# Govee H7131 Hardware & Wire Protocol Reference

This document records the hardware pinout, RTL8720CF flash geometry, AmebaZ2 OTA image signing, stock firmware binary patches, local MQTT wire protocol, and internal MCU UART protocol verified directly against Govee H7131 hardware (`HW 1.02.00`, `SW 1.00.29`).

---

## 1. Hardware Architecture & Pinout

The Govee H7131 uses a split two-processor architecture:

- **Wi-Fi / BLE Module:** Realtek **RTL8720CF** (AmebaZ2, ARM Cortex-M33, 2 MiB flash). Handles **both** Wi-Fi and Bluetooth LE (unlike the H6072/H60B0 floor lamps, there is no separate BLE chip — the stock `1.00.29` binary runs the full Realtek BLE peripheral stack `rtl8720cf_ble_app_init`, exposing only GAP `0x1800`, GATT `0x1801`, and Govee's single control service `00010203-0405-0607-0809-0a0b0c0d1910`, with no BLE OTA service), Wi-Fi OTA updates, RGB night light PWM, and communicates with the main control MCU over 2-wire UART0 (`PA14`/`PA13` only; no reset or programming lines, and no direct wiring to the fan motor or heating elements). Under ESPHome `2026.12`, LibreTiny `rtl87xx` has no BLE tracker or `bluetooth_proxy` backend (and `ble_device_base` disallows out-of-tree BLE hubs), so the RTL8720CF's BT radio stays unused in ESPHome builds.
- **Control MCU:** Directly drives the PTC heating elements, blower fan, oscillation stepper motor, top-panel touch buttons/LEDs, onboard NTC thermistor, tip-over switch, thermal cutoff, and 24-hour hardware auto-shutdown timer. Has **no** wireless update path (no BLE radio of its own, no UART bootloader/read/write commands, and no MCU-flashing code in the stock Wi-Fi firmware).

### RTL8720CF Pin Map

| Pin | Function | Configuration |
| --- | --- | --- |
| `PA14` | UART0 TX (Wi-Fi -> Control MCU) | `9600` baud, `8N1` |
| `PA13` | UART0 RX (Control MCU -> Wi-Fi) | `9600` baud, `8N1` |
| `PA2` | RGB Night Light — **Red** | Hardware PWM (`libretiny_pwm`), `2 kHz` |
| `PA11` | RGB Night Light — **Green** | Hardware PWM (`libretiny_pwm`), `2 kHz` |
| `PA3` | RGB Night Light — **Blue** | Hardware PWM (`libretiny_pwm`), `2 kHz` |

> **Important:** Because `PA14`/`PA13` is UART0, ESPHome configs **must** set `logger: baud_rate: 0` so log output never corrupts the MCU serial protocol.

---

## 2. RTL8720CF Flash Partition Table & AmebaZ2 OTA Format

### Dual-Slot OTA Layout (2 MiB Flash)

| Partition | Start Offset | Size | End Offset | Notes |
| --- | --- | --- | --- | --- |
| Bootloader / Partition Table / Calibration | `0x000000` | `0x00C000` (48 KiB) | `0x00BFFF` | Factory Realtek bootloader |
| **`OTA1`** | `0x00C000` | `0x0E0000` (896 KiB / 917,504 B) | `0x0EBFFF` | Primary dual-slot image |
| **`OTA2`** | `0x0EC000` | `0x0E0000` (896 KiB / 917,504 B) | `0x1CBFFF` | Secondary dual-slot image |
| User / NVRAM / Wi-Fi / Key Storage | `0x1CC000` | `0x034000` (208 KiB) | `0x1FFFFF` | Preserved across OTA swaps |

The AmebaZ2 ROM bootloader inspects both `OTA1` and `OTA2`, verifies every HMAC-SHA256 signature, and boots whichever valid slot carries the **higher `ImageHeader.serial`** (`uint32` little-endian at offset `0x00F4`).

### AmebaZ2 OTA Image Binary Structure

Every OTA slot image (`H7131_SW1.00.29_OTA.bin` = `872,260` bytes = `0x0D4F44`, or a LibreTiny `firmware.ota1.bin`) follows this structure:

```
0x000000 .. 0x00001F  ota_signature[32]  = HMAC-SHA256(KEY, img[0x00E0 : 0x0140])
0x000020 .. 0x0000DF  key_block_rest     (public/user key + 0xFF padding; total key block = 0xE0 bytes)
0x0000E0 .. 0x00013F  fw_img_hdr_t[0]    (96-byte / 0x60 header for sub-image 0)
  +0x00 (0x00E0)        uint32 imglen      (payload byte length)
  +0x04 (0x00E4)        uint32 nxtoffset   (relative offset to next fw_img_hdr_t, or 0xFFFFFFFF if last)
  +0x08 (0x00E8)        uint8  type_id     (0x02 = FW head, 0x08 = XIP code/rodata)
  +0x14 (0x00F4)        uint32 serial      (version serial: stock 1.00.29 = 10029, patched = 10030, ESPHome = 10040)
0x000140 .. hash0-1   sub-image 0 payload (imglen bytes)
hash0    .. hash0+31  sub-image 0 HMAC   = HMAC-SHA256(KEY, img[0x0000 : hash0])
...
hdr_N    .. hdr_N+5F  fw_img_hdr_t[N]    (96-byte header for sub-image N)
hdr_N+60 .. hashN-1   sub-image N payload
hashN    .. hashN+31  sub-image N HMAC   = HMAC-SHA256(KEY, img[hdr_N : hashN])
[optional 32 bytes]   0x87 padding (present in Govee stock images)
EOF - 4  .. EOF - 1   uint32 LE sum32    = sum(img[0 : EOF - 4]) & 0xFFFFFFFF  (Govee HAL_Ota_DoChecksum)
```

### Cryptographic Key & Signing Order

- **HMAC-SHA256 Key (public Realtek AmebaZ2 SDK default, verified 4/4 on stock `1.00.29`):**
  `000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e5f`
- **Critical signing order:** Recompute `ota_signature` (`0x0000..0x0020`) **first**, because sub-image 0's HMAC (`0x0000..hash0`) covers the leading 224-byte key block including `ota_signature`.
- **Govee OTA check fields:**
  - `size`: total byte length of the file **including** the trailing 4-byte `sum32`.
  - `md5`: middle 16 hex characters of the file's MD5 (`hashlib.md5(img).hexdigest()[8:24]`).

---

## 3. Binary Patches in `tools/patch_h7131.py` (`1.00.29` -> `1.00.30`)

Applied to stock `H7131_SW1.00.29_OTA.bin` (MD5 `d1c099e2cee5d6bd406a79dffb6e9707`, 872,260 bytes):

| # | Symbol / Region | Virtual Addr | File Offset | Stock | Patched | Purpose |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `ImageHeader.serial` | — | `0x0000F4` | `10029` (`2d270000`) | `10030` (`2e270000`) | Makes bootloader select `1.00.30` slot |
| 2 | `qcloud_iot_network_init` | `0x9B03D6E0` | `0x0416E0` | `movs r3, #2` (`0223`) | `movs r3, #0` (`0023`) | Plain LAN TCP MQTT instead of TLS |
| 3 | `GetMqttURL` literal | `0x9B040C1C` | `0x044C1C` | `0x10009756` | `0x9B80A5B2` | Redirect MQTT host to `.rodata` slot 1 |
| 4 | `GetMqttPort` | `0x9B040CA0` | `0x044CA0` | NVRAM lookup (10 B) | `ldr r0,[pc,#0]; bx lr; .word 18883; nop` | Return fixed local MQTT port (`18883`) |
| 5 | `GetOtaURL` literal | `0x9B040CDC` | `0x044CDC` | `0x10009885` | `0x9B80A5E1` | Redirect OTA check URL to `.rodata` slot 2 |
| 6 | `.rodata` slot 1 (47 B) | `0x9B80A5B2` | `0x0AE5B2` | `a3d1vz6v56pkuw-ats.iot.us-east-1.amazonaws.com` | `govee-local.nateshome.net` (NUL-padded) | Local MQTT hostname |
| 7 | `.rodata` slot 2 (47 B) | `0x9B80A5E1` | `0x0AE5E1` | `aqm3wd1qlc3dy-ats.iot.us-east-1.amazonaws.com` | `http://govee-local.nateshome.net/ota` (NUL-padded) | Local OTA check URL |

After patching, all 4 AmebaZ2 HMAC-SHA256 digests (`0x0000`, `0x2C60`, `0xA0AE0`, `0xD4F00`) and the trailing `sum32` (`0x0D4F40`) are recomputed and verified.

---

## 4. Local MQTT Wire Protocol (Patched Stock `1.00.30`)

### Tencent qcloud 12-Byte `CONNECT` Quirk

Govee's firmware embeds Tencent's `qcloud-iot-sdk` MQTT client, which has a bug when encoding `CONNECT`: the MQTT Fixed Header's `Remaining Length` field is **12 bytes shorter** than the actual packet payload because the username string's declared length extends past `rem_len`.

Standard brokers (such as Mosquitto) drop the connection on the next packet because those 12 trailing bytes desynchronize the TCP stream. Librevee's in-process broker (`custom_components/librevee/protocol.py` -> `parse_mqtt_connect`) and `tools/ota_and_mqtt_server.py` detect the declared username/password length overrun and read those exact trailing bytes from the socket before sending `CONNACK`, keeping the stream aligned.

### Topics & JSON Envelopes

- **Subscribe / Command topic (HA -> Heater):** `GD/<32-hex-hash>`
- **Publish / Telemetry topic (Heater -> HA):** `GA/<32-hex-hash>`

Commands use Govee's standard JSON envelope:

```json
{
  "msg": {
    "accountTopic": "GA/<hash>",
    "cmd": "ptReal",
    "cmdVersion": 0,
    "data": { "command": ["<base64 20-byte frame>"] },
    "transaction": "u_1734140000000",
    "type": 1
  }
}
```

- `cmd: "turn"` (`data: {"val": 0|1}`, `type: 1`) — Power off / on. The integration never sends `val: 0` while the last reported state is already off (a repeated OFF restarts the heater's fan cooldown), except within 10 s of sending an ON that has not been reported back yet.
- `cmd: "status"` (`data: {}`, `type: 0`) — Request immediate telemetry refresh.
- `cmd: "ptReal"` (`data: {"command": ["<b64>", ...]}`) — Send one or more 20-byte frames.

### 20-Byte `0x33` / `0x3A` / `0xAA` Frames

Every frame is **20 bytes**, zero-padded, with byte 19 equal to the **XOR of bytes `0..18`**:

- Lead byte `0x33`: Set feature without forcing power ON.
- Lead byte `0x3A`: Set feature and wake / power ON if needed (also used for RGB night light).
- Lead byte `0xAA`: Telemetry status frame inside `op.command[]` reported on `GA/<hash>`.

| Feature | Command Frame (TX) | Status Frame (`0xAA`, RX) |
| --- | --- | --- |
| Fan Only | `[3A/33, 05, 09, ...]` | `[AA, 05, 09, ...]` |
| Heat Low / Med / High | `[3A/33, 05, 01, level(1..3), ...]` | `[AA, 05, 01, level(1..3), ...]` |
| Auto Thermostat | `[3A/33, 05, 03, auto_stop(0/1), u16_hi, u16_lo, ...]` (`u16 = (display_f ? 0x8000 : 0) \| round(°F*100)`) | `[AA, 05, 03, auto_stop, u16_hi, u16_lo, ...]` |
| Oscillation | `[33, 1F, 01, 0/1, ...]` | `[AA, 1F, osc(0/1), child_lock(0/1), ...]` |
| Child Lock | `[33, 1F, 02, 0/1, ...]` | *(same `AA 1F` frame)* |
| Night Light Power | `[3A, 1B, 01, 01, 0/1, ...]` | `[AA, 1B, 01, on(0/1), brightness(1..100), ...]` |
| Night Light Brightness | `[3A, 1B, 01, 02, pct(1..100), ...]` | *(same `AA 1B 01` frame)* |
| Night Light RGB | `[3A, 1B, 05, 0D, R, G, B, ...]` | `[AA, 1B, 05, 0D, R, G, B, ...]` |
| Display Active | *(read-only on stock MQTT)* | `[AA, 16, on(0/1), ...]` |

---

## 5. Internal MCU UART Protocol (`55 10` / `AA 10`)

Used by ESPHome (`components/librevee_h7131`) over `PA14` (TX) / `PA13` (RX) at `9600 8N1`. Every byte offset, command length, and checksum formula below was verified directly against the H7131 stock binary (`govee_uart_protocol_calu_chk`, `Govee_Uart_Protocol_Package`, `govee_uart_service_rx_state_process_parse`, and the `.rodata` command table at file offset `0xB36CC`).

### Wire Framing

| Direction | Byte 0 | Byte 1 | Byte 2 | Byte 3..4 | Byte `5 .. 5+len-1` | Byte `5+len` |
| --- | --- | --- | --- | --- | --- | --- |
| **Wi-Fi -> MCU (TX)** | `0x55` | `0x10` | `cmd` | `0x00`, `len` (BE16, `<= 20`) | `payload[0..len-1]` | `sum8(bytes[0..4+len])` |
| **MCU -> Wi-Fi (RX)** | `0xAA` | `0x10` | `cmd` | `len_hi`, `len_lo` (BE16, `<= 20`) | `payload[0..len-1]` | `sum8(bytes[0..4+len])` |

- **Checksum:** 8-bit additive sum `sum(frame[:-1]) & 0xFF` (**not** XOR).
- **TX pacing:** Minimum **150 ms** spacing between frames; queue capacity 16 frames, one pending frame per command. Power OFF (`01 00`), Auto "stop heating" (`09 00`) and the status polls that verify an OFF or a mode change bypass the queue, in that order, and take the next TX slot. Within the queue, commands go ahead of routine frames (heartbeat `F0`, polls `F1`/`16`, version `F7`, Wi-Fi LED `F3`), which only wait; order among commands and among routine frames is kept. A mode frame (`02`) is not sent within 300 ms of an ON frame.
- **RX timeout:** Reset partial frame state machine if idle > **10 s**.
- **RX buffer:** 9600 baud is 1.04 ms per byte, so the 256-byte default UART ring of LibreTiny holds only ~270 ms of back-to-back frames. The heater build reads it under an `InterruptLock` (the ring's index update is not atomic against the RX interrupt) with a 1024-byte ring (`rx_buffer_size: 1024` plus `-DLT_SERIAL_BUFFER_SIZE=1024`, which sets the Arduino-layer ring; both must be set), so a ~1 s stall of the main loop loses and corrupts nothing.

### Command Table

All 20 entries from the `.rodata` table at file offset `0xB36CC` (`0x9B80F6CC`, 6 bytes each: `uint16 cmd, uint16 tx_len, uint16 rx_len`):

| Cmd | Name | TX Len | RX Len | Payload & Notes |
| --- | --- | --- | --- | --- |
| `0xF0` | Heartbeat (`DEV_CMD_HEART`) | `1` | `1` | TX every 1 s (`0x00` first boot handshake, then rolling `1..255`). The MCU echoes the payload it received. |
| `0xF1` | Status Poll (`DEV_CMD_CHK_SEND`) | `0` | `14` | TX every 5 s. The MCU answers with an **`F2`** frame carrying the 14-byte status payload (it never answers with `F1`). |
| `0xF2` | Status Push (`DEV_CMD_CHK_REC`) | — | `14` | 14-byte MCU state, sent in answer to `F1` and unsolicited on changes. **Never send `F2` to the MCU:** a zero-length `F2` is not an acknowledgement, it switches the heater off. The MCU does not repeat a push that is not answered. |
| `0xF3` | Wi-Fi LED (`DEV_CMD_CHK_WIFI`) | `1` | `0` | `0x00`=off, `0x01`=blinking, `0x02`=on. Nothing else: the stock firmware refuses higher values (`Govee_Uart_Protocol_WifiLED_Handle`, `0x9B0296D8`), and the MCU leaves the LED dark on `0x03`, which `librevee_h7131` sent until `heater-fw-2026.12.24b`. Not answered, so it is repeated every 30 s and after a power change. |
| `0xF4` | Bind Indicator (`DEV_CMD_BAND`) | `1` | `0` | Pairing/bind indicator (`0`/`1`; `device_uart_protocol_bind_handle`). |
| `0xF5` | Factory Test (`DEV_CMD_TEST_FACTORY`) | `1` | `0` | Factory test command (`0..4` or `0x10..0x13`; `device_uart_protocol_factory_test_handle`). |
| `0xF6` | Factory Reset (`DEV_CMD_REST_FACTORY`) | `0` | `0` | MCU -> Wi-Fi notification triggering a Wi-Fi module factory reset. |
| `0xF7` | MCU Version (`DEV_CMD_MCU_VER`) | `1` | `4` | TX `0x01` (SW ver) or `0x02` (HW ver). RX `[subcmd, major, minor, patch]` -> `"%d.%02d.%02d"` (`"%02d.%02d.%02d"` if `major > 9`). |
| `0xF8` | PCBA Test (`DEV_CMD_TEST_PCBA`) | `1` | `1` | MCU -> Wi-Fi board test trigger (`1..4`). |
| `0x01` | Power (`DEV_CMD_ONOFF`) | `1` | `1` | `0x00`=OFF, `0x01`=ON. **Never echo `01 00` when already OFF** (restarts fan cooldown). |
| `0x02` | Mode (`DEV_CMD_SHIFT`) | `1` | `1` | `1`=Low, `2`=Medium, `3`=High, `4`=Fan Only, `5`=Auto. |
| `0x03` | Oscillation (`DEV_CMD_SHAKE`) | `1` | `1` | `0x00`=off, `0x01`=on. |
| `0x04` | Shutdown Timer (`DEV_CMD_SHUTDOWN_DELAY`) | `2` | `2` | BE16 minutes `0..1440` (`0x0000`=off). |
| `0x05` | Child Lock (`DEV_CMD_CHILD_LOCK`) | `1` | `1` | `0x00`=off, `0x01`=on. |
| `0x06` | *(Unused table slot)* | `1` | `1` | Present in the `.rodata` table (index 14), but **never sent** by any caller in `1.00.29` and absent from `device_cmd_rsp_handle` (logs `unknown dev cmd`). MCU-side behaviour is unknown; do not probe on a live heater. |
| `0x07` | Display Sleep (`DEV_CMD_DISPLAY`) | `1` | `1` | `0x00`=awake, `0x01`=sleep: the panel goes dark at once, except its red power LED, which no known command reaches. Any other value (tried `02 03 04 08 80 FF`, 2026-12-24) is answered with `07 00` and means awake. |
| `0x09` | Auto Output Gear (`DEV_CMD_ECO_SET`) | `1` | `1` | `0`=idle/fan, `1`=Low, `2`=Medium, `3`=High (used in Mode `5` Auto). |
| `0x15` | Target Temp (`DEV_CMD_ECO_TAR`) | `2` | `0` | BE16 centi-°F (`°F × 100`, `4100..8600` = 41–86°F / 5–30°C). Ignore `0` on MCU boot. The MCU sends no echo and the value does not appear in the status payload. |
| `0x16` | NTC Temp Poll (`DEV_CMD_ECO_NTC`) | `0` | `2` | TX every 5 s. RX BE16 centi-°F; valid range `1400..11300` (ignore `0xFFFF`). `°C = (raw / 100 - 32) / 1.8`. |
| `0x17` | Link Num (`DEV_CMD_LINK_NUM`) | `3` | `3` | 3-byte link counter (`device_cmd_rsp_handle` at `0x9B02AC08`). |

### 14-Byte Status Payload (`F1` Response / `F2` Push)

| Byte(s) | Field | Encoding / Bitmask |
| --- | --- | --- |
| `F2[0]` | Appliance Running | `0x00`=Off, `0x01`=Running |
| `F2[1]` | Operating Mode | `1`=Low, `2`=Medium, `3`=High, `4`=Fan Only, `5`=Auto |
| `F2[2]` | Auto Output Gear | `0`=Idle, `1`=Low, `2`=Medium, `3`=High |
| `F2[3]` | Function Flags | `0x80` Child Lock \| `0x40` Oscillation \| `0x20` Display Sleep \| `0x10` Display Temporarily Awake |
| `F2[4]` | Physical Light Button | `1` in exactly one frame per press of the light button, `0` in every other frame. Every frame with a non-zero value is a new press; do not wait for a `0` in between |
| `F2[5..6]` | Shutdown Timer Remaining | BE16 `& 0x7FFF` (`0..1440` minutes) |
| `F2[7..8]` | Reserved | Always `00 00` on MCU `1.00.02` |
| `F2[9..10]` | Onboard Temperature | BE16 centi-°F, the same reading `0x16` returns (observed; `librevee_h7131` uses the `0x16` poll) |
| `F2[11..12]` | 24h Cutoff Remaining | BE16 minutes remaining until mandatory 24-hour hardware auto-shutdown |
| `F2[13]` | Warnings & Panel Flag | See bit table below |

### `F2[13]` Warning & Event Bitmask

| Bit | Mask | Meaning | Inhibits Heating (`0x1D`)? |
| --- | --- | --- | --- |
| 0 | `0x01` | **Overheat** (`overheat`) | **Yes** |
| 1 | `0x02` | **24h Auto-Shutdown Triggered** (`auto_shutdown_24h`) | **No** (explicit user restart allowed, matching stock) |
| 2 | `0x04` | **Tip-Over** (`tip_over`) | **Yes** |
| 3 | `0x08` | **NTC Temperature Sensor Fault** (`sensor_fault`) | **Yes** |
| 4 | `0x10` | **Safety Guard Flag** (`safety_guard_flag`) | **Yes** |
| 7 | `0x80` | **Front-Panel Key Interaction** (`panel_interaction` event) | **No** (not a fault) |

- Derived safety interlock: `control_inhibited = (F2[13] & 0x1D) != 0`. While `control_inhibited` is active, `librevee_h7131` refuses power-ON, manual heat modes, and non-zero Auto heat stages (and forces Auto output to `0`), both when a command is requested and again when a queued frame is about to be sent. The same applies while no fresh status frame is available.
- Overheat (`0x01`) or tip-over (`0x04`) while the appliance is running additionally triggers a power OFF; the heater stays off until it is turned on again. The full list of fail-safe rules is in [`esphome.md`](esphome.md#safety-behavior).

### Observed on the Real Heater (MCU `1.00.02`, 2026-12-14)

Traced on an H7131 with `logger: level: VERBOSE` (the component logs every frame with its payload at that level). The host simulation in `tests/firmware/` models each of these.

- **A zero-length `F2` from the Wi-Fi module switches the heater off.** Earlier `librevee_h7131` versions sent one after every status frame, so the heater went off 0.3–4 s after every power-on.
- An `F1` poll is answered with `F2`, 0.1–1.1 s later. Unsolicited `F2` pushes arrive on changes (for example each minute of the 24 h countdown).
- Power: `01 01` / `01 00` are echoed within about 0.3 s, and the next status shows the new state. While the heater is off, a status poll is enough to confirm it; no `01 00` is needed.
- The Auto heat gear (`09`) is accepted and echoed while the heater is off, and **stays latched in the MCU across power off** (`F2[2]` keeps its value). The MCU wakes up in the mode it was last used in. `librevee_h7131` therefore sends `09 00` before every `01 01`, and gives no Auto heat while another mode is requested but not confirmed.
- A mode frame that arrives while the MCU is still handling a power-on (about 0.2 s) can be ignored: the echo then reports the old mode. `librevee_h7131` holds the first mode frame back until 300 ms after the ON frame (`MODE_AFTER_ON_MS`), so it lands the first time; the 0.8 s retry stays as a backstop. The simulated MCU is deaf for 250 ms after an ON.
- After a firmware update of the Wi-Fi module (heater running in Auto when it started), the heater was **off** once the new firmware had booted. It happened in all three updates of a running heater on 2026-12-24 as well; which side switches it off was not traced. Expect the heater to be off after an update.

Panel keys and lights (traced 2026-12-24, with a person at the panel):

- A key press is one unsolicited `F2` with `F2[13]` bit 7 set (and `F2[4]` = 1 for the light button). The MCU sends at most one such frame per ~220 ms; faster presses are merged.
- **A held key cannot be detected.** Holding the light button for 5 s and longer produced the same single frame as a tap, status polls once a second read "not pressed" while the finger was still on it, and nothing is sent on release.
- The timer button steps the shutdown timer through 1 to 7 hours and off; each step arrives as `F2[5..6]` within a second.
- While the heater is off, the mode (M) button does nothing and is not reported either: no `F2[13]` bit 7 arrives. Press power first; the heater then wakes in its last mode, and M steps through Low, Medium, High, Fan and Auto.
- In display sleep the first press of any key only wakes the panel: `F2[3]` shows `0x30`, `F2[13]` bit 7 is set, the key's own function does not run, and the panel goes dark again after 15 s.

### What the Stock Wi-Fi Firmware Sends (`1.00.29`, disassembly, 2026-12-14, 2026-12-16 & 2026-12-24)

- It **never acknowledges an `F2`** and never sends a zero-length `F2`. Its only `F2` is 14 bytes long: its cached copy of the heater state, sent only in answer to an `F1` that the MCU itself sends. A zero-length `F2` is therefore most likely read by the MCU as "state = all zeros", which is power off. `librevee_h7131` ignores an `F1` from the MCU and never answers it.
- `F1` (empty) is sent after link-up and after a cloud power command, not on a timer. `librevee_h7131` polls every `status_interval`; the MCU answers every poll.
- `F0`: `00` once a second until the MCU answers, then a counter from `1` every 15 s. `librevee_h7131` sends the counter every second.
- `16` (empty) every 5 s, as `librevee_h7131` does.
- No call site sends `15` (target temperature), although the command table lists it. `librevee_h7131` no longer transmits `15` either (clamping, local state, immediate climate publish, and the RX boot-zero guard remain intact).
- `F3` follows the network (`Govee_NetDisplay_WifiStatus_Handle`, `0x9B0203F8`): `01` while connecting or pairing, `02` when connected, `00` when the heater is off or its display sleeps.
- The night light PWM runs at 2 kHz (`pwmout_period_us(500)`, `0x9B01E2EC`) in 2000 steps (`0x9B02FAF8`, `0x9B02FA70`): each colour is `value × 2000 / 255`; if the three add up to more than 2000 they are scaled down to 2000; then the brightness is applied linearly (`× percent / 100`), values of 1 to 5 become 6, green is multiplied by 0.6 and blue by 0.9. `night_light_duty()` uses the same limits, but starts the scale at 5 % light (in a lit room 1 and 2 % could not be seen, 5 % could; tried on the heater). Until `heater-fw-2026.12.24c` ESPHome's `rgb` platform drove it at 25 kHz with gamma 2.8 and no common limit: 22 % came out as 1.4 % duty in 0.6 µs pulses, which the LEDs do not show, and white at 100 % got three times the power the stock firmware allows.
- A light button press toggles the night light and nothing else (`Govee_DeviceClassServcie_NightLight_Handle(2)`, `0x9B02E1DC`), after clearing its copy of `F2[4]` so that the next press counts at once.
- No retransmits and no acknowledgements in either direction; frames are at least about 95 ms apart.
- **No independent fan-speed control (verified 2026-12-16):** Every call to `HAL_DeviceUart_Send` (`0x9B0398CC`) goes through `Govee_Uart_Protocol_Package` (`0x9B029B68`) and the 20-entry command table above. `Govee_DeviceClass_DeviceShift_Set` (`0x9B02DDD4`) accepts only shifts `1..4`, and `GOVEE_DEV_MODE_FAN` inside `Govee_DeviceClass_DeviceMode_Set` (`0x9B02DF98`) hardcodes shift `4` with no speed parameter. Cross-checked against the Govee Android app (`dex_006`/`dex_026`): the H7131 UI defines only five mode controls (`gear_1`, `gear_2`, `gear_3`, `fan`, `auto`). Modifying the Wi-Fi firmware cannot add separate fan-speed control because the RTL8720CF has no direct fan wiring.
- **No Control MCU OTA path (verified 2026-12-16):** All OTA routines (`IOT_OTA_*`, `HAL_Ota_*`) write solely to the RTL8720CF's own `OTA1`/`OTA2` flash slots; `serial_init` (`0x9B01E5D8`) is called only for internal BT HCI (`0x80`/`0x81`) and UART0 (`PA14`/`PA13` at `9600` baud); the UART protocol has no flash read, write, or bootloader commands (only `0xF7` version query); and the RTL8720CF's BLE stack registers only GAP (`0x1800`), GATT (`0x1801`), and Govee control service `1910` (`server_add_service` `0x9B058478` has only two callers). Flashing the Control MCU is therefore not possible wirelessly.

---

## 6. Getting a Device's Stock Wi-Fi Firmware (read-only)

The stock image catalogue can be queried independently of an installed lamp. The following historical read-only request obtained the H6072 offer. This is **not** the network route used by every module or an installation procedure:

```
POST http://app.govee.com/device/rest/devices/v1/wifiCheckVersion
{"sku":"H6072","wifiVersionHard":"1.02.00","wifiVersionSoft":"2.06.00","device":"<any id>","timezoneID":"America/New_York","yearDST":"2026","supportDST":1}
```

The reply's `checkVersion` holds `needUpdate`, `versionSoft`, `downloadUrl`, `size` and `md5` (hex digest slice `[8:24]`, 16 characters, **not** a signature). In the observed catalogue, `1.00.00` got no H6072 offer and `2.06.00` did. A LAN `scan` reply (UDP 4001 → 4002) reports the SKU and hardware/software versions. `tools/prepare_esphome_ota.py` has the **heater** slot ceiling, not a universal fit test.

Images fetched this way on 2026-12-14 (kept in `firmware/`, not committed):

| Device | File name on Govee's server | Findings |
| --- | --- | --- |
| H6072 Lyra floor lamp | `H6072_RTL8720CF_WIFI_BLE_HW1.02.00_SW2.06.02_OTA.bin` (770,500 bytes) | **RTL8720CF**, the heater's chip. Same AmebaZ2 OTA layout: 3 sub-images, all hashes valid with the public default HMAC key, 4-byte trailing `sum32`, fits the `0xE0000` slot. Talks to a separate light-controller MCU over UART; cloud link is AWS IoT MQTT (the heater uses Tencent qcloud). |
| H60B0 Uplighter floor lamp | `H60B0_RTL8720CM_WIFI_BLE_HW1.04.01_SW1.06.24_matter1.3_OTA.bin` (1,543,940 bytes) | **RTL8720CM**, Matter 1.3. Default-key hashes, 32 bytes of `87` padding plus sum32. Above the heater limit but below the stock application's `0x1D0000` limit. Separate Freqchip controller updated by the phone over Bluetooth. |

### What the two stock updaters actually check

**Observed in the Wi-Fi applications, not on a booted replacement:** the lamp, not the phone, runs the version poll. Both include the controller and Wi-Fi versions and identity/time metadata. The [H6072](devices/h6072-wifi.md#6-update-path-and-install-feasibility) normally uses an HTTP app host and also has a separate MQTT update agent. The [H60B0](devices/h60b0-wifi.md#73-govee-updater-download-validation-and-boot) normally uses HTTPS with a stored URL or device host; its factory branch is not evidence that the heater's DNS method works.

| Stage | H6072 (2.06.02) | H60B0 (1.06.24) |
|---|---|---|
| `status` 200, `checkVersion` fields, size fits, `needUpdate` true | `0x9b0325ae`, `0x9b033504` | `0x9b03aa60`, `0x9b03bccc` |
| Write window (end excluded), max file | `[0xC000,0x1CC000)`, `0xE0000` (`0x9b029c8c`) | `[0xC000,0x3AC000)`, `0x1D0000` (`0x9b0322bc`) |
| Downloaded MD5 slice, little-endian sum of bytes excluding final u32 | `0x9b032b08`, `0x9b032c8c` | `0x9b03b1e2`, `0x9b03b2f0` |
| Commit held-back first 32 bytes in two halves, low half last | `0x9b006484` | `0x9b0084dc` |

**Not established:** the partition table, bootloader validation, fuse settings, higher-serial precedence and fallback of either physical lamp. The three sub-images match the public Realtek HMAC-SHA256 format offline. A file that passes those checks is not a full backup, proof of boot, or a rollback mechanism. Neither lamp has been flashed or patched. See [ESPHome lamps](devices/esphome-lamps.md) before considering installation.

### Android side of pairing and updates

**Observed in the unpacked Android app**, not a network trace. DEX numbers 006, 007, 025, 027 identify the 12,721,576 / 11,579,792 / 1,469,488 / 726,364-byte files respectively in the December 15 capture. Offsets are file offsets of first Dalvik instructions unless marked annotation. Follow the package and method, not adjacent SKUs in the same file.

- **Phone → controller:** both model Wi-Fi chooser classes inherit `base2light.ac.AbsBleWifiChooseActivity`. In DEX 007, `j0` (`0x471af0`) considers `MatterInfo.hasMatterWifi`, constructs `MultipleWifiController` (`0x601ca8` or `0x601dec`), then uses shared multipart communication. Write protocol A1 versus read A2 (`0x5fc214`), command 11 (`0x601fd0`), 16-byte pieces (`MultipleControllerComm.a`, `0x5f7c14`). Not the 17-byte A3 lighting format. The body includes length-prefixed network name/password, mode, offset hour, IoT environment and offset minute, with optional domain/type data. [H60B0 §1.7](devices/h60b0-wifi.md#17-matter-data-over-the-same-uart) shows the controller's C4/A4 bridge. H6072's controller firmware is missing. This is sensitive setup data, not an OTA carrier or an interface to preserve by accepting credentials in ESPHome.
- **Phone → service:** DEX 007 `IUpdateNet.checkWifiUpgrade` is `GET /bff-app/v1/devices/upgrade/wifi/check` (annotation `0xa5a8c7`); `checkWifiUpgradeDes` is `GET /bff-app/v1/device/wifi-upgrade-des` (`0xa5a8f7`). `VersionCheckManager.onVersionCheckEvent` (`0x43dde8`) uses `DeviceWifiUpdateRequest` with SKU, device, BLE and Wi-Fi hardware/software versions. `haveOta` (`0x440944`) tests `canOta == 1`. `VersionCheckManager.b` (`0x43d884`) compares offered and requested new Wi-Fi software strings for **equality**; a mismatch can post `NoticeDeviceDownloadNewVerEvent`, while the matching path builds a `CheckVersion` presentation object. An app event is not evidence the phone transfers a Realtek image or decides which slot boots.
- **Lamp → service:** the Realtek POST templates (H6072 file `0xa607e`, H60B0 `0x143e6b`) include `chip`, `sku`, `wifiVersionHard`, `wifiVersionSoft`, `bleVersionHard`, `bleVersionSoft`, `device`, `timezoneID`, `yearDST`, `supportDST`, `gid`; H60B0 also includes `matterid`. These are distinct from the phone's GET and the [captured phone-to-controller Bluetooth update](devices/govee-app.md). The exact per-SKU event-to-poll trigger is not established.
