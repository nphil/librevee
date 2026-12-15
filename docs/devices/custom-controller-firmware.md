# Custom light-controller firmware: feasibility and design

Design study, 2026-12-15, for changing or replacing the firmware on the lamps' **light controller** (the Bluetooth chip that drives the LEDs, motor and buttons). The Wi-Fi chip is a separate project: [`esphome-lamps.md`](esphome-lamps.md). Nothing here was sent to a lamp; it comes from the H60B0 controller image `GoveeHomeHard_H60B0_3.05.01_1.00.15`, the Freqchip FR801xH SDK, its datasheet and user guide, and the Govee Home app code. **Observed** means seen in one of those, with an address (image base `0x01000000`; "file" offsets from the start of the image). **Inferred** means a conclusion that still needs hardware.

Detailed hardware and command maps stay in [`h60b0-light-controller.md`](h60b0-light-controller.md); this document is the plan built on them.

## 1. Summary

- **Both lamps use a Freqchip FR801xH-family controller.** H60B0: observed in the image. H6072: observed in the app, which maps controller hardware versions starting `3.` to Freqchip and treats H6072 `3.02.00` exactly like the H60B0 for updates (§2). The H6072 image itself was not obtained.
- **The update path accepts a modified image.** It checks only a Govee checksum stored in the image's first word, which anyone can recompute (§4). There is no signature and no downgrade protection.
- **The update service also has unguarded maintenance commands** that read any flash address, read any memory address and write any RAM address (§5). They make a full backup, a ROM dump and RAM-only experiments possible without flashing anything.
- **The one way to brick it:** an image that boots but breaks Bluetooth before the update service runs. Recovery then needs the chip's serial boot loader on pins PA2/PA3, whose pads on the lamp boards are not located yet (§6).
- **Recommended route:** small binary patches (§8, option A), tested in emulation, then in RAM, then flashed. A full replacement firmware (§9, option B) is possible with the public SDK but is much more work for little extra gain.

## 2. Which chip each lamp uses

| | H60B0 Uplighter | H6072 Lyra |
| --- | --- | --- |
| Controller versions | hardware `3.05.01`, software `1.00.15` | hardware `3.02.00`, software `2.04.10` |
| Chip family | **Observed:** Freqchip FR801xH (SDK `1.03.16` jump table, ROM symbol match, platform string `8018HD`). | **Observed (app):** `OtaType.parseHardVersion` maps major version `3` to Freqchip: `3.02.xx` → `FRK_02`, `3.05.xx` (not listed) → `FRK_DEF`. Both select the same updater class (`FrkOtaStrategy`, kind `NORMAL`). **Inferred:** same chip family and same update code; exact part unknown. |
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
| `0x18` | `firmware_version` | `0` in the file; the lamp overwrites it during the update (§4). |
| `0x2C` | `system_option` | `0x4F` (bit 14 clear: serial boot on the default pins) |
| `0x4A` | `handshake_to` | `30` (serial-boot handshake window, unit not documented) |
| `0x4B` | `boot_uart_pc_en_magic` | `0` (would be `0x55` to move serial boot to PC6/PC7) |
| `0x58` | check word | `0x51525251` |

**Boot.** **Observed (SDK user guide §1.6.2):** at power-up the ROM boot loader first tries to talk to a PC tool over UART on PA2 (chip receive) and PA3 (chip transmit); after a successful handshake it can program flash. Otherwise it starts the application. **Observed (startup `0x010306e4`):** the application re-reads the header option and returns those pins to normal use. **Inferred (SDK `ota.c`):** the ROM starts the bank whose header is valid and has the higher `firmware_version`. The ROM itself is not in the image, so whether it checks anything else (check word, checksum) is unknown until it is dumped (§5).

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
- **Inferred:** the ROM may check the `0x58` check word; keep it.
- **Observed (app):** the app downloads the file, enables notifications, sends `03`, `04`, the chunks (10 ms gaps, waits for the tenth-chunk acknowledgement) and `09`. An update tool can follow the same sequence.

## 5. The maintenance commands (06, 07, 08)

These are the SDK's development commands left enabled. Nothing gates them except the Bluetooth codec, whose key is the same in every H60B0 image ([`h60b0-light-controller.md`](h60b0-light-controller.md) §6); the H6072 link is plain.

- **Full backup without flashing (observed capability):** `06` over `0x000000–0x0FFFFF` reads both banks, the settings and the Bluetooth storage. About 1,800 reads of up to ~580 bytes (the `ff00` attribute holds 600).
- **ROM dump (observed capability):** `08` over `0x00000000–0x0001FFFF` returns the 128 KB boot ROM, which answers the open boot questions in §3 and makes faithful emulation possible.
- **RAM-only trials (inferred technique):** `07` can place code in free RAM and redirect one of the firmware's RAM function pointers to it. The change disappears at the next power cycle, so a new behaviour (for example a boost mode) can be tried on the real lamp with no flash write.
- **Security (inferred):** anyone in Bluetooth range who has the public key can read the lamp's stored secrets (Wi-Fi password, bonding keys) and run code on it. Worth knowing; a custom firmware should remove `06–08` after the backup is taken, or gate them behind a button press.
- **Inferred, H6072:** if its controller uses the same update code (the app treats it the same), `06` is a no-account way to obtain the H6072 controller image. That needs a Bluetooth session with the lamp and nphil's approval.

## 6. What bricks it, and recovery

| Failure | Result | Recovery |
| --- | --- | --- |
| Wrong checksum, interrupted transfer, power loss before `09` | Header never written; old image keeps running. | None needed (observed logic). |
| Image boots but crashes or hangs before Bluetooth starts | ROM keeps picking it (higher version). **Bricked over the air.** | Serial boot on PA2/PA3 at power-up, or SWD on PC6/PC7. |
| Image runs but the update service is broken or removed | Same as above. | Same. Every custom image must keep `fe00` working. |
| Bad `07` write | Crash or odd behaviour until restart. | Power cycle (RAM only). |
| Erasing `0xD2000+` or `0xFD000` | Lost settings or Bluetooth identity. | Restore from the `06` backup. |

**Inferred:** PC6 doubles as an LED data line on the H60B0, so SWD may be unusable once the firmware runs; PA2/PA3 serial boot is the primary recovery. Before the first flash write, find the PA2/PA3 (and 3.3 V, GND) pads on the controller board and confirm the boot handshake with Freqchip's download tool (SDK `tools/FR8010H_Download_Tool.exe`).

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

Value and risk are for nphil's use (Home Assistant control, smooth effects). Power figures are **inferred** from the 24 V / 1 A (24 W) whole-lamp rating; nothing has been measured.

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
| `E0` | Wi-Fi → ctrl | `seq:u16, lease_ms:u16, ring 8×RGB, ripple RGB, warm, cold` | Direct frame for the next tick. If no frame arrives within `lease_ms` (max 1000), return to the stock effect. |
| `E1` | ctrl → Wi-Fi | `level:u8, beat:u8, peak:u8` | Microphone level, ≤ 10 per second, only while enabled. |
| `E2` | both | `flags` | Enable/disable boost, zone-rule override, mic reports; reply carries the active limits. |
| `E3` | ctrl → Wi-Fi | `version, patch id, limits` | Capability report at boot, so the Wi-Fi side knows it talks to a patched controller. |

## 12. Safety rules for any custom code

1. **Current budget:** keep the whole lamp at or below 0.9 A at 24 V. Enforce it in the controller, not only on the Wi-Fi side: sum of duty fractions per zone with per-zone weights measured once with a power meter.
2. **Boost:** only with the other zones off; duty ≤ 75 % per channel; 10-minute cap, then a 5-second ramp to stock; 10-minute cool-down before it can start again.
3. **Fail-safe:** streaming and boost end on lease expiry, UART silence, reboot or any app command; the default after reset is always stock behaviour.
4. **Watchdog:** keep the stock watchdog; feed it only from the main loop.
5. **Never touch:** the running bank, `0xFD000–0xFFFFF`, the `fe00` service, the header layout.

## 13. Test plan

1. **Emulator first.** Load the image in [Unicorn](https://www.unicorn-engine.org/) at `0x01000000`, copy its three RAM sections (file `0x4fc18`, `0x4fc64`, `0x5225c` per the table at `0x0104fb3c`), and stub ROM calls by address from the SDK symbol list (later: use the real ROM dump). Run single functions, not the whole system: the mixer, the zone setter, the LED writer, the UART parser. Compare stock against patched outputs over every input (all CCT values, all zone masks, random frames).
2. **Checksum tool test:** `govee_crc(stock[0x100:])` must equal `0xE49531FE` (already verified), and a patched image must pass the lamp's own `0x20001868` run in the emulator.
3. **RAM trial on the lamp** (needs approval): use `07` to install the patch in RAM, measure input current and LED temperature (IR thermometer) for 30 minutes per mode, then power-cycle.
4. **Flash** only after the PA2/PA3 recovery path is confirmed on that board.
5. **After flashing:** confirm the update service works by re-installing the same image; then run 24 hours with effects, streaming and power cycles.

## 14. Open questions

- Controller board: chip marking, flash size, PA2/PA3 and SWD pads, LED and motor driver parts, PWM loads.
- ROM: bank choice rule and any boot checks (answered by the `08` ROM dump).
- Input current per zone and at full bottom white, and the bottom board's temperature.
- H6072 controller image (via `06`, or a logged-in update check), its LED count and whether its update code matches.
- Whether stock firmware uses UART commands `E0–E7`.
