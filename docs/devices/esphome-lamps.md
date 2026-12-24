# ESPHome on the lamp Wi-Fi module

**Live-verified on both lamps (H6072 Lyra on 2026-12-15, H60B0 Uplighter on 2026-12-16).** Both Realtek Wi-Fi modules have completed full wireless migration (`stock → stock serial bump → Stage 1 ESPHome → matching double-read full-chip flash backup → Stage 2 ESPHome with lan_api: stream_only + A/B boot_guard`), with real ROM partition tables confirmed and Home Assistant running over Librevee's encrypted ESPHome transport. A lamp has two computers: replacing the Realtek network module leaves the light controller in charge of LEDs, motor, physical controls, Bluetooth, saved settings and effect playback (or pairs with Librevee's optional patched controller firmware over `E3`). If vendor cloud, an existing Matter pairing or a Realtek Bluetooth gateway must keep working, do not migrate.

| Board | Evidence | Status |
|---|---|---|
| [H6072 Lyra, RTL8720CF](h6072-wifi.md) | Stock 2.06.02 is 770,500 bytes; real 2 MiB flash backup confirmed `Boot 0x004000+0x8000` (serial-selecting), `OTA1 0x00C000+0xE0000`, `OTA2 0x0EC000+0xE0000`, `kvs 0x1F8000+0x7000`. | **Live-verified** ([H6072 build](#h6072-build)): `lan_api: stream_only` (`6.81 ms` median UDP wake), A/B `boot_guard` confirmed, encrypted HA transport + Patch 2 controller. |
| [H60B0 Uplighter, RTL8720CM](h60b0-wifi.md) | Stock 1.06.24 is 1,543,940 bytes; real 4 MiB flash backup confirmed `Boot 0x004000+0x8000` (serial-selecting, no `"fw1 USE"`), `OTA1 0x00C000+0x1D0000`, `OTA2 0x1DC000+0x1D0000`, `kvs 0x3FB000+0x4000` cleanly isolated from intact Matter factory data (`0x3F8000`) and GID copies (`0x3F7000`/`0x3FA000`). | **Live-verified** ([H60B0 build](#h60b0-build)): `lan_api: stream_only` (`4.05 ms` median UDP wake), A/B `boot_guard` confirmed, encrypted HA transport + Patch 2 v2 controller. |

Stock application sizes do not measure room to extend ESPHome. The new application replaces, rather than appends to, one slot. The [updater evidence](../protocol.md#what-the-two-stock-updaters-actually-check) and [Android evidence](../protocol.md#android-side-of-pairing-and-updates) distinguish a version offer, file validation, slot selection and controller update. None substitutes for the other three.

## One light engine, two front ends

**Proposed:** one `components/librevee_lamp/` external component, a board profile for each SKU and a thin ESPHome adapter around a portable C++ protocol/state machine. Reuse the heater's hardware-UART and simulator patterns, **not** its framing, command semantics, retry rules, flash assumptions or safety states. Keep device secrets in the local ESPHome configuration, never in a board profile. UART, time and network callbacks enqueue bounded work; one nonblocking scheduler owns all transmissions. No synchronous waits in ESPHome's loop.

| Interface | Purpose | Limits |
|---|---|---|
| **Govee-compatible UDP** | Compatibility & high-FPS streaming (`lan_api: full` or `stream_only`). Uses LwIP `socket_loop_monitored` fast wake (`~6.8 ms` median, `2.9 ms` min on H6072). `stream_only` keeps UDP discovery, status and fast Razer streaming open while rejecting unauthenticated UDP writes. | Unauthenticated, no native zone read-back. Explicit opt-in, never routed from the internet. No raw UART, firmware, credentials, arbitrary URLs, factory or reset operations. |
| **Direct DDP (`UDP :4048`)** | Opt-in (`ddp: true`, `ddp_port: 4048`, `ddp_reverse`) standard DDP v1 receiver with LwIP fast-select wake for Hyperion, SignalRGB, LedFX, xLights, and WLED sync. Answers `0xFA`/`0xFB` JSON discovery queries (`132` px H6072 / `9` px H60B0), routes patched lamps straight into `E0` + `460800` baud (with optional trailing white channels), and falls back to downsampled Razer `B0` on stock controllers. | Strictly gated on `stream_ready_()` (`writes_ready_() && light_.on`) so stray UDP packets never turn on an off lamp; `ddp_port` cannot collide with `4001`/`4003` when `lan_api` is enabled. |
| **Encrypted ESPHome native API** | Recommended daily control protocol for Librevee ESPHome lamps: Noise-encrypted `lamp_*` actions, instant `state_json` push, `pt_reply` read-back, diagnostics, plus optional standalone `light` + `gradient` switch for users without the Librevee HA integration. Pair with `lan_api: stream_only` and Librevee's `udp_stream` toggle for encrypted control + fast UDP streaming. | Standalone native lights alone do not implement the Librevee card's catalogue, looks or preview contract; keep `light:` commented when using the Librevee HA integration to avoid duplicate light entities. |

Use a single device identity derived from the controller's validated C0, not the new module's Wi-Fi address. Match the existing `device` string, separator placement and SKU byte-for-byte against a private stock scan before migration; retain the original hardware/controller version fields and report the actual replacement software version. If identity or model is missing or mismatched, disable writes and discovery rather than inventing a device or attaching the wrong profile. Rejoin multicast after reassociation.

### UDP contract

- Listen for `scan` on multicast `239.255.255.250:4001` and direct requests on UDP 4003. Reply to the sender's **port 4002**, not the ephemeral source port. Accept the `msg.cmd`/`msg.data` envelope and `scan.data.account_topic = "reserve"` without retaining it. Reply with `ip`, `device`, `sku`, `bleVersionHard`, `bleVersionSoft`, `wifiVersionHard`, `wifiVersionSoft`. No unsolicited replies to other hosts.
- `devStatus` returns the **last complete valid** `onOff`, `brightness`, `color.{r,g,b}`, `colorTemInKelvin`. `status` returns `onOff`, `brightness`, `pt` (cached 03 in base64 or stock fallback); `online` returns empty data. Never wait for UART inside a poll, return synthetic black/off on startup, or present an expired snapshot as current. Refresh stale data independently; suppress state replies until synchronized.
- `turn.value`, `brightness.value`, `colorwc`, `ptReal.command[]`, `razer.pt` are writes, **no UDP response**. Reject truncated messages, malformed base64, unsupported command families, wrong lengths, non-finite or out-of-range values and mixed colour representations. Keep diagnostic `package_test`/`package_test_sw` out of the public control surface. No passthrough to cloud or phone provisioning. Restrict clients at the network boundary; a checksum is not authentication.
- Preserve Librevee's normal pacing (≥150 ms between outgoing messages, ≤12 app frames per `ptReal`). The lamp must still receive requests while transmitting. Order a whole operation atomically; replace a queued slider change only when every affected field is superseded. A colour-only change must not remove a brightness or power change. Streaming has a separate latest-frame path, not a faster HA control queue.

## UART contract and startup

**Observed:** both Realteks use UART0, 115200 8N1, PA14 TX and PA13 RX. These are SoC pins, not connector numbers. Use hardware serial with explicit pin mux where required; `logger: baud_rate: 0`. The heater's `55 10` / `AA 10` messages are invalid here. See [Lyra §1](h6072-wifi.md#1-controller-link-uart) and [Uplighter §1](h60b0-wifi.md#1-link-to-the-light-controller-chip-uart) for opcode tables and addresses. Hex bytes below omit `0x`.

**Proposed decoder:** hunt for `55 01`, collect four little-endian length bytes, command, exactly that many payload bytes, then additive sum modulo 256 over all preceding bytes. Zero-length commands are legal; e.g. `55 01 00 00 00 00 81 D7`. Compare the unsigned length to 1015 **before** adding header size or copying. Use a fixed receive buffer, no allocation based on incoming length. Keep partial frames across reads, expire after 500 ms from the initial marker, recover on a new valid header after corruption and consume concatenated frames. Validate each opcode's length before touching any field. Never log raw payloads. Record counts of timeouts, bad lengths/checksums, queue overflows and unknown opcodes.

**Proposed startup / resynchronization:**

1. **Listening.** Disable automatic light restore, default transitions, scene replay and effects. Start receiving before Wi-Fi joins. Set no unverified GPIO. Handle valid C8, CA, CC, CE and CF even before identity; none is a request to change light state. Do not tie the controller to HA connectivity.
2. **Identify and read.** Mirror each board's normal service order using monotonic deadlines. After the initial approximately one-second delay, A8 carries HW/SW and the local module address. Lyra normally tries 81 then 82/B3; Uplighter normally tries 82/B3 then 81. B3 is a query inside 30, **not** a stream start. Suppress redundant 81 after unsolicited C0. Buffer an early C1 but require valid identity **and** fresh state before accepting light writes. This conservative gate belongs to the replacement; it is not a proven controller unlock. Retry missing reads with backoff, not a tight loop.
3. **Ready.** Accept user actions. One response-bearing operation at a time; continue handling service requests. C1 may answer either 82 or 86, C2 answers 87, C3 answers 88, and 63/64 can carry app replies for 83. Match command, expected report content and current operation, never the report flag alone. The original LAN path does not wait for acknowledgements. A state report is not proof that a particular multipart upload succeeded.
4. **Lost or reset.** Detect repeated failed reads, an unexpected new identity or a restart sequence, not silence alone: neither Wi-Fi image requires a periodic ping. Invalidate outstanding work and any partial upload, stop the player, deassert verified wake, mark affected state unavailable and reacquire. A lone C8 or CA is normal, not proof of reset. Never replay previous writes, turn on, factory-reset or power-cycle the controller automatically. A changed identity requires explicit reconfiguration.

Stock retry parameters are a reference for **reads**: Lyra direct identity about every 2 s, queued state up to three sends 500 ms apart; Uplighter queued identity/state up to three sends with 1 s waits. After a bounded failure, back off. On ambiguous writes read state, never blindly resend toggles, selectors or individual stream fragments. No extra periodic poll if pushes suffice; otherwise schedule a low-rate idle 82 freshness check independent of LAN `devStatus`. No watchdog tied to LAN, cloud or HA presence.

### Services to keep separate from lighting

- CF is a versioned controller request, not a GPIO discovery tool. Validate profile-specific byte counts, flag values and pin order; accept only bench-confirmed wiring. If a required wake configuration is unknown, inhibit TX that depends on it and report the conflict. When verified and enabled, idle high, assert low, wait the configured 1–254 ms (fallback 10), transmit, wait for the final stop bit, release high, allow the measured post-delay. Use nonblocking deadlines. Do not silently shorten a required interval to hit an animation target.
- Answer CE → AE 01; accept supported CF → AF 01. CC → AC 00 without vendor cloud. If link changes are requested, report 00 offline or 01 Wi-Fi only, not 02 for HA. Treat 64 → 84 as a cloud result, not a generic transport acknowledgement; never report an upload that did not happen. Characterize whether explicit failure causes an upload loop on each controller. Never mirror pairing, account, D0/D1, reset, HTTP or arbitrary bulk-data requests into ESPHome actions.
- Use a trusted clock independent of HA when available, with configured local timezone and DST rules. CA → AA only with valid time; refresh at sync and offset changes. 13 requests 23; CF may request it on sync. Keep local calendar AA distinct from epoch-plus-signed-offset 23. A configured timezone wins over conflicting C7; do not apply an offset twice. Never reset stored timers, create a duplicate HA schedule, or send epoch zero while waiting for time. The Uplighter requests time frequently until set, then approximately every 12 h.

## Lighting, read-back and entities

Keep [`frames.py`](../../custom_components/librevee/frames.py) as the canonical encoder. For the normal path, decode its base64 frames once, check the inner XOR, and pass **unchanged 20-byte records** in 83. No UART header inside a record, no base64 on UART, no second effect compiler. For native-only controls use a small typed C++ encoder validated against the same Python-generated vectors. Keep catalogue conversion, palettes and AI on the host. Use the [effect format](effect-format.md) and [existing model rules](../../custom_components/librevee/models.py), not generic Govee examples.

| Operation | Encoding / limits |
|---|---|
| Both master lights | 86 `[0/1]`, 87 `[1..100]`, 88 `[R,G,B,K_hi,K_lo]`. RGB uses zero Kelvin; Librevee white uses zero RGB. Lyra 2000–9000 K, Uplighter 2700–6500 K. Power off is not brightness zero. Preserve `33 04` master brightness inside saved looks. |
| Lyra segments | `33 05 15 01` RGB, Kelvin BE, white RGB, mask; `… 02` brightness, mask. Index 0 = bit 7, downward. Respect the configured 1–8 logical segments. Do not conflate these with streaming points. |
| Uplighter zones | `33 30 zone on` (1 ripple, 2 side, 3 bottom). `33 05 2C zone operation …` for colour/temperature (01), brightness (02), ripple speed (03, 0–100). Ring index 0 = bit 0, clockwise. Bottom colour is **only two Kelvin bytes**, 2700–6500 K; never add RGB bytes. Model at most two zones on; prefer fresh reported bits to guessing which was dropped. Do not force a third light back on. |
| Scenes and uploaded native effects | `stream_frames` splits `01 count opcode data` into 17-byte pieces with A3 index 00, consecutive middle indices, FF last, zero padding and XOR. Lyra uses 02. Uplighter uses **5A** after `repack_h60b0` for catalogue data; already encoded 5A is not repacked. `33 05 04 codeLE16` selects; `0x0192` is Librevee's custom label. A standalone built-in selector is distinct from an upload. |
| Music, sleep, wake, timers, gradient | Keep verified controller behavior, including physical controls and power-on memory. Gate unverified setters by per-model evidence. Do not promote factory motor direction, raw PWM or reset commands into user actions. No verified Wi-Fi-side microphone level or button press event. |

**Multipart safety:** reserve a bounded assembly area for one sender and one upload (at most 254 × 17 = 4318 stream bytes before headers). Check the declared count, opcode, model, indices, bounds, padding and complete structure before forwarding; tolerate identical duplicates without appending them. Reject conflicts, missing fragments, a late selector from a failed transaction or a different sender taking over. Hold the associated selector until the stream is complete. Split into measured-safe 83 batches (initially ≤12 records); 12 records take 248 outer bytes. When the SKU returns `A3 opcode 00`, validate that result before selecting. Where no correlated result has been demonstrated, qualify the exact ordered stream/selector timing on a spare before enabling uploads; do not claim success from 63 alone. Abort on negative reply, reset, timeout or manual override. A lost UDP packet must not activate an older staged look. Leave 8C/99 off unless both ends demonstrate support.

**Read-back:** C0 identifies the hardware, not a light state. For C1 require `13 ≤ H ≤ payload_size`, use the actual first byte H as the tail offset, require `(size − H) % 20 == 0`, validate inner records and publish a coherent snapshot. Decode power, master brightness, pact, mode, RGB and big-endian Kelvin; C2/C3 update only their own fields. Validate 63/64 as independent record arrays. Keep 03/B2 stream status separate from power. Unknown reports must not erase or invent other state.

- On H60B0, use [C1 tail evidence](h60b0-wifi.md#18-cross-check-against-controller-10015) for AA 42 zone bits, temperatures, speed and bottom brightness; AA A5 groups provide segment settings only in the applicable mode. On Lyra do not assume the same grouping. Tag fields as reported, last-set or unknown; don't publish last-selected colours as live animation pixels.
- In compatibility mode, [current Librevee behavior](../lamps.md) remains unchanged: Lyra follows global polls, H60B0 is optimistic after initial power, zone lights and switches share one state, and HA owns scenes, looks, previews and restore. A richer UART cache does **not** automatically fix the integration's optimistic model. Expose additional confirmed state via the encrypted native API, not extra fields the old client ignores.
- Native-only controls: master light with brightness/RGB/temperature/effect, three Uplighter zone lights (bottom CT only), ripple flow number, segment action, select/play/stop effect and scene actions. Expose music sensitivity, gradient, timer and wake/sleep controls only after a model-specific write/read round trip is understood. Diagnostic entities: controller online, version, synchronization age, clock valid, Wi-Fi RSSI, rejected frames, timeouts, dropped animation frames and active player. Hide noisy counters by default. No credentials, account data, raw frames or MACs in diagnostics.

## Smooth playback and Wi-Fi

Prefer controller-native A3 effects: the controller runs them even when the network disappears. For effects that cannot be expressed natively, upload a bounded sequence once through the encrypted API: model, point count, frame count, period, loop policy and content checksum. Check size arithmetic and available RAM before accepting; stage and verify the complete sequence before replacing a running one. Retain in RAM only until a safe persistence area is proven. Reject oversize rather than truncating. No per-frame flash writes.

For live input, use a small bounded jitter buffer (start with two frames) and the same player. Legacy `razer` has no sequence number; preserve arrival order, discard stale backlog, never claim reordering protection. Use a monotonic clock: at 50 Hz choose `floor((now − start)/20 ms)`; skip missed frames and keep phase, never burst to catch up. If live input stalls, hold briefly then exit within a configured bounded lease, even if unrelated polls continue. Stop on manual edits, stream failure, controller reset, maintenance or explicit stop. A user-requested off takes priority. Exit stream mode once if entered, read state, and never restore stale power or overwrite a newer manual choice.

Use 30 with a validated `BB lengthBE16 op data xor` inner packet. Enter B1 01, confirm B2 active where supported, send B0 `[gradient, count, RGB…]`, stop B1 00; query B3 if uncertain. Reject counts and payload sizes before forwarding. **Do not send Lyra's measured 16-point stream to H60B0:** its controller rejects more than nine. Test each supported distribution. At 115200 8N1 the wire budget is 11,520 bytes/s or 230 bytes per 20 ms tick. A 16-point B0 uses `8 + 5 + 2 + 48 = 63` bytes (~5.5 ms); nine points use 42 (~3.6 ms). This excludes wake, buffering and controller render time. If the stock 50 ms wake post-delay is required, 50 Hz per-frame UART streaming is impossible with that handshake. Use native playback or reduce the rate; never queue indefinitely.

**Observed (controller 1.00.15):** the H60B0 controller fixes its UART at 115200 (SDK rate code 8, set at 0x0100e78c), and its own firmware update runs only over its BLE service, not UART. A faster link would need a controller patch; the replacement module cannot update the controller.

The [stock Lyra measurement](README.md) is median 57 ms, p90 152 ms, worst 449 ms. **Target:** p90 <20 ms for cached `devStatus` and no visible judder at 50 Hz, not a guaranteed MCU response in 20 ms. Request Wi-Fi power saving off (`NONE` where supported); verify the actual LibreTiny driver setting after association and reconnect. If ignored, use a documented board-specific driver setting or mark the target unverified. Both stock images already have power-save disable paths; latency alone does not identify the cause. Prefer a good 2.4 GHz AP on the same trusted subnet. Compare roaming with an optional known BSSID; do not hard-code a channel that strands the lamp when the AP moves. Stay within module and regional transmit limits. Compare RSSI, packet loss and timing with the same sender before changing radio power. No shared AP or router changes are required by this design.

## Installation gates and rollback

**Not a flashing recipe.** The OTA files omit the partition table, bootloader, calibration and per-unit secrets. Boot ROM → system/partition metadata → selected slot → loaded RAM and mapped flash application is the working model; only the application's view of the running index, offsets and serials is established here. The reference bootloader does pick the higher serial and does not auto-revert a broken new image ([how the boot stage chooses a slot](#how-the-boot-stage-chooses-a-slot)); the lamps' own bootloaders are unread. The optional [boot guard](#boot-guard) adds a software rollback for one case; it does not replace these gates.

1. **Before any install**, use an owner-approved, electrically isolated spare and establish a documented independent wired recovery route. Confirm module revision, voltage, pin routing, flash size, active slot, partition metadata, boot policy and recoverability. Obtain two matching private reads of the original static flash regions and a complete restorable backup, including both slots, boot, system, calibration and all unnamed sectors. Account for mutable counters separately. If read-back, original boot or exact recovery cannot be established, stop. Never clone per-device data between lamps.
2. **Prove the board map offline.** Match the linker, initial image, update writer, safe-mode/recovery image and **all** SDK persistence (preferences, filesystem, crash logs, Wi-Fi and OTA counters). Reserve every original non-app range. Verify a distinct writable area from actual metadata before enabling any new persistence; otherwise block installation. Treat the first update, next OTA, failed OTA, reset and rollback as separate write sets. Never erase an apparently blank sector just because the OTA doesn't mention it.
3. **H6072:** `[0x00C000,0x0EC000)` and `[0x0EC000,0x1CC000)` are candidates, not facts. Preserve everything below and above, including SDK Wi-Fi restore at `0x1FF000`. Compare the CF hardware UART settings with the heater and verify the exact complete file ≤ `0xE0000`, all sub-image hashes, trailing sum and serial against both installed slots. The heater's stock-network precedent is not a validated lamp installer. Prefer the verified wired route on the spare, writing only the confirmed inactive application slot under the board's supported update procedure; leave the original working image and boot metadata intact.
4. **H60B0:** equal slots filling the updater window would be `[0x00C000,0x1DC000)` and `[0x1DC000,0x3AC000)` of `0x1D0000` each. Neither the Matter abort length `0x1AC000` nor the generic CM board proves the map. Enforce the smaller of actual slot capacity and updater ceiling. Preserve low flash and **all** of `0x3AC000` through flash end that stock uses: settings, logs, device ID, DST, Matter littlefs, both key/value stores, GID copies, factory data at `0x3F8000` including device attestation certificate and key. Generic CM preferences there are a hard stop. The only unclaimed range, `0x3FB000–0x3FEFFF`, is where the H60B0 build puts ESPHome's preferences; that is a **risk the owner must accept** (it is not proven free and is formatted at first boot). The preferred install is a verified board-specific wired update on a spare. The one wireless alternative considered, stock Matter OTA, is described under [H60B0 Matter OTA route](#h60b0-matter-ota-route): it needs the owner's explicit acceptance of having no wired recovery, and ESPHome's own OTA stays off-limits until the real partition table has been read from the first flash backup. Do not redirect HTTPS or relax the heater packager's global limit (the `--slot-size` option sets a per-board limit instead).
5. **First boot and rollback, either board:** require independent recovery access throughout. Start with listening-only firmware and no autonomous lighting writes. Confirm stable boot, active slot, UART, private identity match and that no protected region changed. Prove supported fallback to the untouched original slot **before** permitting a second OTA that would overwrite it. If unsupported or unbootable, use the independent recovery method to restore this unit's original verified application/boot state, preserving unique calibration and provisioning. Do not replay obsolete Matter counters into a live fabric. Verify stock versions, normal boot, local controls, BLE, network and (where applicable) Matter; if fabric state is no longer valid, stop for owner-approved recommissioning. DNS changes cannot restore ESPHome or a nonbooting slot. Use authenticated ESPHome OTA only after its write bounds and rollback have passed the same checks.

## Verification plan

This is the broader acceptance plan. The host core and controller simulator have [recorded offline results](../HANDOFF.md#how-to-verify-without-hardware); hardware and recovery checks remain outstanding. Automated tests use only simulation or loopback, never a real lamp.

1. **Host simulation** like `tests/firmware/`: compile the production parser, service and scheduler against fake UART, GPIO and monotonic time. Replay both boot orders, unsolicited C0, C8/CA before identity, late sync, negative fractional zone, DST/weekday changes, malformed CF, missing replies, controller-only restart and reconnect. Assert no light writes on setup, restore, recovery or network changes; no unapproved pin toggles.
2. **Wire fixtures:** split at every boundary, concatenate, corrupt header/length/checksums, include `55 01` inside a payload, test 0/1015/1016 and u32 overflow, timeouts and tick wrap. Compare `frames.py` vectors for top/bottom masks, bottom white, mutually exclusive zones, snapshots, both A3 encodings, C1 lengths 133/193 and late C2/C3/63. Drop, duplicate or reorder every multipart boundary; no stale selector or repeated writes.
3. **Compatibility on loopback:** use the existing `tests/fake_lamp.py` / `tests/lamp_harness.py` client scenarios against the proposed UDP adapter. Verify identity, 4002 routing, no write replies, all ordinary commands, unchanged `assumed_state`, 12-frame snapshot, split 18-frame scene, queue supersession and simultaneous native/manual stop. Test malformed or unsupported input, queue/RAM exhaustion, absent controller and loss of clock.
4. **Player and updater simulation:** measure scheduled versus emitted frames at 30/45/50 Hz with jitter, missing packets, variable wake and competing polls. Verify bounded memory, no catch-up and prompt exit/off. On synthetic flash maps simulate interrupted erase/write/header commit and bad updates in both slot directions; assert no protected-byte changes. Reject the generic CM layout explicitly.
5. **Separate future bench approval:** passively record both UART directions and candidate wake at stock boot, physical input, BLE, schedules, stream entry/exit and controller restart. Correlate UDP arrival, handler time, UART start/end, controller reply and visible output. Redact captures before making fixtures. Only after the recovery gates, compare on a spare with the same AP and client: cached poll p50/p90/p99, loss, frame gaps and visible smoothness, then controller-native effects, power restoration and actual stock rollback. No claim of feature parity until these checks pass per model.

## Step 0: stock re-install test (before any ESPHome image)

**Prepared offline only. This is a firmware write, not a preflight check.** The proposed re-install changes the stock package's version metadata. A successful test could establish delivery and slot switching, not custom boot, safe storage or fallback. The [installation gates](#installation-gates-and-rollback) apply even to this experiment. No independent recovery has been established for either installed lamp.

### How the boot stage chooses a slot

**Observed in the Realtek reference bootloader** (`bootloader.axf` in the PlatformIO `framework-realtek-ambz2` package, disassembled; function `boot_get_load_fw_idx`). **Inferred for the lamps:** their own bootloader is not in any OTA file and has not been read. The H7131 precedent (docs/esphome.md) is consistent with this rule.

- The ROM supplies per slot a valid flag and a serial (the 32-bit `ImageHeader.serial` at image offset `0xF4`). **Observed:** the reference flash bootloader (`bootloader.axf`, `boot_get_load_fw_idx` at `0x100379FC`) does not decide either: it reads them from a ROM table (`fw_img_info_tbl_query`; the struct is LibreTiny's `fw_img_export_info_type_t`) and only applies the choice below. The running application reads the same table. Only valid slots compete.
- **Strong SDK confirmation of `+0xE8` invalidation (2026-12-15, observed in Realtek AmebaZ2 SDK + LibreTiny source):** Realtek's own official rollback helper `sys_clear_ota_signature()` (`framework-realtek-ambz2/.../rtl8710c/sys_api.c` lines 99–135) invalidates the running slot by inverting `pbuf[0]` (the first byte of `ota_signature` at `+0x00`), proving the AmebaZ2 mask ROM checks `ota_signature` (`HMAC-SHA256(KEY, img[0xE0:0x140])`) when deciding `fw1_valid`/`fw2_valid` and skips a slot whose signature fails regardless of serial. LibreTiny's `lt_ota_image_invalidate()` (`cores/realtek-ambz2/base/api/lt_ota.c` lines 59–74) achieves the same ROM invalidation without erasing the sector by clearing byte `+0xE8` (`type_id` `0x02 → 0x00`), which lies **inside** the `[0xE0:0x140]` header covered by `ota_signature` and also clears the `FWHS_S` type marker. Every wireless ESPHome update on the H7131 space heater (same RTL8720CF family) already ran `lt_ota_image_invalidate()` on its previous slot. **Remaining gap:** a forced crash-loop rollback from a *higher-serial* invalidated slot back to a *lower-serial* stock slot on the lamps' own unread bootloaders is still unproven on hardware.
- **Warning on subsequent ESPHome OTAs (observed in `lt_ota.c` lines 183–186):** `lt_ota_switch()` always calls `lt_ota_dual_switch_flag()`, which writes to `FLASH_SYSTEM_OFFSET + 4` (`0x1004` in low flash) even when the bootloader uses serial numbers. This does not happen on first boot, only during an ESPHome-to-ESPHome OTA.
- **First-boot flash writes audited & verified on hardware (2026-12-15 / 2026-12-16):** LibreTiny explicitly `#undef`s `CONFIG_EXAMPLE_WLAN_FAST_CONNECT` and `CONFIG_FAST_DHCP` (`cores/realtek-ambz2/base/config/platform_opts.h` lines 8–9), so Wi-Fi association does **not** write Realtek's fast-connect sector (`0x1FF000` / `0x3FF000`). On a first ESPHome boot (with `boot_guard` off and before any OTA), the **only** flash region written is **`kvs`** (FlashDB preferences): `0x1F8000+0x7000` on H6072 (verified unused by stock in 2 MiB backup, `0x1FF000` untouched) and `0x3FB000+0x4000` on H60B0 (verified completely clear of intact Matter factory data at `0x3F8000`, GID copies at `0x3F7000`/`0x3FA000`, and untouched `0x3FF000` in 4 MiB backup).
- **No stock read-only flash/boot export (observed offline, 2026-12-15):** inspecting both stock Wi-Fi images (`H6072` `2.06.02` and `H60B0` `1.06.24`) confirms neither exposes any AT command (`log_service`, `ATSR`, `ATFD`), telnet/HTTP debug shell, LAN UDP command, or Matter diagnostic handler capable of dumping flash, the partition table, or the bootloader.
- **Comparison with the H7131 space heater (2026-12-15):** the H7131's chip family (RTL8720CF), public Realtek HMAC key, HTTP OTA entry path (for H6072), and LibreTiny/ESPHome toolchain carry over directly. What does **not** carry over is the risk profile: H7131 needed patched-stock Wi-Fi to get local control at all (both lamps already have 100% local LAN control on stock firmware), H7131 had no per-unit Matter factory data to protect, and without a spare lamp or wired recovery any early boot crash or header/slot mismatch before `BootGuardComponent::setup()` still ends in the bootloader's infinite watchdog loop (`bootload_fail_callback`).
- Both valid: the **higher serial wins**. **Observed (reference bootloader):** an exact tie goes to slot 2, so never rely on a tie. One valid: that slot. None valid: the bootloader logs a failure and does not boot.
- An optional pin override exists (a flag word in the partition table, off when `0xFF`; it would pick the *lower* serial while the pin is at a set level). Nothing says the lamps use it.
- **No fallback after the choice.** Once a slot is picked, the bootloader checks the sub-image headers and HMAC-SHA256 hashes ("Invalid FW Image Signature", "Sub_img Section Hdr Validate"). A failure returns an error to `boot_start`, which leaves the bootloader's watchdog running and ends in `bootload_fail_callback`, an endless empty loop. So a failed check is a watchdog-reset loop (period inferred about 20 s; the unit of the programmed value is unverified) that picks the same slot every time. It never tries the other slot. There is no boot counter either: an image that passes the checks but crashes or never joins Wi-Fi is selected again on every boot. ESPHome's safe mode runs inside the application, so it only helps if the application starts.
- The Matter updater and the Govee HTTP updater (observed in both stock images) only erase and write the *other* slot and write the 32-byte signature last. Neither changes a boot flag. So if the lamp boots the new image at all, the serial rule is what selects it (strong inference). If its bootloader were the flag-based kind (LibreTiny detects those by the string `fw1 USE` in the boot region), a stock-style update could never switch slots; Step 0 would then show the old version after reboot.
- Consequences: the new image needs a serial **above both slots** (the inactive slot's serial is unread, so use a margin); a bad-but-valid-looking higher-serial image is a dead lamp until wired recovery; and after Step 0 the lamp runs from the other slot, so the next OTA (ESPHome) overwrites the original stock slot and leaves only the Step 0 copy of stock as the way back, selectable only by re-sending it with a higher serial.
- **ESPHome A/B OTA rollback (`preserve_fallback_on_ota: true`):** LibreTiny's stock `lt_ota_switch()` zeroes the running slot's type byte (`+0xE8`) on every OTA, which would leave no fallback behind. When `boot_guard:` enables `preserve_fallback_on_ota: true` (default in `esphome/librevee-h6072.yaml`), `BootGuardComponent` hooks `ota::OTAGlobalStateListener`: right after `OTA_COMPLETED` (before reboot), it checks `BootGuard::should_preserve_fallback` (serial-selecting bootloader and `new_serial > current_serial`, which LibreTiny guarantees via timestamp serials) and calls `lt_ota_image_revalidate(loaded)` to keep the previous working ESPHome image valid. If the new ESPHome/LibreTiny update crash-loops, `BootGuard` clears the new slot's `+0xE8` after `max_failed_boots` (12) and the bootloader automatically boots back into the previous working ESPHome build! ESPHome also starts a 10 s hardware watchdog early in `setup()` (`arch_init`), after the bootloader's watchdog is off.

### Boot guard

**Enabled in both `esphome/librevee-h6072.yaml` and `esphome/librevee-h60b0.yaml`, with `require_wifi: true`.** The host-tested logic is `BootGuard` in `components/librevee_lamp/lamp_core.h` (tests: `tests/test_lamp_core.py`, mode `guard` of `tests/firmware/sim_lamp_core.cpp`, with a fake flash); the ESPHome side is `boot_guard.h/.cpp`.

```yaml
librevee_lamp:
  boot_guard:
    max_failed_boots: 12   # 2-20; must stay above safe mode's 10 so safe mode gets its chance
    confirm_after: 2min    # a boot counts as healthy after the main loop ran this long
    require_wifi: true     # true also waits for Wi-Fi (see api reboot_timeout below)
    preserve_fallback_on_ota: true  # keeps the previous working ESPHome slot valid across future OTAs
text_sensor:
  - platform: librevee_lamp
    boot_guard_status: {name: "Boot Guard Status"}
```

**What it does.** It is registered before ESPHome's `safe_mode` (`CoroPriority.PREFERENCES` + `past_safe_mode()`) and runs before every other component (`setup_priority::POWER + 100`). Keeping it ahead of `safe_mode` prevents a deadlock where a Wi-Fi crash or quick power-cycle during Safe Mode (whose `clean_rtc()` is not immediately synced to flash) would loop in Safe Mode forever without ever reaching `BootGuard`. `BootGuard` only confirms a boot healthy after `LibreveeLamp::setup()` signals a normal (non-safe-mode) boot and `confirm_after` has elapsed (plus Wi-Fi connected when `require_wifi: true`). It keeps a boot log in the last 4 KB sector of the running slot. Each boot adds a "started" mark; after confirmation it adds "confirmed", which restarts the count. At `max_failed_boots` unconfirmed boots in a row it re-verifies the fallback slot, clears the image-type byte (`+0xE8`, `0x02` → `0x00`) of **its own** slot and resets. The boot stage then sees only the other slot valid and starts it. A new image (new signature or serial) starts a fresh count. When `boot_guard:` is enabled, an optional `rollback_to_stock` button (`disabled_by_default: true`) invokes the exact same re-verified `+0xE8` bit-clear to return directly to the previous slot without running an OTA write or touching `0x1004`.

**What it writes.** During normal boots and rollbacks, only inside the running slot: the log sector and that one byte (`+0xE8`), both by clearing bits (no erase except the log sector). When `preserve_fallback_on_ota: true` is enabled and an ESPHome OTA completes (`OTA_COMPLETED`), `BootGuardComponent` re-checks the ROM boot-table geometry, verifies the bootloader uses serial selection (not `"fw1 USE"` flag mode) and `new_serial > current_serial`, and calls `lt_ota_image_revalidate(loaded)` (a 4 KiB sector rewrite of the *just-replaced* slot's header sector) so the previous working ESPHome build remains a valid A/B fallback for the incoming update. Never touches low flash, the boot area, calibration, `kvs`, or any protected range. Any geometry mismatch, missing/invalid fallback, or unrecognised image layout makes it do nothing (status `INERT`).

**Covers.** An image that starts but then crash-loops, hangs until the 10 s watchdog, or fails to join Wi-Fi (when `require_wifi: true`; see the next paragraph), both on the initial ESPHome install (stock in the other slot) and across subsequent ESPHome/LibreTiny Wi-Fi updates when `preserve_fallback_on_ota: true` is active.

**`api: reboot_timeout: 0s` (both YAMLs).** ESPHome's API component reboots the lamp after 15 minutes with no Home Assistant client, whatever the Wi-Fi state, and again every 15 minutes. With `require_wifi: true` each of those is an unconfirmed boot, so about 3 hours of Home Assistant or router outage (`max_failed_boots: 12`) would roll the lamp back to the stock firmware. `reboot_timeout: 0s` switches that reboot off. The trade: a build that boots but never joins Wi-Fi no longer reboots itself, so a `require_wifi` rollback is only triggered by power cycles; the fallback hotspot stays reachable meanwhile.

**Fallback hotspot.** Both YAMLs start an **open** hotspot (`wifi: ap:` without a password, plus the captive portal) after 90 s without a Wi-Fi link. This is the owner's choice, so the way back in never depends on a remembered password. The trade-off: while the hotspot is up, anyone in range can join it and reach the captive portal, which includes a firmware upload page. Add `password: !secret <name>` under `ap:` (and the secret to `secrets.yaml`) if you prefer a protected one.

**Does not cover.** A crash before the guard runs (SDK/RTOS start, static constructors, `arch_init`); a bad header or hash (the bootloader's watchdog loop above, which no software can undo); power loss mid-erase during `lt_ota_image_revalidate()` (leaves the new target slot valid, just without A/B fallback until the next OTA); or a fallback slot that is valid but not actually bootable. Do not enable on H60B0 until its real partition table is read from a flash backup.

### Network guard (`librevee_ip_guard`)

Shared by both lamps and the H7131 heater (`components/librevee_ip_guard/`, LibreTiny only, on by default in all three YAMLs). It closes four holes in the Realtek network stack. The decisions are in `ip_guard_core.h` and host-tested by `tests/firmware/sim_ip_guard.cpp`. Seen on hardware on 2026-12-24: a provoked address clash on the H6072 (another computer claimed its address twice; the lamp gave it up, got another and was back in Home Assistant after 3.8 s without a reboot, light still off), and all three devices visible over mDNS for the first time. The slow-router case has only run in the simulation, because it needs the router switched off.

| Hole | What the guard does |
|---|---|
| **Address clash.** lwIP 2.1.3 checks only while a lease is offered. A lamp that got the address of a computer that was still booting kept it for hours (seen 2026-12-24). | Watches incoming ARP for another hardware address using ours, and asks "is anyone else using it?" (an RFC 5227 probe, which disturbs nobody's ARP table) right after getting an address and then every minute. Two sightings at least 1 s apart confirm a clash: it declines the lease (DHCPDECLINE) and asks for another address after 2 s, then 30 s, 60 s and so on up to 10 min if it keeps happening. |
| **Slow router = reboot loop.** The SDK waits up to 62 s for a lease inside the Wi-Fi join, the watchdog bites after 10 s, and `boot_guard` counts each such boot as failed. | Ends the wait after 8 s; ESPHome then retries as usual. The SDK's announcement of its built-in fallback address `192.168.1.80` is kept off the network. |
| **Silent mDNS.** lwIP's responder stops for good if any response names the device while it is still probing its name; a router that reflects mDNS between networks does that. | Drops incoming mDNS *responses* (the device never needs them) and restarts the responder until it reports success, after every address or link change. |
| **Proxy ARP.** A router that answers for everybody would look like an endless clash. | A claim from the router's own hardware address is ignored, and so is a station that has already claimed three different addresses we gave up. Several addresses behind one hardware address are normal (containers on one server) and are treated as real clashes until then. |

With a hand-set address (`manual_ip`) a clash is only logged. The **Network Guard** diagnostic sensor shows the last event and whether mDNS is announced. A network whose DHCP server always needs more than 8 s cannot be joined.

### Prepared files (git-ignored, in `firmware/`)

Both differ from the vendor file in **66-67 bytes only**: the 32-byte signature at `0x0`, the serial, sub-image 0's hash and the trailing sum32. Sizes and hashes were checked with `tools/prepare_esphome_ota.py`.

| File | Contents | Serial |
|---|---|---|
| `H60B0_stock_reinstall_test.bin` (1,543,940 bytes) | stock 1.06.24 | 10799 (shows as 1.07.99; stock is 10624) |
| `H60B0_stock_reinstall_test.PLACEHOLDER-vid1387-pidFFF1.matter.ota.bin` | the same wrapped as a Matter OTA file, version 30, **placeholder PID**: never serve it | - |
| `H6072_stock_reinstall_test.ota.bin` (770,500 bytes, `md5[8:24]` `bc92b53c4f49b772`) | stock 2.06.02 | 20699 (shows as 2.06.99; stock is 20602) |

Serials stay below the ESPHome packages' (`20700` and up), so the later ESPHome install still outranks Step 0.

```bash
python3 tools/prepare_esphome_ota.py firmware/H60B0_RTL8720CM_HW1.04.01_SW1.06.24_matter1.3_OTA.bin \
  --out firmware/H60B0_stock_reinstall_test.bin --serial 10799 --min-serial 10624 --slot-size 0x1AC000
python3 tools/prepare_esphome_ota.py firmware/H6072_RTL8720CF_HW1.02.00_SW2.06.02_OTA.bin \
  --out firmware/H6072_stock_reinstall_test.ota.bin --serial 20699 --min-serial 20602
```

### H60B0: through Home Assistant's Matter server

Needs owner approval to commission the lamp and to turn on `enable_test_net_dcl`, plus acceptance of the risk above. The Matter-side steps are those of [Route A](#route-a-home-assistants-matter-server-preferred).

1. **Record the before state:** Basic Information `VendorID`, `ProductID`, `SoftwareVersion` (expected 29) and `SoftwareVersionString`; the LAN `scan` reply's `wifiVersionSoft` (expected `1.06.24`); that the lamp, the Govee app and the Matter node all work.
2. **Wrap with the real IDs:** `python3 ota_image_tool.py create -v <VID> -p <PID> -vn 30 -vs "stock-1.06.24-reinstall-test" -da sha256 firmware/H60B0_stock_reinstall_test.bin firmware/H60B0_stock_reinstall_test.matter.ota.bin`, then `show` and compare the header with the node. `-vn` must exceed the node's SoftwareVersion.
3. **Upload and check the offer** (Route A steps 3-5). Expected: version 30 offered, nothing installed.
4. **Press Install** and watch. Expected: transfer of about 1.5 MB, then a reboot about 10 s after the apply, the node offline for up to a few minutes, then back on the same Wi-Fi with the same fabric and name.
5. **Pass:** the lamp is back; `wifiVersionSoft` now reads `1.07.99` (the stock updater's `HAL_Ota_GetSWVersion` formats the running slot's serial as the version, observed; that this string feeds the `scan` reply is inferred); lighting, Govee app and Matter work as in step 1. **Expect HA's update entity to look wrong:** the stock image reports a fixed SoftwareVersion 29 whatever the header says, so the server may mark the update failed or keep offering 30. Judge by the lamp, not by HA, and do not press Install again.
6. **If it fails:**
   - The server reports an error or the transfer stops: nothing was applied (the signature is written last, so the new slot never looks valid). The lamp does not retry for 24 h; the server's install action restarts it at once.
   - The lamp reboots but still reports `1.06.24`: the image was written but the old slot booted, so the serial rule is wrong for this lamp. **Stop; do not send ESPHome.** Keep the logs.
   - The lamp does not return in 10 minutes: power-cycle it three times and wait. There is no wireless way back. If it stays dead, the stock-identical image failed the boot checks, which would also have doomed an ESPHome image; recovery then needs the wired route.

### H6072: wireless OTA via custom `baseUrl` + Amazon Root CA 1 (`channelRollback`, decoded 2026-12-15)

**Observed by disassembly (`h6072-wifi.md` §6.1) and confirmed live (zero hits after 5+ min on main LAN with `app.govee.com` redirected):** unlike the H7131 space heater, H6072 Wi-Fi `2.06.02` defaults to **AWS IoT MQTT OTA** (TLS verified against Amazon Root CA 1). The HTTP `wifiCheckVersion` task (`0x9b022308`) is gated behind RAM byte `0x10008417`, which is set **only** if MQTT replies with `"channelType": 0` (`channelRollback true`, `0x9b02b8a6`, which also calls `0x9b033250(60)` setting `check_immediately = 1`). Its only other caller (`0x9b021eec`, factory test mode) forces `iot_env = 3` (HTTPS to `factory-device.govee.com`, also verified against Amazon Root CA 1).

**Local wireless unlock (live-verified on real H6072 hardware, 2026-12-15, stock `2.06.02 → 2.06.99`, plus offline tests in `tests/test_h6072_ota_bridge.py`):** registration (`0x9b0320c2`) checks only that a custom `baseUrl` begins with `https` — there is no `.govee.com` domain check. Sending the controller's `0xA1 0x11` BLE Wi-Fi provisioning sequence (`tools/h6072_ble_provision.py`, decoded from controller `2.04.10` `0x01004694`–`0x01004870`, keeping BLE alive with `AA 01` every 2 s until the controller notifies `EE 11 00` success) forwards UART `0xC4` with `baseUrl = https://<your-amazon-ca-host>`. Using a real Amazon Root CA 1 certificate for `<your-amazon-ca-host>` (e.g., via AWS ACM Public ACME / the Openix relay), `tools/h6072_local_ota_bridge.py` answers HTTPS registration (`:443`, with OpenSSL `SECLEVEL=1` so the lamp's mbedTLS 2.x `AES256-SHA256` cipher negotiates cleanly), accepts the lamp's TLS MQTT connection (`:8883`, draining the 12 extra trailing bytes Govee's QCloud SDK sends past its `CONNECT` remaining-length header before replying `CONNACK`), sends `{"msg":{"cmd":"v1/ota/firmware/check","state":1,"result":0,"data":{"channelType":0,"files":[]}}}` on `gdTopic`, and immediately serves the firmware over plain HTTP (`:80`) on `wifiCheckVersion`. On hardware, the lamp downloaded all 770,500 bytes of `H6072_stock_reinstall_test.ota.bin` (`2.06.02` bumped to serial `20699`), verified MD5/checksum/HMAC, switched to the inactive OTA slot, rebooted cleanly with LAN Control preserved, and reported `wifiVersionSoft: "2.06.99"` on both MQTT and UDP `scan`. Re-provisioning Wi-Fi in the Govee app later restores stock cloud endpoints. ESPHome itself is still **not** installed; the [installation gates](#installation-gates-and-rollback) still apply to any custom image write.

## H6072 build

**Live-verified on real H6072 hardware (2026-12-15, Stage 1 + Stage 2 `lan_api: true`).** Installed wirelessly from stock `2.06.99` -> ESPHome Stage 1 (`596,996` bytes) via `tools/h6072_local_ota_bridge.py`, then upgraded in 9.5 s over native encrypted ESPHome Wi-Fi OTA to Stage 2 (`lan_api: true`). Hardware verification confirmed:
- **UART0 on PA14 (TX) / PA13 (RX) at 115200 8N1 is verified on hardware:** `Controller Link OK = True`, `Controller Version = H6072 BLE hw 3.02.00 sw 2.04.10`, `Reported Light State = off (40%)`, zero framing/checksum errors.
- **Full 2 MiB Wi-Fi flash backup completed double-read verified** via `flash_backup` (two passes matched byte-for-byte and matched the lamp's on-chip CRC32 and SHA-256).
- **Real partition table & bootloader verified from flash backup:** Bootloader `0x004000+0x008000` (standard Realtek AmebaZ2 `Sep 15 2020`, `boot_get_load_fw_idx`), `FW1/OTA1 = 0x00C000+0x0E0000`, `FW2/OTA2 = 0x0EC000+0x0E0000`, both with public default HMAC key `00 01 02 ... 1E 5F`; high sectors `0x1F8000..0x1FEFFF` unused by stock so `kvs 0x1F8000+0x7000` touches zero stock records (`0x1F7000` user config and `0x1FF000` untouched).
- **Boot Guard verified on hardware:** ROM boot table matched YAML slots on Stage 1 boot, armed (`unconfirmed boot 1 of 12`), confirmed healthy (`armed: boot confirmed`) after 2 min with Wi-Fi up while stock `2.06.99` was in OTA1, and safely went `inactive: no valid other image to fall back to` after the second ESPHome OTA invalidated the prior slot.
- **Stage 2 LAN API verified live:** UDP multicast `scan` (`4001`), unicast `devStatus`/`status`/`online` (`4003`), and automatic Home Assistant Librevee reconnection (`wifiVersionSoft: 9.00.01`, `connected: on`) all worked with zero HA config changes; read-only `devStatus` latency (30 probes, 0 loss) measured **best 12.3 ms / median 19.4 ms / p90 28.3 ms / worst 69.0 ms** (vs stock median 57 ms / p90 152 ms / worst 449 ms).

### Files

| File | Purpose |
|---|---|
| [`esphome/librevee-h6072.yaml`](../../esphome/librevee-h6072.yaml) | Copy-paste ESPHome config like the heater's. `!secret` placeholders only: `wifi_ssid`, `wifi_password`, `api_encryption_key`, `h6072_backup_token` (16–64 characters of `A-Za-z0-9_-`). `api:` sets `reboot_timeout: 0s` (see [Boot guard](#boot-guard)). Board `generic-rtl8720cf-2mb-896k`, UART0 on PA14 TX / PA13 RX at 115200 8N1, `wifi: power_save_mode: none`, encrypted API and OTA, `logger: baud_rate: 0`, web server off. |
| `components/librevee_lamp/lamp_core.h` | Portable core, no ESPHome dependency: frame codec and parser, `C0`/`C1`/`C2`/`C3`/`CF` decoders, base64, the strict LAN JSON reader, LAN-to-controller translation, the per-lamp profiles (H6072, H60B0), the zone decoder and rule, boot-order planner, and the patched-controller `E`-command gate (`E3`), H60B0 32-byte and H6072 404-byte (132-LED + dual-white) `E0` builders/planners, `E4` on-demand `BaudManager`, `E5` RF key decoder, and `E1`/`E2` microphone control. Host-tested. |
| `components/librevee_lamp/librevee_lamp.{h,cpp}` | ESPHome adapter: UART link, boot handshake, replies, LAN sockets, diagnostics. |
| `components/librevee_lamp/flash_backup.{h,cpp}` | Read-only flash backup over HTTP. |
| `components/librevee_lamp/{__init__,binary_sensor,text_sensor,button,switch,sensor}.py` | YAML schema and entities (`model: h6072` or `h60b0` picks the profile). |
| `tests/test_lamp_core.py`, `tests/firmware/sim_lamp_core.cpp` | Builds `lamp_core.h` for the host and checks framing, resynchronisation, decoders, every LAN write against frames `custom_components/librevee/frames.py` and `lan.py` really produce, and for the H60B0: profile limits, zone report and rule, both boot orders, the `E3` gate and the `E0`/`E1`/`E2` rules. |

**Inferred, not observed on this lamp:** the `ota1`/`ota2` addresses (copied from the heater's map), UART0 on PA14/PA13 (taken from the stock firmware's code, wiring not checked), and that the controller tolerates the replacement Wi-Fi software string (`wifi_version_soft`, default `9.00.01`).

### Flash map choices

- `ota1 0x00C000+0xE0000`, `ota2 0x0EC000+0xE0000`: as the heater, same size as the stock slot ceiling.
- **`kvs 0x1F8000+0x7000`** avoids the stock SDK's Wi-Fi restore sector at `0x1FF000`. Contents of `0x1F8000–0x1FEFFF` are unknown. ESPHome can format that area on first boot. A backup taken through the running ESPHome helper would be too late to protect it. Require an independent original backup and a proven free preferences region before installation.
- **`tail 0x1FF000+0x1000`** is declared only so LibreTiny's root partition spans the whole 2 MB (`FLASH_ROOT_LENGTH=0x200000`; without it, `lt_flash_read` stops at `0x1FF000` and the backup would miss that sector). Nothing writes it.

### Build and package

```bash
cp esphome/librevee-h6072.yaml /tmp/h6072/ && cd /tmp/h6072      # plus a secrets.yaml with the four keys above
esphome compile librevee-h6072.yaml                              # ~2 min with a warm toolchain
python3 tools/prepare_esphome_ota.py \
  .esphome/build/librevee-h6072/.pioenvs/librevee-h6072/image_firmware_is.0x00C000.bin \
  --out firmware/librevee-h6072-esphome.ota.bin --serial 20700
```

**Reproducible builds:** pin the `external_components` `ref:` to a firmware tag (for example `lamp-fw-2026.12.24`) instead of `main`. A tag makes the build reproducible and forces a fresh fetch; with `ref: main` and `refresh: 1d`, a rebuild within a day can silently reuse the cached older component.

For a local component checkout, replace the `external_components` block with `type: local`, `path: <repo>/components`. Result of the 2026-12-15 build (ESPHome 2026.11.3, LibreTiny 1.14.0):

| | Bytes | vs slot `0x0E0000` (917,504) |
|---|---|---|
| ESPHome H6072 image, packaged (`--serial 20700`) | **579,524** | 337,980 free; all sub-image hashes, `ota_signature` and trailing sum32 OK |
| Stock 2.06.02 image, for comparison | 770,500 | 147,004 free |

Static RAM 13,417 of 262,144 bytes. `firmware/*.bin` is git-ignored. The packaged serial (`20700`) is above the stock `20602`; later ESPHome builds carry a LibreTiny timestamp serial that is far larger, so an update never needs repackaging.

### What stage 1 does (default)

Passive and bounded. It parses every controller frame (`55 01 len cmd payload sum8`, length ≥ 1016 refused before copying, 500 ms frame timeout, resynchronises inside corrupt data) and counts bad length, bad checksum, timeouts, junk bytes, unknown and ignored commands. Payloads are never logged unless `log_payloads: true` (private bench captures).

- **Boot handshake** (`boot_handshake: true`, the documented observed boot order, not a proven requirement): `A8` versions + Wi-Fi MAC after 1 s; `81` identity request every 2 s from 2 s until `C0` arrives (then every 30 s after 15 tries); one `82` state read once identity is known, repeated at 500 ms ×3 then 10 s / 60 s while no `C1` has arrived. Reads only.
- **Answers** (`answer_requests: true`): `CE`→`AE 01`; `C8`→`A8`; `CC`→`AC 00` (no cloud); supported `CF` (4/6/7-byte versions 1/2/3)→`AF 01`; `CA`→`AA` and `13`→`23` only when `time_id` has a valid clock; link-change pushes `AC 00/01` only if `CF` asked for them.
- **Never done:** driving any GPIO (a `CF` wake request is logged, counted and **not acknowledged**); acknowledging or emulating provisioning, reset, base URL, GID, Matter, HTTP upload (`C4 C5 C6 CB D0 D1 F1`); retrying or replaying a write; unsolicited writes. `boot_handshake: false` with `answer_requests: false` sends nothing at all.
- **Controller link ok:** true after a valid frame has arrived and no read of ours has stayed unanswered for `link_timeout` (30 s). Silence alone does not drop it (no periodic ping exists on the stock side); set `state_poll_interval` (≥ 5 s) to poll with `82` if the first-boot checks show the controller does not push state.
- **Entities:** binary sensor `Controller Link OK`; diagnostic text sensors `Controller Version` (`H6072 BLE hw … sw …`), `Device ID` (disabled by default), `Reported Light State`, `Controller Link Stats`, `Flash Backup Status`; button `Start Flash Backup`.

### What stage 2 does (`lan_api: true`, default off)

Needs `boot_handshake: true`. UDP 4001 (also joined to multicast `239.255.255.250`, re-joined after reconnect) and 4003; replies go to the sender's IP on port 4002. Datagram ≤ 1024 bytes, whole document must be valid JSON of the `msg.cmd`/`msg.data` shape; duplicate `cmd`/`value`/colour keys, truncation, trailing bytes, `\u` escapes, float or string numbers where an integer is required are refused.

| LAN message | Reply | Controller frame |
|---|---|---|
| `scan` | `ip`, `device`, `sku`, `bleVersionHard/Soft`, `wifiVersionHard/Soft` (needs a valid, SKU-matching identity) | none |
| `devStatus` / `status` / `online` | last valid snapshot (`status.pt` = cached `03` blob, else `uwEAsgAI`); nothing until identity, state and link are all good | none |
| `turn.value` 0/1 | none | `86` |
| `brightness.value` 1..100 | none | `87` |
| `colorwc` | none | `88 R G B Khi Klo`; RGB 0..255 **or** Kelvin 2000..9000, never both, never all zero |
| `ptReal.command[]` | none | one `83`: each entry exactly 20 bytes, inner XOR valid, first byte `33`, `A3` or `AA` (other families refused), ≤ 50 entries |
| `razer.pt` | none | `30` after `BB len op data xor` validation (ops `B0`, `B1`, `B3`); an unsent `B0` is replaced by a newer one; a stream that goes quiet for `razer_idle_timeout` (10 s) gets one exit packet |

Writes are refused (and counted) until identity, a `C1` state and the link are good. Frames go out through a bounded queue (16 items / 4 KB) with 20 ms spacing, never retried. `package_test*` is not implemented. The Librevee integration's 150 ms pacing stays the client's job. Allow only your Home Assistant host at the network boundary: the LAN API has no authentication.

### H6072 Patch 2 controller support (`probe_patched_controller: true`)

Safe on stock controllers: `esphome/librevee-h6072.yaml` probes with an empty `E3` at link-up (3 tries at 0 / 1 / 3 s, declares `stock` after 5 s if unanswered) and never sends `E0`, `E2`, or `E4` unless the controller replies with `protocol >= 2` and the matching capability bit (`PatchGate`). When a patched H6072 controller (`tools/controller_patch_h6072.py`, `E3` reply `[02, 03, 1F, E8, 03, 84]`) is detected:

- **`state_json` metadata:** immediately adds `"patched":1,"patch_caps":31,"num_pixels":132` so `EsphomeLampTransport` learns the controller's capabilities without extra polling.
- **132-LED + dual-white `E0` streaming (404 B payload: `seq:u16`, `lease_ms:u16`, `ww:u16`, `cw:u16`, `rgb[396]`):** strictly gated on `gate.stream_ok() && gate.num_pixels() == 132`, mirroring the controller's per-pixel RGB cap (`490`), dual-white channel/sum caps (`2399` / `3118`), and combined PSU cap (`1024`). Exposed via encrypted API actions `lamp_stream_h6072(pixels_b64, ww, cw, lease_ms)` and `lamp_stream_stop()`, and automatically used by UDP/API Razer `B0` packets (accepting `1..132` points with smooth gradient upsampling onto all 132 pixels; `B1 00` emits a lease-0 `E0` stop frame; stock controllers stay on legacy `0x30` with the 16-point limit). Pacing adapts to UART speed (`40 ms` / 25 fps at `115200`, `25 ms` / 40 fps at `230400`, `20 ms` / 50 fps at `>= 460800`).
- **On-demand `E4` fast baud (`fast_baud: 460800`, default `0` in schema):** stays at `115200` while idle; negotiates `E4 [10]` when 132-LED streaming begins, switches UART0 in place via LibreTiny's `SerialClass::configure()` only after receiving the controller's `E4` ACK (no UART deinit or RX buffer reallocation), sends a lightweight `E3` keepalive every `500 ms` (so a single lost keepalive still recovers within the `1500 ms` RX silence window), drops cleanly back to `115200` via `E4 [8]` after `500 ms` of idle, and forces an immediate local revert to `115200` after `1500 ms` without a valid controller RX frame (safely before the controller's `2000 ms` auto-revert) or after `500 ms` if an `E4` command stalls unsent. `E4` and fast-baud `E3` keepalives use priority TX queueing so bursty traffic cannot drop them.
- **`E5` RF remote events:** maps incoming `E5 [key]` presses (`0x07` `power`, `0x01` `brightness_up`, `0x19` `brightness_down`, `0x0F` `cooler`, `0x1A` `warmer`, `0x0C` `color_cycle`, `0x09` `music_cycle`, unknown as `0xXX`), clears any tracked E0 lease, and publishes `{"key":"...","code":N,"seq":S}` on `rf_event` (plus optional `rf_remote_key`) so repeated presses of the same button always trigger Home Assistant automations.
- **Opt-in `E2`/`E1` microphone (both lamps):** default OFF at every boot; exposes the `microphone` switch, `microphone_level`/`microphone_peak` sensors, and `microphone_beat` binary sensor. The last three are for Librevee's own link: `disabled_by_default: true` in the yaml keeps them out of Home Assistant, where they would write up to 10 database rows a second each. While a built-in music mode runs, the reports are paused (they would starve the lamp's own music code) and resume by themselves afterwards; the switch keeps the user's choice. While it is on, the component asks for the lamp's state every 2.5 s, because a mode started at the lamp is not reported. If the reports fall silent for 2.5 s it switches them off and on again (`MicControl`), less often each time.
- **Text states stay within 255 characters** (Home Assistant refuses longer ones). `state_json` uses 0/1 for booleans and, when it would be too long, leaves out in this order: values equal to their default, `pt`, `mode`, the whole-lamp colour of a zone lamp, the white settings of an unlit bottom light, motor direction, `num_pixels`, patch data. The last two are also in `Controller Patch`. `pt_reply` holds a burst of up to 8 frames, because the API only delivers the newest state.

### Flash backup helper

Configure `flash_backup:` (token, port 8099, window 10 min), press **Start Flash Backup** (or enable the button's entity in Home Assistant). For the window the lamp serves `GET /flash.bin?token=…` (or `Authorization: Bearer …`), streams all 2 MB with `lt_flash_read` in 1 KB chunks, supports `Range: bytes=N-` to resume, closes after five bad tokens, and publishes the CRC32 and SHA-256 of a complete transfer in `Flash Backup Status`. Read-only. Download twice and compare the two files and both hashes. **A dump contains the lamp's Wi-Fi credentials and its API key**, and the server speaks plain HTTP with the token in the URL; it only listens after the button press, for the window, and closes after five bad tokens. It stays enabled and token-gated in the shipped YAMLs. Once your backups are taken you can delete the `flash_backup:` block (and the button) from your YAML and re-flash to remove the feature.

```bash
curl -o a.bin "http://<lamp-ip>:8099/flash.bin?token=<token>"
curl -o b.bin "http://<lamp-ip>:8099/flash.bin?token=<token>"
cmp a.bin b.bin && sha256sum a.bin      # must match the SHA-256 in Flash Backup Status
```

### First-boot checklist

Do these in order on the spare; stop at the first failure.

1. Boots, joins Wi-Fi, ESPHome API connects. (The stock controller keeps working on its own: check the physical lamp controls and Bluetooth.)
2. **Flash backup saved:** run the helper twice, `cmp` the files, hashes match, keep `a.bin` offline. Check `0x1F8000–0x1FEFFF` in it before trusting the relocated preferences store, and read the real partition table / active slot from it to confirm the inferred `ota1`/`ota2` map.
3. `Controller Link OK` turns on within about a minute (otherwise: UART pins, baud rate or controller behaviour; see open questions).
4. `Controller Version` reads `H6072 BLE hw <x> sw <y>` with the lamp's own controller versions. A different SKU keeps the LAN API off by design.
5. `Controller Link Stats`: `badsum`, `badlen`, `tmo`, `junk`, `unk` stay near zero; `ign` and `wake` show what the controller asks for that is not supported.
6. `Reported Light State` follows the physical lamp when it is switched on, dimmed or recoloured. If it does not change until a read, set `state_poll_interval`.
7. Only now set `lan_api: true`, compare a private stock `scan` reply with this firmware's (`device` string and separators must match byte for byte), then run the Librevee integration against it.

### Return to stock

The stock image repackaged with a serial above anything installed goes back through ESPHome's own OTA, like any other update:

```bash
python3 tools/prepare_esphome_ota.py firmware/H6072_RTL8720CF_HW1.02.00_SW2.06.02_OTA.bin \
  --out firmware/H6072_stock_for_esphome_ota.bin --serial 99999999
# then upload it with ESPHome (esphome upload <yaml> --device <ip> --file <that file>) or Device Builder's file upload
```

The repackaged file was checked offline (770,500 bytes, all hashes OK, serial 99999999); **uploading it through ESPHome's OTA has not been tried**. It restores the stock *application* only. `0x1F8000–0x1FEFFF` stays as ESPHome formatted it; restoring that range, or anything else, from the backup needs the wired route.

### Open questions (need the lamp)

- Controller behaviour with replacement versions (`A8`, `9.00.01`) or without `AC`/`A8`; whether it needs `AC`/`AF` at all.
- Whether `C1` is pushed on local changes or only in answer to `82`.
- Whether the controller sends `CF` with wake enabled and on which pin (never driven; request unacknowledged, effect unknown).
- Real flash map and active slot; contents of `0x1F8000–0x1FEFFF`; real UART pins on the board.
- Whether unanswered `64`→`84` upload results make the controller loop.
- Multicast join and scan reply timing on the RTL8720CF driver; whether `power_save_mode: none` is honoured.
- Whether the `device` string produced from `C0` equals the stock scan's.

## H60B0 build

**Built and packaged. Not installed on any lamp, nothing sent to one.** The same `librevee_lamp` component as the H6072 build, with `model: h60b0` (a profile in `lamp_core.h`) and [`esphome/librevee-h60b0.yaml`](../../esphome/librevee-h60b0.yaml). Everything below is host-tested against the Librevee integration's own frames; the protocol facts come from [h60b0-wifi.md](h60b0-wifi.md) and [custom-controller-firmware.md](custom-controller-firmware.md) §11 and §15, not from the running lamp.

### What the profile changes

| | H6072 | H60B0 |
|---|---|---|
| White range (LAN `colorwc`) | 2000–9000 K | 2700–6500 K |
| Razer colour points (`B0`) | up to 16 | up to 9 |
| Boot order | `A8` at 1 s, `81` from 2 s, `82` once identity is known | `A8` at 1 s, `82` from 2 s (1 s ×3, 10 s, 60 s), one `B3` query after the first `82`, `81` from 3 s (1 s ×8, then 30 s). The first state read does not wait for the identity. |
| Wi-Fi hardware version told to the controller | `1.02.00` | `1.04.01` (`wifi_version_hard`, else the profile's; soft is `9.00.01`) |
| Service config (`CF`) | versions 1–3 | versions 1–5 (4–9 bytes); the v4/v5 sub-contract and indexed flags are refused and counted as ignored |
| Zones | none | ripple, side, bottom |

`razer` data is checked per operation before it is forwarded: `B0` = `[gradient 0/1, count 1..max, RGB × count]` with the length matching; `B1` = one byte 0 or 1; `B3` = one byte 0. The controller's own SKU must be `H60B0` before any write is accepted (identity conflict resets everything below).

### Zones & live `AA 42` state

`C1` carries the zone report in its tail (`AA 42` record, XOR-checked: master, ripple, side, bottom bits, ripple Kelvin and speed, bottom Kelvin and brightness). `lamp_core.h` parses `AA 42` into `state_json.zones` (`ripple`, `side`, `bottom`, `ripple_speed`, `ripple_kelvin`, `bottom_kelvin`, `bottom_brightness`) so Home Assistant receives real-time hardware zone state over `esphome_push` instead of guessing. Three switches (`Ripple`, `Side Light`, `Bottom Light`) follow that report and send `33 30 zone on` through `83`. The lamp lights at most two of the three in stock modes: the component applies the same rule as the Librevee integration (`ZONE_ON_TURNS_OFF`: turning ripple or side on with the other two lit drops bottom, bottom drops ripple), uses it only to predict the answer, asks the lamp for fresh state 300 ms after a zone write, and counts a prediction that the lamp contradicted (`zone mismatch` in `Controller Link Stats`). The lamp's report always wins.

### LAN API (`lan_api: off | stream_only | full`, default `off`)

Same stage 2 as the [H6072](#what-stage-2-does-lan_api-true-default-off), with the H60B0 limits above, scan reply for SKU `H60B0` and `ptReal` forwarded as in the integration (the zone frames above go through it). Kept `off` (and `boot_guard` disabled) in Stage 1 until a full 4 MiB Wi-Fi flash backup verifies the real partition table and `0x3F8000` Matter factory data.

### Patched controller (`probe_patched_controller: true`)

For the patched H60B0 controller of [custom-controller-firmware.md](custom-controller-firmware.md) (§11, §15, §17). The rule is: **a controller that has not answered `E3` with protocol 2 or newer is never sent anything in the `E0`–`E7` range.**

- At every controller link-up the component sends one empty `E3` (at 0 s, again at 1 s and 3 s); the gate then reads *probing*, becomes *patched* on a valid reply (6 bytes for Patch 2 v2: `02 04 7F E8 03 08`, protocol ≥ 2, `caps = 0x7F`, `max_lease = 1000 ms`, `num_pixels = 8`), or *stock* after 5 s without one. A late valid reply still upgrades it. A reply nobody asked for, protocol 1, or a wrong length is refused. Link loss or an identity conflict resets the gate and drops everything below. `Controller Patch` shows the state and `state_json` exports `patched`, `patch_caps`, `num_pixels`, `motor`, and `power_budget` (a long state may leave out the first three: read `Controller Patch` then).
- **Direct 3-zone hybrid frames (`E0`, 35 B)**, needs caps bit 0: payload `seq:u16, lease:u16, ring[24] (8×RGB), ripple_rgb[3], ripple_cw:u8, ripple_ww:u8, bottom_cw:u8, bottom_ww:u8` (35 bytes). Both the encrypted API action `lamp_stream_h60b0` (and legacy `lamp_stream`) and `razer` packets go through one bounded 50 fps planner with `stream_lease` (300 ms, capped to controller `max_lease`). Stopping (`lamp_stream_stop`, razer exit, lamp off, link loss, shutdown) sends one lease-0 frame. When the lamp reports off, or its button or remote is used, stream frames still waiting in the queue are dropped, because an `E0` frame would light an H60B0 again.
- **Microphone (`E2`/`E1`)**, needs caps bit 1: opt-in `Microphone` switch (`E2 01`) feeds `Microphone Level`, `Microphone Peak`, and `Microphone Beat`. With Patch 2 v2 (`caps=0x7F`), the controller cold-starts its `8 kHz` I²S codec in any lighting mode.
- **On-demand fast baud (`E4`)**, needs caps bit 2: identical `115200 ↔ 460800` in-place `SerialClass::configure()` negotiation + 500 ms keepalive + 1500 ms auto-revert as H6072.
- **Physical button events (`E5`)**, needs caps bit 3: publishes 2-byte `[button_id, gesture]` events (`button_event` text sensor: `{"button":B,"gesture":G,"seq":S}`).
- **Ripple motor (`E6`)**, needs caps bit 4: encrypted API action `lamp_motor(mode, speed_hz, period_s)` for stop (`0`), forward (`1`), reverse (`2`), and pendulum (`3`) at `15–180 Hz`.
- **Combined power budget (`E7`)**, needs caps bit 5: encrypted API action `lamp_power_budget(pct)` for `100–150%` combined 3-zone budget (default `100%`, per-zone always `<= 100%`).
- `probe_patched_controller: false` sends nothing from the `E` range, ever.

### Direct local HTTPS/HTTP Wi-Fi OTA path (`1.06.24`, live-verified 2026-12-16)

Static audit and live wireless rollout on H60B0 Wi-Fi `1.06.24` (4 MiB RTL8720CM) established:
1. **Hardware-verified 4 MiB flash map** (from matching double-read full-chip backup, ROM partition table at `0x000000`):
   - `Boot`: `0x004000+0x008000` (serial-selecting, no `"fw1 USE"` — compatible with `boot_guard` + `preserve_fallback_on_ota: true`).
   - `OTA1` (`FW1`): `0x00C000+0x1D0000` (`1,900,544 B`, end `0x1DC000`).
   - `OTA2` (`FW2`): `0x1DC000+0x1D0000` (`1,900,544 B`, end `0x3AC000`).
   - `0x3F7000` (GIDv2), `0x3F8000` (Matter factory data, `3,923/4,096 B`), `0x3FA000` (GID backup): **100% untouched** when `kvs` is placed at `0x3FB000+0x4000` (`tail` at `0x3FF000+0x1000` remains `0xFF`).
2. **Local OTA bridge requirements (`tools/h60b0_local_ota_bridge.py`):** unlike H6072, stock H60B0 `1.06.24` has no MQTT `channelRollback` command and fetches `urls.otaUrl` directly from `baseUrl` (supplied via encrypted BLE `A1 11` using [`tools/h60b0_ble_provision.py`](../../tools/h60b0_ble_provision.py)) — **however**, its background MQTT thread repeatedly attempts TLS `:8883` connections and blocks NTP sync (`yearDST: "1970"`) until it receives a `CONNACK`, and full-speed HTTP writes can trigger TCP resets on the RTL8720CM's receive window. Running `h60b0_local_ota_bridge.py` with its built-in minimal TLS MQTT `:8883` responder (`CONNACK`/`SUBACK`/`PUBACK`/`PINGRESP`) and 4 KiB-chunked HTTP (`SO_SNDBUF=32768`) cleanly delivered both the stock serial bump (`1.06.24 → 1.07.99`, `1,543,940 B` in `36.7 s`) and Stage 1 ESPHome (`1.07.99 → 1.08.00`, `615,492 B` in `19.5 s`). After download, stock `1.06.24` waits for the lamp to be off before rebooting. Always verify a stock-identical serial bump first, then Stage 1 listen-only ESPHome, then take **two matching 4 MiB flash backups** before enabling `boot_guard` and `lan_api: stream_only`.

### Entities and actions

As the [H6072 build](#what-stage-1-does-default) plus: switches `Ripple`, `Side Light`, `Bottom Light`, `Microphone`; sensors `Microphone Level`, `Microphone Peak`; binary sensor `Microphone Beat`; text sensor `Controller Patch`; native API actions `lamp_stream` and `lamp_stream_stop`. Zone switches need `model: h60b0`, microphone entities need `probe_patched_controller: true` (the config check says so otherwise). Everything is optional in the yaml; `model` and `wifi_version_hard` replace the old `expected_sku`.

### Build, size and packaging

```bash
# secrets.yaml: wifi_ssid, wifi_password, api_encryption_key, h60b0_backup_token; local component checkout
esphome compile esphome/librevee-h60b0.yaml
python3 tools/prepare_esphome_ota.py .esphome/build/librevee-h60b0/.pioenvs/librevee-h60b0/image_firmware_is.0x00C000.bin \
  --out firmware/librevee-h60b0-esphome.ota.bin --serial 10800 --min-serial 10624 --slot-size 0x1D0000
```

| 2026-12-16 live-verified builds (ESPHome 2026.11.3, LibreTiny 1.14.0) | Bytes | Room |
|---|---|---|
| H60B0 Stage 2 image (`lan_api: stream_only` + `boot_guard`) | **605,425** | verified slot `0x1D0000` (1,900,544): 1,295,119 free (34.5% flash, 5.1% RAM) |
| H6072 Stage 2 image (`lan_api: stream_only` + `boot_guard`) | 591,777 | verified slot `0x0E0000` (917,504): 325,727 free |

### Open questions (need the lamp)

- Real controller reaction to the Uplighter boot order and the answers (versions `1.04.01`/`9.00.01`, the `B3` reply, whether `C1` is pushed after local changes).
- Which colour each ripple channel makes, how razer colours should map to ripple and bottom, and `E0` with the lamp off or before the first state (frames are refused then).
- Controller reboot without link loss (the gate keeps its answer until the link drops); whether a stock 1.00.15 controller ignores `E3`; the real scale of the `E1` level.
- Multicast join and scan timing on the RTL8720CM, UART pins, flash map: as for the [Matter OTA route](#open-questions-need-the-lamp-2).

## H60B0 Matter OTA route

**Offline feasibility study, not an installation procedure.** No commissioning, update offer or install was performed for this study. The stock Matter client is a possible delivery mechanism only. The [installation gates](#installation-gates-and-rollback) are unmet; consent to investigate, pair or read identification is not approval to update, and approval cannot substitute for recovery evidence.

### Verdict

- **Observed in stock code only:** the Matter client contains an image transfer and alternate-slot write path. The payload format appears compatible with the Realtek application format. This is not proof of acceptance, validation, activation or boot of a custom application. See [H60B0 Wi-Fi evidence](h60b0-wifi.md#5-matter-provisioning-storage-and-ota).
- **Observed:** the slot address comes from the boot ROM at run time (the same helper as the Govee updater), so this route does not depend on the inferred flash map below. The ESPHome-side map does (see gates).
- **Inferred:** slot selection and failure behaviour. The lamp's own bootloader is not in the image. The [Realtek reference behaviour](#how-the-boot-stage-chooses-a-slot) is a reason not to rely on fallback. [Step 0](#step-0-stock-re-install-test-before-any-esphome-image) is also blocked.
- **Not known until the lamp is commissioned:** the lamp's real Vendor ID, Product ID and Matter software version.

### What is prepared

| Item | State |
|---|---|
| [`esphome/librevee-h60b0.yaml`](../../esphome/librevee-h60b0.yaml) | **Live-verified** with ESPHome 2026.11.3 and LibreTiny 1.14.0. Board `generic-rtl8720cm-4mb-1712k`, UART0 on PA14/PA13 at 115200 (on-demand `E4` `460800` during active `E0` stream). Image 605,425 bytes (34.5% of verified `0x1D0000` slot). Secrets: `wifi_ssid`, `wifi_password`, `api_encryption_key`, `h60b0_backup_token` (16–64 characters of `A-Za-z0-9_-`). |
| Behaviour of the yaml | The [H60B0 build](#h60b0-build) profile: the Uplighter's own boot order and answers, live `AA 42` zones, the `E3` probe for Patch 2 v2 (`E0` 35 B 3-zone stream, `E4` fast baud, `E5` buttons, `E6` motor, `E7` power budget, opt-in `E1`/`E2` mic), `lan_api: stream_only` (`4.05 ms` median UDP `devStatus`), A/B `boot_guard` (`preserve_fallback_on_ota: true`), encrypted ESPHome API/OTA, and the read-only [flash backup helper](#flash-backup-helper) for the whole 4 MB chip. |
| Flash map in the yaml | **Hardware-verified from 4 MiB flash backup (2026-12-16).** `ota1 0x00C000+0x1D0000`, `ota2 0x1DC000+0x1D0000`, `kvs 0x3FB000+0x4000`, `tail 0x3FF000+0x1000`. Keeps Matter factory data (`0x3F8000`) and GID copies (`0x3F7000`/`0x3FA000`) 100% intact. |
| Packaged image | `firmware/librevee-h60b0-esphome.ota.bin` (git-ignored): serial 20700, above stock 10624, hashes and sum32 checked, 596,612 bytes (see [H60B0 build](#h60b0-build)). The placeholder Matter wrapper next to it wraps an earlier, smaller build: re-wrap before using it. |
| Rollback image | `firmware/H60B0_stock_for_esphome_ota.bin` (git-ignored): the stock image repackaged with serial 1000000000, 1,543,940 bytes, all hashes OK. Untested. |
| Matter wrapper | **Placeholder only:** `firmware/librevee-h60b0-esphome.PLACEHOLDER-vid1387-pidFFF1.matter.ota.bin` proves the wrapping command works. Its product ID is invented. **Never serve it**; rebuild with the node's real VID and PID. |

### Rebuild and package

```bash
# build (secrets.yaml needs wifi_ssid, wifi_password, api_encryption_key, h60b0_backup_token)
esphome compile esphome/librevee-h60b0.yaml
B=.esphome/build/librevee-h60b0/.pioenvs/librevee-h60b0
python3 tools/prepare_esphome_ota.py $B/image_firmware_is.0x00C000.bin \
  --out firmware/librevee-h60b0-esphome.ota.bin --serial 20700 --min-serial 10624 --slot-size 0x1AC000
python3 tools/prepare_esphome_ota.py firmware/H60B0_RTL8720CM_HW1.04.01_SW1.06.24_matter1.3_OTA.bin \
  --out firmware/H60B0_stock_for_esphome_ota.bin --serial 1000000000 --min-serial 10624 --slot-size 0x1AC000

# Matter wrapper: VID, PID and the version from the commissioned node (see step 2)
python3 ota_image_tool.py create -v <VID> -p <PID> -vn 100 -vs "librevee-esphome-stage0" -da sha256 \
  firmware/librevee-h60b0-esphome.ota.bin firmware/librevee-h60b0-esphome.matter.ota.bin
python3 ota_image_tool.py show firmware/librevee-h60b0-esphome.matter.ota.bin
```

`ota_image_tool.py` is `src/app/ota_image_tool.py` from connectedhomeip. It needs only the standard library plus the pure-Python `matter.tlv` package: place `src/controller/python/matter/tlv/{__init__,tlvlist}.py` (and an empty `matter/__init__.py`) at `../controller/python/` relative to the script. No build of connectedhomeip is needed. `-vn` must be greater than the lamp's reported SoftwareVersion; the stock image has a fixed value, **29** (observed: the basic-information handler and the update client both read the same constant). Use the node's own value if it differs. Keep the `.matter.ota.bin` suffix so `firmware/*.bin` keeps ignoring it.

### Route A: Home Assistant's Matter server (preferred)

Needs owner approval to commission the lamp into Home Assistant (step 1) and to enable the add-on option (step 3). Home Assistant 2026.12 uses the OHF Matter(.js) Server (the Python server is archived); its add-on is a drop-in.

1. **Commission the lamp into Home Assistant's Matter fabric** (the lamp stays on its Govee fabric too). Either open a sharing window from the Govee app's Matter/another-ecosystem sharing, or use the lamp's own setup code over Bluetooth. Neither was tried here; the sharing menu and what a factory reset removes are **unverified**. Commissioning needs the lamp's attestation chain to validate, so the server needs internet (the central certificate list) on first use.
2. **Read the node's Basic Information:** `VendorID`, `ProductID`, `SoftwareVersion` (expected 29) and `SoftwareVersionString`. The product ID comes from the lamp's factory record (`+0xF5C`), so it cannot be guessed. The vendor ID is probably `0x1387` but is also per unit; use the node's value. Rebuild the wrapper with them.
3. **Allow local images:** in the Matter Server add-on turn on `enable_test_net_dcl` (the server flag `--enable-test-net-dcl`). Without it the server does not serve local images and the upload fails. Restart the add-on.
4. **Hand the image to the server**, any one of:
   - add-on dashboard (ingress): node page, upload the `.matter.ota.bin`;
   - add-on option `matter_server_args: --ota-provider-dir <dir>`: files in that directory are imported at server start and then **deleted** from it (keep your own copy);
   - WebSocket `initiate_ota_upload`, then `POST /ota-upload/<id>` with the raw bytes (limit 64 MB).
   The server stores it by the VID, PID and version in its header.
5. **Check the offer without installing:** force a check on the node's update entity (`homeassistant.update_entity`; the default check interval is 12 h). It should offer version 100, `librevee-esphome-stage0`. If nothing is offered, VID/PID or version is wrong, or the lamp's own requestor reports no update; do not retry blindly (a failed attempt is not re-offered by the lamp for 24 h, though the server's install action restarts it at once).
6. **Stop and run the gates below.** Only then press Install in Home Assistant (this calls the server's `update_node`, which refuses a version the lamp already runs or newer).
7. **Watch:** the lamp downloads about 0.58 MB, then reboots about 10 s after the apply. Expect it to vanish from Matter. It should then join your Wi-Fi as `librevee-h60b0`; if it cannot, the open fallback hotspot `librevee-h60b0 Fallback` appears. Allow several minutes before concluding anything.
8. **First-boot checklist** (same as [H6072](#first-boot-checklist), with these changes): run the flash backup twice and `cmp`; read the **real partition table at flash offset 0** and the active slot from the backup, and compare `ota1`/`ota2`/`kvs` with the yaml. If they differ, correct the yaml **before any ESPHome OTA**. The preferences store was already formatted on first boot, so the backup cannot show what the range held before. Remove the dead Matter node from Home Assistant.

Why the gates matter: ESPHome's own OTA writes to the slot address declared in the yaml. A wrong declared address could overwrite the running slot.

### Gates before pressing Install

1. All [independent recovery and storage gates](#installation-gates-and-rollback) are met, and the owner explicitly approves a specific test on a recoverable spare, including loss of stock Matter, cloud and Realtek Bluetooth gateway functions. **Not met.**
2. The wrapper carries the node's real VID/PID and `-vn` above its SoftwareVersion; `ota_image_tool.py show` output was read back.
3. Verify that the spare has its **own independent Wi-Fi backup** and that the test network and credentials are correct. A controller backup is for a different chip and does not satisfy this requirement.
4. The ESPHome device name must not already exist in Home Assistant.
5. [Step 0](#step-0-stock-re-install-test-before-any-esphome-image) passed on this lamp: the stock-identical image installed, the lamp came back reporting the new serial's version and behaved as before.

### Route B: `chip-ota-provider-app` as a second admin (fallback)

Use only if the Matter server will not serve the image. **Inferred from the connectedhomeip documentation; none of it was run.** The provider does not check VID/PID and serves one file (`--filepath`), which must carry the Matter header.

1. Build `examples/ota-provider-app/linux` (`scripts/examples/gn_build_example.sh examples/ota-provider-app/linux out/debug chip_config_network_layer_ble=false`), run `chip-ota-provider-app --filepath <wrapped.ota>` on a host in the lamp's LAN (IPv6 multicast must reach the lamp).
2. With `chip-tool` (its own fabric), commission the lamp as a second admin from an **open commissioning window** opened by Home Assistant, then commission the provider app (`pairing onnetwork <provider-node> 20202021`).
3. Write the provider's ACL so other nodes may use the OTA Provider cluster (cluster `0x29`, operate privilege), keeping its existing entry (see the app's README for the exact JSON).
4. `chip-tool otasoftwareupdaterequestor announce-otaprovider <provider-node> 0 0 0 <lamp-node> 0`. The lamp's update client handles provider announcements (observed in the image).

### Rollback

- **ESPHome runs and joins Wi-Fi (preferred path):** after step 8 has confirmed the real `ota1`/`ota2`, upload `firmware/H60B0_stock_for_esphome_ota.bin` with ESPHome (`esphome upload esphome/librevee-h60b0.yaml --device <ip> --file firmware/H60B0_stock_for_esphome_ota.bin`). Its serial (1000000000) is far above any LibreTiny build's timestamp-like serial (61,626,365 at build time). It restores the stock *application* only; the preferences range stays formatted, and the Matter fabric and Govee provisioning stored in untouched regions should still be there (inferred, untested). To go back to ESPHome afterwards, repackage with a serial above 1000000000.
- **The first image does not boot or cannot join Wi-Fi:** the stock image is still in the other slot until something overwrites it, but the Realtek reference bootloader does **not** revert by itself (inferred for this lamp, observed in the SDK bootloader): a failed hash check hangs, and an image that passes but never joins Wi-Fi is selected again on every boot. Wait, power-cycle a few times (ESPHome safe mode only helps if the application starts), try the fallback hotspot. There is no other wireless way back. Recovery then needs the wired route (opening the lamp), which is ruled out for now.
- **Controller:** the light controller is a separate chip with its own updater and is not touched by any step here.

### Risks

- Unknown partition table, boot-slot rule and fallback; the inferred slot addresses in the yaml are used by ESPHome's own OTA.
- The preferences range `0x3FB000–0x3FEFFF` is formatted on first boot and is not proven unused (a Bluetooth key store or other SDK data may live there).
- Replacing the image removes Matter, Govee cloud and the Realtek Bluetooth gateway on this lamp.
- Whether the controller tolerates a Wi-Fi module that never answers (the passive settings above) is untested; lighting should keep working on its own, per the design above.
- Rollback through ESPHome OTA is untested.
- The Matter factory data at `0x3F8000` and the GID copies are not touched by design; nothing here was validated against a real flash read.

### Open questions (need the lamp)

- Real VID, PID, SoftwareVersion; whether the Govee app can open a sharing window on this model.
- Real partition table, active slot and boot fallback; contents of `0x3FB000–0x3FEFFF`.
- Whether the lamp's update client accepts the image over BDX as analysed, and how long the lamp waits before it reboots.
- Whether the controller keeps working with the Uplighter boot order and answers of the [H60B0 build](#h60b0-build) (unverified on the lamp), and with a silent Wi-Fi module.
