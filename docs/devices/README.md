# Device research: Govee H6072, H60B0 and H6095

Start with the [lighting handoff](../HANDOFF.md) for release status, evidence and open decisions. The [LAN integration](../lamps.md) runs on stock lamp firmware. The studies below combine stock image analysis, app code, traffic captures and offline simulation. An observation in code is not the same as a result on hardware.

| Document | Covers |
| --- | --- |
| [**Full Lamp Firmware & Platform Architecture**](lamp-firmware-architecture.md) | **Start here:** unified 4-chip architecture (H6072 & H60B0 Wi-Fi + lighting controllers), verified flash maps, `E0`–`E7` protocol, dual-layer A/B rollback, wireless flashing, and complete code/test map |
| [`h6072-wifi.md`](h6072-wifi.md) | H6072 Lyra, Wi-Fi chip (RTL8720CF): UART link to the light controller, pins, LAN API, cloud, Bluetooth, update path, what an ESPHome component needs |
| [`h60b0-wifi.md`](h60b0-wifi.md) | H60B0 Uplighter, Wi-Fi chip (RTL8720CM, Matter 1.3): the same, plus the Matter data and the flash map |
| [`h6072-light-controller.md`](h6072-light-controller.md) | H6072 Lyra light controller (Freqchip FR801xH BLE SoC, 512 KiB flash): 132 RGB LEDs on PB6, 8-segment cap, 20 kHz dual white PWM on PC2/PC3, 2000–9000 K mixer, RF receiver on PD7, PD0/PD1 UART, plain BLE & OTA |
| [`h60b0-light-controller.md`](h60b0-light-controller.md) | H60B0 light controller (Freqchip FR801xH BLE SoC): LED outputs, ripple motor, buttons, command frames, effects, Bluetooth, its own update |
| [H6095 Nebula](h6095.md) | Experimental basic integration and card, app evidence, disabled scene path and first-test checklist |
| [ESPHome lamp firmware](esphome-lamps.md) | Both Wi-Fi builds (live-verified on H6072 and H60B0), controller startup, LAN compatibility, verified 2 MiB / 4 MiB flash maps, local OTA bridges, and A/B Boot Guard rollback |
| [Lighting-controller study](custom-controller-firmware.md) | H60B0 & H6072 FR801xH boot evidence, offline simulator, and live-verified `BootGuard + Patch 2` firmware |
| [Effects](effect-format.md) | Scene and custom animation formats, playback model and verification limits |
| [Previous HA integration](govee-ha-integration.md) | `lasswellt/govee-homeassistant` v2026.12.1, used before migration: source of compatibility requirements, not a runtime dependency |
| [`govee-app.md`](govee-app.md) | Govee Home 7.8.10: Bluetooth encryption and update sequence (decoded from a capture), state read-back, scene data sources, firmware endpoints, feature inventory |
| [`unused-hardware.md`](unused-hardware.md) | What each lamp's hardware can do that the integration does not expose (ripple direction, on-lamp wake/sleep/timers, gradient, mic, buttons, Matter, sensors): evidence, how to expose it, value, risk, ranked shortlist |

How the firmware images were obtained: [`../protocol.md`](../protocol.md#6-getting-a-devices-stock-wi-fi-firmware-read-only). The images and the raw capture are local only (`firmware/`, `captures/`), never committed.

## The picture so far

- **Two chips per lamp.** A Realtek Wi-Fi chip (network services, plus Matter on the H60B0) and a separate light controller with Bluetooth (LEDs, buttons, effects and the H60B0 motor) communicate over a serial link at 115200 baud. The lamp protocol is distinct from the H7131 heater's. Ordinary effects are relayed to the controller for playback; live colour streaming is a different path.
- **Native effects run on the lighting controller.** Both ESPHome Wi-Fi builds preserve stock native effect playback and startup handshakes on real hardware, and also unlock optional `E3`-gated direct streaming when paired with Librevee's custom lighting-controller firmware.
- **H6072 Wi-Fi:** **live-verified on hardware (2026-12-15)** via `tools/h6072_ble_provision.py` + `tools/h6072_local_ota_bridge.py`, full 2 MiB Wi-Fi flash backed up (`Boot 0x004000+0x8000`, `OTA1 0x00C000+0xE0000`, `OTA2 0x0EC000+0xE0000`, `kvs 0x1F8000+0x7000`), upgraded to `lan_api: stream_only` (`6.81 ms` median UDP) + A/B `boot_guard`.
- **H60B0 Wi-Fi:** **live-verified on hardware (2026-12-16)** via `tools/h60b0_ble_provision.py` + `tools/h60b0_local_ota_bridge.py` (with local TLS MQTT `:8883` responder + 4 KiB HTTP chunk pacing), full 4 MiB Wi-Fi flash backed up (`Boot 0x004000+0x8000`, `OTA1 0x00C000+0x1D0000`, `OTA2 0x1DC000+0x1D0000`, `kvs 0x3FB000+0x4000` preserving intact Matter factory data at `0x3F8000` and GID copies at `0x3F7000`/`0x3FA000`), upgraded to `lan_api: stream_only` (`4.05 ms` median UDP) + A/B `boot_guard` live-confirmed `'armed: boot confirmed'`.
- **More than the app offers (and firmware caveats discovered 2026-12-15):** on the H60B0 controller, `33 FF 19 08 <dir> <speed>` drives the ripple motor in either direction, **but enters `"factory"` mode and blanks the LEDs to a single test blue pixel**, so it cannot reverse ripple direction during normal lighting. Both controllers support `33 A3` gradient, `33 11`/`12`/`23` on-lamp sleep/wake/timers (shorter layouts on H6072), `razer` streaming (H6072 divides 132 pixels across point count; H60B0 caps at 9), and H6072 `2.04.10` adds Eye Protection (`33 BA 01`). On H60B0 the two-of-three zone rule (`0x0100B9F4`) drops Bottom when adding Ripple or Side, and drops Ripple when adding Bottom. Music modes differ by lamp: H60B0 uses `33 05 13`, while **H6072 rejects `33 05 13` and uses `33 05 0F`** (plus `A3 41` for multi-packet modes). The H60B0 side ring has 8 addressable positions in hardware; H6072 has 132 RGB LEDs capped at 8 segments (`4×17 + 4×16`).
- **How the Govee app talks to both lamps (decompiled from `govdex`, 2026-12-15):** `ClientUnionMgr` has only **BLE** (preferred when connected) and **AWS IoT MQTT** (`ptReal`); the Govee app itself never sends LAN UDP 4001/4003 traffic (`CmdWlanSwitch` `ptIotOp` `E3 01` only enables the lamp's UDP server for third parties).
- **State read-back:** the LAN API cannot return zone or segment state (nor can H60B0 Matter, which reads the same `C1`/`C2`/`C3` Wi-Fi cache). Over Bluetooth the H60B0 answers a batch read (`AA 42` / `AC`) and the H6072 answers `aa a5 <0..3>` segment reads. Over UART the H6072 controller pushes `C1`/`C2`/`C3` on RF remote and BLE whole-bar changes; H60B0 `C2`/`C3` carry only whole-lamp brightness or Kelvin / segment-0 RGB.
- **Bluetooth:** H60B0 app traffic is encrypted (AES-128 on whole blocks, RC4 for the rest, session key from an `E7 01`/`E7 02` handshake); H6072 traffic is plain with an XOR checksum. The H60B0 controller's own update runs over the same encrypted channel and ends with a CRC32 check.
- **Bluetooth proxy:** both chips can scan, but no stock path forwards advertisements, and ESPHome's Bluetooth proxy only exists for ESP32. It would have to be written for the Realtek Bluetooth stack. Treat it as a separate, uncertain project.
- **Scenes:** the built-in catalogue for a model is a public HTTP list; each entry carries the parameter block that is cut into `a3` multi-packet frames and sent to the lamp. A DIY effect made in the app is stored the same way (the H6072 "Snow effect" is five `a3` parts plus `33 05 04 92 01`), so it can be replayed without decoding its inner format.

## Verified on the real lamps (2026-12-14, stock firmware, LAN `ptReal` from a server on the same network)

Hardware observations below are distinct from app captures. Rows marked as decoded from the app are not direct Librevee hardware tests.

| What | Result |
| --- | --- |
| Built-in scene, H6072 ("Sunrise") | Plays. One `ptReal` message of 9 frames: `a3 00 01 <parts> 02` + the catalogue's `scenceParam` in 17-byte parts (index `00`, `01`…, last `ff`), then `33 05 04 <code lo> <code hi>`. |
| Built-in scene, H60B0 ("Aurora") | Played with the `02` recipe (5 frames); the integration now sends H60B0 scenes as opcode `5a` (see `effect-format.md` §7). |
| Saved look, H60B0 (app snapshot) | A saved app snapshot is 12 plain zone frames (decoded from a Bluetooth capture); replaying them in one `ptReal` message reproduces it. |
| H6072 segment order | Segment colour `33 05 15 01 RR GG BB 00 00 00 00 00 <mask>`; mask bit 7 (`0x80`) is the top segment, counting down to bit 0. |
| H60B0 side segments and ripple speed | Decoded from the app's own commands (not yet sent by us): side colour `33 05 2c 02 01 RR GG BB KK KK <mask>` with a one-byte mask, bit 0 = top, clockwise; ripple speed `33 05 2c 01 03 <0-100>`. |
| Two of three H60B0 zones | The lamp itself switches one zone off when a third is turned on. |
| Our own animations (native) | New effects written with the decoded format ([`effect-format.md`](effect-format.md)) play from the lamp's memory: H6072 `rgb-step` (whole bar red → green → blue, about one second each, hard cuts) with opcode `02`; H60B0 `ring-solid-blue` (steady blue ring, blue ripples) with opcode `5a`. Both used the custom selector code `0x0192`. |

## Wi-Fi performance (measured 2026-12-14, and goals for our own firmware)

Smooth effects and streaming depend on the lamp's Wi-Fi link more than on anything else.

- **Measured on stock firmware (H6072, IoT network, server on another subnet):** `razer` streaming at 30 and 45 frames/s with 16 colour points and the lamp's gradient on looked smooth with occasional judder. The sender was steady (largest gap 36 ms at 45 frames/s); UDP `devStatus` round trips were median 57 ms, 90th percentile 152 ms, worst 449 ms over 60 tries with no loss. The bursts point at the lamp's Wi-Fi power saving, which the stock firmware does not let us change.
- **Goals for the ESPHome firmware on the Wi-Fi chip:** join the main network (same subnet as Home Assistant, no inter-VLAN routing); Wi-Fi power saving off; strongest transmit power the chip allows; pin the nearest access point where it helps; a UDP streaming receiver with a small jitter buffer that plays frames to the light controller at a fixed rate over the UART; animations uploaded once and played locally. Acceptance: round trip under 20 ms at the 90th percentile and no visible judder at 50 frames/s, measured with the same test as above.
- **Router side (optional, affects every device on that Wi-Fi):** the network's DTIM interval and 2.4 GHz channel load change how long a power-saving device waits for packets. Not changed so far.

## Known gaps

- **Known gaps:** Both lamps' controllers (H6072 `2.04.10`/`2.04.05` + 512 KiB flash + ROM; H60B0 `1.00.15`/`1.00.12` + 1 MiB flash + ROM), both full Wi-Fi chips (H6072 2 MiB flash + partition table + bootloader; H60B0 4 MiB flash + partition table + bootloader), and the recovered Govee Home 7.8.10 DEX classes are backed up and analysed. Still missing without opening a lamp: physical board pad locations (UART, debug, boot pins) and a forced crash-loop recovery test on a spare unit.
