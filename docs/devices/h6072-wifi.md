# Govee H6072 Lyra floor lamp – Wi-Fi chip firmware (RTL8720CF)

Static analysis of `H6072_RTL8720CF_HW1.02.00_SW2.06.02_OTA.bin` (Wi-Fi/BLE chip image, Realtek RTL8720CF = AmebaZ2/RTL8710C family, Cortex-M33). The lamp's light-controller is a separate chip; this image only talks to it over a UART. No device was touched; everything below comes from the file.

Tags: **observed** = read directly from the binary (function address or string offset). **inferred** = reasoned from observed facts, not proven on hardware.
Address spaces: *file* = offset in the `.bin`; *VA* = address after load. Function names `FUN_9b0xxxxx` are Ghidra auto-names (VA of the function); the firmware has no symbols.

Image layout (observed, needed to turn string offsets into VAs):

| Sub-image | Header at file | Payload file range | Loads at | Content |
|---|---|---|---|---|
| 0 | 0x0E0 | 0x220..0x2AA0 | VA 0x10000480 (len 0x2880) | RAM image: entry table + `.data` (config strings, server-host table) |
| 1 | 0x4000 | 0x4140..0x904F8 | VA 0x9B000140 (len 0x8C3B8); VA = 0x9B000000 + (file − 0x4000) | XIP code: Realtek SDK + Govee app |
| 2 | 0x94000 | 0x94140..0xBC190 | VA 0x9B800140 (len 0x28050); VA = 0x9B76C000 + file | Realtek BT-controller patch first, then read-only data (all strings, root CA, tables) |

The tool `tools/prepare_esphome_ota.py` accepts the image (size 770,500 B, Govee serial 20602 = SW 2.06.02, all three sub-image HMACs and the trailing sum32 verify with the public default key).

---

## 1. Controller link (UART)

### 1.1 Port, pins, framing (observed)

| Item | Value | Evidence |
|---|---|---|
| Function | `HAL_UserConsole_Init`, the only UART used for the lamp controller | string at file 0xa2380, init at `FUN_9b029100` |
| Pins | TX = PA14 (pin 0xE), RX = PA13 (pin 0xD); same pair as the H7131 heater | `serial_init(obj, 0xE, 0xD)` in `FUN_9b029100`; `hal_uart_check_uart_id` (`FUN_9b01e0f0`) requires both pins on one UART |
| Baud | **115200** (heater: 9600) | `mov r1,#0x1c200` before `serial_baud` call at 0x9b029118 |
| Format | 8 data bits, no parity, 1 stop bit, no flow control | `serial_format(obj, 8, 0, 1)` at 0x9b029128 |
| Interrupts | RX and TX IRQ enabled; RX bytes go to a 0x400-byte ring buffer read by `_uart_rx_handle_task` | `FUN_9b029100`, `FUN_9b02277c`, `FUN_9b022474` |
| Tasks | `_uart_parse_handle_task` (stack 0x280, parses frames), `_uart_rx_handle_task` (stack 0x100, feeds the parser), `_uart_send_handle_task` (retry queue) | `FUN_9b02277c`, `FUN_9b0226c0`, `FUN_9b022474`, `FUN_9b023c40` |

**The frame is NOT the heater's frame.** Both directions use one layout (observed, builder `FUN_9b0239e8`, parser `FUN_9b022ecc`):

```
offset  0     1     2..5            6     7..7+len-1   7+len
        0x55  0x01  len (u32 LE)    cmd   payload      sum8
```

| Field | Meaning |
|---|---|
| byte 0 | always 0x55 (`'U'`). The parser rejects a chunk whose first byte is not 0x55 ("invalid uart msg!!!") |
| byte 1 | `pack_info` = 0x01. Checked in the byte receiver `0x9b0225ac`, even though the later dispatcher only logs it |
| bytes 2..5 | payload length as u32 LE; the byte receiver rejects `len >= 0x3F8` (`0x9b0225ec`); maximum 1015 payload bytes |
| byte 6 | command byte |
| payload | `len` bytes |
| last byte | **additive checksum, sum8** of all preceding bytes (0x55 included). The heater uses `55 10 cmd 00 len payload sum8`; this lamp has the same 0x55 start and sum8 tail but a 7-byte header with a 32-bit length |

Total frame length = len + 8. **Observed:** `0x9b022540` reads one byte at a time, hunts for `55 01`, and resets partial state after more than 500 ms from the start marker (not a fresh deadline per byte). On the checksum byte it hands the complete frame to the 1024-byte ring (`0x9b022614`, allocated at `0x9b0227aa`). `0x9b022474` drains it; `0x9b0226c0` dispatches and resubmits leftovers of at least eight bytes. A split UART read is therefore normal; an invalid second byte or timeout can lose that frame.

`Cx → Ax` is a common request/reply pair, **not** a rule for generating replies. Reports can be unsolicited; there is no transaction ID. All offsets in the tables are zero-based within the payload, excluding the seven-byte header.

### 1.2 Wi-Fi chip → controller (TX)

| Cmd | Payload | When sent | Expected reply / ack | Evidence |
|---|---|---|---|---|
| 0x81 | none | Repeated about every 2 s from boot until the controller answers 0xC0 (flag `0x100079f4`, set to 1 at start of the main loop). Looks like "tell me who you are" | 0xC0 (identity) | `FUN_9b023e7c`, main loop `FUN_9b02089c` |
| 0x82 | none | "Report your state": at startup (flag `0x10000638` initially 1), after MQTT connects (`FUN_9b01e7cc`) and on cloud `status` | 0xC1 (state) | `FUN_9b023f98` (queued with ack), `0x9b020a06` |
| 0x83 | N × 20 B app frames, concatenated (N ≤ 50, so ≤ 1000 B) | Every cloud `ptReal`/`ptRedirect`/`ptIotOp` command carries up to 50 base64 strings; each is decoded (must be ≤ 20 B) and appended. LAN `ptReal` uses the same builder without the ack queue | 0x63 or 0x64 (pass-through reply) clears the ack flag | `FUN_9b024058` (queued) / `FUN_9b024164` (direct) |
| 0x84 | 1 B: 1 = upload ok, 0 = failed | After a 0x64 reply was published to the cloud (or the cloud busy lock refused it) | none | `FUN_9b0244a0`, `FUN_9b022acc` |
| 0x86 | 1 B on/off | Cloud/LAN `turn` command (cloud needs `type` 1 or 2) | 0xC1 (shares the ack flag with 0x82) | `FUN_9b023e88` (queued), `FUN_9b023eb0` (direct, LAN) |
| 0x87 | 1 B brightness | Cloud/LAN `brightness` | 0xC2 | `FUN_9b023ecc`, `FUN_9b023ef4` |
| 0x88 | 5 B: R, G, B, Kelvin high, low | Cloud/LAN `colorwc` | 0xC3 | `FUN_9b023f0c`, `0x9b023f7e` |
| 0x23 | UTC seconds u32 LE, signed hours, signed minutes | 0x13 request, or NTP success with 0xCF[6] = 1 | none | `0x9b020910`, `0x9b0209b4..9b0209f8` |
| 0xA4 | 2 B: status, 00 | Bad 0xC4 length: 01. With config timeout clear, Wi-Fi event 3: 00; events 2/4: 04 | none | `0x9b0224d4`, `0x9b023330`, `0x9b023cf0` |
| 0xA5 | 1 B | Completion of 0xC5 | none | `FUN_9b022888` |
| 0xA6 | **empty** | After 0xC6 reset, before reboot | none | `0x9b023276` |
| 0xA8 | 36 B: HW[7], NUL, SW[7], NUL, binary Wi-Fi MAC[6], 14 zeros | Boot send waits for nonzero MAC; 0xC8 reply builds it directly | none | `0x9b022954`, `0x9b022e4c`, `0x9b023756` |
| 0xAA | local second, minute, hour, day, month, full year u16 LE, weekday (Mon 1..Sun 7) | 0xCA and clock/offset refresh when time valid; no timezone bytes here | none | `0x9b023fe8`, `0x9b023286`, `0x9b02bccc` |
| 0xAB | 2 B: status, 00 | 0xCB bad length: 01; config events 6/7: 00/01 if timeout clear | none | `0x9b02343e`, `0x9b02252c`, `0x9b023cf0` |
| 0xAC | 1 B: 0 offline, 1 Wi-Fi only, 2 MQTT connected | 0xCC reply is binary (2 if both up, else 0). Change pushes require 0xCF[1]; **wake enable** selects three sends spaced 500 ms, otherwise one | none | `0x9b02379c`, `0x9b024d16`, `0x9b024b30`, `0x9b023fce` |
| 0xAE | 1 B (1) | Answer to 0xCE (looks like a ping/keep-alive) | none | `FUN_9b022ecc` |
| 0xAF | 1 B (1) | Answer to 0xCF | none | `FUN_9b022ecc` |
| 0x30 | raw LAN `razer.pt` decoded from base64 | `BB 00 01 B1 00 0B` exits on LAN disable/idle (§3.1); startup sends `BB 00 01 B3 00 09` after 0x82 (state query inferred from [H60B0](h60b0-wifi.md#35-razer-streaming-mode)) | no queued ack | `0x9b02425c`, `0x9b0242d0`, `0x9b020a0a`, `0x9b024f9c` |
| 0x40 | 2 B: type, result (initially 0; 2 on failed type 4 check, 1 on failed type 5 save) | 0xD0 completion | none | `0x9b022c88..9b022dc4` |
| 0x41 | fragmented record, see §1.5 | 0xD1 request `[?,01,04,…,xor]` | none | `0x9b024420`, `0x9b023aec` |

### 1.3 Controller → Wi-Fi chip (RX)

| Cmd | Payload | Effect on the Wi-Fi chip | Reply | Evidence |
|---|---|---|---|---|
| 0xC0 | identity: device-id text (up to 20 chars, colons are inserted every 2 chars), SKU[8] at payload 20, BLE software version[8] at 28, BLE hardware version[8] at 36 | Stores them in flash `device_data` if changed; clears the 0x81 retry; later used in HTTP/MQTT bodies | clears ack of 0x81 | `FUN_9b022ecc` (case 0xC0), setters `FUN_9b031b78/9b031994/9b031a20/9b031a9c` |
| 0xC1 | byte 0 = header length H; byte 1 = report_flag; then turn, brightness, pactType (2 B big endian), pactCode (1 B), mode, red, green, blue, colour temperature (2 B big endian); bytes after H = N × 20 B app frames | Updates the cached light state, stores pactType/pactCode, publishes `status` (state plus the frames as base64 `command[]`) to the cloud | clears ack of 0x82/0x86 | `FUN_9b022ecc`; log format at file 0x9faf5 |
| 0xC2 | report_flag, brightness | Publishes `brightness` | clears ack of 0x87 | same |
| 0xC3 | report_flag, R, G, B, colour temp (2 B) | Publishes `colorwc` | clears ack of 0x88 | same |
| 0x03 | base64 source: raw bytes of one pass-through blob | Cached and attached to the next status report under key `pt` | none | `FUN_9b0228a0` |
| 0x63 | N × 20 B app frames | Splits in 20-byte frames, base64 each, publishes as `ptReal` to the cloud (direct) | clears ack of 0x83 | `FUN_9b022a00`, `FUN_9b01f990` |
| 0x64 | N × 20 B app frames | Same but guarded by a busy flag ("upload is busy,please wait"); the publish result is returned as 0x84 | clears ack of 0x83; 0x84 | same |
| 0x13 | payload unused | Sets `0x100079fc` to 1 (`0x9b023686` → `0x9b020cc8`), consumed and cleared at `0x9b0209b4` | deferred 0x23 |
| 0xC4 | ssid_len(≤32), ssid, pwd_len(≤64), password, run mode, **environment, signed hour, signed minute**, optional URL (length ≤128 + string) | UART bytes are reordered 0,2,1,3 in the Wi-Fi job, where fields +0x63 and +0x65 are signed time components. Starts Wi-Fi configuration | 0xA4 | `0x9b02335c..9b023398`, `0x9b0336e4..9b033710` |
| 0xC5 | none | Runs a Wi-Fi configuration job with a completion callback | 0xA5 | `FUN_9b021fa0`, `FUN_9b022888` |
| 0xC6 | none | Clears user config (`FUN_9b030c44`, `FUN_9b03192c`, `FUN_9b020d00`), replies, then **reboots** the Wi-Fi chip (`FUN_9b027528`) | 0xA6 | `FUN_9b022ecc` |
| 0xC7 | 2 B: signed hours, minutes | Sets the timezone offset (hours×60+minutes) | none | `FUN_9b030d20` |
| 0xC8 | none | Returns versions and MAC | 0xA8 | `FUN_9b022ecc` |
| 0xCA | none | Returns local time (error text "can't get time" if the clock is not set) | 0xAA | `FUN_9b022ecc` |
| 0xCB | url_len (1..128), URL | Stores the base server URL | 0xAB | `FUN_9b033a3c` |
| 0xCC | none | Returns network state (0 unless Wi-Fi and MQTT are both up, then 2) | 0xAC | `FUN_9b023fb8` |
| 0xCE | none | No action | 0xAE (1) | `FUN_9b022ecc` |
| 0xCF | [0] version; v1 [1] push link changes, [2] wake enable, [3] pin index; v2 adds [4] state filter, [5] delay ms; v3 adds [6] epoch sync on NTP | Known layouts use 4/6/7 B respectively; saves user config. An unknown version can still get 0xAF | 0xAF (1) | `0x9b0234fc..9b0235e2`, `0x9b020910` |
| 0xD0 | 20-byte chunks starting `?` (0x3F), see 1.5 | Reassembles GID/UUID blobs, then acts | 0x40 | `FUN_9b022c88`, `FUN_9b022b2c` |
| 0xD1 | Matter request, XOR-checked (not sum8) | Builds Matter info and answers in 0x41 chunks | 0x41 | `FUN_9b024420` |
| 0xD3 | any | Ignored | none | `FUN_9b022ecc` |
| 0xF1 | type, path_len(≤64), path, data_len (u16 LE), data | HTTP upload to the Govee device server (paths such as `/device/v1/wifi/data`, `/device/v1/push/alert`) | none | `FUN_9b024518` |

### 1.4 Acknowledgement, retry, timeouts, heartbeat (observed)

- Queued commands are 0x82, 0x83, 0x86, 0x87, 0x88. One bit per type is set in a pending-ack byte at `0x10007ff0` when the command is queued; the matching controller reply (table 1.3) clears it (`FUN_9b023d08`, `FUN_9b0238a4`). 0x82 and 0x86 share a bit.
- `_uart_send_handle_task` (`FUN_9b023c40`) pops a message, counts `retry_times`, and re-sends it while the ack bit is still set; it sleeps 500 ms between rounds and drops the message when `retry_times` passes 3. Net result: **3 transmissions about 0.5 s apart, then give-up** (inferred from the loop; log text "cmd_type:0x%x, send timeout!!!").
- The thread that issued the command (cloud handler) polls the ack flag every 500 ms and gives up after about 3 s (`FUN_9b0238fc`), returning an error to the cloud (error code 0xfffffc15).
- Direct sends (LAN path, 0x84, all 0xAx replies, 0x23, 0x30) have no ack and no retry.
- **Observed boot order, not a required handshake:** `0x9b02089c` starts identity acquisition. On the normal path `0x9b020946` sleeps 1 s then attempts 0xA8, `0x9b02095a` sleeps another 1 s then sends direct 0x81 if still needed. `0x9b0209fc` consumes a separate initial flag for queued 0x82 then direct 0x30/B3. The loop itself sleeps; blocking work, retries and unsolicited 0xC0 can change this trace. Valid-format identity also requests an OTA version check (`0x9b023012`). No periodic UART ping, silence reset, or Wi-Fi-side unlock before 0x83 was found. **Unknown:** the controller's startup requirements without its image or a passive recording.
- **Observed:** C7 uses two signed bytes (`0x9b023422`). The inverse in 0x23 divides total offset minutes by 60 toward zero and sends the signed remainder, e.g. −210 → `FD E2`. Keep this separate from 0xAA; schedule execution and light restore are not implemented by this clock sender.

### 1.5 App frames and multi-packet data

- A 20-byte app frame (`0x33 ...` / `0xAA ...` Govee BLE frame, 19 bytes plus xor) from MQTT `ptReal`, from BLE, or from LAN `ptReal` arrives as a **base64 string** in `command[]` (max 50 entries). Each entry is decoded and must be ≤ 20 bytes; the decoded entries are concatenated into a single 0x83 UART frame (`FUN_9b024058`, `FUN_9b024164`). The Wi-Fi chip does **not** look inside them, does not check the Govee xor byte and does not reassemble scene/DIY/segment multi-packet transfers (those are sequences of ordinary 20-byte frames that the controller itself reassembles). Inferred from the absence of any parser on those bytes.
- Replies come back the same way: 0x63/0x64 carry N × 20 B frames; the Wi-Fi chip base64-encodes each 20-byte slice and publishes them as `command[]` in a `ptReal` message (`FUN_9b022a00`, `FUN_9b01f990`). Replies also ride along inside 0xC1 state reports.
- **Observed:** 0xD0 provisioning uses `3F index data[17] XOR` (XOR of bytes 0..18, **not** the outer sum8; `0x9b022c6c`, `0x9b022d00`). First index 0: byte 3 count, 4 type, 5..6 record length LE, then data; continuation indices ascend, final FF. Type 3 UUID, 4 GID check (`0x9b0242f4`), 5 GID info. Out-of-order or corrupt frames abort (`0x9b022b2c`). 0x41 uses a different format: `00 countLE16 last_size kind` then up to 13 bytes; continuations `index data[≤17]` ending FF for multi-frame records (`0x9b023b46..9b023c3e`, kind 1, data begins 04). These provisioning paths are not light-control or proof of a Matter stack.

### 1.6 What the Wi-Fi chip interprets itself (observed)

- Light state is parsed from 0xC1/0xC2/0xC3 (turn, brightness, mode, RGB, colour temperature, pactType, pactCode) and cached to build cloud `status`, `turn`, `brightness`, `colorwc` replies.
- Identity (device id text, SKU, BLE hardware/software version) from 0xC0 is stored in flash and used in HTTP/MQTT payloads.
- GID/UUID (cloud group id) and Matter blobs (0xD0, 0xD1) are handled and stored by the Wi-Fi chip.
- Wi-Fi credentials, timezone, base URL, factory reset and reboot are controller-triggered (0xC4, 0xC7, 0xCB, 0xC6).
- **Android cross-check** (DEX 025, offsets to first instruction; [shared flow](../protocol.md#android-side-of-pairing-and-updates)): `H6072ApplicationImp.create` at `0xa6eb8` registers common pairing, `NormalWifi`, and the `straightfloorlamp` module. `WifiChooseAc` at `0xad350` extends the shared BLE Wi-Fi chooser. This supports a controller-assisted path, not proof that every H6072 uses that instead of §5.4.
- **Observed in that module:** `CmdBrightness`, `CmdColorWc`, `CmdPtReal`, `CmdTurn` return `brightness`, `colorwc`, `ptReal`, `turn` at `0xb6d10`, `0xb6d40`, `0xb6fe4`, `0xb7b0c`. `AbsEffectOp4BleIot.applyPtControllers` (`0xbaef0`) builds `CmdPtReal.command`; music and new scenes have builders at `0xb71b8`, `0xb7230`. These are app IoT operations; matching names do not imply Android sent UDP or that the LAN has MQTT read-back.
- Time (NTP result) is pushed to the controller (0x23, 0xAA).
- Everything else (colour modes, scenes, DIY, segments, music) is opaque to the Wi-Fi chip.


---

## 2. Other pins and peripherals

### 2.1 Pin table (observed)

Pin numbers follow the Realtek convention PA_x = x. The Wi-Fi chip application uses **only two pin functions**: the controller UART and one optional "wake" output.

| Pin | Dir | Function | Evidence |
|---|---|---|---|
| PA14 | out | UART TX to the controller, 115200 8N1 | `FUN_9b029100` (see 1.1) |
| PA13 | in | UART RX from the controller | same |
| one of PA2, PA3, PA4, PA7, PA11, PA17, PA18, PA19 | out | Optional **wake line to the controller**, chosen at run time by the controller (0xCF payload[3] = index 0..7 into this table) | table of eight u32 at file 0xa0614 (VA 0x9b80c614): `2,3,4,7,11,17,18,19`; read in `FUN_9b024b44` |
| (none) | - | PWM, ADC, I²C, SPI, buttons, LEDs | not used: no code path in the image touches them (see 2.3) |

### 2.2 The wake line (observed behaviour, purpose inferred)

- Set up by the controller with 0xCF (1.3): `FUN_9b024b44(enable, index)` configures the chosen pin with the SDK GPIO HAL (`gpio_init` wrapper `FUN_9b01d8b8`, direction = output, pull-up, then driven **high**). Disabling it calls `gpio_deinit` (`FUN_9b01d984`). Index above 7 logs "invalid pin id".
- **Observed:** `0x9b023a30..9b023a42` passes `(low,1)` to `0x9b024c04`, selecting the configured delay (1..254 ms, else 10). After TX, `0x9b023aba` uses `(high,0)` for a fixed 50 ms wait. Neither delay applies if wake is disabled.
- **Inferred:** this wakes a sleeping controller. The controller, not the Realtek, can send 0xCF; settings also persist (§6.5). No observed board wiring or proof that this model enables wake. Never try pin candidates in turn.

### 2.3 What else the chip does (observed) and the split with the controller

- Watchdog: `feed_dogs_thread` (`FUN_9b027558`) refreshes the hardware watchdog every 2 s (`FUN_9b027548`). A replacement must feed its own watchdog or not enable one.
- Bluetooth: runs on the chip's internal controller. The Realtek BT patch (first part of sub-image 2, see the layout table) is downloaded over an internal HCI UART that is not routed to a pin (see section 5). Log output goes to the ROM log UART configured by the boot loader, not by the application (inferred).
- The only GPIO HAL wrappers linked into the image are `FUN_9b01d8b8` (init), `FUN_9b01d914` (mode), `FUN_9b01d950` (direction), `FUN_9b01d970` (write), `FUN_9b01d984` (free); the ROM GPIO table at 0x5F040 is used by nothing else. There are no PWM, ADC, I²C or SPI wrappers and no strings for them (inferred from absence).
- **Which lamp function lives where (inferred from the command set, since the Wi-Fi chip never sees pixel data):** the Wi-Fi chip has no light driver. On/off, brightness, colour, colour temperature, scenes, DIY, music, segments, gradient and the physical button/LED are all handled by the controller; the Wi-Fi chip only forwards 20-byte app frames and caches turn/brightness/RGB/colour temperature from the controller's reports (1.5, 1.6). The Wi-Fi chip owns: Wi-Fi, LAN API, MQTT/cloud, HTTP, NTP and time, OTA of its own image, BLE radio (provisioning, gateway role), Matter data blobs, GID/UUID storage.

---

## 3. LAN API (UDP 4001 / 4002 / 4003)

### 3.1 Sockets (observed)

| Port | Who listens | Role | Evidence |
|---|---|---|---|
| **4001** | Lamp, UDP, bound to 0.0.0.0:4001 and joined to multicast group **239.255.255.250** | Discovery (`scan`) and also every control command | `FUN_9b024fec` ("mcast bind success"), socket helper `FUN_9b0297d8` (bind to any address, `IP_ADD_MEMBERSHIP`, multicast loop on). Receive buffer is only **0x100 bytes**, so a multicast datagram must be under 256 B |
| **4002** | The *client* (app/controller) | Where the lamp sends **all replies**: the destination is the sender's IP, port forced to 4002 whatever the sender's source port was | `*(u16*)(msg+0x18) = 0xfa2` in both threads, send helper `FUN_9b024dd4` (log "send udp data ... to ip, port") |
| **4003** | Lamp, UDP, bound to 0.0.0.0:4003 | Unicast control and status (all commands except `scan`) | `FUN_9b0251c0` ("ucast bind success"), 0x400-byte buffer |

- Both threads (`0x9b025394`) use a **10 s socket timeout**, not a 10 s stream timeout. Dispatch arms a **60 s** deadline (`0x9b024e50` → `0x9b035a5e`) before selecting the command, so unrelated LAN traffic can postpone it. The timeout path `0x9b024f9c` checks expiry; disabling LAN also sends exit (`0x9b0251c0`). Socket guards: Wi-Fi associated, LAN switch on and two internal flags clear (`0x9b033ab8`, `0x9b021f94`; purposes unresolved).
- The **LAN switch** is one byte at offset 0x3C of the 0x5C-byte user config (RAM 0x10007a00, flash 0x1F7000, see 6.5). It is **off after a factory reset** (the config is zero-filled by `FUN_9b020d00`). It is changed **only by the cloud**: the MQTT command `lan_switch`, or a `ptIotOp` message carrying the app frame `E3 01 <0|1> … xor` (`FUN_9b01f3d0`, `FUN_9b01f328`; both save the config with `FUN_9b020cd4`). Nothing on the UART or the LAN socket itself can turn it on. Consequence: **a lamp that has never been told "LAN control on" through the Govee cloud/app will not answer on 4001/4003; once it is set the value persists in flash.** The LAN API does not need MQTT to be connected.

### 3.2 Request format and commands (observed, `FUN_9b025468`, dispatcher `FUN_9b024e4c`)

Request: one JSON object per datagram, `{"msg":{"cmd":"<name>","data":{...}}}`. Both `cmd` and `data` must exist (an empty object `{}` is enough) or the request is dropped with "cmd or data is not find". Unknown `cmd` is logged "unknown cmd" and gets no reply. No other key (token, sequence number, signature) is read.

| `cmd` | `data` keys read | What the lamp does | Reply | Handler |
|---|---|---|---|---|
| `scan` | `account_topic` (optional string, copied but unused afterwards) | Reply with identity | yes (3.3). **Only honoured on the multicast thread (4001)**; sent to 4003 it is "unknown cmd" | `FUN_9b025884("scan")` |
| `devStatus` | none | Reply with the cached light state | yes | `FUN_9b025884("devStatus")` |
| `status` | none | Reply with on/off, brightness and the cached `pt` blob | yes | `FUN_9b025884("status")` |
| `online` | none | Reply with empty data (presence check) | yes | `FUN_9b025884("online")` |
| `turn` | `value` (integer, non-zero = on) | UART 0x86 | none | `FUN_9b023eb0` |
| `brightness` | `value` (integer 0..255 stored in one byte; app range 1..100) | UART 0x87 | none | `FUN_9b023ef4` |
| `colorwc` | `color.r`, `color.g`, `color.b`, `colorTemInKelvin` (all optional, missing = 0) | UART 0x88 with R,G,B and the Kelvin value | none | `FUN_9b023f58` |
| `ptReal` | `command` = array of ≤ 50 base64 strings (each ≤ 20 B decoded) | UART 0x83 sent directly (no ack/retry), then 20 ms pause | none | `FUN_9b024164` |
| `razer` | `pt` = one base64 string | Decodes and forwards the bytes unchanged as UART 0x30, sleeps 20 ms; also tracks the gap between packets (more than 200 ms counts as a "timeout") | none | `FUN_9b024d7c`, `FUN_9b02425c` |
| `package_test_sw` | `state` 1 = start, 0 = finish | Debug: starts or ends a packet-loss counter and logs the drop ratio | none | `FUN_9b024e4c` case 0xa7 |
| `package_test` | `count` (index) | Debug: counts received packets | none | case 0xa8 |

`turn`/`brightness`/`colorwc` have no validation (no range check on the Wi-Fi chip): the 0x87/0x88 payloads are whatever the JSON integer truncates to. The controller is the one that clamps (inferred).

### 3.3 Reply formats (observed, `FUN_9b025884`)

Replies are single JSON datagrams `{"msg":{"cmd":"<same name>","data":{...}}}` sent to the requester IP on port 4002.

| `cmd` | `data` |
|---|---|
| `scan` | `ip` (lamp IPv4), `device` (device id), `sku`, `bleVersionHard`, `bleVersionSoft`, `wifiVersionHard`, `wifiVersionSoft` |
| `devStatus` | `onOff` (0/1), `brightness`, `color` = {`r`,`g`,`b`}, `colorTemInKelvin` |
| `status` | `onOff`, `brightness`, `pt` (last 0x03 in base64, else `BB 01 00 B2 00 08` from `0x9b0259ba` → `0x9b022dfc`, literal `0x9b80b875`) |
| `online` | `{}` |

`devStatus` and `status` are served from the Wi-Fi chip's **cache** (turn, brightness, R, G, B, colour temperature) that is refreshed only by controller reports 0xC1/0xC2/0xC3 (1.3). The chip does not ask the controller (no 0x82 is sent for a LAN request), so the answer is as fresh as the last report. **Cross-checked against H6072 controller `2.04.10` (`h6072-light-controller.md` §6, Observed):** the controller proactively pushes `0xC1` (RF power & BLE power-on), `0xC2` (RF brightness), and `0xC3` (RF colour/CCT & BLE whole-bar RGB/CCT), though not music mode or partial-segment edits.

### 3.4 Rate limit, auth, what cannot be read

- **No authentication, no key, no per-client state** (observed; nothing besides `cmd` and `data` is parsed). Anyone on the LAN can control a lamp whose LAN switch is on.
- **No rate limit** in code. Requests are handled one at a time in each thread; `ptReal` and `razer` sleep 20 ms after each datagram, so about 50 datagrams/s is the effective ceiling for them. Replies are built on the fly with a fresh UDP socket per reply.
- **Segment, scene, DIY, music or gradient state cannot be read over the LAN API.** The only status fields are the four cached values above plus an opaque `pt` blob. A `ptReal` query frame is forwarded as 0x83, but the controller's answer (0x63/0x64) is published to the **cloud** only (`FUN_9b022a00` → MQTT), never to a LAN client (observed: no LAN sender exists for it). Setting segments or scenes works (send the app frames via `ptReal`); reading them back does not.
- LAN `ptReal` bypasses the ack/retry queue; cloud allows three transmissions total (§1.4).
- **Observed, not a latency diagnosis:** initialization `0x9b02773c` → `0x9b006570` starts the task at `0x9b00652c`; `0x9b00654e` → `0x9b004838` (`wifi_disable_powersave`) → `0x9b078b64` requests power save **off**. Bluetooth lifecycle paths can disable it (`0x9b0025f0`) or re-enable it (`0x9b0025c2` → `0x9b004834` `wifi_enable_powersave` → `0x9b078b20` `rltk_wlan_resume_powersave`, IPS=3, LPS=9). **No Govee application, LAN or Razer function (`0x9b01c000–0x9b040000`) calls `wifi_disable_powersave`**, so stock firmware never forces power-save off when LAN/Razer traffic starts. Measuring the active radio state still needs hardware.

---

## 4. Cloud (HTTP registration + MQTT over TLS to AWS IoT)

Everything in this section is the stock firmware talking to Govee's servers. None of it is needed once the stock firmware is replaced (see 4.9).

### 4.1 Life cycle (observed unless marked)

| Step | When | What | Code |
|---|---|---|---|
| 1. Wi-Fi credentials arrive | Controller message 0xC4/0xCB (1.3) or BLE provisioning (5.4) | The message carries SSID, password, run mode, time offset, "iot env" (host row), optionally a base URL. They are queued to the Wi-Fi-config task | `FUN_9b033680` (task), `FUN_9b0339bc` (`IOT_WIFICONFIG_Start`) |
| 2. Join the access point | Same task | Station connect with a time budget; failures return codes -0x32c.. and the task answers the sender | `FUN_9b027858` |
| 3. **Registration** (certificate download) | Same task, only right after a successful join | HTTPS `POST` to the "config/endpoint" URL (4.3). On success the task stores SSID, password, time zone, iot env, run mode, base URL and the registration result in the system config and saves it to flash (4.4) | `FUN_9b032014`, then `FUN_9b030da0/df4/d20/c80/ecc`, `FUN_9b030aec` |
| 4. Optional app notification | After step 3 when the request flag byte is 1 | Plain-HTTP `POST` of the Wi-Fi name to the app server (4.7). Inferred: the flag marks "provisioned by the app" | `FUN_9b031e08` |
| 5. MQTT | Every boot after Wi-Fi is up | Connects with the stored client certificate, subscribes to the stored topic (4.5) | `FUN_9b01e7cc` |
| 6. OTA check | About 3-4 min after Wi-Fi is up, then every 4 h; also on demand (6.1) | `wifiCheckVersion` HTTP request | `FUN_9b032e04` |

Registration happens only inside the Wi-Fi-config task (observed: its single caller is `FUN_9b033680`). So a lamp that already holds a certificate does not re-register at boot (inferred); a factory reset (0xC6, section 1) clears the system config and with it the certificate.

### 4.2 Server host names (observed, all public)

Four rows of 32-byte strings are stored in the RAM image (file 0x5C9..0x64A region, VA 0x10000729..0x1000091F). The row is chosen by the "iot env" byte of the system config (`FUN_9b030d04`, config offset +0x99; values 0-3, anything else falls back to the stored value).

| Row (iot env) | App table `0x10000729` / `0x100008a9` | Device table `0x100007a9` / `0x10000829` |
|---|---|---|
| 0 (production) | `app.govee.com` | `device.govee.com` |
| 1 (dev) | `dev-app.govee.com` | `dev-device.govee.com` |
| 2 (pre-production) | `pda-app.govee.com` | `pda-device.govee.com` |
| 3 (factory) | `factory-app.govee.com` | `factory-device.govee.com` |

- Registration uses the **device** host (`FUN_9b031ffc`, table 0x100007a9) unless a base URL beginning with `https` is stored (4.3).
- `setWifi` uses the **app** host (`FUN_9b031df0`, table 0x10000729).
- `wifiCheckVersion` uses the **app** host over plain HTTP for rows 0-2, and the **device** host over HTTPS for row 3 only (`FUN_9b032e04`, tables 0x100008a9 / 0x10000829).
- Other names in the image: `dlog.govee.com` (log upload; appears only in the HTTP client connect helper `FUN_9b02c7fc`, the sender was not isolated), the NTP names in 4.8, and two AWS IoT endpoints (4.5).

### 4.3 Registration request (observed, `FUN_9b032014`, body `FUN_9b02483c`, parser `FUN_9b03229c`)

- URL: `<stored base URL>/bff-iot/device/v1/config/endpoint` if a stored base URL (system config +0x3A) starts with `https`, else `https://<device host>/bff-iot/device/v1/config/endpoint`. Port is fixed 443 (0x1bb).
- Up to 6 attempts, 2 s apart. Request headers: `Accept: text/xml,application/json;*/*`, `Connection:close`, `envId:<n>`, `iotVersion:<n>`.
- Request body (JSON): `chip`, `sku`, `device` (the device id), `wifiHardVersion`, `wifiSoftVersion`, `bleHardVersion`, `bleSoftVersion` (the last two are the controller's versions, section 1), `timestamp`, `saltVersion` (= 1), `data` = `{"upgradeType":0}`, `gid`, `signature`.
- **Signature** (`FUN_9b035018`): lowercase hex of an HMAC-MD5 over a text built with the format `%d."%s"."%s"."%s"."%s"."%s"."%s"."%s".%lld.%d` from the same fields. The 16-byte HMAC key is a constant embedded in the read-only data (file offset 0xa03db). It is not reproduced here; anybody who needs it can read it from that offset. The other signed upload (`FUN_9b02466c`, 4.6) uses the same key and the same style.
- Response (JSON): `status` (200 = OK; 400 logs "recv topic error") and `data` = `{ publish:{accountTopic, gsTopic}, subscribe:{gdTopic}, certificate:{certificatePem, privateKey}, urls:{otaUrl}, mqttAddress, mqttPort, timeStamp }`. Length limits enforced: certificate and key 1..2047 characters, topics 1..63.
- TLS: mbedTLS client, **server certificate is verified** (authmode REQUIRED) against the one built-in CA, file 0xa68ac / VA 0x9b8128ac (`FUN_9b034d68`, `HAL_TLS_Connect` = `FUN_9b028c54`). `openssl` identifies it as **Amazon Root CA 1** (public). No client certificate is presented to the registration host. A local replacement for these HTTPS calls therefore needs a certificate that chains to Amazon Root CA 1 (not possible for a private host), or the plain-HTTP variants only (`wifiCheckVersion` for rows 0-2, `setWifi`).

### 4.4 What is stored in flash (observed; offsets and key names only)

The system config is one 0x1694-byte structure at RAM 0x100085c8, saved by `FUN_9b030aec` to flash 0x1F3000 (full table in 6.5). Fields written by the registration code:

| RAM offset | Field | Setter / getter |
|---|---|---|
| +0x3A | base URL | `FUN_9b030ecc` / `FUN_9b030ec4` |
| +0x98 | run mode (selects which AWS IoT endpoint, 4.5) | `FUN_9b030c80` |
| +0x99 | iot env (selects the host row, 4.2) | `FUN_9b030cd0` / `FUN_9b030d04` |
| +0x9A | `gdTopic` (device subscribe topic, 0x40 bytes) | `FUN_9b030d88` (get), set in parser |
| +0xDA | `accountTopic` (publish topic, begins `GA/`) | `FUN_9b030d90` |
| +0x11A | `certificatePem` (up to 0x800, **stored as PEM text**) | `FUN_9b030e40` |
| +0x91A | `privateKey` (up to 0x800, **stored as PEM text**) | `FUN_9b030e48` |
| +0x111A | `mqttAddress` override | `FUN_9b030f1c` / `FUN_9b030f24` |
| +0x119C | `mqttPort` override | `FUN_9b030f74` / `FUN_9b030f84` |
| other | `otaUrl` (`FUN_9b030fac/fb4`), `gsTopic` (`FUN_9b0318dc`), SSID/password (`FUN_9b030da0/df4`), time zone (`FUN_9b030d20`) | |

Other records written near it: `device_data` (identity, SKU, controller versions, MAC strings), the GID record (`gid_enc`, with MD5; primary and backup sector), the DST table (`timezoneID`, `stime`), the BLE-gateway config. Offsets in 6.5. The certificate and private key are plain text in flash, so a flash dump of a registered lamp exposes a per-device AWS IoT identity. Nothing in this image encrypts them (observed: the setters copy the strings; no cipher call in `FUN_9b030aec`).

### 4.5 MQTT (observed, `FUN_9b01e7cc` task, SDK client `FUN_9b02cd60`/`FUN_9b02d0b0`)

| Item | Value |
|---|---|
| Broker | Stored `mqttAddress` if non-empty; otherwise one of two built-in AWS IoT ATS endpoints in us-east-1, picked by the run-mode byte: run mode 0 -> `aqm3wd1qlc3dy-ats.iot.us-east-1.amazonaws.com`, other -> `a3d1vz6v56pkuw-ats.iot.us-east-1.amazonaws.com` |
| Port | Stored `mqttPort` if non-zero, else 8883 (0x22b3) |
| TLS | Mutual: client certificate and key from flash (4.4), server CA = the same Amazon Root CA 1 pointer (`FUN_9b034d60` = 0x9b8128ac) |
| Client id / names | Product id `iot-sdk`, device name `rtl8720cf`; the MQTT client id and the subscribe topic come from the stored `gdTopic` (client-id text is copied from the parameter block, inferred to be `gdTopic`) |
| Keep-alive / command timeout | 60 s / 8 s |
| Last will | Topic `LWT/<topic>`, retained "offline" payload; the device publishes "online" after subscribing (`FUN_9b01f912`/`govee_response_lastwill_status`) |
| After connect | Subscribe to `gdTopic` (waits up to ~3 s), publish last-will online JSON (`FUN_9b0206c4`: `state.reported.connected`, `connectedTimestamp`), send 0x82 to the controller to get a fresh state, send the gateway status, then loop in `IOT_MQTT_Yield` with 500 ms slices |
| Reconnect | Back-off that doubles up to 35 s; after a long run of failures the Wi-Fi link is re-created (`FUN_9b01f028`) |

### 4.6 Topics and message schema (observed)

- **Cloud to device**: published by the server to the lamp's `gdTopic`. Parser `FUN_9b0201c8`, dispatcher `FUN_9b01f3d0`. JSON shape: `{"msg": {"cmd": "<name>", "type": <int>, "transaction": "<id>", "accountTopic": "GA/...", "redirectTopic": "...", "data": {...}}}`. If `accountTopic` is present, begins with `GA/` and is shorter than 64 characters, the lamp switches its reply topic to it.
- **Device to cloud (replies and state)**: published to `accountTopic`. Builder `FUN_9b01fe84`, publish chain `FUN_9b01f990` -> `FUN_9b01eda8` (queue) -> MQTT. JSON shape: `{"proType":2, "sku", "device", "softVersion", "wifiSoftVersion", "wifiHardVersion", "cmd", "type", "transaction", "pactType", "pactCode", "state": {...}}` where `softVersion` is the controller's version. `state` content depends on `cmd`: `online`, `turn`, `brightness`, `colorwc` (from the cached values), `log_switch`, `dev_info` (adds `baseUrl`, `mqttUrl`, `otaUrl`, `logUrl`), `lan_switch`, `ptReal`/`ptIotOp` (`op` = list of command strings), `status` (adds `op` and `lanInfo` = {`addr`, `lastTimeStamp`}).
- **Device to server services** (OTA check, GID): published to `RT/thing/server/<gdTopic>/data/report` (format `%s/%s/%s`, `FUN_9b02b264`). Commands: `v1/ota/firmware/check` (`FUN_9b02affc`; body fields `cmd`, `cmdVersion`, `chip`, `gid`, `upgradeType`, `sku`, `device`, the four version strings, `checkType`, `timezoneID`, `yearDST`, `supportDST`, `transaction`), `v1/device-info/gid` and `v1/device-info/gid/confirm` (`FUN_9b02b264`, `FUN_9b02b3c0`), `v1/gw-group/data-report` (BLE-gateway sensor reports, `FUN_9b026bd8`).
- **Cloud commands handled** (`FUN_9b01f3d0`): `turn` (`data.val`), `brightness` (`data.val`), `colorwc` (`data.color` {r,g,b}, `data.colorTemInKelvin`), `ptReal` (list of base64 20-byte frames, forwarded as 0x83 with retry, 1.5), `ptRedirect`, `ptIotOp` (binary op frames with an XOR checksum; `E3 01 <0|1> ... xor` = **set the LAN switch** (calls `FUN_9b020f64` then saves user config); `EA 01 ...` is another op, not decoded), `status`, `lan_switch`, `lan_status`, `log_switch` (`logLevel`), `dev_info`, `online`, `config`, `v1/gw-group/sub-config`, and the OTA pushes `v1/ota/firmware/notify` and `v1/ota/firmware/check` (6.1). Anything else logs "invalid cmd".

### 4.7 HTTP endpoints besides registration (observed)

| Endpoint | Scheme / port | Body (request) | Reply fields read | Code |
|---|---|---|---|---|
| `POST /device/rest/deviceWifi/v1/setWifi` on the app host | **HTTP, 80** | `{"device","sku","wifiName","time","gid"}` | `status` | `FUN_9b031e08` |
| `POST /device/rest/devices/v1/wifiCheckVersion` on the app host (rows 0-2) or device host (row 3, HTTPS 443) | **HTTP, 80** for production | `{"chip","sku","wifiVersionHard","wifiVersionSoft","bleVersionHard","bleVersionSoft","device","timezoneID","yearDST","supportDST","gid"}`; **not signed**; headers `Accept: text/xml,application/json;*/*` and `envId:<n>` | `needUpdate` (string `"true"`), `versionSoft`, `downloadUrl`, `md5`, `size` | `FUN_9b032e04`, parser `FUN_9b033504` |
| Signed upload of controller blobs (frame 0xF1) | not isolated (the queue consumer was not found) | `{"sku","device","timeStamp","saltVersion":1,"path":"<from controller>","type":<n>,"bleData":"<blob>","signature"}` | not read | `FUN_9b024518` (enqueue), `FUN_9b02466c` (body) |
| Log upload | HTTP client with `User-Agent: Govee-HTTP-Client/1.1`, optional `Authorization: Basic` | not examined | | `FUN_9b02c428` |

### 4.8 Time (observed / inferred)

- SNTP: the strings `pool.ntp.org`, `time.google.com`, `ntp.aliyun.com` sit in the SDK data (file 0x99bc3, 0x99bd0, 0x99be0). Inferred: these are the SDK's default servers used by the main loop. The main loop logs "Ntp Time is request success/Failed" and then forwards local time to the controller with 0x23 and the zone with 0xAA (`FUN_9b02089c`, 1.2).
- The registration response also carries `timeStamp`, saved at user-config +4 (`FUN_9b020e1c`) as a fallback.
- Time zone and DST: JSON keys `timezoneID`, `stime`, `yearDST`, `supportDST`; DST table in flash 0x1D2000 (`FUN_9b0212dc`, md5 key "dst update md5"). A cloud message can update it.

### 4.9 What a local replacement must emulate or can drop

- **If the stock firmware is kept**: the lamp needs (a) DNS answers for the device and app hosts above, (b) a reachable HTTPS endpoint for registration whose certificate chains to Amazon Root CA 1 (impossible with a private CA; unless the lamp is registered once by Govee and the stored certificate is kept), (c) an MQTT broker on port 8883 that accepts the lamp's client certificate and uses a server certificate chaining to Amazon Root CA 1, or equally (d) leave the cloud alone and control the lamp through the LAN API (section 3) after switching the LAN switch on with an app/cloud action. A purely local cloud is not feasible without patching the CA or the certificate check.
- **The `wifiCheckVersion` OTA path is the exception**: for rows 0-2 it is plain HTTP, so DNS plus a small HTTP server is enough (6.1).
- **If the stock firmware is replaced (the goal)**: all of section 4 can be dropped. Nothing on the controller depends on the cloud; the Wi-Fi chip only relays. What must still be provided to the controller is in 7.1.

---

## 5. Bluetooth hardware and proxy feasibility

### 5.1 Hardware and stack (observed)

- The RTL8720CF has an on-chip Bluetooth LE controller. At start the Wi-Fi image downloads a BT firmware patch into it over the internal HCI UART (`hci_tp_download_patch`; patch is the first block of sub-image 2; config parser `FUN_9b001d74`, reset `FUN_9b0025e8`; log strings "BT patch:svn ...", "BT RESET LOG").
- Host stack: Realtek BT LE host (library version string 1.0.1.147). It is brought up by `rtl8720cf_ble_app_init` (`FUN_9b027f3c`), which waits until Wi-Fi is on, then creates the app task `rtl8720cf_app_task_handle` (stack 0x400).
- Roles at the same time: **peripheral** (connectable advertising, one connection, MTU events) and **central/observer** (active scan for a BLE-gateway feature, `Govee_ScanBleAdv_Start/Stop` `FUN_9b027418`/`FUN_9b02639c`, reports to MQTT `v1/gw-group/data-report`). The scan feeds `FUN_9b0262c0` through a callback.

### 5.2 Advertising and name (observed, RAM template at VA 0x10000696..0x100006C6)

| Item | Value |
|---|---|
| Default (scan/gateway) state | Name `BLE_GW`, adv data `02 01 06 07 09 "BLE_GW"` (11 bytes, set by `FUN_9b027d44`) |
| Lamp name | **Exactly 18 characters**, written into the adv data by `FUN_9b028070`; template `ihoment_H6148_1yyz` shows the shape `ihoment_<5-char SKU>_<4 characters>`. For this lamp expect `ihoment_H6072_xxxx` (inferred; the source of the last 4 characters was not isolated) |
| Advertising data | `02 01 05` (flags: LE limited discoverable, no BR/EDR) + `13 09 <18-byte name>` = 23 bytes |
| Scan response | `03 19 00 00` (appearance 0) + `08 FF 02 88 EC 00 01 01 <status>` (manufacturer-specific, 13 bytes). The last byte is a device status written at run time by `FUN_9b028138` through event 0x102 (`HAL_BLE_Update_DevStatus`) |
| Connection parameters requested after connect | interval 25-50 ms (0x14-0x28 units of 1.25 ms), latency 0, supervision timeout 5 s (`FUN_9b0460d0` call in `FUN_9b0282fc`) |
| When advertising runs | On stack-ready and after each disconnect, **only if the run-time flag `FUN_9b028b04` (RAM 0x100081fc) is set**; otherwise it logs "not start adv <factory>". The flag is controlled by the application layer; its trigger was not decoded |

### 5.3 GATT (partly observed)

- Data from the phone arrives as 20-byte writes and is handed to `FUN_9b030890` (event 4) -> `FUN_9b030678`. Notifications go out through `HAL_BLE_Send_Data` (`FUN_9b028a14`, length < 0x80, `server_send_data` type 2 = notification, `FUN_9b047840`).
- **The service and characteristic UUIDs were not found** by static search (no 128-bit Govee base `00010203-0405-0607-0809-0a0b0c0d1910` in the image, no attribute-table signature in code or data). The attribute handle used for notifications sits in RAM at 0x100006C6 (initial 0xFF). They need a phone-side scan of a running lamp (section 7.3).

### 5.4 What the Wi-Fi chip's own BLE does (observed, `FUN_9b030678`)

Frame: 20 bytes, byte 0 = command, byte 1 = sub-command, 17 payload bytes, byte 19 = XOR of bytes 0-18 (`FUN_9b02ff1c`/`FUN_9b02ff36`). This is Govee's usual 20-byte BLE frame.

| Byte 0 | Handled by this chip | Behaviour |
|---|---|---|
| 0xAA | yes (`FUN_9b0304cc`) | Read queries, reply in place: byte 1 = 0x06 version string; 0x07 with sub 02 = device id (`ble_msg_get_sn`), 03 = hardware version, 06 = BLE MAC; 0x14 Wi-Fi MAC; 0x20 Wi-Fi hardware version; 0x21 Wi-Fi software version; 0xEF "adv protocol" answer `00 01 01` |
| 0xA1 | yes (`FUN_9b030538`) | Multi-packet receive of 17-byte chunks: chunk index 0 starts (total count in the next byte), indexes 1..n follow in order, 0xFF ends; the assembled block is parsed by `FUN_9b02fff8` (Wi-Fi parameters) |
| 0xA3 | yes (`FUN_9b030678`) | Same scheme with its own buffer (RAM 0x1000842E..); when the first assembled byte is 8 the block is parsed by `FUN_9b030150` (Wi-Fi parameters) |
| 0x66 | yes, sub 1/2 only | Present; effect not decoded |
| **0x33 (control / write)** | **no** | Explicitly ignored: the frame produces an error event and no UART traffic |

Assembled Wi-Fi parameters (`FUN_9b02fff8`, `FUN_9b030150`, key `wifiparam`): SSID, password, run mode, time offset (h:min), iot env, optionally base server URL ("mult package get ssid / password / run mode ..."). They are queued to the Wi-Fi-config task (4.1). Result is reported with `EE 11 <ok> <code>` (`FUN_9b0301a0`, `send_wifi_status`).

### 5.5 Provisioning only? Proxy feasibility

- **Observed:** the BLE side of this chip answers identity queries and receives Wi-Fi credentials. It never forwards a lamp command to the UART, and nothing in the image bridges BLE writes to 0x83. Lamp control by Bluetooth is therefore done by the controller's own radio (inferred: the controller advertises separately).
- The scan/observer role is a Govee sensor-gateway feature, not general proxying, and it reports over MQTT.
- **ESPHome BLE proxy on this chip (inferred, not tested):** the hardware is capable of BLE scan and one connection, but the ESPHome side is the unknown: ESPHome has no mainline RTL8720CF Bluetooth support. LibreTiny (used for the H7131) supports Wi-Fi on this chip class; its BLE support on AmebaZ2 is not known to me. Plan on **no BLE proxy** for this lamp unless LibreTiny proves otherwise. The controller's BLE cannot be reached from this chip anyway.

---

## 6. Update path and install feasibility

### 6.1 Check (observed)

- **HTTP path (cloud-gated — NOT active on normal boot, verified 2026-12-15 by disassembly + live DNS test).** Task `_ota_check_version_task` (`FUN_9b032e04`, spawned by `0x9b022308`) sends `POST http://<app host>/device/rest/devices/v1/wifiCheckVersion` (port 80, no TLS, no signature, 4.7) for iot env 0-2, and HTTPS to `device` host for env 3. **Critical gate (`0x9b020828`):** `0x9b022308` is only called on the normal path (`0x9b020886`) when RAM byte `0x10008417` is non-zero (`0x9b02bab8`). The **only** writer of `0x10008417 = 1` is `0x9b02b8a6` inside the AWS IoT MQTT OTA reply handler (`FUN_9b02b838`), when Govee's cloud explicitly replies with `"channelType": 0` (`channelRollback true`). Confirmed live on 2026-12-15: overriding `app.govee.com` on the lamp's main LAN and cold-booting produced zero HTTP requests in 5+ minutes.
- **MQTT path (default on `2.06.02`).** The cloud can push `v1/ota/firmware/notify`, or the lamp asks with `v1/ota/firmware/check` (4.6) over TLS 8883 verified against built-in Amazon Root CA 1. The reply (`FUN_9b02b838`) carries `state`, `result`, `files[]` (`streamName`, `fileid`, `filesize`, `sig-md5`), `channelType`, `channelRollback`. Blocks then arrive as CBOR over MQTT (`HAL_Ota_Agent.c`/`HAL_Ota_Cbor.c`, ingest `FUN_9b02a0f0`, MD5 `FUN_9b02adb0`, "Received entire update and validated the signature"). Because MQTT requires AWS IoT TLS chained to Amazon Root CA 1, it is not usable with a local server.
- **Factory path (`0x9b021eec` / `FUN_9b021c00`).** The only other caller of `0x9b022308` (`0x9b021f28`) scans for `iHoment_<SKU>_OTA`, joins the factory Wi-Fi SSID `iHoment`, and calls `0x9b0332c4(1)` — which sets `check_immediately = 1` (`0x10009ddc`) **and forces `iot_env = 3` (`0x10000930 = 3`, `0x9b0332e2`)**, forcing HTTPS to `factory-device.govee.com` verified against Amazon Root CA 1. **Net result:** unlike the H7131 space heater (`1.00.29`), H6072 Wi-Fi `2.06.02` has **no local plain-HTTP wireless OTA entry path** without cloud intervention or wired serial flashing.

### 6.2 Download (observed)

- `FUN_9b032918` -> fetch module (`FUN_9b032cb8`, connect `FUN_9b032d20`). Request headers: `Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8`, `Accept-Encoding: gzip, deflate`, **`Range: bytes=<start>-<end>`**. **A `downloadUrl` that starts with `https` is fetched over TLS on port 443 against the built-in Amazon Root CA 1; any other URL (e.g. `http://...`) is fetched over plain HTTP on port 80 with no TLS** (observed: the literal compared in `FUN_9b032d20` is `https`). So a local server can serve the image over plain HTTP.
- Resumable: it keeps the received byte count and version, and logs "to download FW from offset: %u, size: %u". Chunks of 0x401 bytes go to the slot writer `HAL_Ota_SavaData` (`FUN_9b029ee0`). The first 0x20 bytes (OTA signature block) are **held back**: flash gets 0xFF there during the download.

### 6.3 Validation (observed)

| Check | Where | Rule |
|---|---|---|
| Size | `FUN_9b029dac` (max), task `FUN_9b032558` | `size` from the server must be <= 0xE0000 (the slot) |
| MD5 | `FUN_9b032b08` (state 4) | MD5 over the received stream; the 16 hex characters from digest offset 8..24 (the "middle" of the 32-character hex digest) must equal the server's `md5` text exactly (length must be 16). This is the same `md5[8:24]` that `tools/prepare_esphome_ota.py` prints |
| Checksum | `HAL_Ota_DoChecksum` `FUN_9b032c8c` | Re-reads the written slot in 0x400 chunks, sums every byte after the first 0x20 up to but excluding the last 4 bytes, and compares with the trailing little-endian sum32 after removing the signature-byte sum (so the stored sum covers the whole image except its last 4 bytes). The stock image passes the tool's sum32 check |
| Signature block | `HAL_Ota_UpdateSignature` `FUN_9b029ea8` -> `update_ota_signature` `FUN_9b006484` | Written **last** (second half first, then the first half), so a power loss mid-download leaves a slot that never looks valid |
| Version / serial | `0x9b0325ae..9b032648` | `status` compares with `200`; `checkVersion` fields must parse, `size` must fit and `needUpdate` must compare equal to `true`. No greater-than test on `versionSoft` found here. Transfer version and boot serial are distinct |
| Signed by Govee? | - | No vendor signature check identified in this HTTP download path. Boot-time enforcement unknown |

After "firmware valid" the code calls the signature update and then reboots ("device will reboot because of ota", `FUN_9b022654`).

### 6.4 Which slot is written, how the boot slot is chosen

- Two application slots (A/B). `FUN_9b050654` reads an SDK RAM structure (`FUN_9b050648`): +0x16 = current index (1 or 2), +4 = slot 1 address, +8 = slot 2 address, +0xC and +0x10 = their serials. The update address is the **other** slot (`sys_update_ota_prepare_addr` `FUN_9b01dd70`, `HAL_Ota_GetUpdateAddr` `FUN_9b029d78`). Erase is 4 KB sectors (`FUN_9b029db4` -> `FUN_9b006404`).
- The slot address check `_is_addr_len_valid` (`FUN_9b029c8c`) accepts only addr >= 0xC000, length <= 0xE0000, addr + length <= 0x1CC000.
- **Observed:** `0x9b029cc0` reads the running slot serial via the index. Values ≤10000 hit the invalid-version log. For larger `s` it prints `(s % 100000) / 10000`, `(s % 10000) / 100`, `s % 100` with integer division and `%d.%02d.%02d`. Stock `0xF4` = 20602 → 2.06.02. This is a display rule, **not** proof of a boot floor.
- **The boot loader is not part of this image.** By analogy with `docs/esphome.md` (H7131, the same SoC and the same SDK) it boots the valid slot with the higher serial and validates each sub-image HMAC (inferred, not observed on this lamp). The Realtek reference bootloader, disassembled, does exactly that and has no fallback to the other slot after a failed check: [how the boot stage chooses a slot](esphome-lamps.md#how-the-boot-stage-chooses-a-slot). A stock-identical re-install with a higher serial is prepared as [Step 0](esphome-lamps.md#h6072-through-the-govee-http-update-path-as-the-heater).

### 6.5 Flash map and where the user configuration lives

Observed from the flash helpers (`HAL_Flash_WriteData` `FUN_9b029170`, `HAL_Flash_ReadData` `FUN_9b0291e0`) and the slot check; the slot addresses and the 2 MB total are inferred from the H7131 map.

| Flash offset | Size | Content | Functions |
|---|---|---|---|
| 0x000000 - 0x000FFF | 0x1000 | **Verified from 2 MiB flash backup (2026-12-15):** AmebaZ2 partition table (`0x00E0`: Boot `0x004000+0x8000`; `0x0120`: FW1 `0x00C000+0xE0000`; `0x0160`: FW2 `0x0EC000+0xE0000`; both with public default HMAC key `00 01 02 .. 1E 5F`) | - |
| 0x001000 - 0x00BFFF | 0xB000 | **Verified:** system/calibration sector (`0x1000`) + standard Realtek AmebaZ2 bootloader (`0x4000..0x8FFF`, built `Sep 15 2020`, `boot_get_load_fw_idx`) | - |
| 0x00C000 | 0xE0000 | **Verified:** Application slot 1 (FW1 / OTA1) | `FUN_9b029c8c` lower bound |
| 0x0EC000 | 0xE0000 | **Verified:** Application slot 2 (FW2 / OTA2) | same |
| 0x1CC000 | to 0x1FFFFF | User data area starts (upper bound of `FUN_9b029c8c`) | |
| 0x1D2000 | 0x90 | DST table (`timezoneID`, `stime`, `yearDST`, `supportDST`; md5-protected) | `FUN_9b0212dc`, `FUN_9b021afc`, `FUN_9b021b78` |
| 0x1D3000 | 0x9C | BLE-gateway configuration | `FUN_9b026594`, `FUN_9b026664`, `FUN_9b0266bc` |
| 0x1ED000 and 0x1EE000 | 0x88 each | GID record, primary and backup (AES-ECB encrypted `gid_enc` plus MD5) | `FUN_9b03114c`, `FUN_9b0311b8`, `FUN_9b031510`, `FUN_9b0315bc` |
| 0x1F2000 | 0x72 | `device_data`: SKU, controller versions, device id and MAC strings | `FUN_9b03192c` and setters |
| 0x1F3000 | 0x1694 | **System config**: Wi-Fi SSID and password, run mode, iot env, base URL, topics, client certificate, private key, MQTT address/port, OTA URL (4.4) | `FUN_9b030aec` (save), `FUN_9b030b18` (load), `FUN_9b030c44` (reset), `FUN_9b030e50` |
| 0x1F7000 | 0x5C | **User config** (RAM copy at 0x10007a00) | `FUN_9b020cd4` (save), `FUN_9b020d00` (reset), `FUN_9b020d50` (load) |
| 0x1FF000 | 0x9C read | SDK Wi-Fi restore compares this additional record with the saved SSID. Treat it as private even if the application config is empty | `0x9b004e08..9b004e52` |

User-config bytes (observed): +0 / +8 / +0x38 marker `0x11031920` after a factory reset, +4 cloud timestamp, +0xC wake enable, +0x10 wake pin index (section 2), +0x14 "iot status update" enable, +0x15 wake delay, +0x16 epoch sync flag, **+0x3C LAN switch** (0 after reset, section 3). These are network/service settings; no colour, brightness or scene restore record was identified here.

**Preservation rule:** a slot-only update leaves private records in flash. Preserve the entire original flash privately, including the low boot/system/calibration area and **all** high sectors, not just named records. Do not erase these to make room for preferences or log/decode their contents. The generic AmebaZ2 low map (§7.2 of [H60B0](h60b0-wifi.md)) is a comparison, not a read of the Lyra partition table.

### 6.6 Secure boot and flash encryption (inferred from evidence)

- The image payload is plain text: code and strings decompile directly, so there is **no flash/RSIP encryption of the OTA file**.
- The stock file's sub-image HMACs match the public Realtek default used by `tools/prepare_esphome_ota.py`. This identifies the file format. It says nothing conclusive about additional validation, fused policy, or encryption of installed flash.
- Not known without hardware: whether the boot ROM enforces the HMAC check at all, and whether a downgrade to a lower serial is accepted.

### 6.7 Would an image from `tools/prepare_esphome_ota.py` be accepted like the H7131 install?

**Format-compatible candidate, not a verified install path.** See the [per-board gates and rollback plan](esphome-lamps.md).

| Requirement | H6072 status |
|---|---|
| Fits one slot, including the 4-byte checksum | Same 0xE0000 limit (6.3) |
| Sub-image HMACs and sum32 | Stock file matches; the updater's sum32 check is distinct from boot authentication |
| Serial | Installed image 20602. Higher valid serial is the heater precedent, not an observed lamp requirement |
| `md5` field | The tool's `md5[8:24]` value matches the on-chip comparison exactly (6.3) |
| URL scheme | Plain HTTP is accepted by the fetch module (6.2) |
| Delivery | **Local Amazon Root CA 1 bridge (`tools/h6072_local_ota_bridge.py` + `tools/h6072_ble_provision.py`, live-verified 2026-12-15 on real H6072 stock `2.06.02 → 2.06.99`):** normal boot uses AWS IoT MQTT TLS (`Amazon Root CA 1`, hostname checked); HTTP `wifiCheckVersion` only starts if MQTT returns `channelType: 0` (`channelRollback true`, `0x9b02b8a6`). Because registration (`0x9b0320c2`) accepts any `https://<host>` `baseUrl` supplied via controller BLE `0xA1 0x11` -> UART `0xC4`, a real Amazon Root CA 1 cert for your own hostname lets the lamp register locally (`:443`, needs OpenSSL `SECLEVEL=1` for mbedTLS `AES256-SHA256`), connect to local TLS MQTT (`:8883`, draining QCloud SDK's 12 trailing `CONNECT` bytes before `CONNACK`), receive `channelType: 0`, download over HTTP `:80`, switch OTA slots, and reboot cleanly |

**Unknown:** installed partition table, actual active and alternate offsets, ROM policy and recovery access. A successful network transfer does not show a new slot will boot or fall back. After replacement there is no stock update poll to restore the prior image.

### 6.8 How the controller chip is updated

- **Observed:** no explicit controller firmware relay was identified. The UART tables contain no dedicated erase/write/verify, version-select or bootloader command, and this OTA contains only Wi-Fi-chip code. `bleVersionHard/Soft` are reported to the server (§4.3, §6.1), not evidence of delivery. **Observed (2026-12-15 re-check of the file):** the three sub-images account for the whole 770,500 bytes (last payload ends `0xBC190`), entropy is that of compressed or code data throughout, and there are no `Freq`, `FR80`, `8018`, `EasyFlash` or `GoveeHomeHard` strings, so no controller image is embedded and the Wi-Fi image cannot reveal the controller's chip family.
- The controller's own Bluetooth is the likely update route (inferred, as for other Govee lamps whose "BLE" version is the lamp MCU's). A controller DFU tunnelled through MQTT `ptReal` (opaque 20-byte frames, 1.5) cannot be excluded from this image alone, but no such flow exists in the Wi-Fi application's own logic.

---

## 7. Verdict

### 7.1 What an ESPHome external component must implement (to replace this chip)

**Hardware:** UART at 115200 8N1 on PA14 (TX) and PA13 (RX) (§2.1). Only drive a wake pin verified for that board. Shared implementation and simulator plan: [ESPHome lamps](esphome-lamps.md).

**Frame:** `55 01 <len u32> <cmd> <payload> <sum8>` (1.1). Receive and send both.

**Minimum UART subset** (section 1 tables):

| Direction | Cmd | What to do |
|---|---|---|
| TX | 0x81 | Send about every 2 s after boot until 0xC0 arrives (identity request) |
| RX | 0xC0 | Store device id, SKU, controller versions (use them for the Home Assistant device info); stop 0x81 |
| TX | 0xA8 | Send versions and the Wi-Fi MAC once after boot and on 0xC8 (36-byte layout in 1.2) |
| TX | 0xAA, 0x23 | Supply valid local time for 0xCA and clock changes; 0x23 only per §1.2 |
| TX | 0xAC | Report actual link changes when enabled. Wi-Fi alone is 1, not cloud state 2; 0xCC asks specifically for cloud connectivity |
| TX | 0x82 | Read the full state after startup or loss of synchronization, not on each LAN poll |
| TX | 0x83 | Forward 20-byte app frames (scenes, segments, DIY, music) to the controller; frames come back in 0x63/0x64 and inside 0xC1 |
| TX | 0x86 / 0x87 / 0x88 | Turn, brightness, RGB + colour temperature |
| RX | 0xC1 / 0xC2 / 0xC3 | Parse light state (turn, brightness, mode, RGB, colour temperature, pactType/pactCode) |
| RX | 0x63 / 0x64, 0x03 | Pass-through replies and the opaque state blob |
| RX | 0x64 | 0x84 is the cloud upload outcome; do not claim a successful upload when offline |
| RX | 0xC7 | Handle signed offset; avoid conflict with an explicitly configured time zone |
| RX | 0xCE, 0xCF | 0xAE (1) for ping; validate service version, length and allowed wiring before acknowledging settings |
| RX | 0xC4, 0xC5, 0xC6, 0xCB, 0xD0, 0xD1, 0xF1 | Outside the local lighting interface: do not accept credentials, emulate successful provisioning, reset, or forward uploads |

**Behaviour:**

- Treat stock queue timings as bounds, not permission to replay uncertain writes. Serialize requests and resynchronize with a read on timeout.
- There is no UART heartbeat. Missing 0xC0 is retried by 0x81.
- Feed a watchdog only if ESPHome enables one (the stock firmware feeds every 2 s).
- Optional LAN API (UDP 4001/4002/4003, section 3) can be reimplemented against the same commands: `turn`/`brightness`/`colorwc` map to 0x86/0x87/0x88, `ptReal` to 0x83, `devStatus` to cached 0xC1 values (no scene/segment read-back exists, 3.4).

### 7.2 What is lost by removing the stock Wi-Fi firmware

| Lost | Note |
|---|---|
| Govee cloud and the Govee app's Wi-Fi control, voice assistants, Matter, scenes synced by the cloud | The cloud connection (section 4) is dropped by design |
| Govee OTA for the Wi-Fi chip (6) | Replaced by ESPHome OTA |
| BLE sensor gateway and provisioning over the Realtek | Controller Bluetooth is separate; continued app behavior needs verification |
| GID/UUID and provisioning services | Preserve records privately for rollback |
| Stock LAN API | Keep the local lighting subset for Librevee (§3) |
| Stock recovery | Requires an independent recovery path and original backup; the heater's DNS approach cannot restore a non-booting device |

### 7.3 Open questions / needs hardware

1. **Controller behaviour without the Wi-Fi chip's replies**: does the lamp keep its own behaviour and BLE control working if the Wi-Fi chip never sends 0xAC or 0xA8? Does an unanswered 0x81 loop affect it? (Needs a bench test with the Wi-Fi chip removed or held in reset.)
2. **Is 0xC1 pushed on local changes** — **Resolved statically from controller `2.04.10` (`h6072-light-controller.md` §6):** yes for RF remote power/brightness/colour/CCT and BLE power/whole-bar colour/CCT; not for music mode or partial-segment edits. Confirm on hardware with a UART log.
3. **0xCF wake line**: which, if any, of the eight pins is populated? Record both directions and wake passively from power-on; no proof the controller sends 0xCF every boot.
4. **0x83 replies**: correlate [known app writes](govee-app.md) with 0x63/0x64 and 0xC1; do not assume the Uplighter's report layout.
5. **Razer B3**: confirm the H6072 controller answers with the same 0x03/B2 state as the Uplighter.
6. **Boot selection and rollback**: establish from original metadata and a recoverable spare. Even a stock image with a changed serial is a real update, not a harmless test.
7. The `0x66` BLE command and the scan-response field `02 88 EC 00 01 01`: only matter for BLE emulation.
8. **GATT UUIDs** for the Wi-Fi chip's BLE (5.3): not in the image; needs a phone BLE scan of a running lamp (advertised name `ihoment_H6072_xxxx`, inferred).
9. **HTTP-upload consumer** (0xF1, 4.7) host and path; the consumer of `s_http_post_queue` was not found.
10. **Cloud-registration state of the actual lamp**: whether the lamps hold a certificate in flash 0x1F3000 (needs a flash dump; the doc deliberately contains no values).
11. **Pin map to the chip package** (which physical pads are PA13/PA14): from the module's board photo, not from firmware.
