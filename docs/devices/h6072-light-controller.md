# H6072 Lyra light controller

**Observed** (static analysis of official `H6072_controller_HW3.02.00_SW2.04.10.bin`, 218,772 bytes, plus read-only Bluetooth 128 KiB boot ROM dump and full physical 512 KiB flash backup from an H6072 unit on 2026-12-15): the H6072 lighting/Bluetooth controller uses the **same Freqchip FR801xH mask ROM** as the H60B0 Uplighter (`docs/devices/h60b0-light-controller.md`), paired with a **512 KiB SPI flash chip** (`0x80000`) and an unencrypted Bluetooth link. Function addresses below use the image's `0x01000000` XIP base; offsets are from the start of the 2.04.10 file.

**Status update (2026-12-16):** Custom **`BootGuard + Patch 2`** controller firmware built on this analysis ([`tools/controller_patch_h6072.py`](../../tools/controller_patch_h6072.py)) is now **live-verified on H6072 hardware** (`v9` on Bank B = Patch 2 v3, `0x73000..0x73001 = fc fc`, golden stock `2.04.10` `v8` (byte-identical to the earlier `v6`) untouched on Bank A; see [`custom-controller-firmware.md`](custom-controller-firmware.md#16-controller-bootguard-pmu-watchdog--fault-rollback-unicorn-verified-2026-12-15) and [`lamp-firmware-architecture.md`](lamp-firmware-architecture.md)). Sections below preserve the original static/ROM/flash analysis; every finding is marked **Observed** or **Inferred**.

---

## 1. Image, chip, ROM and flash layout

| Item | Evidence |
|---|---|
| Image header (`0x00–0x5F`) | **Observed:** Freqchip SDK `jump_table_t`: Govee checksum `0x7C94E3FE` (`0x00`, verified with `govee_crc` over `0x100..end`), `image_size = 0x3A000` (232 KiB bank), marker `0x33333333` (`0x08`), Thumb entry `0x01019EED` (`0x0C`), RAM/heap init `0x0101A209` (`0x10`), stack `0x2000BFF0` (`0x14`), `firmware_version = 0` in the OTA file (`0x18`), `system_option = 0x4F` (`0x2C`), `handshake_to = 30` (`0x4A`, ~30 ms serial boot window on PA2/PA3), `boot_uart_pc_en_magic = 0` (`0x4B`), check word `0x51525251` (`0x58`). |
| Size & free bank room | **Observed:** file length `218,772` bytes (`0x35694`), leaving **`18,796` bytes (`0x496C`, ~18.4 KiB)** free before the end of the `0x3A000` bank. |
| CPU & mask ROM | **Observed:** 16/16 direct ROM calls and **124/124** Thumb veneers (`5f f8 00 f0`) match `tools/controller_sim/rom_symbols.json` (FR801xH SDK `syscall.txt`) with zero mismatches. **Observed (live read-only 128 KiB ROM dump `H6072_controller_rom_2026-12-15.bin`):** identical to the H60B0 boot ROM on **131,069 of 131,072 bytes**; only 3 bytes at `0x1E808–0x1E80A` differ (FPB ROM-to-flash patch target). `boot_select` (`0x21A4–0x2700`) and `ROM main` (`0x193FC–0x19600`) are **100% bit-for-bit identical**. |
| Flash size & banks | **Observed (full read-only dump + ROM simulation):** the fitted SPI flash chip is **512 KiB (`0x80000`)** — `raw[0x3A000:0x80000]` is an exact byte-for-byte mirror of `raw[0xBA000:0x100000]`. Bank A is `0x00000–0x39FFF` (232 KiB), Bank B is `0x3A000–0x73FFF` (232 KiB), settings/identity live in `0x77000–0x7CFFF`, BLE bond sectors at `0x7D000–0x7EFFF`, and Freqchip factory calibration (`FREQUUU...`) at `0x7F000`. **Critical remap behaviour observed on hardware:** when Bank B is active (`fw_ver = 3` vs Bank A's `fw_ver = 2`), the FR801xH hardware remap intercepts `0x06` reads of `0x00000–0x39FFF` and returns Bank B twice; reading `0x80000–0xFFFFF` bypasses the remap window and wraps modulo 512 KiB to yield the true un-remapped physical flash (Bank A = `2.04.05`, `fw_ver = 2`, CRC `0x8463DAA3`, 217,816 B; Bank B = `2.04.10`, `fw_ver = 3`, bit-for-bit identical to the official file except `0x18 = 3`). Confirmed in `tools/controller_sim/rom.py` (`RomBoot` selects Bank B via remap `0x01000000+0x3A000 → 0x0103A000`). Because Bank B is running, the next controller update would erase Bank A (the boot anchor). |
| Boot & recovery rules | **Observed (identical ROM `0x21A4`/`0x2398`):** Bank A (`0x00000`) is the anchor (`0x33333333` at `+0x08`, `0x51525251` at `+0x58`). Higher unsigned 32-bit `firmware_version` (`+0x18`) wins (tie goes to A). **No ROM checksum verification, no boot counter, no automatic fallback** if the chosen bank crashes or loses Bluetooth. Every power-up offers the ~30 ms serial boot window (`freqchip` / `FR801HOK`) on **PA2/PA3 at 115200 baud** before the application starts. |

---

## 2. Pins, LED driver, segments and white mixing

**Observed** (`0x0100E3F0` LED init, `0x0100BC90` segment renderer, `0x0100DD84` CCT mixer, `0x0100E030–0x0100E1C4` output writer, `0x0100FA20` RF receiver, `0x01019058` audio init, `0x0100B4C4`/`0x010191C0` UART init):

| Function | Pins, timing and limits | Evidence |
|---|---|---|
| Addressable RGB strip | **PB6** (Port 1, Pin 6, mux 4 = SSP0 data out) at **6 MHz** (`0x005B8D80`). Drives **132 addressable RGB positions** (`0x84` pixels × 3 bytes = `0x18C` = 396 bytes). | **Observed** (`0x0100E458–0x0100E46E`, `0x0100BCDE`, `0x0100AF46`). Also has a secondary I²C output branch (`0x50064000`, 401-byte `3A 01 01 8C ...` packet, `0x0100E038–0x0100E096`) gated by a runtime flag at `0x20004BA0`; LED init sets `0x20004BA0 = 1` (`0x0100E4BE`) selecting the SPI path. |
| Warm / cool white LEDs | **PC2** (Port 2, Pin 2, mux 3 = PWM2) and **PC3** (Port 2, Pin 3, mux 3 = PWM3), both **20 kHz** (`0x4E20`), full-scale count `2399` of `2400`. | **Observed** (`0x0100E47C–0x0100E4B2`, `0x0100DD84`). **Inferred:** which of PC2/PC3 is warm vs cold needs board/hardware evidence. |
| Enable / power GPIOs | **PC1** (Port 2, Pin 1, GPIO OUT = HIGH) and **PD4** (Port 3, Pin 4, GPIO OUT = HIGH). | **Observed** (`0x0100E3FC–0x0100E442`). **Inferred:** LED rail or peripheral enable lines. |
| RF remote receiver | **PD7** (Port 3, Pin 7, GPIO IN) sampled by Timer0 (`0x50020000`) at **100 µs** (`0x64`, IRQ 1). Decodes 4-byte packets checked with `(b0 ^ b1 ^ b2 ^ 0xA5) & 0x3F == b3 & 0x3F`. | **Observed** (`0x0100FA20–0x0100FAB8`). Matches the Lyra's bundled RF remote control. |
| Microphone / audio | Internal audio codec + **I²S IRQ 9** (priority 4) at **8000 Hz** (`0x1F40`), feeding a **1024-byte (`0x400`) audio ring buffer** at `0x2000524C`. Read by music/FFT routines (`0x01018FF0`, callers `0x0100585E`, `0x01014732`, `0x010147CA`). | **Observed** (`0x01019058–0x010190B4`, `0x01018FF0`). |
| Internal Wi-Fi UART0 | **PD0 RX / PD1 TX** (Port 3, Pins 0 and 1, mux 5), **115200 baud** (`BAUD_RATE_115200 = 8`), 512-byte (`0x200`) ring buffer. (Differs from H60B0's PA4/PA5.) | **Observed** (`0x0100B4C4`, config struct `0x0102F428`, `0x010191C0`). |
| Debug UART1 | **PA2 / PA3** (Port 0, Pins 2 and 3, mux 6), 115200 baud (`0x50058000`). | **Observed** (`0x01000178–0x01000194`). Same pins as the ROM serial boot window. |
| Temperature / current ADC | **None.** Zero references to the SAR ADC peripheral (`0x50090000`). | **Observed absence.** |

### Settled: segment count and pixel layout

- **Logical segments (`33 05 15`): hard-capped at 8.** **Observed** (`0x0100BC90`): `cmp r6, #8; bls ...`; any count > 8 logs `[error] too more segment numbers, please reset color_segm_num less than 9` and aborts.
- **Physical mapping:** the **132** (`0x84`) addressable RGB positions are divided across the active segment count (`132 / 8 = 16` remainder `4`): the first **4 segments get 17 pixels each** and the remaining **4 segments get 16 pixels each** (`4 × 17 + 4 × 16 = 132`).
- **Razer streaming (`0x30` / `BB ... B0`):** **Observed** (`0x0100AF0C–0x0100AF5C`): divides the same **132** pixels (`movs r0, #0x84; udiv r0, r0, r8`) across the incoming point count `r8` (explaining why 16-point LAN Razer streaming works smoothly on H6072 while H60B0 caps at 9).
- **Render tick:** **20 ms** (50 fps; `0x0100B53E: cmp r0, #0x13; bls`).

### Brightness, per-pixel RGB cap and white-temperature mixing (`2000–9000 K`)

- **Brightness floor (`0x0100E2F4`):**
  - Mode `0x15` (colour/segments): `effective = 3 + 97 × brightness / 100` (floor 3%).
  - Other modes (scenes/music): `effective = 30 + 70 × brightness / 100` (floor 30%).
- **Per-pixel RGB current cap (`0x0100E11C–0x0100E182`):** if `R + G + B > 490` (`0x1EA`, ~64% of 765), each channel is scaled proportionally by `490 / (R + G + B)`, after optional per-channel white-balance gains (`50 + raw/2` %, default 100%).
- **Dual-channel white PWM mixer (`0x0100DD84`, `0x01002874`):** **Observed:** accepts **2000–9000 K** (`sub r0, r7, #0x7D0; cmp r3, #0x1B58`) with a piecewise-linear curve around **5500 K** (`2000 + 3500`, IEEE-754 constants `3500.0`, `1559.0`, `840.0`, `2399.0`):
  - **2000–5500 K** (`t = (K − 2000) / 3500`): channel A = `1559 × t`, channel B = `2399 − 840 × t`.
  - **5500–9000 K** (`u = (9000 − K) / 3500`): channel A = `2399 − 840 × u`, channel B = `1559 × u`.
  - Unlike the H60B0 (whose warm + cold always sum to 100%), the Lyra drives **both** white channels to `1559 / 2400` (~65% each, ~130% combined single-channel equivalent) at **5500 K**. Any nonzero target in `1..59` is clamped up to `60` (`0x3C`, ~2.5% duty) to avoid flicker.

---

## 3. UART0 protocol to the Wi-Fi chip

**Observed** (`0x0100AA58` TX builder, `0x0100B294` RX parser, table `0x0102F440`): identical framing to H60B0: `55 01 <len:u32le> <cmd:u8> <payload> <sum8>` (max TX payload `0x1C5` = 453 bytes at `0x0100AA74`, RX buffer 512 bytes).

| Cmd (RX) | Handler | Behaviour |
|---|---|---|
| `0x81` | `0x0100AB01` | Identity query → TX `0xC0` |
| `0x82` | `0x0100AD9F` | Full state query → TX `0xC1` |
| `0x83` | `0x0100AA1B` | Inject 20-byte app frames into the shared BLE command queue |
| `0x86` | `0x0100B20F` | Power on/off → TX `0xC1` |
| `0x87` | `0x0100ADD1` | Brightness → TX `0xC2` / `0xC1` |
| `0x88` | `0x0100B195` | Colour / Kelvin (`2000–9000 K`) → TX `0xC3` / `0xC1` |
| `0xA4`, `0xA5` | `0x0100A9D1`, `0x0100AA11` | Wi-Fi provisioning status replies |
| `0xA8` | `0x0100A941` | Store Wi-Fi HW/SW/MAC block (controller requests via `0xC8` if missing, `0x0100AB64`) |
| `0xAA` | `0x0100A915` | Set local clock/calendar |
| `0xAC` | `0x0100AA25` | Wi-Fi / cloud link state |
| `0x30` | `0x0100B129` | Razer streaming (`BB <lenBE16> <op> <data> <xor>`: `B0` frame, `B1` enter/exit, `B3` query → TX `0x03` with `B2` state) |
| `0x40`, `0x41` | `0x010188CC` (post-table) | Forward to raw BLE heads `0x3F` / `0xAB` (GID/Matter passthrough, matching `D0`/`D1` on Wi-Fi) |

**Observed:** commands **`0xE0–0xE7` are completely unused** in the 12-entry dispatch table (`0x0102F440`) and post-table handler (`0x010188CC`).

---

## 4. Bluetooth and OTA service (`fe00`)

- **No encryption (Observed):** unlike H60B0, there is **no AES S-box** in `H6072_controller_HW3.02.00_SW2.04.10.bin`, no `E7 01`/`E7 02` session handshake, and both the control service (`00010203-...-1910`, `2b10`/`2b11`) and the Freqchip OTA service (`02f00000-...-fe00`, `ff00`–`ff03`) operate in **plain unencrypted bytes**.
- **OTA GATT handler (`0x010001F8`):** `ff01` write (`handle idx 0xA`, `0x01000284`) calls `app_otas_recv_data` (`0x01000574`) directly without decryption; `ota_gatt_report_notify` (`0x010002D8`) sends `ff02` notifications directly without encryption.
- **Read-only maintenance commands (`0x06` flash read, `0x08` memory/ROM read):** **Observed** (`0x01000758`, `0x0100077E`, `ff00` callback `0x01000540`): identical wire format to H60B0 (`<op:u8><pkt_len=9:u16le><addr:u32le><len:u16le>`), no range checks. For `len <= 10` data returns inline in `ff02`; for `len > 10` (up to `ff00` max 600 bytes) the chip sends a 10-byte `ff02` ack and serves raw bytes on one `ff00` read, then resets its pending read opcode to `0x0A` (`0x0100055E`). Because the Lyra negotiates an ATT MTU of **247 bytes** (observed live and in tablet captures), `tools/controller_backup.py` uses **240-byte chunks** so each `ff00` read completes in a single ATT Read without relying on Read Blob.
- **OTA write/finish (`0x03`, `0x04`, `0x05`, `0x09`):** identical to H60B0 (`govee_crc` over `0x100..end`, no cryptographic signature check, automatic `firmware_version = running + 1`, alternates `0x0` ↔ `0x3A000`). Same bricking and PA2/PA3 recovery constraints as H60B0 (`docs/devices/custom-controller-firmware.md` §6).

---

## 5. BLE / app command table (`33`, `AA`, `A3`, `A1`)

**Observed** (`0x0102EAE8` 24-entry main table + 8-entry `33 60` sub-table at `0x0102EBA8`, dispatcher `0x01004656`, `A3` multi-packet handler `0x010048AC`; cross-checked against Govee Home 7.8.10 `com.govee.straightfloorlamp.MusicModeV1` and `com.govee.shared.config.h6072.*`):

| Opcode | Handler | Behaviour and exact payload layout (after the 2-byte head+opcode) |
|---|---|---|
| `33/AA 01` | `0x01003C15` | Power on/off (`payload[0]`). |
| `33/AA 04` | `0x01003CB9` | Master brightness (`0..100`). |
| `33/AA 05` | `0x01004015` | **Mode multiplexer — ONLY 5 modes accepted** (`0x04`, `0x0A`, `0x0F`, `0x15`, `0x16`; anything else — including `33 05 13` — logs `[error] Wrong mode type...` at `0x01004226`):<br>• **`04`** Scene: `<code_lo> <code_hi>`.<br>• **`0A`** DIY: `<code_lo> <code_hi>` (or 4 bytes when `[0x0D] == 3`).<br>• **`15 01`** Colour/segments: `<R> <G> <B> <kelvin_hi> <kelvin_lo> ... <mask_lo @10> <mask_hi @11>`. If `kelvin != 0`, clears all 8 RGB segments (`[0x1B..0x32]`) and drives whole-lamp white PWM (`0x01002874`) — **no per-segment white exists**. If `kelvin == 0`, `(1, 1, 1)` is mapped to `(0, 0, 0)` and RGB is written to bits `0..7` of the mask.<br>• **`15 02`** Per-segment brightness: `<bright> <mask_lo> <mask_hi>` (`[0x33 + bit]`, bits `0..7`).<br>• **`15 03`** All-8-segment brightness in one frame: `<b0> <b1> <b2> <b3> <b4> <b5> <b6> <b7>`.<br>• **`0F`** **Classic Music Mode** (NOT `0x13`!): `<submode> <sensitivity> ...`. For `submode == 4`: `<subparam0> <color_en> [R G B]`. For `submode in {0, 2, 6, 7, 8}`: `<color_en> [R G B]`. Multi-packet music submodes `{50, 77, 78, 79, 80, 81}` upload via `A3 41` then select with `33 05 0F <submode> <sens>` (corroborated by `MusicModeV1.java`).<br>• **`16`** **Abstract Music (`ab_music`)**: `<param1> <param2> <sens>` (`0xFF` keeps local sensitivity); paired with `A3 42`. |
| `AA 06`, `AA 07` | `0x01003BD9`, `0x01003B31` | Controller SW (`2.04.10`) and HW (`3.02.00`) versions. |
| `33 09` | `0x01003AB1` | Set real-time clock; notifies Wi-Fi chip via UART `0xC7` (`0x01003B20`). |
| `33/AA 11` | `0x0100394D` | **Sleep fade — 4 payload bytes (differs from H60B0's 10-byte layout):** `[0]` enable (`[0x124]`), `[1]` start brightness clamped `>= 10` (`[0x125]`), `[2]` minutes capped `<= 240` (`[0x127]`), `[3]` minutes capped `<= 240` (`[0x126]`). No RGB/CCT fields. |
| `33/AA 12` | `0x010033FD` | **Wake alarm — 6 payload bytes (differs from H60B0's 12-byte layout):** `[0]` enable (`[0x11D]`), `[1]` final brightness `>= 10` (`[0x11E]`), `[2]` hour `< 25` (`[0x11F]`), `[3]` minute `< 61` (`[0x120]`), `[4]` repeat day mask (`[0x121]`), `[5]` ramp minutes `>= 10` (`[0x122]`). No mode/RGB/CCT fields. |
| `33/AA 23` | `0x01003679` | **Four timers:** `[0]` slot `0..3`, `[1..4]` 4 timer bytes stored at `state + 0x10D + slot*4`. |
| `33/AA A3` | `0x010035B3` | **Gradient toggle:** `[0]` = `0` or `1` (`[0x1A]`; rejects `> 1` with reply byte `1`). |
| `AA A5` | `0x010034C5` | **Segment read-back (1-based groups `1..3`):** `[0]` = group `1`, `2`, or `3` (`cmp r3, #3; bls` then `subs r3, #1`, so `0` underflows!). Returns 3 segments per group (`<bri> <R> <G> <B>` × 3) where slot `s = (group - 1)*3 + k` maps to bit `s` = Lyra index `7 - s`. |
| `33/AA BA` | `0x0100335D` | **Eye Protection (added in `2.04.10`):** `33 BA 01 <enable> <R_pct> <G_pct> <B_pct>` (clamped `0..100`, default `00 64 64 64` as observed in `govee-app.md`). Applies `50 + raw/2` % per-channel gain before the 490 RGB sum cap (`0x0100E11C`). |
| `33/AA 60` | `0x010032F1` | **Music Sync DreamView / Group Control Master** (8-entry sub-table `0x0102EBA8`, subcodes `0x01..0x08`): `01` (`0x01003165`) enable/disable group master, `02` (`0x01003029`) `MUSIC_FEAST_MODE` submode, `05` (`0x01002FB1`) `ble_msg_op_slave_device`, `07` (`0x01002F45`) `ble_msg_clean_all_slave` (`0xFF` clears all). The Lyra can act as a BLE central master driving slave lamps (`[debug] <Client %d> ...`). |
| `AA 14/20/21`, `33/AA 0E/0F/40/A4/A6/EE/EF` | `0x01003543`..`0x010038D7` | Wi-Fi HW/SW/MAC (`20`/`21`/`14`), sub-device info (`A4`/`A6`), keepalive/status (`EE`/`EF`). |
| `33 FF` | `0x01003A15` | Factory reset/test (`0x010052B4`); sends UART `0xC5` to Wi-Fi chip (`0x01003A60`). |
| `A3` multi-packet | `0x010048AC` | Assembles up to 512 B (`0x200043A8`); dispatches byte `[0]`: `01`/`02` scenes (`0x01007EF0`), `03` graffiti (`0x01004A96`), `04` DIY (`0x010049A4`), `41` music block (`0x01003D56`), `42` `ab_music` block (`0x01004AD0`), `51` sub-device list (`0x01004AC2`), `60` group control (`0x01004AAE`). |

---

## 6. RF remote buttons, UART state pushes, flash map and `2.04.05` → `2.04.10` diff

- **7-button 433 MHz RF remote (`0x0102F83C`, Observed):**
  - `0x07` (`0x0100F515`): Power toggle (starts/stops group control; pushes UART **`0xC1`** via `0x0100ABD6(1)`).
  - `0x01` (`0x0100F589`): Brightness +20% up to 100% (pushes UART **`0xC2`** via `0x0100ADA4(1)`).
  - `0x19` (`0x0100F5BD`): Brightness −20% down to 1% (pushes UART **`0xC2`** via `0x0100ADA4(1)`).
  - `0x0F` (`0x0100F5F1`): Cooler white +1400 K (`0x578`) up to 9000 K (pushes UART **`0xC3`** via `0x0100AE14(1)`).
  - `0x1A` (`0x0100F641`): Warmer white −1400 K (`0x578`) down to 2000 K (pushes UART **`0xC3`** via `0x0100AE14(1)`).
  - `0x0C` (`0x0100F711`): 7-colour cycle (pushes UART **`0xC3`**). Also implements a hidden factory reset: pressing Power (`0x07`) then Colour (`0x0C`) 10 times (`cmp r3, #9; bls`) resets and reboots.
  - `0x09` (`0x0100F699`): Cycles classic music mode `0x0F` through `[0, 4, 8, 2, 6, 7]` (does **not** push `C1`/`C2`/`C3`).
- **UART TX callers (all 13 call sites to `0x0100AA58`, Observed):** `0xC0` (identity reply), `0xC1` (full state reply & push on RF power and BLE power-on via `33 05`), `0xC2` (brightness push), `0xC3` (colour/Kelvin push on RF colour/CCT and BLE `33 05 15 01` when Kelvin != 0 or whole-bar mask `0xFF`), `0xC4` (Wi-Fi provisioning from `A1 11`), `0xC5` (factory reset from `33 FF`), `0xC7` (time from `33 09`), `0xC8` (request Wi-Fi info `A8` if missing), `0xCA` (status/time request), `0x63` (BLE frame reply/echo), `0x03` (Razer `B2` state). **Resolves `h6072-wifi.md` §3.3 / §7.3 #2:** the H6072 controller **does** proactively push `C1`/`C2`/`C3` to the Wi-Fi chip on RF remote and BLE power/brightness/whole-bar-colour changes (not on music mode or partial-segment edits).
- **Physical 512 KiB flash storage above Bank B (Observed in live backup `H6072_controller_flash_phys512k_2026-12-15.bin`):** `0x74000–0x76FFF` erased; `0x77000` lighting state; `0x78000` & `0x79000` SKU identity (`H6072`); `0x7A000` segment/app state (including 8-segment brightness array); `0x7B000` saved scene/DIY buffer; `0x7C000` BLE MAC record; `0x7D000–0x7EFFF` BLE bond storage (erased); `0x7F000` Freqchip calibration (`FREQUUU...`).
- **Diff `2.04.05` (Bank A, 217,816 B) → `2.04.10` (Bank B, 218,772 B) (Observed):** only two functional additions: **Eye Protection (`33/AA BA 01`, `[debug] eye protection en(%d) (%d) (%d) (%d)`)** and **GID BLE↔UART passthrough** (`UART 0x40`/`0x41` ↔ BLE `0x3F`/`0xAB`).

---

## 7. SRAM map, UART baud rates & H6072 Patch 2 blueprint (Observed 2026-12-15)

- **Exact 48 KiB SRAM map (`0x20000000–0x2000BFFF`):** `0x20000000–0x2000007F` RAM vector table (`SCB->VTOR = 0x20000000` set in `user_entry(0)` @ `0x01019F92`), `0x20000080–0x20000B57` ROM jump table/data/bss, `0x20000B60–0x20000BAB` QSPI cache switch, `0x20000BB0–0x200037C7` RAM-resident ISRs + `govee_crc` (`0x20000C8C`) + QSPI flash write/erase wrappers (`0x20000C50`, `0x2000147C`, `0x20001564`), `0x20003800–0x2000402F` app `.data`, `0x20004030–0x2000611B` app `.bss`, `0x2000611C–0x20006643` BLE dynamic tables, `0x20006644–0x2000A9FF` `ke_mem` Heap 3 (17,340 B), `0x2000AA00–0x2000BFEF` MSP stack (5,616 B, initial SP `0x2000BFF0`). **No provably unused SRAM pocket exists for blind `0x07` code injection** (largest static gap is 56 B).
- **Key Patch 2 hook addresses & buffers:**
  - **Free flash in Bank B:** `0x01035694..0x0103A000` = `18,796 B` total (`14,700 B` before a reserved 4 KiB BootGuard log sector at `0x39000..0x39FFF`, physical `0x73000..0x73FFF`).
  - **UART RX hook (`0x0100B400`):** stock already accepts up to **`460 B`** payloads (`cmp.w r3, #0x1CC`) inside a 512 B RX ring buffer — enough for a full 132-LED RGB (396 B) + warm/cold white + lease `E0` frame (~408 B) with zero buffer changes. Hooking at `0x0100B400` bypasses stock's `co_printf` hex-dump loop (`0x0100B40A..0x0100B432`).
  - **Single-point effect gate (`0x200040E0` + `0x01001F52`):** stock already checks mode-pause flag `*(uint8_t*)0x200040E0` inside `lamp_main_tick` (`0x01001EEC`). Hooking the sole `bl 0x0100E2E0` at `0x01001F52` runs `E0` lease expiry + `E1` mic reporting cleanly and restores stock via `0x01001FE0()` (when on) or `0x01001F9C()` (when off).
  - **LED / PWM / Mic buffers:** 396 B target RGB `0x20004888`, smoothed RGB `0x20004A14`, WS2812 GRB output `0x20004BAC`; PWM ch 2 (`PC2` Warm White) curr/tgt `0x20005DC4`/`0x20005DD2`, PWM ch 3 (`PC3` Cold White) curr/tgt `0x20005DD0`/`0x20005DC6`, hardware writer `0x01001448(ch, 20000, duty)`; Mic `ringbuf_t*` pointer at `0x2000524C` (8 kHz mono `int16_t` PCM, 1,024 B heap ringbuf, API `0x01019024` count / `0x01018FF0` drain).
  - **Combined RGB + Dual-White PSU safety cap:** stock never drives RGB and white simultaneously. Any `E0` handler driving both MUST enforce `load_rgb + load_w <= 1024` (where `load_rgb = sum_132(R+G+B)*1024/64680` and `load_w = (ww+cw)*1024/3118`), scaling proportionally so total draw never exceeds 100% of the factory PSU rating.
  - **UART0 high-speed baud rates (ROM `0x0001FC70`, 14.7456 MHz clock):** `idx 8` = `115200` (boot default), `idx 9` = `230400`, **`idx 10` = `460800`** (`div = 2`, 0.00% err, 8.9 ms/412 B frame), **`idx 11` = `921600`** (`div = 1`, 0.00% err, 4.5 ms/412 B frame) — all natively supported by RTL8720CF LibreTiny UART0 (`< 0.1%` err). Always boot at `115200` and switch dynamically via `E4` with 2 s fallback timeout.
- **`BootGuard` + Patch 2 builder (`tools/controller_patch_h6072.py`, verified in Unicorn with real 128 KiB mask ROM and live-verified on H6072 hardware):**
  - Appends **`+1,912 B` (`0x778`)** to stock `2.04.10` in the earlier v7 image (`0x35694 → 0x35E0C`, `govee_crc = 0xC814E421`). The image now live, `firmware/H6072_controller_patch2_v3.bin` (**live since 2026-12-16 20:16 EST as `v9` on Bank B**; carries the fixes below) is **`+1,928 B` (`0x788`)**: `0x35694 → 0x35E1C`, `220,700 B`, **12,772 B** free before the reserved BootGuard log sector `0x39000..0x39FFF` / physical `0x73000..0x73FFF`, `govee_crc = 0x9FB7C1B9`, sha256 `725a5103c026d341fdabe4daefcf0a6ebdc039775fa04aae7e24c71e3c453742`. Uses 31 B of the provably unused 56 B SRAM gap (`0x200037C8..0x200037FF`).
  - **`BootGuard` + PMU WDT + RAM fault catcher (hooked at `0x01019FD2`):** runtime Bank B guard (`*(u32*)0x50000018 == 0x3A000 && *(u32*)0x50000014 == 0x01000000`; 100% inert on Bank A), patches `vec[2..6]` (`0x20000008..0x20000018`) to reset via `SCB->AIRCR` + ROM `platform_reset(0)`, arms `wdt_init(0, 15)` + `wdt_start()`, logs `0xFE` → confirms `0xFC` at 60 s healthy uptime in `0x73000..0x73FFF` (preserving unconfirmed failure counts across sector wraps), and after 6 consecutive unconfirmed boots bit-clears Bank B's check word `0x3A058 → 0` so the mask ROM deterministically boots untouched stock Bank A.
  - **Patch 2 features (all gated by `E3` probe `[02, 03, 1F, E8, 03, 84]`):**
    - `E0`: 404-byte 132-LED RGB + dual-white PWM stream with WS2812 `SSP0` busy spin-wait (`<= 10 ms`), per-pixel `R+G+B <= 490`, `ww,cw <= 2399`, `ww+cw <= 3118`, combined PSU cap `load_rgb + load_w <= 1024`, and clean white PWM zeroing + stock restore on lease expiry, `lease_ms == 0`, RF press, or mutating stock UART commands (`0x83`/`0x86`/`0x87`/`0x88`/`0x30`; non-lighting `0xAA`/`0xA4`/`0xA5` do not interrupt a stream).
    - `E0` skips stock's per-channel white-balance calibration (`((c>>1)+0x32)/100`), which is only applied when stock's flag at `+0x1A5` is set (default 100 % = off). **Power cap exact (live in v9):** the PSU load of the incoming frame is rounded **up** before scaling, so the scaled frame never exceeds the `1024`-unit cap in exact arithmetic; the earlier v7 image rounded down and an adversarial frame (`ww = cw = 781` plus RGB sum 32398) reached 1.0019 of it (+0.19 %). Costs at most ~0.2 % of brightness on frames within 2 units of the cap.
    - `E0` **while the lamp is off (live in v9):** frames with `lease_ms != 0` are ignored (no LED, no PWM, no pause flag; stock's off state stays dark and unchanged); `lease_ms == 0` is still accepted and releases an existing lease. The earlier v7 image lit the LEDs for up to the 1 s lease.
    - `E2`/`E1`: opt-in cold-start microphone control & `<= 10 Hz` PCM reports (default OFF; `AUDIO_INIT` null-buffer guard, stale ring-buffer flush on `E2 01`, and 4×128-sample/tick full 8 kHz drain loop — works cleanly while lamp is off). **`E2 00` stops the reports and the drain and nothing else, by design:** stock itself runs `AUDIO_INIT` (codec, I2S, IRQ 9, ring buffer) once at boot from its start-up code (`0x01001DB4`, its only caller), and the stock image has no audio stop routine (the audio driver at `0x0100118C..0x010012B4` has init, enable and read entry points but no disable, and nothing outside `AUDIO_INIT` touches IRQ 9), so the running chain *is* the stock idle state and there is nothing to restore. A hand-written codec/IRQ shutdown would put the chip in a state stock never produces and cannot be tested on silicon, so it was deliberately not added. After `E2 00` the patch makes no audio access at all (simulator: zero sample-count/drain/`AUDIO_INIT` calls over 10 ticks; three on/off/on cycles each cold-start cleanly with the stale flush). Unlike the H60B0, which has a stock mic stop.
    - `E4`: dynamic UART0 baud switch (`8..11` = `115200..921600`) with old-baud ACK, ROM flush, and 2,000 ms auto-revert to `115200`.
    - `E5`: RF remote key push (`0x0100FC0E`).
    - Brightness floor for scenes/music (`0x0100E32A`, one immediate: `movne r4, #0x1e → #2`; `effective = 2 + 98*bri/100`; mode `0x15` keeps its own stock 3 % floor). **Live in v9** (v7 had `#3`, a 3 % floor). The stock renderer clamps tiny non-zero codes (G 1..2 → 3, B 1..3 → 4, R unclamped) and rounds every channel below ~50/255 down to 0. At 2 % a full-white pixel is a clean `5/5/5`, pure red/green/blue are 5, orange `255,120,0` is `5/3/0`, and a 200-grey is `4/4/4`; dim greys (about 60-130/255) still shift to `1-2/3/4` and anything under ~30/255 is off. A 1 % floor was built first and rejected because full white came out `2/3/4` (tinted). Proved by running the real stock gain loop in the simulator (`test_real_renderer_led_codes_at_the_2_percent_floor`). The white PWM gain (`0x20005DA9`) is not written by this path, so warm/cold white are unaffected.
  - Verified by `tests/controller_sim/test_h6072_patch.py` (**27/27 tests passing**, real 128 KiB ROM + `phys512k`) and live on hardware: `v9` on Bank B (check word `0x51525251`, header version 9), `0x73000..0x73002 = fc fc fc` after >60 s, live `E3` `proto 2 id 3 caps 0x1F px 132`, flashed 2026-12-16 20:11-20:16 EST through the wired PoE proxy (stock `v8` into Bank A first, then this image into Bank B; both 100 % `0x06` read-back matches, zero retries). Live behaviour of the three fixes (2 % floor on a lit strip, `E0` while off, cap at the frame level) has NOT been looked at on the lamp yet; only the simulator proves them.
