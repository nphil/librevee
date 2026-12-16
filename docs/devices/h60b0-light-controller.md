# H60B0 Uplighter light controller

**Observed** (static analysis of the 338,444-byte `GoveeHomeHard_H60B0_3.05.01_1.00.15` Freqchip light-controller application plus full 1 MiB flash + 128 KiB ROM backup): function addresses below use the image's `0x01000000` memory base; offsets are from the start of this file. **Status update (2026-12-16):** Custom **`BootGuard + Patch 2 (v2)`** controller firmware built on this analysis ([`tools/controller_patch.py`](../../tools/controller_patch.py)) is now **live-verified on H60B0 hardware** (`v3` on Bank B, `0xD1000 = 0xFC`, golden stock `1.00.15` `v2` untouched on Bank A; see [`custom-controller-firmware.md`](custom-controller-firmware.md#17-h60b0-uplighter-bootguard--patch-2-v2-live-verified-2026-12-16) and [`lamp-firmware-architecture.md`](lamp-firmware-architecture.md)).

## 1. Image, chip and startup

| Item | Evidence |
|---|---|
| Header | **Observed** (file `0x0–0x5f`): Freqchip SDK `jump_table_t`; `image_size=0x69000`, app type `0x33333333`, Thumb entry `0x010306e5`, RAM init `0x01030a01`, stack `0x2000bff0`, ROM parameter getter/setter `0x01030b29`/`0x01030c09`, system options `0x4f`, checkword `0x51525251` at offset `0x58`. The image size field is not the file length. |
| CPU and software | **Observed** (`0x01008b0c`, strings `0x475d0`, `0x4e75c`): platform `8018HD`, SDK `1.03.16`, build 2024-11-29, Freqchip BLE library build 2023-07-24. The startup options enable sleep, extended scanning, coded PHY configuration and UART1 logging, but not the SDK RTOS option. **Inferred** (FR801xH SDK register and ROM table match): Cortex-M3 Thumb, 48 KiB SRAM, ROM BLE stack, vendor cooperative LightRuntime task loop. Exact package and chip marking are unconfirmed. |
| Flash | **Observed** (`0x01030a00`, descriptors `0x4fb3c–0x4fb74`): flash `0x5225c` initializes RAM `0x200031c0–0x2000396f`; `0x20003970–0x20005c3b` is cleared. The OTA target base alternates between flash offsets `0` and `0x69000` (`0x0102fd5c`). BLE init passes `0xfd000` and `0xfe000` to its storage setup (`0x01007228`); EasyFlash and flash-density logs are at `0x43489` and `0x4738e`. **Inferred:** this layout expects at least 1 MiB of flash; the fitted device's flash ID and the complete partition map remain unconfirmed. |

## 2. Pins, lights and motor

**Observed** (`0x0102e9bc`, `0x0102ecd0`, SKU table `0x4db0c`, board table `0x4db4c`): H60B0 selects board index 1, which configures three output records: 8 + 1 + 1 pixel slots. The SKU's separate `ic num` value is 9, not a count of the three board records. Accessors to the board records are at `0x0102ebe8–0x0102ec78`. Treat pin names as SoC port names, not connector pin numbers.

| Function | Pins, timing and limits | Evidence |
|---|---|---|
| Side ring (zone 2) | PD6, SSP0 data out; 8 RGB positions. SPI generates the waveform for a single data wire, not a conventional second chip with clock and chip select. The requested SPI clock is 6 MHz; the three raw board channel-limit fields are 150 each. | **Observed** (board-1 header at `0x4dd30`, first record `0x4dd34`; builder `0x0102ecd0`; SPI init `0x01001fc0`; pulse encoder `0x01001cac`). **Inferred:** WS281x-class signaling; the driver part number and whether several LEDs share each address are unknown. |
| One-pixel output 1 (Ripple projector, hybrid 5-ch) | **PC6 RGB SPI** (3 B, 1 pixel) **AND PB6/PWM2 (CW) + PB7/PWM3 (WW)**, both 15 kHz, ceiling 1700/2400 (~70.8%). Three raw board limit fields are 204 each. | **Observed** (board-1 record `+0x40`, builder `0x0102ecd0`, LED writer `0x0100225c`, deep audit 2026-12-16). Both RGB SPI (`PC6`) and dual-white PWM (`PB6`/`PB7`) drive the projector simultaneously. |
| One-pixel output 2 (Bottom downlight) | PB2 data field (unused on bottom); **PD0/PWM0 (CW) and PD1/PWM1 (WW)**, both 15 kHz, ceiling 2399/2400. Three raw board limit fields are 765 each. | **Observed** (board-1 record `+0x7c`, builder `0x0102ecd0`, LED writer `0x0100225c`). Bottom downlight is dual-white only (2700–6500 K). |
| Power-rail enable pins | **PC5, PD5, PC7** (LED rails, `0x0100E870`) and **PC0** (motor rail, `0x0100E8B8`). | **Observed** (deep audit 2026-12-16). Must be enabled when driving LEDs or motor outside stock mode transitions. |
| Ripple motor | PC4/PWM4 (mux function 3); one waveform output. Stock speed input 0–100 maps frequency from 50 to 150 Hz, with zero duty at stop. Hardware timer has **no 50 Hz lower limit** (supports down to ~15 Hz ultra-slow drift). Two direction settings select duty values 1800 (`75%` forward) and 600 (`25%` reverse) out of 2400; a 150 ms stop precedes reversal; stock also supports auto-oscillation (pendulum). | **Observed** (`0x0102de30`, `0x0102e07c`, PWM `0x0102fb08/44/8c`; record RAM `0x200032ec`, flash `0x52388`; deep audit 2026-12-16). **Inferred:** pulse-commanded motor electronics; no identified position feedback or sensor input on this code path. Do not treat frequency as actual measured RPM. |
| Buttons | PB1 (button ID 1) and PB5 (ID 2), GPIO inputs with sleep/wake support; firmware already decodes **14 gestures** (click, double, hold, release, multi-press) into `0x01005ff4`. | **Observed** (SKU selector `0x0102eb28` reads `+0x16=2`; init `0x0100e7bc` loads the two records at flash `0x52303–0x5230a`; dispatch `0x01005ff4`). |
| Microphone | Local sample/FFT path (`8 kHz` I²S codec) enables the I²S interrupt (IRQ 9, priority 4) and can be started independently of music scenes; a separate path consumes UART-fed audio. | **Observed** (`0x01007b68`, `0x01007e50`, `0x010084d0` → `0x01001324` → `0x010015f0`; SDK `driver_plf.h`; UART `0x01007aa0`). |
| Internal Wi-Fi link | PA4 RX / PA5 TX, UART0 mux 5, 115200 baud, RX buffer 512 bytes. | **Observed** (`0x0100e768`, `0x010055e4`); SKU row `+0x12=1` enables init. |
| Debug serial | UART1 logging is selected in the image header. | **Observed** (`0x0–0x5f`, startup `0x010306e4`). **Inferred:** whether connected to pads is unconfirmed. |
| IR/RF receiver, temperature probe, supply switch, discrete indicator | No confirmed H60B0 pin assignments from this image. | **Inferred:** do not identify a peripheral as populated based solely on generic SDK routines. |

**Observed** (`0x01003048`, `0x01001e68`, `0x01001fc0`, `0x0100225c`): the general LED layer supports SPI/GPIO, external I²C driver and custom callbacks. I²C mode uses `3A 10/11` messages; its presence does not prove the H60B0 uses it. The board builder supplies the SPI/GPIO path. PWM brightness scales from an 8-bit value to each record's ceiling; zero turns the channel off and drives the pin low. The raw limit fields are not calibrated milliamps. Per-pixel brightness is also scaled in `0x0102714c`.

**Observed** (`0x0102bdb4`, mask table `0x4cd39`, setter `0x0100b9f4`): section 1 (ripple) is mask `02`, section 2 (ring) is `01`, section 3 (bottom) is `04`. On an exact `01` enable request, if the other two zones are already active, ripple or ring activation clears bottom; bottom activation instead clears ripple. This is an application state rule: the setter changes the saved zone mask before rendering. The lower output driver does not implement this policy. The reason for the rule is **inferred** to be a power or product constraint; no electrical evidence establishes it.

**Observed** (`0x0102c1cc`, `0x01026310`): split-zone colour data indexes the ripple immediately after the eight ring entries, and indexes the bottom after that. The generic white mixer works over 2700–6500 K and drives the PWM pair in opposite proportions; the bottom setter explicitly floors CCT at 2700 K. **Inferred:** exact mapping to warm/cold pins and behavior of out-of-range input in every path require board or capture evidence.

**Observed** (`0x0102e07c`, `0x01026938`, `0x010269b8`): factory motor control accepts separate direction and speed, and the factory mode also writes raw RGB data. The public ripple control carries speed only. **Inferred:** no evidence of app-facing reverse, closed-loop position control, or addressing side-ring positions finer than the eight board slots.

### Bottom white pair: brightness ceiling and derating (static analysis)

**Observed** (board table `0x4dd30–0x4dde7`, writer `0x0100225c`, brightness stage `0x01002c58`, white-pair stage `0x0102714c`/`0x010272a4`, mixer `0x01026310`): the last of the three LED outputs is the bottom pair. It is PD1/PWM1 and PD0/PWM0 at 15 kHz, with a full-scale count of 2399 of 2400 (99.96%) on both pins. The order ring, ripple, bottom comes from the split-zone colour indexing above; the pin-to-zone mapping is **inferred**.

| Stage | What the firmware does | Evidence |
|---|---|---|
| Mixer | Warm and cold bytes always add to 255. Cold = (CCT − 2700) × 255 / 3800 and warm = (6500 − CCT) × 255 / 3800; 4000 K is about 34% cold and 66% warm, 2700 K is warm only, and 6500 K is cold only. The 50/50 point is about 4600 K. An RGB cell and a CCT cell are alternatives, not additive: a non-zero CCT replaces the RGB value for that cell. | `0x01026310`, caller `0x01019c0e` |
| Per-channel gain | White byte × a 10-entry percentage table (`0x20004b50`, entries 8 and 9 for ripple and bottom), filled from the effect context on each render. Where its defaults come from was not decoded. Each board output record also carries five bytes of value 100 (file `0x4dd8c`, `0x4ddc8`). No code that raises a gain above 100 was found. | `0x01027446`, `0x01027466`, `0x01028072` |
| Brightness | Effective brightness = floor + (100 − floor) × brightness / 100; at brightness 100 it is exactly 100% whatever the floor. Stock imposes harsh brightness floors: DIY `35%` (`0x0101E030`), scene `0x17` `40%` (`0x010232B0`), scene `0x18` `10%`, and SDK `6%` (`0x01002C58`). The value is capped at 100 on input. A separate per-device brightness (1–100, default 100, never below 5) can only scale down. | `0x01002c58`, `0x0100a56c`, `0x0100a508`, `0x0101e030`, `0x010232b0` |
| Current-style caps | The board record holds sum limits for each output (150 ring, 204 ripple, 765 bottom). 765 = 3 × 255 is the largest sum three 8-bit channels can reach; a two-channel pair reaches 510 at most, so the cap cannot engage on the bottom pair. The ripple's 204 can. The three cap modes are not fully decoded. | board record, `0x01002e38–0x01003018` |
| Output | duty = 2399 × byte / 255. Linear: no gamma table or curve was found in this path. | `0x0100225c` |

**Result (observed):** at brightness 100 and a pure CCT end point, one bottom channel can reach 2399/2400 and the other is 0. Through the application mixer the pair always carries one channel-equivalent of drive in total, spread across both pins. There is no firmware cap below 100% duty on the bottom pair.

**No both-channels-full path found (observed absence):** the only code that sets the two white bytes independently is the factory/burn-in routine (`0x0101cd78`, called through the step table at `0x104ac38`; step names such as "down cold white" and "down warm white" at `0x104ad73`). It sets one channel to 255 and the other to 0, runs at 30–80% brightness, and is started by the factory state machine (`0x01026738`, `0x0101d568`), not by the normal opcodes. Nothing found raises a ceiling. **Inferred** because the opcode table was not exhaustively fuzzed: no stock frame makes both pins 100% at the same time.

**Derating & temperature sensors (observed absence, deep audit 2026-12-16):** neither chip on the H60B0 provides a usable calibrated °C die temperature sensor. The FR801xH lighting controller has no SAR ADC driver linked (`0x50090000` unreferenced, no calibration curve, no NTC/voltage/current strings), and the RTL8720CM Wi-Fi chip only contains an uncalibrated 6-bit BT RF thermal meter. The only timers are the burn-in ticker (60 s), sleep/wake schedules and the gradual on/off ramp. No time-based dimming was found. The two-of-three zone rule (`0x0100b9f4`) is a plain mask rule with no power figures next to it; it is **inferred** to be a 24 W stock PSU limit. In custom firmware (`tools/controller_patch.py` Patch 2 v2), all 3 zones can operate simultaneously during `E0` streaming within an enforced combined power budget (default `100%` matching the 24 W stock PSU, opt-in `E7` `100–150%` for upgraded power supplies while keeping every individual zone strictly `<= 100%` of its stock hardware ceiling).

**Hardware limits (web, not from the image):** the Govee specification sheet gives a 24 V DC, 1 A (24 W) lamp input and about 1000 lm for the lower light. That is the whole lamp: ring, ripple, motor, Wi-Fi and bottom share it. The bottom driver and LED power are not published; the FCC filing (ID 2A7VD-H60B0) lists internal photos but the schematics and block diagram are confidential.

**Options.** Without firmware changes the only lever is the CCT end point: 6500 K drives the cold channel to 100%, 2700 K the warm channel to 100%. Total drive stays about constant, so gain is only the efficacy difference between the two LED types (inferred, roughly 0–20%). Driving both pins at 100% needs a firmware patch (change the mixer in `0x01026310` so each channel is scaled to 255), which would give up to roughly +100% electrical drive on the bottom board. That is untested, would leave the 24 W supply, driver and LED temperature unmeasured (no sensor), and the OTA route has no signature check in the app but a bad image can brick the controller (see section 7).


## 3. Local command frames

**Observed** (`0x01006824`, `0x010064e8`): most messages are 20 bytes, with a head byte, opcode byte, 17 payload bytes and XOR of the first 19 bytes. The normal heads are `33`, `AA`, `AC`, `C0`, `66`, `CC`; the receiver also accepts concatenated 20-byte frames. The following are different framing families:

| Head | Layout and dispatch |
|---|---|
| `A1` | **Observed** (`0x010064e8`): opcode at byte 1; sequence byte 2. Sequence 0 starts with count at byte 3; ordinary packets append bytes 3–18; `FF` ends and dispatches the assembled data if the count matches. |
| `A3` | **Observed** (`0x010064e8`): sequence at byte 1; first frame (`00`) carries count at byte 3 and data from byte 4; continuation and `FF` end carry data from byte 2. The assembled first byte is the opcode; it is removed before dispatch. A connection configuration also permits direct single-frame `A3`. |
| `A4` | **Observed** (`0x01006824`): variable length, final XOR; 16-bit sequence at bytes 1–2 (`0` first, `FFFF` last), count at bytes 4–5 on the first packet, first data from byte 6. Reassembled first payload byte supplies the opcode. Max buffer is set by the BLE config. |
| `A5`, `B0–BF`, `C1` | **Observed** (`0x01006824`): variable length; last byte is XOR; callback gets the first byte as opcode and the remaining bytes minus the checksum as payload. |
| `3F`, `AB` | **Observed** (`0x01006824`): raw input passed whole, without this layer checking XOR. |

**Observed** (`0x0102a6ac`, table `0x4d520`, reply helper `0x0102a280`): these are the main local handlers. Payload offsets below start after the two command bytes. Replies generally reuse the request head/opcode. A dash indicates that a table address is established but the full field meaning is not.

| Opcode | Payload, effect and reply | Handler |
|---|---|---|
| `33 01` | **Observed:** first byte power boolean; one-byte status reply. | `0x0102c80c` |
| `33 04` | **Observed:** first byte master brightness; one-byte zero acknowledgement. | `0x0102c7ac` |
| `33 05` | **Observed** (`0x0102c1cc`): colour/mode multiplexer — accepts 5 modes (`04` scene, `0A` DIY, `13` music, `16` `ab_music`, `2C` zone colour/brightness/motor). For `13` (music): reads **2 bytes** `[mode, sensitivity]` (`0x0102c324`, logged `music_sensitivity_%d`; unlike H6072's `33 05 0F`). For `2C`, a 5-entry `tbh` jump table (`0x0102c260`) handles sub-groups `01..05` (confirmed against `BleProtocolH60B0` & `ControlConfig4H60B0`):<br>• `2C 01` (Top/Ripple): `01` RGB + BE CCT, `02` brightness, `03` motor speed.<br>• `2C 02` (Side ring): `01` RGB + BE CCT + LE 2-byte mask (bits `0..7`), `02` brightness + mask.<br>• `2C 03` (Bottom white): `01` BE CCT (floor 2700 K), `02` brightness, `03` BE CCT + bottom-zone activation.<br>• `2C 04` (`SUB_LIGHT_TOP_SIDE_PLATFORM`, activates Side + Ripple) & `2C 05` (`SUB_LIGHT_TOP_SIDE`, keeps active zones): `01` RGB+CCT+mask, `02` all 9 segment brightnesses in one frame (`[0x51 + i]`), `03` 4-segment RGB batch (`<chunk_1based> <RGB×4>`), `04` brightness+mask. | `0x0102c1cc` |
| `33 09` | **Observed:** copies seven time bytes into the real-time setter; one-byte zero acknowledgement. | `0x0102c13c` |
| `33 0E`, `33 0F` | **Observed:** registered; `0F` sends an empty acknowledgement. | `0x0102a676`, `0x0102a67e` |
| `33 11` | **Observed:** sleep configuration (10 bytes): `[0]` enable (bit 0), `[1]` start brightness (bits 1..7), `[2]` countdown minutes, `[3..4]` pre-sleep bytes, `[5..7]` RGB, `[8..9]` BE CCT; zero acknowledgement. (Differs from H6072's 4-byte `33 11`.) | `0x0102c060` |
| `33 12` | **Observed:** wake configuration (12 bytes): `[0]` enable, `[1]` final brightness, `[2]` hour, `[3]` minute, `[4]` repeat flags, `[5]` ramp duration, `[6]` mode byte, `[7..9]` RGB, `[10..11]` BE CCT. (Differs from H6072's 6-byte `33 12`.) | `0x0102bf28` |
| `33 23` | **Observed:** timer configuration; logs enable, on/off, hour, minute and repeat flags. | `0x0102be38` |
| `33 30` | **Observed** (`0x0102bdb4`, table `0x0104cd39` = `02 01 04`, rule `0x0100b9f4`): section `1` = Ripple (`bit 2`), `2` = Side (`bit 1`), `3` = Bottom (`bit 4`), plus `0/1` on/off; replies zero for a recognized section, one otherwise. **Exact two-of-three exclusion truth table (`0x0100b9f4`):**<br>• **Side + Bottom** on → turn on **Ripple (`1`)** → drops **Bottom** (leaves Ripple + Side).<br>• **Ripple + Bottom** on → turn on **Side (`2`)** → drops **Bottom** (leaves Ripple + Side).<br>• **Ripple + Side** on → turn on **Bottom (`3`)** → drops **Ripple** (leaves Side + Bottom).<br>Turning any zone off never changes another zone. | `0x0102bdb4`, `0x0100b9f4` |
| `33 41` | **Observed:** subcommand `02` forwards byte 1 to the state setter and acknowledges. | `0x0102bc30` |
| `33 76` | **Observed:** dispatches a seven-byte configuration to one of two setters according to byte 0; zero acknowledgement. | `0x0102bd10` |
| `33 A3` | **Observed:** colour-gradient toggle. | `0x0102bca8` |
| `33 EE`, `33 FF` | **Observed:** `EE` sends a one-byte zero acknowledgement. `FF` dispatches factory controls (`0x01026d68`), including `19 08 <direction> <speed>` (`0x010269b8`, speed capped at 100), **then calls `0x01011370("factory", 0)`** (`0x01026d9e`), switching the lamp into `"factory"` mode. **Critical caveat (`0x01026940–0x010269b0`):** the factory motor runner overwrites the LEDs to all black with a single test blue pixel (`00 00 FF`) while driving `motor_set(0, dir, speed)` (`0x0102e07c`), so `33 FF 19 08` **cannot** reverse the ripple motor during normal lighting. | `0x0102a64c`, `0x0102bc6e`, `0x01026d68`, `0x010269b8`, `0x01026940` |
| `AA 01`, `04`, `05` | **Observed:** power, brightness, and mode/status queries. | `0x0102a7ac`, `0x0102a7fc`, `0x0102a61c` |
| `AA 06`, `07` | **Observed:** version responses include `1.00.15`; `07` composes a longer response. | `0x0102bbf4`, `0x0102bb34` |
| `AA 11`, `12`, `23` | **Observed:** sleep, wake and timer read-back. | `0x0102a568`, `0x0102a4d0`, `0x0102a422` |
| `AA A3` | **Observed:** reads back colour-gradient state. | `0x0102a3ea` |
| `AA 41`, `42` | **Observed:** `41` replies with subcommand `02` plus a state byte. `42` replies with seven bytes; bits 7, 6, 5 and 4 of byte 0 are master power, ripple, side and bottom respectively. | `0x0102a332`, `0x0102a2a0` |
| `AA 00`, `0E`, `0F`, `14`, `20`, `21`, `40` | **Observed:** registered queries; not all reply fields resolved. | `0x0102a67a`, `0x0102a6a8`, `0x0102a5ea`, `0x0102a82e`, `0x0102acc0`, `0x0102a860`, `0x0102af68` |
| `AA A5`, `AB`, `EF`, `FF` | **Observed:** registered queries; not all reply fields resolved. | `0x0102a368`, `0x0102bad8`, `0x0102ba94`, `0x0102ba34` |
| `A1 11` | **Observed:** Wi-Fi provisioning block; fields include network name, password, mode, time offset, domain and Wi-Fi type. | `0x0102b8ac` |
| `A3 01`, `02`, `0A`, `5A` | **Observed:** registered block handlers; `01`, `02`, `0A` share one implementation. | `0x0102b7d4`, `0x0102b824` |
| `A3 03`, `08`, `41`, `42`, `58` | **Observed:** graffiti, another effect configuration, music, abstract music, DIY. | `0x0102b644`, `0x0102b5f0`, `0x0102b314`, `0x0102afa0`, `0x0102acf4` |
| `AC 03` | **Observed:** packaging/validation for SKU information table. | `0x0102cee8` |
| `66 xx` | **Observed:** default main-table reply echoes 17 payload bytes. | `0x0102a6ac` |

**Observed** (parallel callbacks `0x01009cd0`, `0x0100c464`, `0x0100a7ac`, `0x0100c29c`, `0x01011d1c`, `0x0102dbc4`, `0x0102e1c0`): the main table is not the whole firmware. Extra commands include native preview `AA 72/73/74`, scene removal/order `33 77/78`, preview block `A3 0B`, and pairing `AA B1`/`33 B2`; there are also multi-device, Matter, spatial, DreamView and phone-music paths.

## 4. Effects and storage

**Observed** (`0x01009cd0`, `0x01009904`, `0x01009c7c`): native preview handles up to six scene IDs/records and up to eight colour/CCT entries. An `A3 0B` type-1 block holds a little-endian scene ID at 1–2, a little-endian field at 3–4, flags/type at 5, and data length at 6–7 with bytes from 8. Type 2 holds an entry count then compact RGB-or-CCT entries. `AA 72/73/74` query preview state and records. **Inferred:** scene lists visible to the app are not necessarily a closed set of firmware-baked scene IDs.

**Observed** (`0x0102b644`, `0x0102acf4`, `0x0102b314`, `0x0102afa0`): graffiti includes effect, speed, background RGB/brightness and colour-group count. DIY branches on mode, submode and speed, with a colour list and optional flow parameters. Music accepts typed variable-length groups. Abstract music accepts movement direction/range, fade, spot count/length/brightness ranges and a colour table. Local audio samples pass through FFT (`0x01007e50`); other inputs include UART audio (`0x01007aa0`) and phone music (`0x0102e1c0`). **Inferred:** the block families offer useful authoring targets, but arbitrary new payloads need an exact grammar or a captured known-good example before use.

**Observed** (`0x43489`, `0x0100ead4`): EasyFlash and a save-all config callback exist. RAM for native preview starts at `0x20004594` (`0x01009cd0`); RAM state is not evidence that every preview is persisted. **Inferred:** the exact flash keys and lifespan for DIY, snapshots and scene uploads still need tracing.

## 5. UART to the Wi-Fi processor

**Observed** (`0x010051d8`, `0x01005498`): UART0 uses `55 01 <payload_length:u32le> <command:u8> <payload> <sum8>`. Receive accepts any nonzero byte after `55`, bounds the length below `0x335`, and times out reading the payload after 2 seconds. The send side caps the payload at `0x32d`. `sum8` is the low byte of the additive sum of all preceding bytes, not XOR. This is not the H7131 heater's `55 10` dialect even though both have a leading `55` marker.

| Command | Controller-side behavior and evidence |
|---|---|
| RX `81` → TX `C0` | **Observed** (`0x0102d768`): requests a 60-byte identity/version response including controller software `1.00.15`. |
| RX `82` → TX `C1` | **Observed** (`0x0102d8e4`, `0x0102d59c`, `0x0102d844`): requests full state: power, brightness, RGB/CCT, mode and appended packed application reports. State helper `0x0102d844` (also called from event observer `0x0100a2d8`) sends `C2` (2 B brightness) or `C3` (6 B: whole-lamp Kelvin if nonzero, else **only segment 0's 3 RGB bytes** at `sp+0x2C..0x2E`). Neither `C2` nor `C3` carries zone switches, ripple speed, side-ring colours, or downlight state — explaining why cached LAN `devStatus` and Matter attributes cannot track per-zone state. |

**Observed — button-disable flag (`0x20004ea4`, `0x0102d0a8`, event publisher `0x01011f58`):** there is no child-lock setting. Event `0x0D` (`0x01026b34`, factory mode start) and event `8` (`0x0102e2c4`, Razer / phone-music streaming start) set `0x20004ea4 = 1`; event `9` (`0x0102e29a`, streaming stop) clears it.
| RX `83`, `86`, `87`, `88` | **Observed** (`0x0102d548`, `0x0102d518`, `0x0102d508`, `0x0102d46c`): `83` injects application frames into the shared message queue, `86` sets power, `87` sets brightness, `88` updates colour/mode. |
| RX `A4`, `A5`, `A6`, `A8`, `AA`, `AE`, `AB` | **Observed** (table `0x4d788`): `A5` stores a one-byte state at `0x2000327e` (`0x0102d818`); `A8` loads a 22-byte config block (`0x0102d42c`); `AA` sets time (`0x0102d3fc`). Remaining behavior and exact `A5` state enums not resolved. |
| TX `CA` | **Observed** (`0x0102d3b0`, `0x0102d75e`): the IoT init schedules a callback that sends empty `CA`. **Inferred:** a status/time request or keepalive; required response and cadence are unconfirmed. |
| RX `40`, `41`, `43` → TX `D3` for `43` | **Observed** (`0x0100c220`, `0x0100bd38`): `40` and `41` forward to raw BLE heads `3F` and `AB` respectively; `43` selects a Matter mode and returns its state via `D3`. |
| RX `30`; audio | **Observed** (`0x0102e710`, `0x01007aa0`): game mode validates its own inner head and checksum; a separate callback parses UART-fed music data. |

**Inferred:** mismatched length/checksum framing prevents valid inbound packets from reaching these callbacks. Stock BLE, buttons, output and local effects have their own tasks, so a silent Wi-Fi chip should not be assumed to disable them; Wi-Fi-mediated controls, synchronization and reporting need active peers. Which messages the lamp requires after boot and which functions time out need live or captured traces.

## 6. Bluetooth

**Observed** (attribute table `0x46bb8–0x46cc3`, central profile `0x457af`): vendor service `00010203-0405-0607-0809-0a0b0c0d1910`; app command write `00010203-0405-0607-0809-0a0b0c0d2b10` (index 2), notify `00010203-0405-0607-0809-0a0b0c0d2b11` (index 6), and configuration descriptors. **Observed** (`0x01006ba0`): advertising and scan-response payloads are separately configurable and passed to the stack; the default-name string at `0x4cc81` is a generic SKU fallback, not the active identity. **Inferred:** assign capture handles `0x0014` and `0x0021` by matching discovery or decoded traffic, not from their numbers alone.

**Observed** (`0x01004e2c`, `0x01004aa0`, `0x01004ec8`, `0x01004f14`, `0x01004dd4`): application-level encryption uses AES-128 independently on full 16-byte blocks (ECB) and restarts an RC4 stream for trailing bytes. The key is at file `0x45a7b` (16 bytes); the precomputed 256-byte permutation follows at `0x45a8b` and equals standard RC4 key scheduling for that key. No raw key bytes are included. The XOR frame checksum is not a cryptographic authenticator.

**Observed** (GAP callback `0x01006c2c`, session handler `0x01006f58`, key update `0x01004e50`): the controller creates a 16-byte random session key. In the `E7 01`/`E7 02` handshake it validates the decrypted XOR checksum, returns the key in the first encrypted response and random filler in the second; then it switches the AES schedule and RC4 permutation to the session key. A separate GAP event branch for company ID `0x02fc` selects the non-codec path; applicability to any specific phone needs a capture. The button-mediated pairing callback at `0x0100c464` uses a separate persisted eight-byte credential, not this session key. It answers `AA B1` and verifies `33 B2`, disconnecting on mismatch.

### Bluetooth hardware and proxy feasibility

**Observed** (`0x01003cb4–0x010042a8`, central UUID table `0x457af`; `0x01007228` peripheral init): this SoC runs a peripheral GATT server and also has scanner/central client code for compatible peer devices. The ROM and option bits support extended scan/coded-PHY functions; the exact Bluetooth qualification version and antenna are not established by this application. UART0 has a usable application data path, but no general forwarding of advertisements was identified.

**Inferred:** a proxy could be built by adding a scanner-to-UART relay and a Wi-Fi-side service that Home Assistant understands, or by adding separate proxy hardware. Stock central support is not a transparent proxy. At 115200 baud, ideal UART throughput is about 11.5 kB/s assuming 8N1, shared with lamp traffic; free BLE radio duty under stock operation is unknown. Connection proxying would additionally require lifecycle, coexistence and buffering work. This is not a drop-in ESPHome `bluetooth_proxy` target.

## 7. Firmware replacement and open hardware questions

**Observed** (SDK `FR801xH-SDK`; image header `0x0–0x5f`): the public family SDK provides matching ROM symbols and board examples; the reference update profile uses service `FE00`, write `FF01`, notify `FF02`, and operations for base/version, erase, write and reboot. SDK tooling for serial boot and J-Link exists. **Inferred:** that does not prove the H60B0 exposes boot pads, allows read-back, or uses the unmodified OTA protocol. Establish a wired recovery path before trying native replacement; a wrong image can lose lighting or control before rollback is possible.

**Observed** (OTA registration `0x0103068c`, attributes `0x4e618–0x4e75b`; SDK `components/ble/profiles/ble_ota/ota_service.h`): the separate OTA family matches the SDK's 128-bit UUIDs of form `02f00000-0000-0000-0000-00000000xxxx`, where `xxxx` is `fe00` service, `ff01` write (index 10), `ff02` response (index 4), `ff00` read data and `ff03` version/status. Govee's write and notify paths wrap the messages in the same AES/RC4 codec as normal application traffic (`0x0103052c`, `0x01030648`); matching UUIDs do not make the stock SDK updater wire-compatible.

**Observed** (`0x0102ff74`, `0x0102fd5c`): the decrypted OTA state machine supports base/version operations (`00–02`), erase (`03`), transfer setup/data (`04`/`05`), other data operations (`06–08`) and finish (`09`). Transfer uses numbered chunks and a `FFF0` end marker. Finish checks CRC32 against the supplied expected value and only then writes the buffered first 256 bytes with the image header to the alternate slot. CRC mismatch is reported as a check failure (`0x0102fe84`); the finish path schedules its reboot callback (`0x0102ff10`). **Inferred:** no signature verification was found in this application finish handler; that is not proof that the ROM bootloader or every OTA mode accepts arbitrary images.

**Inferred recommendation:** keep the stock controller first. Implement the UART dialect and confirmed state/report command payloads on the Wi-Fi side, with limits that match stock. Only consider replacing the controller if a required capability cannot be reached that way and the board has a proven recovery route.

### Open questions / needs hardware

- **Inferred:** board photos or continuity tracing would settle the chip marking, flash kind/size, debug and boot pads, PWM loads, actual LED/motor part numbers, indicator, microphone and any thermal or IR/RF sensors.
- **Inferred:** compare the two-zone setter's reported state with real output for scenes, power cycling and alternate command paths. Raw channel gains and duty limits are not measured current or thermal limits.
- **Inferred:** compare existing ATT discovery and update traffic to the attribute registration order, key state and OTA sequence.
- **Inferred:** decode remaining mode, manufacturing, calibration, serial/reset, gradual-on and power-on fields; confirm scene persistence, UART startup/status behavior and BLE scan duty before promising parity.
