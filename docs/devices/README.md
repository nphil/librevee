# Device research: Govee floor lamps (H6072, H60B0)

Static analysis of the stock firmware and the Govee app for two lamps, done 2026-12-14 to plan full local control and a firmware replacement. **This is research on the stock firmware; the lamps are supported over the LAN API by the integration, see [`../lamps.md`](../lamps.md).** Each document tags its claims as observed in the binary (with addresses) or inferred, and ends with the questions that need hardware.

| Document | Covers |
| --- | --- |
| [`h6072-wifi.md`](h6072-wifi.md) | H6072 Lyra, Wi-Fi chip (RTL8720CF): UART link to the light controller, pins, LAN API, cloud, Bluetooth, update path, what an ESPHome component needs |
| [`h60b0-wifi.md`](h60b0-wifi.md) | H60B0 Uplighter, Wi-Fi chip (RTL8720CM, Matter 1.3): the same, plus the Matter data and the flash map |
| [`h60b0-light-controller.md`](h60b0-light-controller.md) | H60B0 light controller (Freqchip FR801xH BLE SoC): LED outputs, ripple motor, buttons, command frames, effects, Bluetooth, its own update |
| [`h6095.md`](h6095.md) | H6095 Star Light Projector (Nebula): research only (product page, community projects, Govee app code, scene catalogue), what Librevee sends, what is unverified, first-test checklist |
| [`esphome-lamps.md`](esphome-lamps.md) | ESPHome lamp firmware: design (UART startup and recovery, Librevee-compatible UDP, native API, smooth playback, protected flash map, install gates, rollback and simulator plan) and the H6072 build (files, how to build, first-boot checklist, return to stock) |
| [`govee-ha-integration.md`](govee-ha-integration.md) | The `lasswellt/govee-homeassistant` integration (v2026.12.1) that currently runs the lamps: what it sends, where scenes, DIY and snapshots come from, quirks to copy or avoid |
| [`govee-app.md`](govee-app.md) | Govee Home 7.8.10: Bluetooth encryption and update sequence (decoded from a capture), state read-back, scene data sources, firmware endpoints, feature inventory |
| [`unused-hardware.md`](unused-hardware.md) | What each lamp's hardware can do that the integration does not expose (ripple direction, on-lamp wake/sleep/timers, gradient, mic, buttons, Matter, sensors): evidence, how to expose it, value, risk, ranked shortlist |

How the firmware images were obtained: [`../protocol.md`](../protocol.md#6-getting-a-devices-stock-wi-fi-firmware-read-only). The images and the raw capture are local only (`firmware/`, `captures/`), never committed.

## The picture so far

- **Two chips per lamp.** A Realtek Wi-Fi chip (network, cloud, Matter) and a separate light controller with its own Bluetooth radio (LEDs, motor, buttons, effects). They talk over a UART at 115200 baud with `55 01` framed messages; this is a different dialect from the H7131 heater's `55 10` link. The Wi-Fi chip only relays: 20-byte app frames go through command `0x83`, and it never sees pixel data.
- **Replacing the Wi-Fi firmware keeps the lamp's effects**, because they run on the controller. A replacement must speak the UART dialect, handle the controller's service requests and treat reports as state, not as transaction acknowledgements. Design: [`esphome-lamps.md`](esphome-lamps.md).
- **H6072 install route:** format-compatible with the heater path, but its partition table, boot fallback and controller startup are unverified. Use a recoverable spare and a wired restore path first.
- **H60B0 install route:** not ready. Its normal update check uses HTTPS, generic LibreTiny storage overlaps Matter factory data, and slot offsets come from unread boot metadata. Preserve all original high flash.
- **More than the app offers (found in the H60B0 controller):** a factory command that sets the ripple motor's direction as well as speed, a factory mode that writes raw RGB, a "Razer" streaming mode for frame-by-frame colour data, and firmware brightness ceilings on the PWM outputs (the ripple pair is capped near 70 %). The side ring has 8 addressable positions in hardware; there is nothing finer to unlock. Any use of the factory paths needs hardware tests and care with the ceilings, which are probably thermal limits.
- **State read-back:** the LAN API cannot return zone or segment state. Over Bluetooth the H60B0 answers a batch read and the H6072 answers `aa a5 <group>` segment reads. Over UART the controller pushes status frames (`0xC1`–`0xC3`), which is what a replacement firmware would use.
- **Bluetooth:** H60B0 app traffic is encrypted (AES-128 on whole blocks, RC4 for the rest, session key from an `E7 01`/`E7 02` handshake); H6072 traffic is plain with an XOR checksum. The H60B0 controller's own update runs over the same encrypted channel and ends with a CRC32 check.
- **Bluetooth proxy:** both chips can scan, but no stock path forwards advertisements, and ESPHome's Bluetooth proxy only exists for ESP32. It would have to be written for the Realtek Bluetooth stack. Treat it as a separate, uncertain project.
- **Scenes:** the built-in catalogue for a model is a public HTTP list; each entry carries the parameter block that is cut into `a3` multi-packet frames and sent to the lamp. A DIY effect made in the app is stored the same way (the H6072 "Snow effect" is five `a3` parts plus `33 05 04 92 01`), so it can be replayed without decoding its inner format.

## Verified on the real lamps (2026-12-14, stock firmware, LAN `ptReal` from a server on the same network)

Each item was sent from Home Assistant's side and confirmed by eye at the lamp; nothing went through Govee's cloud or app.

| What | Result |
| --- | --- |
| Built-in scene, H6072 ("Sunrise") | Plays. One `ptReal` message of 9 frames: `a3 00 01 <parts> 02` + the catalogue's `scenceParam` in 17-byte parts (index `00`, `01`…, last `ff`), then `33 05 04 <code lo> <code hi>`. |
| Built-in scene, H60B0 ("Aurora") | Played with the `02` recipe (5 frames); the integration now sends H60B0 scenes as opcode `5a` (see `effect-format.md` §7). |
| Saved look, H60B0 ("Indigo’s") | The app's snapshot is 12 plain zone frames (decoded from a Bluetooth capture); replaying them in one `ptReal` message reproduces it. |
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

- No copy of the H6072 light-controller firmware (Govee's check offered no update for it), so its hardware map is missing.
- The Govee app's code is packed; the app document rests on the capture, the app's stored data and public projects, not on decompiled code. Some settings commands and the inner layout of DIY effect data are unverified.
- Physical wiring (which pads carry the UART, debug and boot pins) is not known for either lamp.
