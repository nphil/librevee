# Librevee Lamp Firmware & Platform Architecture

This is the single starting reference for understanding how Librevee controls and liberates the **Govee H6072 Lyra** and **Govee H60B0 Uplighter** floor lamps end-to-end — from the Home Assistant dashboard card down to all four microcontrollers (two Realtek Wi-Fi chips and two Freqchip lighting-controller chips), wireless flashing, and automatic A/B rollback.

**Status:** Both lamps are **live-verified on hardware** running custom firmware on **both** chips — **100% open-source ESPHome C++** on the Wi-Fi chip and **reproducible ARM Thumb `BootGuard + Patch 2`** on the lighting chip (with untouched stock firmware anchored permanently in Bank A for automatic rollback).

---

## 1. End-to-End System Topology

Each lamp contains **two independent computers** connected over an internal 3.3 V UART link (`115200` baud idle, automatically switching to `460800` baud during high-FPS streaming):

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Home Assistant (custom_components/librevee)                                  │
│                                                                              │
│  Lucent Light Card (www/librevee-light-card.js)                              │
│         │  HA entities + WebSocket (librevee/stream/*, ai/*, palettes/*)     │
│         ▼                                                                    │
│  LibreveeLamp (lamp.py)                                                      │
│   ├── frames.py           20-byte Govee frames, scenes, native effects       │
│   ├── stream_engine.py    35 fps (H6072 132-LED) / 50 fps (H60B0 3-zone)     │
│   ├── stream_sync.py      Cross-room sync (mirror/wave/complement) & mic     │
│   ├── preview.py          Temporary preview + backend revert timer           │
│   ├── ai/ & palettes/     AI Look Builder + WLED / Color Hunt / LIFX         │
│   └── Transport layer:                                                       │
│        ├── esphome_transport.py  Encrypted Native API (TCP :6053, Noise PSK) │
│        │                         + instant state_json push + pt_reply        │
│        └── lan.py                UDP :4003 fast Razer/stream bypass          │
│                                  (also standalone stock-lamp LAN control)    │
└───────────────────────────────┬──────────────────────────────────────────────┘
                                │ Wi-Fi (LAN only, zero cloud)
                                │ Encrypted TCP :6053 · UDP :4003 · Direct DDP UDP :4048
                                ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ Chip 1 — Wi-Fi Module (Realtek AmebaZ2: RTL8720CF on H6072 / CM on H60B0)    │
│ Firmware: 100% open-source ESPHome + LibreTiny (components/librevee_lamp/)   │
│                                                                              │
│  ├── librevee_lamp.cpp    ESPHome adapter, encrypted lamp_* API actions,     │
│  │                        LwIP fast-select UDP wake (4–7 ms) + DDP :4048     │
│  ├── lamp_core.h          Portable C++ UART codec, LAN JSON + DDP parser,    │
│  │                        E3 PatchGate, E0 planners, E4 BaudManager          │
│  ├── boot_guard.cpp       A/B OTA rollback (preserve_fallback_on_ota: true)  │
│  └── flash_backup.cpp     Read-only HTTP full-chip flash dumper (:8099)      │
└───────────────────────────────┬──────────────────────────────────────────────┘
                                │ Internal UART0 (PA14 TX / PA13 RX)
                                │ 115200 8N1 idle ↔ 460800 8N1 during E0 stream
                                │ Framed: 55 01 <len:u32be> <cmd> <data> <sum8>
                                ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ Chip 2 — Lighting & BLE Controller (Freqchip FR801xH Cortex-M3, 128 KB ROM)   │
│ Firmware: Stock Govee base + reproducible ARM Thumb BootGuard + Patch 2      │
│           Bank A = untouched golden stock anchor (automatic rollback target) │
│           Bank B = custom BootGuard + Patch 2 (active)                       │
│                                                                              │
│  ├── Stock base preserved: built-in scenes, native effects, BLE OTA,         │
│  │                         power-rail sequencing, hardware calibration       │
│  ├── BootGuard:           PMU direct-reset WDT + RAM fault catcher +         │
│  │                        6-boot Bank B counter → bit-clear +0x58 → Bank A   │
│  └── Patch 2 hooks:       E3 discovery, E0 direct LED/PWM stream, E4 fast    │
│                           baud, E5 RF/button push, E1/E2 cold-start mic,     │
│                           E6 motor control & E7 PSU budget (H60B0), low dim  │
└───────────────────────────────┬──────────────────────────────────────────────┘
                                │ Direct hardware peripherals
                                ▼
   H6072 Lyra:  132 RGB LEDs (PB6 SPI) · Warm/Cold White 20 kHz PWM (PC2/PC3)
                RF Remote Receiver (PD7) · 8 kHz I²S Microphone
   H60B0 Uplighter:  8-LED Side Ring (PD6 SPI) · Ripple RGB (PC6 SPI) +
                     Ripple WW/CW 15 kHz PWM (PB7/PB6) · Bottom WW/CW (PD1/PD0)
                     Ripple Motor PWM (PC4, 15–180 Hz fwd/rev/pendulum)
                     2 Physical Buttons / 14 Gestures (PB1/PB5) · 8 kHz I²S Mic
```

---

## 2. Four-Chip Hardware & Verified Flash Map

Every flash offset below was verified from matching double-read full-chip backups on real hardware (never guessed from generic board definitions).

### Wi-Fi Modules (Realtek AmebaZ2)

| Property | H6072 Lyra (`RTL8720CF`) | H60B0 Uplighter (`RTL8720CM`) |
|---|---|---|
| **Flash size** | 2 MiB (`0x200000`) | 4 MiB (`0x400000`) |
| **Bootloader** | `0x004000+0x008000` (serial-selecting, no `"fw1 USE"`) | `0x004000+0x008000` (serial-selecting, no `"fw1 USE"`) |
| **OTA1 / OTA2** | `0x00C000+0xE0000` / `0x0EC000+0xE0000` (896 KiB each) | `0x00C000+0x1D0000` / `0x1DC000+0x1D0000` (1,856 KiB each) |
| **ESPHome `kvs`** | `0x1F8000+0x7000` (`tail 0x1FF000+0x1000`) | `0x3FB000+0x4000` (`tail 0x3FF000+0x1000`) |
| **Protected stock data** | `0x1FF000` (SDK Wi-Fi restore sector) | `0x3F7000` (GIDv2), **`0x3F8000` (Matter factory DAC/keys)**, `0x3FA000` (GID backup) |
| **Wi-Fi UART0 pins** | `PA14` TX / `PA13` RX (`1024 B` RX buffer) | `PA14` TX / `PA13` RX (`1024 B` RX buffer) |
| **ESPHome YAML** | [`esphome/librevee-h6072.yaml`](../../esphome/librevee-h6072.yaml) | [`esphome/librevee-h60b0.yaml`](../../esphome/librevee-h60b0.yaml) |
| **Measured UDP latency** | `2.91 ms` min / **`6.81 ms` median** / `17.22 ms` p90 | `2.89 ms` min / **`4.05 ms` median** / `8.41 ms` p90 |
| **Stage 2 image size** | `591,777 B` (of `917,504 B` slot) | `605,425 B` (of `1,900,544 B` slot, 34.5% flash, 5.1% RAM) |
| **A/B Boot Guard** | Live-confirmed `'armed: boot confirmed'` | Live-confirmed `'armed: boot confirmed'` |

> **Critical rule for H60B0 Wi-Fi:** LibreTiny's generic `generic-rtl8720cm-4mb-1712k` default places `kvs` at `0x3F8000+0x8000`, which would destroy the per-unit Matter attestation certificate and private keys. `esphome/librevee-h60b0.yaml` relocates `kvs` to `0x3FB000+0x4000`, keeping `0x3F7000–0x3FAFFF` 100% untouched.

### Lighting & BLE Controllers (Freqchip FR801xH Cortex-M3)

Both controllers share a nearly identical 128 KiB mask ROM (`131,069 / 131,072` bytes identical; `boot_select` and `ROM main` 100% bit-for-bit identical) and remap whichever flash bank boots to XIP base `0x01000000`.

| Property | H6072 Lyra Controller | H60B0 Uplighter Controller |
|---|---|---|
| **Stock base / HW** | `2.04.10` / HW `3.02.00` | `1.00.15` / HW `3.05.01` (`8018HD`) |
| **Flash size** | 512 KiB (`0x80000`) | 1 MiB (`0x100000`) |
| **Bank A (golden stock)** | `0x00000–0x39FFF` (`0x3A000`, 232 KiB) | `0x00000–0x68FFF` (`0x69000`, 420 KiB) |
| **Bank B (Patch 2)** | `0x3A000–0x73FFF` (`0x3A000`, 232 KiB) | `0x69000–0xD1FFF` (`0x69000`, 420 KiB) |
| **BootGuard boot log** | `0x73000–0x73FFF` (last 4 KiB of Bank B; `0xFC` = healthy) | `0xD1000–0xD1FFF` (last 4 KiB of Bank B; `0xFC` = healthy) |
| **Controller UART0** | `PD0` RX / `PD1` TX | `PA4` RX / `PA5` TX |
| **Serial boot (recovery)** | `PA2` / `PA3` (`115200` baud, ~30 ms `freqchip`/`FR801HOK`) | `PA2` / `PA3` (`115200` baud, ~30 ms `freqchip`/`FR801HOK`) |
| **BLE OTA link** | Plain `fe00` (XOR checksum) | Encrypted `fe00` (`E7 01`/`E7 02` AES-128-ECB + RC4) |
| **LED / PWM outputs** | `PB6` 6 MHz SPI (132 RGB) · `PC2`/`PC3` 20 kHz WW/CW (`0..2399`) | `PD6` SPI (8 RGB ring) · `PC6` SPI (ripple RGB) + `PB7`/`PB6` 15 kHz WW/CW (`0..1700`) · `PD1`/`PD0` 15 kHz bottom WW/CW (`0..2399`) |
| **Power-rail GPIOs** | `PC1`, `PD4` | `PC5`, `PD5`, `PC7` (LED rails), `PC0` (motor rail) |
| **Extra peripherals** | `PD7` RF remote (100 µs Timer0) · 8 kHz I²S mic | `PC4` PWM4 ripple motor (`15–180 Hz`) · `PB1`/`PB5` buttons (14 gestures) · 8 kHz I²S mic |
| **Patcher & size** | [`tools/controller_patch_h6072.py`](../../tools/controller_patch_h6072.py) (`+1,928 B`) | [`tools/controller_patch.py`](../../tools/controller_patch.py) (`+2,880 B`) |
| **BLE OTA uploader** | [`tools/controller_ota_h6072.py`](../../tools/controller_ota_h6072.py) | [`tools/controller_ota_h60b0.py`](../../tools/controller_ota_h60b0.py) |

---

## 3. UART Protocol & Custom `E0`–`E7` Extension Contract

All traffic between the Realtek Wi-Fi chip and the Freqchip lighting controller uses Govee's length-prefixed frame format:

```text
55 01  <length: u32 big-endian>  <cmd: u8>  <payload: length-1 bytes>  <sum8>
       └── length = 1 + len(payload); sum8 = sum(all preceding bytes) & 0xFF
```

### Standard Govee Commands (Preserved 100%)
- **Boot handshake:** `81`/`82` (versions), `A8` (device state/identity), replies to controller clock/config requests (`C8`, `CA`, `CC`, `CE`, `CF`, `13`). Provisioning, cloud, and reset requests are never acknowledged.
- **Control:** `86` (power), `87` (brightness), `88` (colour/Kelvin), `83` (20-byte `33`/`A3`/`AA` `ptReal` commands for scenes, segments, zones, routines, hardware read-back), `30` (Razer `BB` packets).
- **Live state push:** `C0`/`C1`/`C2`/`C3` (controller reports), `63`/`64` (`ptReal` replies forwarded via `pt_reply` for `librevee.sync_hardware`), plus H60B0 `AA 42` tail (live `ripple`/`side`/`bottom` zone state, Kelvin, speed, and bottom brightness).

### Custom Patch 2 Extensions (`E0`–`E7`, Strictly `E3`-Gated)

`PatchGate` in [`components/librevee_lamp/lamp_core.h`](../../components/librevee_lamp/lamp_core.h) sends an empty `E3` probe at link-up (`probe_patched_controller: true`). **If a stock controller does not reply with `protocol >= 2`, `PatchGate` declares it stock and refuses every `E0`–`E7` frame permanently.**

| Opcode | Direction | H6072 Lyra (`proto=2 id=3 caps=0x1F px=132`) | H60B0 Uplighter (`proto=2 id=4 caps=0x7F px=8`) |
|---|---|---|---|
| **`E3`** | Both | Probe → reply `[02, 03, 1F, E8, 03, 84]` (`max_lease=1000 ms`, `132 px`) | Probe → reply `[02, 04, 7F, E8, 03, 08]` (`max_lease=1000 ms`, `8 px`) |
| **`E0`** | Wi-Fi → Ctrl | **404 bytes:** `seq:u16`, `lease_ms:u16`, `pixels[396]` (132×RGB, bottom-to-top mapped by HA), `ww:u16`, `cw:u16` (`0..2399`, PSU-capped). `lease_ms=0` stops stream. Ignored while the lamp is off (live in `v9`); lease 0 is still accepted. | **35 bytes:** `seq:u16`, `lease_ms:u16`, `ring[24]` (8×RGB), `ripple_rgb[3]`, `ripple_cw:u8`, `ripple_ww:u8`, `bottom_cw:u8`, `bottom_ww:u8`. Drives all 3 zones simultaneously (PSU-capped). |
| **`E1` / `E2`** | Ctrl ↔ Wi-Fi | `E2 01`/`00` enables/disables opt-in mic reports (always off at boot). Auto-calls `AUDIO_INIT` if needed, flushes stale ring-buffer backlog on cold-start (works while lamp is off), drains up to 4×128 samples/tick (full 8 kHz rate), and emits `E1 <level> <beat> <peak>` at ≤ 10 Hz. `E2 00` only stops reports/draining: stock runs its audio chain from boot and never stops it, so that is the stock idle state. | Same, plus **cold-starts** the `8 kHz` I²S codec and audio analyser independently of music scenes (works even when lamp is off). |
| **`E4`** | Both | On-demand UART0 fast baud: Wi-Fi negotiates `460800` only while `E0` streams, auto-reverts to `115200` after `500 ms` idle, `1500 ms` Wi-Fi silence, or `2000 ms` controller timeout. A stream whose last lease has run out (the producer vanished without `stream_stop`: Home Assistant crashed, Wi-Fi lost) is forgotten by the planner, so the UART returns to `115200` instead of staying fast with keep-alives. | Same fail-safe `115200 ↔ 460800` state machine. |
| **`E5`** | Ctrl → Wi-Fi | Pushes decoded `PD7` RF remote key presses (triggers HA `librevee_rf_remote` event and hands control back from active streams/previews). | Pushes 2-byte `[button_id, gesture]` for all 14 `PB1`/`PB5` gestures (triggers HA `librevee_button` event and hands control back). |
| **`E6`** | Wi-Fi → Ctrl | *(not applicable)* | Ripple motor control (`PC4`/`PWM4` + `PC0` rail): `mode` (`0`=stock, `1`=forward, `2`=reverse, `3`=pendulum), `freq_hz` (`0` or `15–180 Hz`), `osc_period_s` (`3–60 s`, safe `150 ms` stop before flip). |
| **`E7`** | Wi-Fi → Ctrl | *(not applicable)* | Opt-in combined 3-zone PSU budget (`100–150%`, resets to `100%` on every boot; per-zone ceilings stay strictly `<= 100%`). |

### Direct DDP Receiver (`UDP :4048`, External Screen-Sync & Audio-Sync)

When `ddp: true` is configured on `librevee_lamp:`, the Wi-Fi chip opens a LwIP fast-select UDP socket on port `4048` (`ddp_port`) speaking **Distributed Display Protocol (DDP v1)** for **Hyperion, SignalRGB, LedFX, xLights, and WLED sync**:

- **Auto-discovery (`DDP_FLAG_QUERY`):** Answers `id 0xFA` (status) and `id 0xFB` (config) with compact JSON reporting manufacturer `"Librevee"`, SKU (`H6072`/`H60B0`), and pixel count (`132` on H6072, `9` on H60B0).
- **Pixel mapping:**
  - **H6072 Lyra (patched):** 132 RGB pixels (`396 B`, top-to-bottom reversed when `ddp_reverse: true`, plus optional `4 B` `ww`/`cw` u16le if `400 B` sent) → direct `E0` + automatic `E4` `460800` baud.
  - **H60B0 Uplighter (patched):** 8-LED side ring (`0..23`) + `PC6` ripple RGB (`24..26`, 9 standard RGB pixels = `27 B`) + optional `4 B` (`27..30`: `ripple_ww`, `ripple_cw`, `bottom_ww`, `bottom_cw` = `31 B`) → direct 35-byte `E0` + `E4` `460800` baud.
  - **Stock controllers:** Automatically downsamples RGB to Razer `B0` (`<= 16` pts H6072, `<= 9` pts H60B0) once `E3` probing concludes.
- **Safety:** Strictly enforces `stream_ready_()` (`writes_ready_() && light_.on`) so stray LAN UDP packets never turn on an off lamp, and never fires stock Razer fallback while `E3` probing is in flight. The same holds for LAN Razer packets on the stock path (`lan_api: stream_only`/`full`): they are dropped while the lamp is off or the `E3` probe is undecided, except the Razer "exit" command, which always passes.

---

## 4. Dual-Layer Safety & Automatic A/B Rollback

Both chips on both lamps implement software-assisted A/B rollback so an application bug, Wi-Fi misconfiguration, or runtime fault automatically falls back to a known-good image without opening the lamp.

### Layer 1: Wi-Fi Chip (`boot_guard:` in `components/librevee_lamp/boot_guard.cpp`)
1. **Boot-time geometry check:** Reads the Realtek ROM export table (`fw_img_export_info_type_t`) and refuses to activate (`INERT`) unless the ROM table, YAML `ota1`/`ota2` offsets, and serial-selecting bootloader all match.
2. **Failed-boot counter:** Uses bit-clear-only writes in the running slot's last 4 KiB sector. After `2 min` healthy uptime with Wi-Fi connected (`confirm_after: 2min`, `require_wifi: true`), marks the boot confirmed (`'armed: boot confirmed'`).
3. **Automatic fallback:** If a new firmware fails to confirm `12` times in a row (above ESPHome `safe_mode`'s `10` boots), `BootGuard` clears byte `+0xE8` (`type_id`) inside the running slot's HMAC-signed header so the AmebaZ2 ROM skips it and boots the other valid slot.
4. **Surviving future ESPHome OTAs (`preserve_fallback_on_ota: true`):** Stock LibreTiny invalidates the old slot on every OTA. `BootGuardComponent` hooks `OTAGlobalStateListener::OTA_COMPLETED`, verifies `new_serial > current_serial`, and calls `lt_ota_image_revalidate(loaded)` so the previously working ESPHome build stays valid as an automatic A/B fallback across every future update.

### Layer 2: Lighting Controller (`BootGuard` in `tools/controller_patch*.py`)
1. **Bank A permanent anchor:** Untouched golden stock firmware stays in Bank A (`2.04.10` `v8` on H6072, byte-identical to the original `v6`; `1.00.15` `v2` on H60B0). Custom `BootGuard + Patch 2` runs in Bank B (`v9` on H6072; `v3` on H60B0).
2. **Hardware watchdog + RAM fault catcher:** At the end of `user_entry(0)` (after `SCB->VTOR = 0x20000000` and SRAM flash helpers are ready), `BootGuard` arms the FR801xH PMU hardware watchdog in direct-reset mode (`irq_en = 0`, 15 s — escapes even `cpsid i` or ROM `b .` hangs) and hooks `HardFault`/`BusFault`/`UsageFault` vectors in SRAM.
3. **6-boot confirmation & Bank B rollback:** Tracks unconfirmed boots in Bank B's last 4 KiB sector (`0x73000` on H6072; `0xD1000` on H60B0). Once BLE + app tasks run cleanly for >60 s, marks the sector `0xFC` (healthy). If Bank B crashes or hangs 6 times in a row, `BootGuard` verifies hardware remap registers (`0x50000018 == BANK_B_OFFSET && 0x50000014 == 0x01000000`), bit-clears Bank B's `+0x58` check word (`0x51525251 → 0`), and resets — causing the mask ROM to boot untouched golden stock from Bank A.

### Honest Residual Risk Boundaries
Neither rollback mechanism can recover from (a) a corrupt header or early crash *before* `setup()` / `user_entry(0)` runs, or (b) power loss during the one-time write that places a golden stock anchor in Bank A. Those rare cases require wired serial recovery (`PA2`/`PA3` on FR801xH; UART download pins on AmebaZ2). A half-written Bank A is as dangerous as a corrupt one: the controller's boot ROM does not check images and a rollback does not look at Bank A first, so an interrupted Bank A flash must be repeated until it verifies.

### Known Faults of the Live Controller Images (simulator review, 2026-12-24)
None is worth a controller flash on its own. Bundle them into the next controller build:

| Lamp | Fault | Smallest fix | Until then |
|---|---|---|---|
| H6072 `v9` | With microphone reports on (`E2 1`) the patch empties the audio buffer on every pass, so the stock music modes starve. | Drain only the samples above 256. | The Wi-Fi firmware pauses the reports while a stock music mode runs. |
| H6072 `v9` | A stream that ends without its lease-0 frame within 1 s of the 23.3 h clock wrap can stay on screen; a fast baud rate can revert once at the same moment. | Compare elapsed time modulo `0x05000000`. | The Wi-Fi firmware always ends a stream with lease 0. |
| H60B0 `v3` | Leaving a stock music mode stops the audio analysis, and `E2 1` alone does not restart it. | Restart the analysis on `E2 1`. | The Wi-Fi firmware sends `E2 0`, `E2 1` when the reports fall silent. |
| H60B0 `v3` | An `E0` frame lights a lamp that is switched off (the H6072 image already ignores it). | Check bit 0 of `0x20004609` before switching the rails on; still accept lease 0. | The Wi-Fi firmware stops the stream when the lamp reports off. |
| H60B0 `v3` | Rounding lets the combined power cap reach 1027.9 of 1024 (+0.38 %). | Round the load up. | Not noticeable. |

---

## 5. Wireless Flashing Workflows (Zero Disassembly)

### Wi-Fi Module Migration (`stock → stock serial bump → Stage 1 ESPHome → full backup → Stage 2 ESPHome`)
1. **H6072 (`tools/h6072_ble_provision.py` + `tools/h6072_local_ota_bridge.py`):** Provisions a local `baseUrl` over plain BLE `0xA1 0x11` (via an ESPHome Bluetooth proxy), answers HTTPS `:443` registration with an Amazon Root CA 1 cert, handles QCloud TLS MQTT `:8883` (`CONNECT` 12-byte remaining-length drain + `channelRollback`), and serves `wifiCheckVersion` + HTTP `:80` Range OTA.
2. **H60B0 (`tools/h60b0_ble_provision.py` + `tools/h60b0_local_ota_bridge.py`):** Provisions `baseUrl` over encrypted BLE `0xA1 0x11`, serves HTTPS `:443` (`urls.otaUrl` + `wifiCheckVersion`), runs a minimal TLS MQTT `:8883` responder (`CONNACK`/`SUBACK`/`PINGRESP` so stock `1.06.24` syncs NTP and stops reconnect churn), and paces HTTP `:80` Range transfers in 4 KiB chunks (`SO_SNDBUF=32768`).
3. **Mandatory safety order on every new unit:**
   - First deliver a stock-identical serial bump (`2.06.02 → 2.06.99` or `1.06.24 → 1.07.99`) to prove delivery and slot switching.
   - Next deliver Stage 1 ESPHome (`lan_api: off`, `boot_guard` disabled, `flash_backup` enabled).
   - Take **two matching full-chip flash backups** (`2 MiB` or `4 MiB`) over `:8099/flash.bin` and verify the real ROM partition table at `0x000000`.
   - Upgrade over native encrypted ESPHome OTA to Stage 2 (`lan_api: stream_only` + `boot_guard` with `preserve_fallback_on_ota: true`), verify `'armed: boot confirmed'`, and switch the Home Assistant Librevee entry in-place under **Configure** to `transport: esphome`.
   - Remove temporary local DNS overrides and stop the bridge immediately afterward.

### Lighting Controller Migration (BLE OTA via ESPHome Bluetooth Proxy)
- **Tools:** [`tools/controller_ota_h6072.py`](../../tools/controller_ota_h6072.py) (plain `fe00`) and [`tools/controller_ota_h60b0.py`](../../tools/controller_ota_h60b0.py) (encrypted `E7 01`/`E7 02` AES-128-ECB + RC4).
- **Live H6072 controller image (`firmware/H6072_controller_patch2_v3.bin`, `v9` on Bank B since 2026-12-16 20:16 EST, stock `v8` in Bank A):** 2 % scene/music brightness floor (`2 + 98·bri/100`, RGB strip only), `E0` frames ignored while the lamp is off (lease 0 still accepted), exact `<= 1024` power cap. `E2 00` still only stops mic reports/draining: stock never stops its audio chain after boot, so that is already the stock idle state. Flashed with the 2-step procedure (stock into Bank A, then patched into Bank B, dry-run first); details, flash record and numbers in [`custom-controller-firmware.md`](custom-controller-firmware.md) §16.
- **Recovery after a BootGuard rollback:** six quick boots roll the controller back to Bank A, but the boot log keeps its six "unconfirmed" marks, so a Bank B re-flashed with the normal uploader would roll back again on its first boot (the uploader's erase stops short of the log sector). Pass `--erase-bootguard-log` to either tool to erase the whole inactive bank including the log sector (Bank B target only; the tool checks that the log reads all `FF` before it streams; mutually exclusive with `--check-bootguard-sector`). Without a rollback you do not need it. Unit-tested against the fake chip, not run on silicon.
- **Bridge and server tools:** `tools/ota_and_mqtt_server.py` requires `--bind-ip <LAN IPv4>` (no default) and creates its certificate folder with mode `0700`; `tools/h6072_local_ota_bridge.py` writes its certificate and identity key with `0600` in a `0700` folder, like the H60B0 bridge.
- **BLE exposure (stock behaviour):** the H6072 controller's OTA service `fe00` is plain BLE with no encryption: anyone within Bluetooth range can read flash and memory and flash an image. The H60B0 uses AES-128-ECB + RC4, but the key is the same in every H60B0 image, so it is obfuscation, not protection. Patch 2 does not change this and deliberately does not lock it: the same service is the recovery path, and closing it would lock out our own OTA. The exposure is Bluetooth range only; BootGuard's A/B rollback still protects against a bad image in Bank B.
- **Hard safety invariants built into both uploaders:**
  - Always defaults to `--dry-run` (must pass `--flash` explicitly).
  - Enforces `--expect-running-version` and `--expect-target-bank` so Bank A is never overwritten accidentally.
  - Refuses to write anything but the unmodified factory image (checked by SHA-256) into Bank A, the BootGuard fallback, and says what to do if a Bank A flash is interrupted.
  - Enforces a `< 3.8 s` chunk/erase window guard (under the FR801xH 5 s BLE OTA watchdog) with zero streaming retries.
  - Performs **100% pre-reboot `0x06` flash read-back verification** (using the `+0x80000` un-remapped alias for H6072 Bank A) before ever sending `0x09` commit/reboot.
  - Always ensures Bank A holds golden unmodified stock before flashing `BootGuard + Patch 2` into Bank B.

---

## 6. Codebase & Documentation Map

Use this table to jump straight to the right file for any task:

| Want to understand or change… | Open these files | Deep-dive docs |
|---|---|---|
| **Home Assistant lamp state, commands, services** | `custom_components/librevee/lamp.py`, `frames.py`, `models.py`, `services.yaml` | [`docs/lamps.md`](../lamps.md) |
| **Encrypted ESPHome transport & UDP bypass** | `custom_components/librevee/esphome_transport.py`, `lan.py`, `config_flow.py` | [`docs/lamps.md`](../lamps.md) · [`docs/devices/esphome-lamps.md`](esphome-lamps.md) |
| **35 fps H6072 / 50 fps H60B0 live animation & cross-room sync** | `custom_components/librevee/stream_engine.py`, `stream_sync.py`, `effects/ws_api.py`, `preview.py` | [`docs/lamps.md`](../lamps.md) · [`docs/devices/effect-format.md`](effect-format.md) |
| **AI Look Builder & Palettes** | `custom_components/librevee/ai/`, `palettes/` | [`docs/ai-effects.md`](../ai-effects.md) · [`docs/palette-sources.md`](../palette-sources.md) |
| **Lucent Light Card UI** | `custom_components/librevee/www/librevee-light-card.js` | [`docs/lamps.md`](../lamps.md) |
| **Wi-Fi ESPHome C++ protocol core & adapter** | `components/librevee_lamp/lamp_core.h`, `librevee_lamp.cpp`, `boot_guard.cpp`, `flash_backup.cpp` | [`docs/devices/esphome-lamps.md`](esphome-lamps.md) |
| **Wi-Fi ESPHome Device YAMLs** | `esphome/librevee-h6072.yaml`, `esphome/librevee-h60b0.yaml` | [`docs/devices/esphome-lamps.md`](esphome-lamps.md) |
| **Stock Wi-Fi reverse-engineering** | `tools/prepare_esphome_ota.py`, `tools/h6072_*.py`, `tools/h60b0_*.py` | [`docs/devices/h6072-wifi.md`](h6072-wifi.md) · [`docs/devices/h60b0-wifi.md`](h60b0-wifi.md) |
| **Lighting controller hardware & decompiled maps** | `tools/controller_backup.py` | [`docs/devices/h6072-light-controller.md`](h6072-light-controller.md) · [`docs/devices/h60b0-light-controller.md`](h60b0-light-controller.md) |
| **Controller `BootGuard + Patch 2` & BLE OTA** | `tools/controller_patch_h6072.py`, `tools/controller_patch.py`, `tools/controller_ota_h6072.py`, `tools/controller_ota_h60b0.py` | [`docs/devices/custom-controller-firmware.md`](custom-controller-firmware.md) |
| **Govee Home app & BLE encryption study** | `docs/devices/govee-app.md`, `docs/devices/unused-hardware.md` | [`docs/devices/README.md`](README.md) |
| **Project status, release history & open work** | `docs/HANDOFF.md`, `AGENTS.md` | [`docs/HANDOFF.md`](../HANDOFF.md) |

---

## 7. Verification Matrix (Offline, Zero Hardware Touched)

All automated tests run against loopback fakes, host-compiled C++ harnesses, or Capstone/Unicorn ARM emulators — never against real household lamps:

```bash
# 1. Home Assistant integration, LAN/ESPHome transport, AI, palettes, card contract
pytest tests/test_lamp_frames.py tests/test_lan.py tests/test_lamp.py \
       tests/test_lamp_platform.py tests/test_esphome_lamp_transport.py \
       tests/test_h60b0_patch2.py tests/test_card_contract.py \
       tests/test_effects.py tests/test_ai.py tests/test_palettes.py
node --check custom_components/librevee/www/librevee-light-card.js

# 2. Wi-Fi C++ protocol core & BootGuard fake-flash tests (requires C++ compiler)
pytest tests/test_lamp_core.py

# 3. Wi-Fi OTA bridges & AmebaZ2 packager self-test
pytest tests/test_h6072_ota_bridge.py tests/test_h60b0_ota_bridge.py
python3 tools/prepare_esphome_ota.py --self-test

# 4. Controller ARM Thumb BootGuard + Patch 2 Unicorn emulation & BLE OTA uploaders
pytest -rs tests/controller_sim tests/test_controller_backup.py \
           tests/test_controller_ota_h6072.py tests/test_controller_ota_h60b0.py

# 5. ESPHome firmware compile checks (both lamps)
esphome compile esphome/librevee-h6072.yaml
esphome compile esphome/librevee-h60b0.yaml
```
