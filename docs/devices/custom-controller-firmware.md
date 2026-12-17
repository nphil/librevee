# Custom light-controller firmware: feasibility and design

Research checkpoint, 2026-12-15. The light controller drives the LEDs, motor and buttons. The [Wi-Fi module](esphome-lamps.md) is a separate computer. Evidence includes the H60B0 1.00.15 application, Freqchip documentation, app classes, a private read-only controller flash and ROM backup, and offline simulation. **Observed** in a file or emulator does not mean installed on hardware. **Inferred** claims need independent confirmation.

**Status update (2026-12-16):** Custom **`BootGuard + Patch 2`** controller firmware is now **live and healthy on BOTH lamps** (H6072 Lyra `v9` on Bank B (Patch 2 v3), `0x73000..0x73001 = fc fc`; H60B0 Uplighter `v3` on Bank B, `0xD1000 = 0xFC`), with untouched golden stock images permanently anchored on Bank A (`2.04.10` `v8` on H6072, byte-identical to the original `v6`; `1.00.15` `v2` on H60B0). See **§16–§17** below for the final live-verified architecture, safety guards, and BLE OTA uploaders (`tools/controller_ota_h6072.py`, `tools/controller_ota_h60b0.py`). Sections 1–15 preserve the original reverse-engineering evidence.

Detailed hardware and command maps stay in [`h60b0-light-controller.md`](h60b0-light-controller.md); this document is the plan built on them.

## 1. Summary

- **H60B0:** the application identifies a Freqchip FR801xH-family controller. The active application matches the captured stock version except for a version counter. The older bank and boot ROM are preserved. This is not a tested restore.
- **H6072:** the official controller image `2.04.10` (hardware `3.02.00`) was obtained from Govee's update service with the owner's account on 2026-12-15 (`firmware/H6072_controller_HW3.02.00_SW2.04.10.bin`, 218,772 bytes, SHA-256 starts `73f4d930`, git-ignored), and both the 128 KiB boot ROM and full physical 512 KiB flash (read via 1 MiB wrap-around to bypass Bank B's hardware remap) were backed up via `tools/controller_backup.py` on 2026-12-15. Full analysis is in [`h6072-light-controller.md`](h6072-light-controller.md). **Observed:** the Lyra runs the **same FR801xH mask ROM** (131,069/131,072 bytes identical; `boot_select` and `ROM main` 100% bit-for-bit identical) on a **512 KiB** flash chip with `0x3A000` (232 KiB) banks (Bank A = `2.04.05` `fw_ver 2`, Bank B = `2.04.10` `fw_ver 3` running), plain unencrypted BLE/OTA, 132 addressable RGB pixels on PB6 + dual 20 kHz white PWM on PC2/PC3, and `E0–E7` free in its 12-entry UART table (`0x0102F440`). Patch 2 is feasible in principle (`18,796` bytes free in the `0x3A000` bank; hook UART dispatch at `0x0100B438`/`0x0100B458` and LED output `0x0100DCE0`/`0x0100DD48` inside `0x0100E2F4`, plus audio ring buffer `0x2000524C`), and would unlock direct 132-pixel RGB + dual-white PWM streaming and mic reports. **Same recovery blocker as H60B0 (plus anchor risk):** the identical FR801xH boot ROM has **no automatic fallback, no boot counter and no ROM checksum check**, and because Bank B is active, the next OTA would erase Bank A (the boot anchor) — recovery from a bad controller flash still requires wired PA2/PA3 serial boot (`freqchip`/`FR801HOK`, ~30 ms window), so no custom controller firmware goes onto either lamp without a spare.
- **Boot risk:** the ROM-backed simulator shows that the old bank is not an automatic rescue after a crash. Losing Bluetooth may remove the only accessible update path. There is no proven unused working memory for an in-place trial.
- **Current scope:** offline simulation and validation of lighting behaviour within stock limits. Hardware timing, power, thermal headroom and independent recovery remain unverified.

## 2. Which chip each lamp uses

| | H60B0 Uplighter | H6072 Lyra |
| --- | --- | --- |
| Controller versions | hardware `3.05.01`, software `1.00.15` | hardware `3.02.00`, software `2.04.10` |
| Chip family | **Observed:** Freqchip FR801xH (SDK `1.03.16` jump table, ROM symbol match, platform string `8018HD`). | **Observed (app):** `OtaType.parseHardVersion` maps major version `3` to Freqchip: `3.02.xx` → `FRK_02`, `3.05.xx` (not listed) → `FRK_DEF`. Both select the same updater class (`FrkOtaStrategy`, kind `NORMAL`). **Inferred:** same chip family and same update code; exact part unknown. **Observed (official image `2.04.10`, 2026-12-15):** the same SDK image header as the Uplighter: marker `0x33333333`, check word `0x51525251`, Govee checksum `0x7C94E3FE` valid over `0x100…end`, `system_option` `0x4F` and `handshake_to` `30` (serial boot on the default pins, as on the H60B0), entry `0x01019EED`, `image_size` `0x3A000` (232 KB bank; the image itself is 214 KB). The image has Govee's own BLE and UART sources (`govee_uart.c`) and the SDK BLE stack paths. Exact part still unread. |
| Package | **Inferred:** a 48-pin FR8018H-class part. The firmware uses ports PB, PC and PD; the datasheet gives port D only to the QFN48 FR8018HA (31 GPIO). The datasheet lists 512 KB of flash for that part, but the image needs 1 MB (§3), so the fitted part is a larger-flash variant ("8018HD" in the image). | Unknown. |
| CPU and memory | **Observed (datasheet):** ARM Cortex-M3, 128 KB mask ROM holding the Bluetooth stack and boot loader, 48 KB SRAM, flash run through an 8 KB cache. | **Inferred:** same. |
| Peripherals that matter | **Observed (datasheet, SDK `driver_plf.h`):** 6-channel PWM (`0x500E0000`), SPI (`0x50040000`), 2 UARTs, I²S (`0x50070000`), PDM microphone input, 16-bit audio ADC with microphone amplifier, 4-channel 10-bit SAR ADC (`0x50090000`), watchdog, SWD debug on PC6/PC7. | **Inferred:** same. |

**Observed (app, dex `ChipOtaStrategyFactory`, `xs1`):** other Freqchip hardware versions use different update kinds: `3.06` erases longer (`LONG_ERASE`), `3.07` and `3.08` ship two separately linked images (A/B area), `3.04` is an "AI" variant. Neither lamp is one of those.

## 3. Flash map and boot (H60B0)

| Flash offset | Contents | Evidence |
| --- | --- | --- |
| `0x00000–0x68FFF` | Bank A, 420 KB | **Observed:** header `image_size = 0x69000`; update target is `0` or `0x69000` (`0x0102fd5c`). |
| `0x69000–0xD1FFF` | Bank B, 420 KB | As above. The flash controller remaps whichever bank runs to address `0x01000000`, so one image works in both banks (SDK `ota.c`). |
| `0xD2000–0xFCFFF` | Outside both banks; erase allowed here even outside an update | **Observed:** the RAM erase helper (`0x20001d18`, copied from file `0x50cd8`) refuses addresses below `2 × image_size` or past `0x100000` unless an update is running. **Inferred:** EasyFlash settings live here; not mapped. |
| `0xFD000`, `0xFE000` | Bluetooth storage (bonding, keys) | **Observed:** passed to the stack init (`0x01007228`). |
| up to `0x100000` | End of flash: 1 MB | **Observed:** erase guard bound. |

**Image header** (first `0x60` bytes, SDK `jump_table_t`; observed values for 1.00.15):

| Offset | Field | Value / rule |
| --- | --- | --- |
| `0x00` | Govee checksum (SDK: `reserved_data`) | `0xE49531FE`; checked by the update finish (§4). |
| `0x04` | `image_size` (bank size) | `0x69000` |
| `0x0C` | entry | `0x010306E5` |
| `0x18` | `firmware_version` | `0` in the file; the lamp overwrites it during the update (§4). The ROM compares this 32-bit word between the two banks (below). |
| `0x2C` | `system_option` | `0x4F` (bit 14 clear: serial boot on the default pins) |
| `0x4A` | `handshake_to` | `30` (serial-boot window: 30 poll steps of about 1 ms each, below) |
| `0x4B` | `boot_uart_pc_en_magic` | `0` (would be `0x55` to move serial boot to PC6/PC7) |
| `0x58` | check word | `0x51525251`; the ROM refuses a bank without it |

**Boot (observed in the ROM dump, `firmware/H60B0_controller_rom_2026-12-15.bin`, 128 KB, SHA-256 starts `ec53a969`; addresses below are ROM addresses; the ROM runs in Unicorn in the tests, §15).** After reset (vector `0x821`) the ROM main (`0x193FC`) calls the boot select `0x21A4`, copies 0x5C header bytes to RAM `0x20000080`, sets the stack from header `0x14`, and calls the image entry (header `0x0C`) with stages 0, 2, 3 and 4. It arms the ROM watchdog only if header `0x2C` bit 10 is set (inferred; this image has `0x4F`, so it does not). The ROM vector table is the only one the application uses (the image never writes `VTOR`); its fault vectors are endless `b .` loops.

*Which bank* (`0x2398`, the image locator; it reads the flash through the window at `0x01000000`):

1. Bank A's header must have marker `0x33333333` at `0x08` (`0x11111111` means a two-stage image whose application header sits behind a first stage, not used here) **and** the check word `0x51525251` at `0x58`. Otherwise the ROM finds **no image**, and ignores bank B even if it is perfect: **bank A's header is the anchor.**
2. Bank B's header is at A + `image_size` (`0x69000`, from A's header offset `0x04`). If B lacks the check word `0x51525251`, bank A boots.
3. If both are valid, the ROM compares the 32-bit word at `0x18` of each, unsigned. **A ≥ B: bank A boots (a tie goes to A). A < B: bank B boots.** Bank B is run by writing three registers at `0x50000014` (A's window base `0x01000000`), `0x50000018` (size `0x69000`) and `0x5000001C` (B's address `0x01069000`), which makes the flash window show B at `0x01000000` (the register roles are inferred from when they are written; the SDK describes the same remap).
4. **Never checked by the ROM:** the checksum at offset 0, the image body, the size field beyond locating B. A bank whose body is garbage but whose two header words are right is booted.

Today bank A has version 2 and bank B version 1, so A boots; the update service writes `running + 1` into the bank it installs (§4), which is why the newest install always wins.

*Serial boot window* (`0x21A4`, handshake `0x2278`, byte read `0x26F0`). On **every** power-up and reset, before the application starts, the ROM sets up UART 0 (`0x50050000`, 115200 baud, table at `0x1FC70`) on **PA2 and PA3** (function 5) and sends the 8 ASCII bytes `freqchip`. It then waits for 8 bytes: each poll step waits 10 × 100 cycles of the system clock (about 1 ms) and reads without blocking. The wait is `handshake_to` (header `0x4A`) steps, clamped to 5..250 (`0xFE` together with header `0x2C` bit 9 skips the window; this image has 30 and bit 9 clear, so about 30 ms; the millisecond figure is derived from the delay loop, not measured). If the 8 bytes are exactly `FR801HOK` the ROM answers `ok` and runs its download command loop (7-byte request header: command, 32-bit argument, 16-bit length). Any other 8 bytes end the window at once (no retry), a partial magic just waits. The PC tool therefore repeats `FR801HOK` while the lamp is power-cycled. PC6/PC7 are used instead only if header `0x4B` is `0x55` and `0x2C` bit 14 is set (not here). The dispatcher (`0x2438`) has commands for writing and reading memory and flash, an unlock (`MAGIC`), erase, CRC and MD5, running a function at an address, changing the baud rate, ending the session and reading the flash ID; their exact encodings were not decoded or run, the vendor tool (§6) speaks them.

*If no image is found* (bank A invalid) the ROM still offers the window (30 steps), then **resets itself** (`0x195D0`, a system-reset request) and repeats forever. **There is no fallback bank, no boot counter, no trial boot and no checksum in the ROM.** A chosen image that crashes is chosen again at every boot (higher version wins every time); the ROM never switches to the other bank by itself.

**Observed (startup `0x010306e4`):** the application re-reads the header option and returns the serial pins to normal use.

**Observed (header `0x2C`, string `wdt_rest` at file `0x4dfa0` next to a PC/LR fault print):** a watchdog reset handler exists. Its timeout was not decoded.

**Observed (update notification in the 2026-12-14 capture, [`govee-app.md`](govee-app.md) §1):** the 1.00.15 erase reply ended at `0x00053000`, so the update was written to bank A. **Inferred:** the lamp ran 1.00.12 from bank B before, and that older image is probably still intact at `0x69000`.

## 4. The Bluetooth update path

**Transport.** Service `02f00000-0000-0000-0000-00000000fe00`; write `…ff01`, notify `…ff02`, read `…ff00` (bulk read data), `…ff03` (status). On the H60B0 every write and notification passes through the same AES/RC4 codec as normal app traffic (`0x0103052c` decrypts before calling the state machine `0x0102ff74`; `0x01030648` encrypts replies). **Inferred:** on the H6072 the link is plain, as its normal control traffic is ([`govee-app.md`](govee-app.md) §1).

**There is no update over the UART.** **Observed:** `0x0102ff74` has exactly one caller, the Bluetooth write handler (`0x010305f2`). The Wi-Fi chip cannot reflash the controller over its serial link. **Inferred:** it could do it over the air with its own Bluetooth radio acting as a central (both Realtek parts have Bluetooth).

**Command set** (decrypted payload, first byte = opcode; replies `result, opcode, length:u16, data`). App side observed in `FrkOtaStrategy` and `FrkCommand`; lamp side in `0x0102ff74`.

| Opcode | Request | What the lamp does |
| --- | --- | --- |
| `00` | `00` | Returns the storage type (OR `0x10`). |
| `01` | `01 06 00 …` | Returns the flash offset of the bank that is **not** running (the update target). |
| `02` | `02` | Returns the running image's `firmware_version`. |
| `03` | `03 09 00 <size:u32>` | Erases the target bank in 4 KB sectors up to `size` (refuses `size > image_size`); returns the end address. Timeout 25 s in the app. |
| `04` | `04 09 00 <size:u32>` | Starts a transfer of `size` bytes (refuses `size > image_size`). |
| data | `<seq:u16> <bytes>` | `seq` must be exactly previous + 1 (a jump of more than one aborts the update via `0x0102fe84`); `0xFFF0` marks the last chunk. Every tenth chunk the lamp sends `02 0B …` (app waits for it). Chunks are 220 bytes when the phone gets a 257-byte MTU. The first 256 bytes (the header) are held in RAM, not written yet. |
| `05` | (internal) | Written chunks; on the header chunk the lamp checks `firmware_version` (offset `0x18`) and, if it is not higher than the running one, sets it to running + 1 (lines `0x0103030c–0x0103033c` area of `0x0102ff74`). |
| `06` | `06 … <addr:u32> <len:u16>` | Reads `len` bytes of **flash** from any offset (`app_boot_load_data`), served through `ff00`. No range check. |
| `07` | `07 … <addr:u32> <len:u16> <data>` | Copies `data` to **any memory address**. No range check. |
| `08` | `08 … <addr:u32> <len:u16>` | Reads `len` bytes from **any memory address** (ROM, RAM, registers, flash window), served through `ff00`. |
| `09` | `09` | Finish: recomputes the checksum over flash `base + 0x100 … base + size` and compares it with the header's first word. Match: writes the held 256-byte header, replies success and reboots after 100 ms (`0x0102ff10`). Mismatch: reports failure; the header is never written, so the bank stays unbootable and the old image keeps running. |

**The checksum** (`0x20001868` + `0x2000183c`, copied from file `0x50934`/`0x508f0`; table at `0x0104e148` is the standard reflected CRC-32 table). **Observed and verified:** recomputing it over file bytes `0x100` to the end of the 1.00.15 image gives exactly `0xE49531FE`, the value at offset 0. It is not standard CRC-32: each step indexes the table with bits 8–15 of the running value.

```python
def govee_crc(data, table):      # table = standard CRC-32 table (0x77073096, ...)
    crc = 0
    for b in data:               # data = image[0x100:]
        q = int(crc / 256) if crc < 0x80000000 else -int((0x100000000 - crc) / 256)  # signed divide, as the ARM code
        crc = (table[(q ^ b) & 0xFF] ^ (crc << 8)) & 0xFFFFFFFF
    return crc                   # store little-endian at image offset 0
```

**What the update accepts (answer: a modified image, yes).**

- **Observed:** no signature, no key, no hash other than the checksum above; the checksum is computed by the lamp from the received data and the image's own first word, so a modified image only needs that word recomputed.
- **Observed:** no downgrade protection. The version field is bumped automatically, so an older image installs like a newer one.
- **Observed:** size limit `image_size` (420 KB); the stock image uses 331 KB, leaving about 90 KB free inside the bank for added code.
- **Observed (ROM):** the ROM refuses a bank without the check word `0x51525251` at `0x58` and the marker `0x33333333` at `0x08`; keep both. It does not look at the checksum (§3).
- **Observed (app):** the app downloads the file, enables notifications, sends `03`, `04`, the chunks (10 ms gaps, waits for the tenth-chunk acknowledgement) and `09`. An update tool can follow the same sequence.

## 5. The maintenance commands (06, 07, 08)

These are the SDK's development commands left enabled. Nothing gates them except the Bluetooth codec, whose key is the same in every H60B0 image ([`h60b0-light-controller.md`](h60b0-light-controller.md) §6); the H6072 link is plain.

- **Full backup without flashing (observed capability):** `06` over `0x000000–0x0FFFFF` reads both banks, the settings and the Bluetooth storage. About 1,800 reads of up to ~580 bytes (the `ff00` attribute holds 600).
- **ROM dump (done):** `08` over `0x00000000–0x0001FFFF` returned the 128 KB boot ROM (`firmware/H60B0_controller_rom_2026-12-15.bin`, git-ignored). §3 gives what it shows; §15 runs it in the simulator.
- **RAM-only trials (inferred technique):** `07` can place code in free RAM and redirect one of the firmware's RAM function pointers to it. The change disappears at the next power cycle, so a new behaviour (for example a boost mode) can be tried on the real lamp with no flash write.
- **Security (inferred):** anyone in Bluetooth range who has the public key can read the lamp's stored secrets (Wi-Fi password, bonding keys) and run code on it. Worth knowing; a custom firmware should remove `06–08` after the backup is taken, or gate them behind a button press. Patch 2 deliberately does not: the same service is our OTA and recovery path, so the exposure stays as stock behaviour (Bluetooth range only). The H60B0 AES-128-ECB + RC4 link uses a key that is identical in every H60B0 image, so it obfuscates rather than protects; the H6072 link is plain.
- **Inferred, H6072:** if its controller uses the same update code (the app treats it the same), `06` is a no-account way to obtain the H6072 controller image. That needs a Bluetooth session with the lamp and owner approval. **Official-source search (2026-12-15, no lamp contact):** the stock H6072 Wi-Fi image contains no controller image, no Freqchip strings and no controller-update UART command, so the controller is not delivered through the Wi-Fi module ([H6072 Wi-Fi §6.8](h6072-wifi.md#68-how-the-controller-chip-is-updated)). The only app route to a controller image is the account-gated `bff-app/v1/devices/upgrade/ble/check` (answers *login required* without a token); the older no-auth `checkVersion` returns an empty offer for H6072 at every version tried (`0.00.00` to `2.04.10`, hardware `3.02.00`). **Obtained 2026-12-15** with an account login (one-time email code): `ble/check` offers nothing when asked with the lamp's own version, and offers `2.04.10` (218,772 bytes, MD5 matches the file name) when asked as `2.04.09`. Request details and the redacted reply are in the private `captures/`.

## 6. What bricks it, and recovery

| Failure | Result | Recovery |
| --- | --- | --- |
| Wrong checksum, or an interrupted transfer into the bank that is **not** the anchor (bank B while A runs) | Header never written; the ROM sees no valid header in B and boots A. | None needed (rule observed in the ROM, §3). |
| Power loss or reset during an update **of bank A** (only while B runs) | `03` erases the bank in 4 KB sectors (inferred: from the start, so the header goes first), so A has no header: the ROM finds no image, ignores a good bank B, and resets in a loop (each cycle offers the serial window). | Serial boot on PA2/PA3 (below): rewrite A, or write B's image again. Stock updates alternate banks the same way, so the exposure is not new. |
| Image boots but crashes or hangs, or its update service is broken or removed (every custom image must keep `fe00` working) | **No automatic fallback.** The higher version is chosen at every boot. A fault stops in the ROM's `b .` loop; a watchdog reset (if the image arms one) repeats the same boot. | If Bluetooth and the update service still work: install the stock file again (§15). Otherwise serial boot on PA2/PA3: erase the 4 KB sector at `0x69000` (B has no header, A boots) or rewrite bank B. |
| Bad `07` write | Crash or odd behaviour until restart. | Power cycle (RAM only). |
| Erasing `0xD2000+` or `0xFD000` | Lost settings or Bluetooth identity. | Restore from the `06` backup. |

**Inferred:** PC6 doubles as an LED data line on the H60B0, so SWD may be unusable once the firmware runs; PA2/PA3 serial boot is the primary recovery. The serial protocol and window are in §3 (a tool must send `FR801HOK` repeatedly while the lamp is power-cycled). Before the first flash write, find the PA2/PA3 (and 3.3 V, GND) pads on the controller board and confirm the boot handshake with Freqchip's download tool (SDK `tools/FR8010H_Download_Tool.exe`).

## 7. The LED engine (H60B0, observed unless marked)

| Part | How it works | Evidence |
| --- | --- | --- |
| Outputs | Side ring: 8 addressable RGB slots on PD6, waveform made by SPI at 6 MHz. Ripple companion: PB7/PB6 PWM. Bottom white: PD1/PD0 PWM (warm/cold). Motor: PC4/PWM4. | [`h60b0-light-controller.md`](h60b0-light-controller.md) §2 |
| Addressable waveform | Each LED data bit becomes one SPI byte (or a 16-bit word) chosen from a 7-entry pulse table (`0x80, 0xC0 … 0xFE` = 1–7 high bits of 8) at `0x010441c8`; at 6 MHz one bit is 1.33 µs. **Inferred:** WS2812-class timing; 8 slots × 24 bits ≈ 0.26 ms per refresh, so the wire is not the limit. The driver also supports many colour orders (RGB, RGBW, RGBWW permutations) set by the board table. | encoder `0x01001cac`, writer `0x0100225c`, builder `0x0102ecd0` |
| PWM | 15 kHz, 2400 counts; duty = ceiling × byte / 255. Ceiling 2399 (bottom) and 1700 (ripple pair, ~71 %). | `0x0100225c`, board table `0x4dd30` |
| Gamma | None on the PWM path; colour temperature on RGB outputs uses a per-100 K lookup table. | `0x0100225c`, mixer `0x01026310` |
| Brightness | floor + (100 − floor) × brightness / 100, capped at 100; per-channel gains ≤ 100 %. | `0x01002c58`, `0x01027446` |
| Caps | Per-output sum limits 150 (ring), 204 (ripple), 765 (bottom; cannot engage on a two-channel pair). | `0x01002e38–0x01003018` |
| Zone rule | Turning on a third zone switches one off (ring or ripple on → bottom off; bottom on → ripple off). | `0x0100b9f4`; the switch-off call is the `bl` at `0x0100ba1e` |
| Render tick | 20 ms (50 frames/s); timers have 10 ms resolution. | log tag `lum_unify_20ms_cnt` at `0x01017570`; timer `0x01031744` divides by 10 |
| UART to Wi-Fi | UART0 PA4/PA5, 115200 baud (`movs r3, #8` at `0x0100e78c`, SDK `BAUD_RATE_115200 = 8`), 512-byte receive buffer, frames up to `0x335` bytes. | `0x0100e768`, `0x010055e4` |
| Sensors | No ADC use, so no temperature, current or voltage sensing. | [`h60b0-light-controller.md`](h60b0-light-controller.md) §2 |

The full command list (Bluetooth frames, UART commands with handler addresses) is in [`h60b0-light-controller.md`](h60b0-light-controller.md) §3 and §5, the effect format in [`effect-format.md`](effect-format.md).

## 8. Gains that need firmware access, ranked

Value and risk are evaluated for local Home Assistant control and smooth effects. Power figures are **inferred** from the 24 V / 1 A (24 W) whole-lamp rating; nothing has been measured.

| # | Gain | Value | Risk | How |
| --- | --- | --- | --- | --- |
| 1 | **Direct frame streaming**: one UART command sets all 8 ring slots, ripple and bottom in one go, rendered on the next tick, with a lease that falls back to the stock effect if frames stop. | High: smooth music/screen sync at a steady 50 fps (100 fps with a 10 ms tick), no 9-point gradient workaround. | Low | New UART command (patch). A full frame is ~36 bytes with framing, so 115200 baud already carries ~300 frames/s; raising the baud (`0x0100e78c`: `08 23` → `0B 23` for 921600) is optional and needs the Wi-Fi side to match. |
| 2 | **Microphone level over UART**: send the FFT's level/beat value (already computed in `0x01007e50`) to the Wi-Fi side every tick or on change. | Medium-high: a real sound-level / beat sensor in Home Assistant; today impossible ([`unused-hardware.md`](unused-hardware.md)). | Low (read-only) | Patch a send in the audio task; rate-limit to ≤ 10/s. |
| 3 | **Bottom white boost**: both warm and cold channels on together. | Up to ~2× bottom electrical drive (brighter, neutral white). | **High:** no temperature or current sensing; total budget 24 W for everything. | Mixer change in `0x01026310` behind a boost flag. Cap at 2 × 75 % duty, only when ring and ripple are off, 10-minute time limit then ramp back to stock over 5 s. Measure 24 V input current first; keep the lamp ≤ 0.9 A. |
| 4 | **Lift the two-of-three zone rule** | Medium: ring, ripple and bottom together. | Medium: likely a power limit. | NOP the switch-off `bl` at `0x0100ba1e` (`00 BF 00 BF`), but scale all zones so input stays ≤ 0.9 A; never combine with boost. |
| 5 | **Motor**: direction as a normal setting, wider speed range, soft start. | Low-medium | Low-medium: stall heat at very low frequency. | Expose the factory path (`0x0102e07c`) through a UART command; keep 50–150 Hz until the motor is measured. |
| 6 | **Per-LED addressing** | None on the H60B0: 8 slots is the hardware. **Inferred:** whether several LEDs share each slot is unknown. H6072: unknown until its image is read. | n/a | n/a |
| 7 | **Other hardware**: debug UART1 logging, PA2/PA3 pins, the audio ADC. | Low | Low | No sensor parts are known on the board. |

## 9. Option A: binary patches (recommended)

1. **Back up (no writes).** `06` dump of all 1 MB and `08` dump of the ROM, stored under `firmware/` (git-ignored).
2. **Patch.** Small changes in place (the baud constant, the zone-rule `bl`), new code in the free space after file offset `0x52A0C` (up to `0x69000`), reached through a `bl` rewritten at the call site. Keep the header, the `0x58` check word and the update service unchanged.
3. **Fix the checksum** with `govee_crc` (§4) and write it to offset 0. Leave `firmware_version` alone; the lamp bumps it.
4. **Test** (§12), then install with the app's sequence (§4).
5. **Roll back** by installing the stock 1.00.15 file the same way (no downgrade block), or by restoring the `06` backup over serial boot.

## 10. Option B: full replacement

- **Toolchain:** the public [FR801xH SDK](https://github.com/qdfreqchip/FR801xH-SDK) (GCC `ldscript.ld` and Keil projects, ROM symbol tables `components/ble/library/syscall*.txt`, drivers for PWM, SPI, I²S, codec, UART, watchdog, and the `ble_ota` profile). There is no community open-source firmware for this chip; the SDK examples are the base. The Bluetooth stack stays in ROM.
- **Must keep:** the `fe00` update service, the image header layout, and the two-bank scheme, so later updates and rollback still work.
- **Must re-create:** board setup (pins, PWM ceilings, SPI encoder), the 20 ms renderer, the zone/brightness/CCT math, button handling, the UART protocol the Wi-Fi side expects, saved state, and, if the app should keep working, the Govee Bluetooth codec and commands.
- **Verdict (inferred):** weeks of work to reach stock parity, for gains that option A reaches with a few hundred bytes. Worth it only if the Wi-Fi side also becomes custom (ESPHome) and the Govee app is no longer used.

## 11. UART protocol for an ESPHome Wi-Fi side

Keep the stock frame `55 01 <len:u32le> <cmd> <payload> <sum8>` ([`h60b0-light-controller.md`](h60b0-light-controller.md) §5) and all stock commands, so stock and patched controllers both work. Add commands in an unused range (proposed `E0–E7`; confirm the range is free in table `0x4d788` before choosing):

| Cmd | Direction | Payload | Behaviour |
| --- | --- | --- | --- |
| `E0` | Wi-Fi → ctrl | `seq:u16, lease_ms:u16, ring 8×RGB (24 bytes), ripple_a:u8, ripple_b:u8, warm:u8, cold:u8` (32 bytes) | Direct frame for the next 20 ms tick. `ripple_a` / `ripple_b` are the levels of the two ripple PWM channels (PB6, PB7; the ripple output has two channels, not RGB), `warm` / `cold` those of the bottom pair. Each pair is cut to a sum of at most 255. If no frame arrives within `lease_ms` (max 1000; 0 ends the lease), the stock logic takes over again. **Patch 2 implements this (§15).** Which colour each ripple channel makes is not confirmed on hardware; the order (a = PB6, b = PB7) follows the board's output order. |
| `E1` | ctrl → Wi-Fi | `level:u8, beat:u8, peak:u8` | Microphone report, at most 10 per second, only while E2 bit 0 is set **and** the stock audio analysis is running (a music scene). `level` = the stock analysis' level (mean \|sample\| of the last 256 samples, 16 bit) `>> 5`, capped at 255, an uncalibrated linear scale; `beat` = 1 if the stock beat detector fired since the last report; `peak` = highest `level` since the last report. **Patch 2 implements this.** |
| `E2` | both | request: none (query) or `flags:u8`; reply: `flags:u8, max_reports_per_s:u8` | `flags` bit 0 = mic reports (default off after every reset; other bits are ignored). A request with more than one byte is ignored. Boost and zone-rule override are not implemented. |
| `E3` | both | request: any payload; reply: `proto:u8, patch_id:u8, caps:u8, max_lease_ms:u16[, num_pixels:u8]` | Capability report, so the Wi-Fi side knows it talks to a patched controller. **H60B0 Patch 2** answers 5 bytes `02 02 07 E8 03` (caps bit 0 = E0, bit 1 = E1/E2 mic reports, bit 2 = effect gate); **H6072 Patch 2** (`tools/controller_patch_h6072.py`) answers 6 bytes `02 03 1F E8 03 84` (adds bit 3 = `E4` baud switch, bit 4 = `E5` RF key push, and non-zero `num_pixels = 132`). `PatchGate::on_probe_reply()` in `components/librevee_lamp/lamp_core.h` accepts both 5-byte and 6-byte (`num_pixels != 0`) replies; neither controller sends `E3` unprompted at boot. |

## 12. Safety rules for any custom code

1. **Current budget:** keep the whole lamp at or below 0.9 A at 24 V. Enforce it in the controller, not only on the Wi-Fi side: sum of duty fractions per zone with per-zone weights measured once with a power meter.
2. **Boost:** only with the other zones off; duty ≤ 75 % per channel; 10-minute cap, then a 5-second ramp to stock; 10-minute cool-down before it can start again.
3. **Fail-safe:** streaming and boost end on lease expiry, UART silence, reboot or any app command; the default after reset is always stock behaviour.
4. **Watchdog:** keep the stock watchdog; feed it only from the main loop.
5. **Never touch:** the running bank, `0xFD000–0xFFFFF`, the `fe00` service, the header layout.

## 13. Test plan

1. **Emulator first (built, §15).** Load the image in [Unicorn](https://www.unicorn-engine.org/) at `0x01000000`, copy its RAM sections (four copy records at the table `0x0104fb3c`, from file `0x4fb98`, `0x4fc18`, `0x4fc64`, `0x5225c`, plus one zero-fill region `0x20003970–0x20005c3c`), and stub ROM calls by address from the SDK symbol list (the real ROM dump is also loaded for the boot rule and for checking the stubs, §15). Run single functions, not the whole system: the mixer, the zone setter, the LED writer, the UART parser. Compare stock against patched outputs over every input (all CCT values, all zone masks, random frames).
2. **Checksum tool test:** `govee_crc(stock[0x100:])` must equal `0xE49531FE` (already verified), and a patched image must pass the lamp's own `0x20001868` run in the emulator.
3. **RAM trial on the lamp: dropped 2026-12-15.** The plan was to install the patch in RAM over Bluetooth (`07`), measure input current and LED temperature for 30 minutes per mode, then power-cycle. No safe RAM area was established, there is no proven recovery and no spare lamp, so the half-built RAM build of `tools/controller_patch.py` was deleted. Rebuild it only if a spare lamp or a test-free recovery route appears.
4. **Flash** only after the PA2/PA3 recovery path is confirmed on that board.
5. **After flashing:** confirm the update service works by re-installing the same image; then run 24 hours with effects, streaming and power cycles.

## 14. Open questions

- Controller board: exact chip marking, LED and motor driver parts and loads. The H60B0 backup covers 1 MiB; its boot ROM is a separate 128 KiB file.
- Serial boot on the real board: where the PA2/PA3 pads are, and the real length of the window (§3 derives about 30 ms from the ROM code).
- Input current per zone and at full bottom white, and the bottom board's temperature.
- H6072 LED count, flash map and compatibility. The official image is now in `firmware/` (§1, §2) but has not been disassembled; no flash backup of the lamp exists.
- Whether stock firmware uses UART commands `E0–E7`: **no.** The stock dispatch table at `0x4d788` has 13 commands (`81 82 83 86 87 88 A4 A5 A6 A8 AA AE AB`), so `E0–E3` are free; `E4–E7` are not used by the stock table either.

## 15. Development environment and patch 2

Everything in this section runs in an emulator. Nothing here has been flashed, sent to a lamp, or sent over UART or Bluetooth.

### Run it

```
python3 -m venv ~/.cache/venvs/controller-sim
~/.cache/venvs/controller-sim/bin/pip install unicorn keystone-engine pytest
# stock image: captures/h60b0-ble-ota-2026-12-14/GoveeHomeHard_H60B0_3.05.01_1.00.15 (git-ignored)
# optional, git-ignored: firmware/H60B0_controller_flash_full_2026-12-15.bin (flash backup tests)
#                        firmware/H60B0_controller_rom_2026-12-15.bin (real-ROM tests)
~/.cache/venvs/controller-sim/bin/python -m pytest tests/controller_sim        # about 8 s, skips what is missing
~/.cache/venvs/controller-sim/bin/python tools/controller_patch.py STOCK -o PATCHED
~/.cache/venvs/controller-sim/bin/python tools/controller_patch.py PATCHED --check --stock STOCK
```

| Path | What it is |
| --- | --- |
| `tools/controller_sim/sim.py` | `ControllerSim`: maps the image, its RAM sections and the SRAM, intercepts ROM calls by SDK symbol name (`rom_symbols.json`, from the SDK's `syscall.txt`), logs every peripheral register write, and runs one firmware function at a time (`call`). Virtual clock for the timer helper. |
| `tools/controller_sim/stubs.py` | Python stand-ins for the ROM functions the code reaches (memcpy family, allocator, port mux, GPIO, critical sections, NVIC, the BLE timer). |
| `tools/controller_sim/rom.py` | `RomBoot`: the real ROM in Unicorn with a flash image behind it: runs the ROM's own bank choice (`0x2398`), the whole boot select (`0x21A4`) and the serial handshake (`0x2278`); delay loops and the UART status register are modelled, everything else is plain memory. |
| `tools/controller_sim/harness.py` | `LampSim`: board and LED-library start-up, the set call, ring slots and PWM readout, mixer, zone setter, UART frame delivery to the registered callbacks, the firmware's loop-task runner. |
| `tools/controller_patch.py` | Patch 2 (includes patch 1): stock image in, patched image out, checksum recomputed; `--check` verifies an image. |
| `tests/controller_sim/` | The tests below; `test_rom.py` needs the ROM dump, `test_flash_backup.py` the flash backup. |

### How the simulator works

It does not boot the lamp. Booting enters a ROM handshake loop that only a real chip answers. Instead the harness runs the firmware's own board initialisation (`0x0100E648`, which builds three outputs: ring, ripple pair, bottom pair) and the LED library's wake callback (`0x0100220C`), then calls individual functions. ROM calls are looked up by address in the symbol table and answered by Python stubs. Given the ROM dump (`ControllerSim(image, rom=…, native=[names])`), the named ROM functions run as the ROM's own code instead; this is used for the memory helpers (memcpy, memset, memclr, memcmp), and the same stock command scenario gives identical results either way. The boot decision and the serial window are not part of this firmware simulation: `RomBoot` (`rom.py`) runs them on the ROM alone. The queue/actor layer the stock UART handlers post to (`0x010288E0`) is not emulated; the harness pretends the light actor exists and records the posts.

### Proven in simulation

- **Checksum:** `govee_crc(stock[0x100:])` is `0xE49531FE`, equal to the value in the file header.
- **White mixer** (`0x01026310`): for the two white zones, `cold = (CCT−2700)·255/3800` and `warm = (6500−CCT)·255/3800` (integer division), no colour; at 4000 K cold 87, warm 167 (tested at 2700, 3300, 4000, 5200, 6500 K).
- **Duty:** the LED writer (`0x0100225C`) programs the PWM channels at 15 kHz (3200 counts) with high-count `3200·(2400 − duty)/2400` (output is active-low), `duty = ceiling·byte/255`, ceiling 2399 (bottom pair, channels 0/1 = PD0 cold, PD1 warm) and 1700 (ripple pair, channels 2/3). At 4000 K the bottom pair gets 818 and 1571 of 2400 counts.
- **Zone rule** (`0x0100B9F4`): all 12 one-step transitions match §7 (the third zone switched on turns one off), and no start state ever ends with all three on.
- **Stock UART colour frame** (`0x88`): reaches the device light state for every zone (cct and RGB bytes) and posts the "state changed" message `(5, 0x2C)`.
- **LED library:** items submitted through its set call (`0x01002C58`) land in the ring frame buffer slot by slot, and the library's own per-slot sum limit of 150 is applied (255,255,255 becomes 50,50,50).
- **Patch image:** checksum valid, header (including the check word at `0x58`) identical, and the only changed stock bytes are six retargeted `bl` instructions: the UART registration (`0x0102D3CE`) and the five stock calls of the LED set function.
- **Stock commands unchanged (mic reports off):** the same 12 frames (`0x86/0x87/0x88`, `E1`, `E4`, wrong-length `E0` and `E2`, an unknown command), each followed by a renderer-style set call and a tick of the stock audio analysis on synthetic PCM, give identical peripheral writes, ROM calls, GPIO writes, light state, zone byte, LED frame buffers, analysis state, posts and UART replies on the stock and the patched image.
- **E3:** replies `02 02 07 E8 03`; the stock image does not reply.
- **E0:** ring slots, ripple and bottom outputs appear on the next 20 ms tick, not before; the two ripple bytes become the two ripple channel levels; PWM high-counts follow the doc formula; ring and ripple sum limits and `warm + cold ≤ 255` hold; a wrong-length E0 (including patch 1's 33-byte form) is ignored.
- **Lease:** the lease runs out after `lease_ms`, the patch then stops forcing frames and posts the stock "state changed" message once; repeated E0 frames extend it; `lease_ms` above 1000 is capped at 1000; `lease_ms = 0` ends it at once. Without E-commands the patch writes no register and posts nothing.
- **Effect gate:** with a lease active, calls of the LED set function made the way the stock renderer makes them are dropped (a "running effect" writing between two ticks cannot change the frame); without a lease they pass through unchanged (same arguments, same result as the stock image); after the lease the effect's writes take effect again. The five gated call sites are every call of that function in the stock image.
- **Microphone (E2 / E1):** the stock audio analysis (`0x01007E50`, in its task `0x01008110`) is run on synthetic PCM: the PCM ring buffer is built in simulated RAM and filled through the firmware's own writer, the analysis and the stock consumer list run unchanged. With E2 off no E1 is sent. With E2 on, E1 frames carry exactly the analysis' level (`mean|sample| >> 5`), a beat flag that is 1 for a loud burst and 0 for a steady tone, and the peak since the last report (a one-tick burst shows as `level 5, beat 1, peak 236`); at most one per 100 ms (15..20 in 2 s of ticks); E2 off removes the consumer again (stock consumer list empty) and it can be re-enabled. E2 query/set replies as documented in §11.

- **ROM boot rule** (real ROM, §3): higher `0x18` version wins, a tie keeps A, the comparison is the whole 32-bit word unsigned; B boots through the three remap writes (`0x01000000`, `0x69000`, `0x01069000`); B without the check word never boots; A without a valid header gives no image whatever B holds; the checksum and body are never read; the real backup boots A, the modelled install (B version 3) boots B, and a rollback (A version 4) boots A again.
- **Serial window** (real ROM): every boot sends `freqchip` and waits `handshake_to` poll steps (clamped 5..250; `0xFE` with option bit 9 skips it); `FR801HOK` is answered `ok`; wrong bytes end the window at once; with no valid image the ROM waits the window and then requests a reset.
- **ROM stand-ins:** the memcpy, memset, memclr and memcmp stubs agree with the ROM's own code on random inputs (memcmp compared by sign; the ROM returns the byte difference).

### What patch 2 is

The patch (0x288 bytes at flash address `0x01052A0C`, appended to the file) works through the firmware's own registration calls; no stock function body is edited. Six stock `bl` instructions are retargeted:

1. The call at `0x0102D3CE` that registers the stock UART dispatcher (`0x0100576C(0x0102D7C5, 0)`) goes to the patch's init. Init makes that same call first, allocates a 0x88-byte state block with the firmware's `malloc`, then registers a second UART callback (called for every frame, with the block as its context) and a 20 ms loop task (`0x01008814`).
2. The callback handles `E3` (reply through the stock send helper `0x0102D570`), `E0` (copy the frame into the block, set the lease deadline) and `E2` (set or query the mic flag). Every other command returns at once.
3. The loop task, while a lease is active, submits the frame to the LED library every tick as 3 items (ring id 0, ripple id 2, bottom id 4; immediate copy). When the lease ends it asks the stock logic to re-apply the current state with the same message the `0x88` handler posts (`0x010288E0(5, 0x2C)`).
4. **Effect gate.** The stock renderer calls the LED set function (`0x01002C58`) from five places (`0x01027324`, `0x010275E2`, `0x01027B72`, `0x01027D80`, `0x01027F7C`); these are the only callers in the image. They now call the patch's gate. The gate finds the state block through the loop task list (the node whose function is the patch's tick) and returns 0 without calling the set function while a lease is active; otherwise it jumps to the set function with registers and stack unchanged. The patch's own tick calls the set function directly. This replaces "pause the effect task": the effect keeps running but its writes are dropped for the length of the lease, then it continues by itself.
5. **Microphone.** E2 bit 0 registers (and clears unregisters) a consumer with the stock audio analysis (`0x01008284(func, ctx)` / `0x01008300(func)`; the analysis task `0x01008110` calls every consumer with its 0x1C-byte result by value). The consumer keeps the latest level, a beat latch and the peak, and sends `E1 level, beat, peak` at most every 100 ms (the stock clock `0x010013F4`). While E2 is off nothing is registered, so the stock path is untouched. The stock code starts the analysis only for features that use the microphone (a music scene); E1 flows only while it runs.

Rules: lease cap 1000 ms; each pair is cut to at most 255 (the stock mixer's sum is always 255 at most), and the LED library keeps its ring (150) and ripple (204) sum limits, so the patch cannot exceed the stock electrical envelope. It does not touch the zone rule, the mixer, the update service or the header. Cost with mic reports off: one 0x88-byte and one 0x20-byte allocation, one 0x10-byte list node and a loop task that returns after a flag check every 20 ms; each renderer write pays a short list walk.

### Install and rollback (bank layout, from the flash backup)

Checked against `firmware/H60B0_controller_flash_full_2026-12-15.bin` (1 MB):

| Region | Content |
| --- | --- |
| `0x000000` bank A | Stock 1.00.15, checksum `0xE49531FE`, `firmware_version` 2, entry `0x010306E5`. Identical to the captured OTA file except byte `0x18` (the lamp raised the version when it installed it). Everything from the image end `0x52A0C` to `0x69000` is erased (0xFF). |
| `0x069000` bank B | 1.00.12 (337,488 bytes), `firmware_version` 1. Tail erased up to `0xD2000`. |
| `0x0D2000`..`0xE5000` | Erased. |
| `0x0E5000`.. | Settings (EasyFlash) and Bluetooth storage; not touched by an update and not examined here. |

The patch applies to bank A's image as found in flash (the checksum covers `0x100` onward, so the version byte does not matter), appends about 0.7 KB inside the erased space, and refuses any other image, including bank B's. The patched image is 339,092 bytes and fits either bank.

**The rule that decides this** (observed in the ROM, §3): the ROM boots the bank with the higher `firmware_version` and never looks at the checksum or the body; bank A's header is the anchor, and there is no fallback. The plan follows from it.

1. The lamp runs bank A (version 2), so op `01` returns bank B (`0x69000`) as the update target.
2. **Install:** send the patched file over BLE (through the Home Assistant proxy, no Wi-Fi involvement): `03` erase, `04` start, data chunks, `09` finish. The lamp checks the checksum, then writes the header with `firmware_version = running + 1 = 3`. This overwrites 1.00.12 in bank B; stock 1.00.15 in bank A is never written, so it stays valid and anchors the boot. Until `09` finishes, bank B has no valid header and the ROM keeps booting A; so a failed or interrupted install changes nothing.
3. After `09` the lamp reboots; the ROM compares 3 against 2 and runs bank B (remapped to `0x01000000`).
4. **Roll back (patched image still answers Bluetooth):** send the stock 1.00.15 file the same way. It goes to the then inactive bank, A, with version 4, and the ROM runs it from there. This is the one step that rewrites the anchor: power loss or a reset between its erase and its `09` leaves bank A without a header, and then the lamp does not boot at all (reset loop, only the serial window answers) even though bank B is fine. Do it with steady power, with the lamp not otherwise being used, and keep the PA2/PA3 recovery ready first. The same applies to every later update once B runs (each one writes A).

**How a bad patched image behaves (plainly):**

- **Transfer fails, wrong checksum, or power is lost during the install:** the lamp stays on stock 1.00.15 (bank A).
- **It installs and boots, but is broken in a way that still lets Bluetooth work:** no change to the rule; it keeps booting. Roll back with step 4.
- **It crashes or hangs before Bluetooth is up:** the lamp does not recover by itself. The ROM picks bank B at every power-up (a fault stops in the ROM's endless loop; if the image arms the watchdog the lamp restarts and repeats the same boot). The lamp looks dead, or reboots in a loop. The only way back is serial boot: every power-up offers the window (about 30 ms; §3) on PA2/PA3 at 115200 baud, so with the pads reached and the vendor tool repeating `FR801HOK` during a power-cycle, erase the sector at `0x69000` (bank B then has no header and the ROM boots 1.00.15) or write the stock image to bank B. No settings are touched. (This describes a crash before BootGuard can act. With BootGuard, §16, six short boots roll the controller back to Bank A by itself. The rollback leaves its six "unconfirmed" marks in the boot log, so a Bank B re-flashed afterwards rolls back again unless the log is cleared: re-flash with `--erase-bootguard-log` on `tools/controller_ota_h60b0.py` / `tools/controller_ota_h6072.py`.)

**Before the first install:** confirm the PA2/PA3 pads, 3.3 V and GND on the board and that the vendor tool gets `ok` from the ROM (that proves the recovery path). **Unverified on hardware:** everything here comes from the ROM code and the simulation; the window length, the flash remap registers' real effect and the update service's erase order have not been seen on the lamp.

`tests/controller_sim/test_flash_backup.py` (skipped when the backup is absent) checks the bank facts above and models steps 1–2: bank A unchanged, settings and everything after `0xD2000` unchanged, bank B header version 3 > 2, checksum valid. `tests/controller_sim/test_rom.py` (skipped when the ROM dump is absent) runs the real ROM over those bank layouts: install boots B, rollback boots A, a bad B never boots, an invalid A boots nothing.

### Needs the real lamp (not shown by the simulator)

- **Ripple channel meaning.** The board has two ripple PWM channels (PB6, PB7), not three colour channels. E0 sets them directly (a → PB6, b → PB7); which colour each makes, and whether a is the cold-side channel as for the bottom pair, needs a look at the lamp.
- **The ring's SPI waveform.** The simulator checks the ring frame buffer the SPI encoder reads, not the 6 MHz pulses: the board record's mode byte is 0, the pulse stage runs through RAM-resident timer code, and neither was followed. The first hardware check is a ring frame on the lamp.
- **Stock `0x88` to the ring (not closable in the simulator).** After the `0x88` handler stores the state and posts `(5, 0x2C)`, the message goes into the firmware's actor framework (an actor named "base mode", lookup `0x01011980`, send `0x01011370`, a transition table at `[0x20004B68]`, timers and message-pump loop tasks such as `0x01011290`), which then calls the renderer (`0x010272A4` / `0x01027560`, product geometry tables at `0x0104DB0C`). Running that needs the product setup, the actor tables and the timer service, none of which the board-init-only harness builds. So "UART colour frame gives these ring values" is proven for `E0` end to end and for stock `0x88` up to the light state, not stock `0x88` to the ring.
- **Effects versus `E0`.** Whether a running effect writes the LED library between ticks could not be shown without the scheduler. The gate makes it moot: every stock write is dropped during the lease and the patch's own writes are the only ones. This is proven for calls made like the renderer's, not for a real effect on a real lamp. The LED set call also stores a duration byte (read by the engine tick `0x010026F4`); the patch's immediate submits write 0 to it every 20 ms. **Inferred** (the callback and context stored next to it have no readers in the image) that this has no other effect.
- **Mic scale and source.** E1's level scale is linear and uncalibrated; the analysis only runs in music modes (the simulator feeds it synthetic PCM instead of the I2S/DMA path). Real room sound, the beat detector's behaviour on music, and the sampling rate need the lamp.
- **Lease end on a running scene.** The "state changed" post re-applies the stored static state; a scene effect keeps running on its own task and takes over again as soon as the gate opens.
- **Lamp off / LED engine asleep:** behaviour of `E0` while the lamp is off.
- **Timing and load:** real UART frame timing, 50 fps `E0` load next to the BLE stack and the watchdog, heap headroom, flashing and rolling back the patched file (above, §4, §9), power and temperature (§12, §13 steps 3–5).

---

## 16. Controller `BootGuard`, PMU Watchdog & Fault Rollback (Unicorn-Verified 2026-12-15)

Exhaustive Capstone + Unicorn analysis of the real 128 KiB FR801xH mask ROM (`firmware/H6072_controller_rom_2026-12-15.bin`) and H6072 `2.04.10` (`firmware/H6072_controller_HW3.02.00_SW2.04.10.bin` + `phys512k`) established an automatic Bank B → Bank A rollback mechanism:

1. **ROM Watchdog & `SCB->VTOR`:**
   - The mask ROM itself has **no watchdog** (`+0x2C` bit 10 is XIP cache enable, not a watchdog) and its fault vectors (`0x00858..0x00864`) are `b .` loops.
   - However, stock `2.04.10` **already relocates `SCB->VTOR = 0x20000000`** in `user_entry(0)` (`0x01019F92`) and copies all QSPI flash write/erase helpers into SRAM (`0x20000BB0..0x200037C7`).
   - Arming the chip's PMU hardware watchdog in direct-reset mode (`wdt_init(0, 15); wdt_start()` @ `0x01001012`/`0x01001092`, writing `PMU[0xB0]` and `PMU[0xB3]` bit 0 with `irq_en == 0`) forces a real hardware reset out of **both** ROM `b .` loops **and** `cpsid i` (interrupts-disabled) hangs. Patching RAM fault vectors `vec[2..6]` (`0x20000008..0x20000018`) catches `HardFault`/`BusFault`/`UsageFault` immediately to trigger controlled reset/rollback.
2. **Verified Bank B Invalidation & Two Critical Traps (Unicorn-Proven):**
   - `RomBoot.locate_image()` on the real 128 KiB ROM confirms: bit-clearing Bank B's `+0x58` check word (`0x3A058`, `0x51525251` → `0x00000000`, NOR 1→0 write with no sector erase) — **or clearing any single one of its 12 set bits (12/12 tested)** — deterministically boots **untouched Bank A** (`bank=A`).
   - **Trap 1 (write guard `[0x2000405c]`):** `ram_flash_write` (`0x2000147c`) and `ram_flash_erase` (`0x20001564`) block all writes/erases `< 0x74000` unless `*(uint8_t*)0x2000405c == 1`. `BootGuard` must set `[0x2000405c] = 1` ONLY around its verified Bank B write and restore `0` immediately.
   - **Trap 2 (reversed args):** `flash_write_remap_safe` (`0x20000C50`) takes **`(offset, buf, len)`** (reversed `r1`/`r2` vs `ram_flash_write(offset, len, buf)`).
   - **Runtime bank check (never touch Bank A):** Check `*(uint32_t*)0x50000018 == 0x3A000 && *(uint32_t*)0x50000014 == 0x01000000` (do **not** trust `0x5000001C` alone, which `app_boot_load` leaves dirty on fallback).
3. **Hook Point & Deployment Order:**
   - Place `BootGuard` at the end of **`user_entry(0)`** (right after `0x01000C2C`, before BLE/UART/app init), using Bank B's last 4 KiB sector (`0x73000..0x73FFF`, currently 100% `0xFF`) for the boot counter. After `N` consecutive unconfirmed boots, bit-clear `0x3A058` via `0x20000C50` and call `platform_reset` (`0x195D0`).
   - **Mandatory Bank A → Bank B ordering:** Because the dining room H6072 currently runs from Bank B (`v3`), flash stock `2.04.10` (`v4`) into **Bank A** first so Bank A holds a verified golden anchor, reboot onto Bank A, and only then flash the `BootGuard + Patch 2` image (`v5`) into **Bank B**.
   - **Residual uncovered window (still requires wired `PA2`/`PA3` if hit):** power loss during the single stock→stock Bank A anchor write, or a corrupt Bank B header/crash *before* `user_entry(0)` finishes scatter-loading. Everything after `user_entry(0)` (BLE, UART, RF, LED, `HardFault`, hangs) is automatically recovered back to stock Bank A.
4. **Offline H6072 Builder, Uploader & Live Hardware Verification:**
   - Implemented (earlier v7 image numbers; the live v9 / Patch 2 v3 image is in the bullet two below) in [`tools/controller_patch_h6072.py`](../../tools/controller_patch_h6072.py) (`+1,912 B`, `0x35E0C`, `12,788 B` headroom before `0x39000`, `govee_crc = 0xC814E421`; upgraded with `AUDIO_INIT` null-buffer guard, `OFF_MIC_FLUSH` stale backlog purge on `E2 01` cold-start while lamp is off, and 4×128-sample/tick full 8 kHz drain loop) and [`tools/controller_ota_h6072.py`](../../tools/controller_ota_h6072.py) (plain BLE `fe00` uploader, `--dry-run` default, 5 s watchdog guard `< 3.8 s`, zero streaming retries, 100% pre-reboot `0x06` read-back verify). Verified offline in [`tests/controller_sim/test_h6072_patch.py`](../../tests/controller_sim/test_h6072_patch.py) (`27/27` Unicorn tests) and [`tests/test_controller_ota_h6072.py`](../../tests/test_controller_ota_h6072.py) (`28/28` tests).
   - **Live-verified on H6072 hardware (2026-12-16):** Upgraded cleanly via 2-step BLE OTA (`v5` → golden stock `2.04.10` `v6` anchored in Bank A → upgraded `BootGuard + Patch 2` `v7` in Bank B with 100% pre-reboot read-back across all `220,428` bytes); confirmed `0x73000..0x73001 = FC FC` healthy on silicon after >60 s, live `E3` `[02, 03, 1F, E8, 03, 84]` (`proto=2 id=3 caps=0x1F px=132`), cold-start mic while lamp is **off** (`level=2, peak=2`, zero stale spike), and synchronized cross-room `460,800`-baud `E0` streaming alongside H60B0.
   - **Live image `firmware/H6072_controller_patch2_v3.bin` (`v9` on Bank B since 2026-12-16 20:16 EST, Patch 2 v3):** `+1,928 B`, `0x35E1C` (`220,700 B`), `12,772 B` headroom before `0x39000`, `govee_crc = 0x9FB7C1B9`, sha256 `725a5103c026d341fdabe4daefcf0a6ebdc039775fa04aae7e24c71e3c453742`, header version field 0 in the file (the uploader assigned `running + 1 = 9`). Four low-priority audit items, all in the emitted patch code (no BootGuard, `E3`/`E4`/`E5`, layout or `PATCH_ID`/`CAPS` change):
     - **C-07 2 % scene/music floor (owner's choice):** the immediate at `0x0100E32A` is `#2` (v7 had `#3`, stock `#0x1e`); `effective = 2 + 98*bri/100`; mode `0x15` keeps its stock 3 %. The stock renderer outputs a clean `5/5/5` for full white at brightness 0/1 and pure R/G/B 5 (channels below ~50/255 go to 0, G and B are clamped up to 3 and 4), but dim greys (about 60-130/255) shift hue and anything under ~30/255 is off; RGB strip only, white PWM unaffected. A 1 % floor (`#1`) was built first and rejected: full white came out `2/3/4`, visibly tinted. Full brightness is bit-exact in both.
     - **C-06 `E0` ignored while the lamp is off:** `Lcmd_e0` calls `LAMP_IS_ON` (`0x01001FCE`) right after the lease-0 branch; lease 0 is still accepted.
     - **C-09 exact power cap:** the RGB and white load denominators are rounded up (`+ divisor − 1` before `udiv`), so the scaled frame is `<= 1024` units in exact arithmetic (was up to +0.19 % over).
     - **C-05 `E2 00` ("mic stop") deliberately unchanged:** stock never stops audio (`AUDIO_INIT` runs once at boot from `0x01001DB4`, its only caller; no stock disable path exists), so the chain that keeps running after `E2 00` is the stock idle state. Pinned by `test_stock_starts_the_audio_chain_once_at_boot_and_has_no_stop_path` and `test_e2_off_touches_no_audio_hardware_and_on_off_on_cycles_restart_cleanly`.
     - **Flash record (2026-12-16, wired PoE proxy `gl-s10-bt-proxy-24a8d0`, `--write-chunk-size 180 --packet-delay 0.04`, zero retries, lamp off throughout):** (1) 20:11-20:13 stock `2.04.10` into Bank A as `v8` (218,516 B read-back 100 % match, 4.2 KB/s write, 3.07 KB/s verify); (2) 20:14-20:16 this image into Bank B as `v9` (220,444 B read-back 100 % match). Read-only checks: running `v9` / Bank B, bank-B check word `0x51525251`, `0x73000..0x73002 = fc fc fc` after >60 s (the third byte reads `fe` while a boot is unconfirmed, then `fc`), and a fresh `E3` after a Wi-Fi restart: ESPHome `controller_patch` = `proto 2 id 3 caps 0x1F px 132`, `controller_link_ok` true. The Wi-Fi chip's `controller_patch` text is cached from link-up and does not re-probe when only the controller reboots, so a Wi-Fi restart is needed to prove a fresh `E3`. Behaviour of the new fixes on a lit lamp has not been looked at yet.
     - **Safe flash (2-step, dry-run first, Bank A golden stock stays intact):** from a lamp on Bank B `v7`: (1) `controller_ota_h6072.py --image firmware/H6072_controller_HW3.02.00_SW2.04.10.bin --expect-running-version 7 --expect-target-bank A` (dry-run), then the same with `--flash` → Bank A `v8`, stock; (2) with the lamp now running stock `v8`: `--image firmware/H6072_controller_patch2_v3.bin --expect-running-version 8 --expect-target-bank B` (dry-run), then `--flash` → Bank B `v9`, patched. Add `--proxy-host/--noise-psk-env/--mac`. Recovery: BootGuard rolls back to Bank A stock; re-flash with `--erase-bootguard-log`.
     - **The on-chip `0x09` CRC check is almost blind:** `govee_crc` (bit-for-bit the device routine at `0x20000C8C`) is nearly insensitive to most bytes (sweeping all 256 values of byte `0xE32A` gives only 2 distinct CRCs; the 1 % and 2 % floor builds share `0x9FB7C1B9`). The tool's 100 % `0x06` read-back is the real integrity guard; do not treat a matching `govee_crc` as proof that two images are identical, compare sha256.

---

## 17. H60B0 Uplighter `BootGuard + Patch 2 (v2)` (Live-Verified 2026-12-16)

Built on the 2026-12-16 deep binary audit of H60B0 `1.00.15` (109,064 instructions), [`tools/controller_patch.py`](../../tools/controller_patch.py) upgrades the original H60B0 Patch 2 prototype into a full `BootGuard + Patch 2 (v2)` image (`+2,880 B`, `341,324 B` total, `84,660 B` headroom before Bank B's `0xD1000` BootGuard sector, `govee_crc = 0x81E3BD16`):

- **`BootGuard` (Bank B → Bank A automatic rollback):** PMU direct-reset hardware watchdog (`irq_en = 0`, 15 s), RAM fault vector catcher (`SCB->VTOR = 0x20000000`), 6-boot Bank B counter at `0xD1000..0xD1FFF`, runtime remap guard (`0x50000018 == 0x69000 && 0x50000014 == 0x01000000`), bit-clears Bank B `+0x58` (`0x69058`) on repeated crash so the ROM boots untouched golden stock `1.00.15` (`v2`) from Bank A.
- **`E3` Capability Handshake:** replies `[02, 04, 7F, E8, 03, 08]` (`proto=2`, `patch_id=4`, `caps=0x7F` = bits `STREAM 0x01`, `MIC 0x02`, `GATE 0x04` (effect gate), `BAUD 0x08`, `BTN/RF push 0x10`, `MOTOR 0x20`, `POWER_BUDGET 0x40`, `max_lease=1000 ms`, `num_pixels=8`).
- **35-byte 3-Zone Hybrid `E0` Stream (`seq:u16`, `lease_ms:u16`, `ring[24]` 8×RGB on `PD6`, `ripple_rgb[3]` on `PC6`, `ripple_cw:u8` `PB6`, `ripple_ww:u8` `PB7`, `bottom_cw:u8` `PD0`, `bottom_ww:u8` `PD1`):** drives all 3 zones simultaneously (side ring + 5-channel hybrid ripple projector + bottom dual-white downlight) at up to 50 fps, enables power rails (`PC5`/`PD5`/`PC7`) cleanly, uses a bounded `LED_BUSY_FLAG` (`0x20003AFA`) spin-wait and 28-bit `NOW_MS()` (`mod 0x05000000`) wrap-safe deadlines, and enforces a combined 3-zone PSU cap while keeping every individual zone `<= 100%` of its stock hardware ceiling.
- **`E6` Ripple Motor Control (`PC4/PWM4` + `PC0` rail):** supports `mode 0` (clean stop / release), `mode 1` (forward), `mode 2` (reverse, `25%` duty), `mode 3` (pendulum auto-oscillate with safe 150 ms stop-before-flip), unlocked frequency **`15–180 Hz`** (down to dreamy ultra-slow drift below stock's 50 Hz floor), and automatic disarm on physical power-off.
- **`E7` Combined Power Budget (`100–150%`, default `100%`):** opt-in combined 3-zone power cap for users with an upgraded external PSU; never raises any single zone past `100%` of its stock channel/sum ceiling and resets to `100%` on reboot.
- **`E5` Physical Button Push:** forwards all 14 decoded `PB1`/`PB5` gestures as 2-byte `[button_id, gesture]` events over UART.
- **`E1`/`E2` Always-Available Microphone:** cold-starts the `8 kHz` I²S codec and audio analyser independently of music scenes when enabled via `E2 01`.
- **`E4` On-Demand Fast Baud (`115200 ↔ 230400/460800`):** identical fail-safe auto-revert protocol to H6072.
- **2% Brightness Floors:** lowers stock's harsh DIY `35%`, scene `0x17` `40%`, scene `0x18` `10%`, and SDK `6%` floors down to `2%`.
- **Verification & Live Deployment (2026-12-16):** Test status at the latest audit: in the simulator environment (`~/.cache/venvs/controller-sim`) `tests/controller_sim`, both controller OTA tool test files and both Wi-Fi OTA bridge test files give **172 passed**, plus 2 that fail only because that venv lacks the `cryptography` module (they pass in the Home Assistant venv); in the Home Assistant venv the OTA tool, backup and bridge tests give **60 passed, 6 skipped** (the skips need `keystone` or `unicorn`, so the real-binary tests run only in the simulator venv; a skip is not a pass). Flashed live onto Living Room H60B0 Bank B (`v3`) via [`tools/controller_ota_h60b0.py`](../../tools/controller_ota_h60b0.py) (encrypted `E7 01`/`E7 02` AES-128-ECB + RC4 over `living-room-bluetooth-proxy`, 100% pre-reboot `0x06` read-back match across all 341,068 bytes), booted cleanly on Bank B (`running_version = 3`, `target = Bank A`), and **confirmed BootGuard healthy on silicon after >60 s (`0xD1000 = 0xFC`)**. Golden stock `1.00.15` (`v2`) remains untouched on Bank A.
