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
| byte 1 | "pack_info". Wi-Fi → controller: always 0x01. Controller → Wi-Fi: only logged (`"pack_info %d"`), never used |
| bytes 2..5 | payload length as 32-bit little endian; receiver rejects len > 0x400 |
| byte 6 | command byte |
| payload | `len` bytes |
| last byte | **additive checksum, sum8** of all preceding bytes (0x55 included). The heater uses `55 10 cmd 00 len payload sum8`; this lamp has the same 0x55 start and sum8 tail but a 7-byte header with a 32-bit length |

Total frame length = len + 8. Several frames can arrive back-to-back in one read chunk: the parser handles one frame and re-parses the left-over bytes if more than 7 remain (`"annother data need to parse"`). There is no byte-wise resync: the first byte of every received chunk must be 0x55 (inferred from `FUN_9b0226c0`; a frame split across two chunks would be dropped).

Command direction convention (observed from the dispatcher): controller → Wi-Fi request `0xCx` is answered by Wi-Fi → controller `0xAx` (cmd − 0x20). Wi-Fi → controller commands `0x81..0x88` are answered by controller `0xC0..0xC3` / `0x63` / `0x64`.

### 1.2 Wi-Fi chip → controller (TX)

| Cmd | Payload | When sent | Expected reply / ack | Evidence |
|---|---|---|---|---|
| 0x81 | none | Repeated about every 2 s from boot until the controller answers 0xC0 (flag `0x100079f4`, set to 1 at start of the main loop). Looks like "tell me who you are" | 0xC0 (identity) | `FUN_9b023e7c`, main loop `FUN_9b02089c` |
| 0x82 | none | "Report your state": after the MQTT connection is up (`FUN_9b01e7cc`), when the main loop flag `0x10000638` is set (end of Razer streaming) and for the cloud `status` command | 0xC1 (state) | `FUN_9b023f98` (queued with ack) |
| 0x83 | N × 20 B app frames, concatenated (N ≤ 50, so ≤ 1000 B) | Every cloud `ptReal`/`ptRedirect`/`ptIotOp` command carries up to 50 base64 strings; each is decoded (must be ≤ 20 B) and appended. LAN `ptReal` uses the same builder without the ack queue | 0x63 or 0x64 (pass-through reply) clears the ack flag | `FUN_9b024058` (queued) / `FUN_9b024164` (direct) |
| 0x84 | 1 B: 1 = upload ok, 0 = failed | After a 0x64 reply was published to the cloud (or the cloud busy lock refused it) | none | `FUN_9b0244a0`, `FUN_9b022acc` |
| 0x86 | 1 B on/off | Cloud/LAN `turn` command (cloud needs `type` 1 or 2) | 0xC1 (shares the ack flag with 0x82) | `FUN_9b023e88` (queued), `FUN_9b023eb0` (direct, LAN) |
| 0x87 | 1 B brightness | Cloud/LAN `brightness` | 0xC2 | `FUN_9b023ecc`, `FUN_9b023ef4` |
| 0x88 | 5 B: R, G, B, then colour temperature in Kelvin as two bytes | Cloud/LAN `colorwc` | 0xC3 | `FUN_9b023f0c`, `FUN_9b023f58` (byte order of T inferred from the decompiled packing) |
| 0x23 | 6 B: u32 UTC epoch seconds, then 2 B timezone offset (hours, minutes) | After a successful NTP sync, once (flag `0x100079fc`) | none | `FUN_9b02089c` |
| 0xA4 | 1–2 B status | Answer to 0xC4 (Wi-Fi credentials from controller), also pushed on Wi-Fi events (connect/disconnect/config timeout) | none | `FUN_9b0224d4`, `FUN_9b022ecc` |
| 0xA5 | 1 B | Completion of 0xC5 | none | `FUN_9b022888` |
| 0xA6 | 1 B (0) | Answer to 0xC6 (reset), sent just before the Wi-Fi chip reboots | none | `FUN_9b022ecc` |
| 0xA8 | 36 B: hardware version string[8], software version string[8], Wi-Fi MAC[6], 14 zero bytes (inferred layout) | Once after boot when the MAC is valid (main loop retries each second while the MAC reads all zero) and as answer to 0xC8 | none | `FUN_9b022e4c`, `FUN_9b022954` |
| 0xAA | 8 B local time: sec, min, hour, day, month, year (u16 LE), weekday 1..7 (field order inferred) | Answer to 0xCA and after time sync completes | none | `FUN_9b023fe8`, `FUN_9b022ecc` |
| 0xAB | 1 B (1 = error) | Answer to 0xCB (base URL) | none | `FUN_9b022ecc` |
| 0xAC | 1 B network state: 0 = Wi-Fi down, 1 = Wi-Fi up but MQTT not connected, 2 = MQTT (cloud) connected | Answer to 0xCC (which reports 2 only when Wi-Fi and MQTT are both up, otherwise 0), and on every network state change; when the "iot status update" switch (0xCF) is on, state changes are sent 3 times 500 ms apart | none | `FUN_9b023fb8`, `FUN_9b024ce8`, `FUN_9b024b30` |
| 0xAE | 1 B (1) | Answer to 0xCE (looks like a ping/keep-alive) | none | `FUN_9b022ecc` |
| 0xAF | 1 B (1) | Answer to 0xCF | none | `FUN_9b022ecc` |
| 0x30 | N B raw "Razer" streaming bytes (base64-decoded from LAN `razer` data `pt`). The Wi-Fi chip sends the 6 B `BB 00 01 B1 00 0B` (base64 `uwABsQAL`, "exit Razer mode") when the stream stops for one receive timeout (10 s) and when the LAN switch is turned off. A second fixed packet `BB 00 01 B3 00 09` is sent once by the main loop when its Razer flag is set (purpose not resolved) | LAN `razer` data; see 3.4 | none | `FUN_9b02425c`, `FUN_9b0242d0`, `FUN_9b024d7c`, `FUN_9b024f9c`; constants at file 0x9fe20 and string at 0xa07c8 |
| 0x40 | 2 B: type, result (1 = ok, 2 = fail) | After a 0xD0 multi-packet transfer (see 1.5) | none | `FUN_9b022c88` |
| 0x41 | Matter commissioning data in 17-byte chunks with a 1-byte index | Answer to 0xD1 (Matter request) | none | `FUN_9b024420` |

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
| 0x13 | none | Sets one internal flag (`FUN_9b020cc8(1)`) | none | `FUN_9b022ecc` |
| 0xC4 | ssid_len(≤32), ssid, pwd_len(≤64), password, 4 B (run mode, time offset hour, time offset minute, cloud environment; stored order differs), optional base URL (len ≤ 128 + string) | Writes Wi-Fi credentials and starts a connection | 0xA4 | `FUN_9b022ecc`, `FUN_9b0339bc` |
| 0xC5 | none | Runs a Wi-Fi configuration job with a completion callback | 0xA5 | `FUN_9b021fa0`, `FUN_9b022888` |
| 0xC6 | none | Clears user config (`FUN_9b030c44`, `FUN_9b03192c`, `FUN_9b020d00`), replies, then **reboots** the Wi-Fi chip (`FUN_9b027528`) | 0xA6 | `FUN_9b022ecc` |
| 0xC7 | 2 B: signed hours, minutes | Sets the timezone offset (hours×60+minutes) | none | `FUN_9b030d20` |
| 0xC8 | none | Returns versions and MAC | 0xA8 | `FUN_9b022ecc` |
| 0xCA | none | Returns local time (error text "can't get time" if the clock is not set) | 0xAA | `FUN_9b022ecc` |
| 0xCB | url_len (1..128), URL | Stores the base server URL | 0xAB | `FUN_9b033a3c` |
| 0xCC | none | Returns network state (0 unless Wi-Fi and MQTT are both up, then 2) | 0xAC | `FUN_9b023fb8` |
| 0xCE | none | No action | 0xAE (1) | `FUN_9b022ecc` |
| 0xCF | payload[0] = version 1, 2 or 3, then: [1] "iot status update" enable (push 0xAC on network change), [2] wake-pin enable, [3] wake-pin index 0..7 (see 2.2); version 2 adds [4] "state filter" enable, [5] wake delay in ms (1..254, bad value → 10); version 3 adds [6] one more flag stored in user config (read by the main loop at `FUN_9b020f20`, effect not resolved). Saved to user config | Stores the settings, saves config to flash 0x1F7000 | 0xAF (1) | `FUN_9b022ecc`, setters `FUN_9b024c4c`, `FUN_9b024b44`, `FUN_9b024cac`, `FUN_9b024ab8`, `FUN_9b020e4c..9b020f2c` |
| 0xD0 | 20-byte chunks starting `?` (0x3F), see 1.5 | Reassembles GID/UUID blobs, then acts | 0x40 | `FUN_9b022c88`, `FUN_9b022b2c` |
| 0xD1 | Matter request, XOR-checked (not sum8) | Builds Matter info and answers in 0x41 chunks | 0x41 | `FUN_9b024420` |
| 0xD3 | any | Ignored | none | `FUN_9b022ecc` |
| 0xF1 | type, path_len(≤64), path, data_len (u16 LE), data | HTTP upload to the Govee device server (paths such as `/device/v1/wifi/data`, `/device/v1/push/alert`) | none | `FUN_9b024518` |

### 1.4 Acknowledgement, retry, timeouts, heartbeat (observed)

- Queued commands are 0x82, 0x83, 0x86, 0x87, 0x88. One bit per type is set in a pending-ack byte at `0x10007ff0` when the command is queued; the matching controller reply (table 1.3) clears it (`FUN_9b023d08`, `FUN_9b0238a4`). 0x82 and 0x86 share a bit.
- `_uart_send_handle_task` (`FUN_9b023c40`) pops a message, counts `retry_times`, and re-sends it while the ack bit is still set; it sleeps 500 ms between rounds and drops the message when `retry_times` passes 3. Net result: **3 transmissions about 0.5 s apart, then give-up** (inferred from the loop; log text "cmd_type:0x%x, send timeout!!!").
- The thread that issued the command (cloud handler) polls the ack flag every 500 ms and gives up after about 3 s (`FUN_9b0238fc`), returning an error to the cloud (error code 0xfffffc15).
- Direct sends (LAN path, 0x84, all 0xAx replies, 0x23, 0x30) have no ack and no retry.
- There is **no periodic heartbeat** in either direction other than: 0x81 every ~2 s until 0xC0 arrives, the once-per-second main loop retrying 0xA8, and 0xAE as a plain ping answer (observed in `FUN_9b02089c`). No UART silence watchdog was found.

### 1.5 App frames and multi-packet data

- A 20-byte app frame (`0x33 ...` / `0xAA ...` Govee BLE frame, 19 bytes plus xor) from MQTT `ptReal`, from BLE, or from LAN `ptReal` arrives as a **base64 string** in `command[]` (max 50 entries). Each entry is decoded and must be ≤ 20 bytes; the decoded entries are concatenated into a single 0x83 UART frame (`FUN_9b024058`, `FUN_9b024164`). The Wi-Fi chip does **not** look inside them, does not check the Govee xor byte and does not reassemble scene/DIY/segment multi-packet transfers (those are sequences of ordinary 20-byte frames that the controller itself reassembles). Inferred from the absence of any parser on those bytes.
- Replies come back the same way: 0x63/0x64 carry N × 20 B frames; the Wi-Fi chip base64-encodes each 20-byte slice and publishes them as `command[]` in a `ptReal` message (`FUN_9b022a00`, `FUN_9b01f990`). Replies also ride along inside 0xC1 state reports.
- The only multi-packet format the Wi-Fi chip reassembles itself is for GID/UUID provisioning (cmd 0xD0, and the BLE Wi-Fi provisioning data). Frame: 20 bytes = `3F`, index (0 = first packet, 0xFF = last), 17 data bytes, sum8 of bytes 0..18. First packet also carries total count and a type: 3 = UUID list, 4 = GID check (MD5-verified against the app MD5, `Govee_Uart_CheckGID` at `FUN_9b0242f4`), 5 = GID info. The reply is 0x40. Lost or out-of-order packets log "lost some mult package" / "Wrong mult package index" and abort (`FUN_9b022b2c`).

### 1.6 What the Wi-Fi chip interprets itself (observed)

- Light state is parsed from 0xC1/0xC2/0xC3 (turn, brightness, mode, RGB, colour temperature, pactType, pactCode) and cached to build cloud `status`, `turn`, `brightness`, `colorwc` replies.
- Identity (device id text, SKU, BLE hardware/software version) from 0xC0 is stored in flash and used in HTTP/MQTT payloads.
- GID/UUID (cloud group id) and Matter blobs (0xD0, 0xD1) are handled and stored by the Wi-Fi chip.
- Wi-Fi credentials, timezone, base URL, factory reset and reboot are controller-triggered (0xC4, 0xC7, 0xCB, 0xC6).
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
- Every frame sent to the controller (`FUN_9b0239e8`, the common TX builder) is wrapped: `FUN_9b024c04(0)` drives the pin **low** and waits the configured wake delay (0xCF payload[5], 1..254 ms, default 10; the code also has a fixed 50 ms branch whose selector argument is not set on the low edge, so the exact delay of the low edge is not resolved), the frame is written to the UART, then `FUN_9b024c04(1,0)` drives the pin high again and waits 50 ms. Log text: "set wake io:%d,wake_delay:%d ms,need_delay:%d".
- Inferred purpose: it wakes a sleeping controller (it is a low-active pulse around each frame). **Disabled until the controller sends 0xCF with the enable byte set**, so an ESPHome replacement that never sends 0xCF never toggles any pin. Which pin (if any) the H6072 controller really wires to this is not known from the Wi-Fi image alone; see section 7.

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

- Both threads (`FUN_9b025394` creates them) block in `recvfrom` with a **10 s timeout** (`0x2710` ms). A timeout only runs the Razer-stream watchdog `FUN_9b024f9c` (sends the exit-Razer packet if streaming was active, log "connection timeout and send msg to ble to exit razer mode!"). The sockets are opened only while: Wi-Fi is associated, the **LAN switch is on**, and two guard flags are clear (`FUN_9b033ab8`, `FUN_9b021f94`; both are internal RAM flags, probably "factory test" and "OTA in progress", not resolved). If the LAN switch is turned off the sockets are closed and any Razer stream is ended with `uwABsQAL` (`FUN_9b0251c0`).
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
| `status` | `onOff`, `brightness`, `pt` (base64 string of the last pass-through blob received with 0x03, or empty) |
| `online` | `{}` |

`devStatus` and `status` are served from the Wi-Fi chip's **cache** (turn, brightness, R, G, B, colour temperature) that is refreshed only by controller reports 0xC1/0xC2/0xC3 (1.3). The chip does not ask the controller (no 0x82 is sent for a LAN request), so the answer is as fresh as the last report. Whether the H6072 controller always pushes a 0xC1 after a button or BLE change is not visible here (section 7).

### 3.4 Rate limit, auth, what cannot be read

- **No authentication, no key, no per-client state** (observed; nothing besides `cmd` and `data` is parsed). Anyone on the LAN can control a lamp whose LAN switch is on.
- **No rate limit** in code. Requests are handled one at a time in each thread; `ptReal` and `razer` sleep 20 ms after each datagram, so about 50 datagrams/s is the effective ceiling for them. Replies are built on the fly with a fresh UDP socket per reply.
- **Segment, scene, DIY, music or gradient state cannot be read over the LAN API.** The only status fields are the four cached values above plus an opaque `pt` blob. A `ptReal` query frame is forwarded as 0x83, but the controller's answer (0x63/0x64) is published to the **cloud** only (`FUN_9b022a00` → MQTT), never to a LAN client (observed: no LAN sender exists for it). Setting segments or scenes works (send the app frames via `ptReal`); reading them back does not.
- LAN `ptReal` bypasses the ack/retry queue, so a lost UART frame is not retried; the cloud path retries three times (1.4).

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

- **HTTP path (the one that matters).** Task `_ota_check_version_task` (`FUN_9b032e04`) sends `POST http://<app host>/device/rest/devices/v1/wifiCheckVersion` (port 80, no TLS, no signature, 4.7) for iot env 0-2; env 3 (factory) uses HTTPS to the device host. First check about 180 s plus up to 60 s of jitter after Wi-Fi is up; then every 14400 s (4 h, initial value of the interval word at VA 0x1000092c) plus jitter (the exact timing is inferred from the constants). A "check now" flag (RAM 0x10009ddc) also exists. Reply parser `FUN_9b033504` reads `needUpdate` (compared with the text `true`), `versionSoft`, `downloadUrl`, `md5`, `size`. Task `FUN_9b032558` rejects a size larger than the slot (6.3) and starts the download.
- **MQTT path.** The cloud can push `v1/ota/firmware/notify`, or the lamp asks with `v1/ota/firmware/check` (4.6). The reply (`FUN_9b02b838`) carries `state`, `result`, `files[]` (`streamName`, `fileid`, `filesize`, `sig-md5`), `channelType`, `channelRollback`. Blocks then arrive as CBOR over MQTT (`HAL_Ota_Agent.c`/`HAL_Ota_Cbor.c`, ingest `FUN_9b02a0f0`, MD5 `FUN_9b02adb0`, "Received entire update and validated the signature"). It needs a working AWS IoT connection (4.5), so it is not usable with a private server. It writes into the same slot with the same helpers as 6.2.
- **Factory path.** A factory-test routine (`FUN_9b021c00`, SSID matcher `FUN_9b021d74`) scans for an access point named `Govee_<SKU>`-style (format strings `Govee_%s`, `iHoment_%s_OTA`), joins a hard-coded factory network (SSID prefix `iHoment`; the passphrase is a constant in read-only data at file 0xa025d and is not reproduced here), then starts an OTA service (`FUN_9b0223a0`, `FUN_9b032cac`). It is not reachable from the cloud; its OTA source was not decoded.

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
| Version / serial | none in the Wi-Fi application | **No local comparison, no anti-rollback check in the download path**. The server decides through `needUpdate`; the pushed `versionSoft` is only logged. Rollback protection, if any, is in the bootloader (6.4) |
| Signed by Govee? | - | The Wi-Fi application does not verify a vendor signature. HMAC of each sub-image is verified at boot (6.6) |

After "firmware valid" the code calls the signature update and then reboots ("device will reboot because of ota", `FUN_9b022654`).

### 6.4 Which slot is written, how the boot slot is chosen

- Two application slots (A/B). `FUN_9b050654` reads an SDK RAM structure (`FUN_9b050648`): +0x16 = current index (1 or 2), +4 = slot 1 address, +8 = slot 2 address, +0xC and +0x10 = their serials. The update address is the **other** slot (`sys_update_ota_prepare_addr` `FUN_9b01dd70`, `HAL_Ota_GetUpdateAddr` `FUN_9b029d78`). Erase is 4 KB sectors (`FUN_9b029db4` -> `FUN_9b006404`).
- The slot address check `_is_addr_len_valid` (`FUN_9b029c8c`) accepts only addr >= 0xC000, length <= 0xE0000, addr + length <= 0x1CC000.
- The software version string is the image **serial** (u32 at image offset 0xF4) printed as `%d.%02d.%02d`; this image has serial 20602 = 2.06.02 (`HAL_Ota_GetSWVersion` `FUN_9b029cc0`; "ERROR invalid firmware sn" when the serial is bad).
- **The boot loader is not part of this image.** By analogy with `docs/esphome.md` (H7131, the same SoC and the same SDK) it boots the valid slot with the higher serial and validates each sub-image HMAC (inferred, not observed on this lamp).

### 6.5 Flash map and where the user configuration lives

Observed from the flash helpers (`HAL_Flash_WriteData` `FUN_9b029170`, `HAL_Flash_ReadData` `FUN_9b0291e0`) and the slot check; the slot addresses and the 2 MB total are inferred from the H7131 map.

| Flash offset | Size | Content | Functions |
|---|---|---|---|
| 0x000000 - 0x00BFFF | 0xC000 | Boot loader, partition table, calibration (inferred; nothing in the application writes there) | - |
| 0x00C000 | 0xE0000 | Application slot 1 (inferred address) | `FUN_9b029c8c` lower bound |
| 0x0EC000 | 0xE0000 | Application slot 2 (inferred address) | same |
| 0x1CC000 | to 0x1FFFFF | User data area starts (upper bound of `FUN_9b029c8c`) | |
| 0x1D2000 | 0x90 | DST table (`timezoneID`, `stime`, `yearDST`, `supportDST`; md5-protected) | `FUN_9b0212dc`, `FUN_9b021afc`, `FUN_9b021b78` |
| 0x1D3000 | 0x9C | BLE-gateway configuration | `FUN_9b026594`, `FUN_9b026664`, `FUN_9b0266bc` |
| 0x1ED000 and 0x1EE000 | 0x88 each | GID record, primary and backup (AES-ECB encrypted `gid_enc` plus MD5) | `FUN_9b03114c`, `FUN_9b0311b8`, `FUN_9b031510`, `FUN_9b0315bc` |
| 0x1F2000 | 0x72 | `device_data`: SKU, controller versions, device id and MAC strings | `FUN_9b03192c` and setters |
| 0x1F3000 | 0x1694 | **System config**: Wi-Fi SSID and password, run mode, iot env, base URL, topics, client certificate, private key, MQTT address/port, OTA URL (4.4) | `FUN_9b030aec` (save), `FUN_9b030b18` (load), `FUN_9b030c44` (reset), `FUN_9b030e50` |
| 0x1F7000 | 0x5C | **User config** (RAM copy at 0x10007a00) | `FUN_9b020cd4` (save), `FUN_9b020d00` (reset), `FUN_9b020d50` (load) |

User-config bytes (observed): +0 / +8 / +0x38 marker `0x11031920` after a factory reset, +4 cloud timestamp, +0xC wake enable, +0x10 wake pin index (section 2), +0x14 "iot status update" enable, +0x15 wake delay, +0x16 extra flag, **+0x3C LAN switch** (0 after reset, section 3). All values the lamp user chose (LAN switch, Wi-Fi, time zone) live in these sectors; the lamp's colour, brightness and scenes are **not** stored here (they belong to the controller).

Consequence for a replacement firmware: an OTA writes only an application slot. The old records stay in flash, including the plain-text Wi-Fi password and the AWS IoT private key (4.4). Erase 0x1F3000 (and ideally 0x1D2000-0x1F7FFF) after the migration, or accept that a flash dump leaks them.

### 6.6 Secure boot and flash encryption (inferred from evidence)

- The image payload is plain text: code and strings decompile directly, so there is **no flash/RSIP encryption of the OTA file**.
- `tools/prepare_esphome_ota.py` verifies the stock image's sub-image HMACs with the public Realtek default key, so **no vendor-unique signing key is in use** (observed with the tool; see the H7131 doc). Secure boot is therefore at most "present with the well-known key".
- No eFuse or key-management code path is linked in the Wi-Fi application (no strings for it).
- Not known without hardware: whether the boot ROM enforces the HMAC check at all, and whether a downgrade to a lower serial is accepted.

### 6.7 Would an image from `tools/prepare_esphome_ota.py` be accepted like the H7131 install?

Short answer: **very likely yes (inferred), not tested.**

| Requirement | H6072 status |
|---|---|
| Fits one slot, including the 4-byte checksum | Same 0xE0000 limit (6.3) |
| Sub-image HMACs and sum32 recomputed with the public key | Application accepts the sum32 rule (6.3); HMAC is a boot-time check with the public key (6.6) |
| Serial above the installed one | Must exceed **20602** (stock SW 2.06.02) |
| `md5` field | The tool's `md5[8:24]` value matches the on-chip comparison exactly (6.3) |
| URL scheme | Plain HTTP is accepted by the fetch module (6.2) |
| Delivery | **Path B, DNS override**: make `app.govee.com` (iot env 0) resolve to the local server, serve `POST /device/rest/devices/v1/wifiCheckVersion` with `needUpdate:"true"`, `downloadUrl` (http), `md5`, `size`, `versionSoft`; honour `Range`. Power-cycling restarts the 180 s timer. `tools/ota_and_mqtt_server.py` needs only a route added for this body and path (its H7131 handler was not compared). Path A (patched stock polling a private URL) does not exist for this lamp |
| Fallback if iot env is 1-3 | Env 1-2 use the dev or pre-production app host over HTTP (override that name instead); env 3 uses HTTPS and cannot be redirected |

Risks: the HTTP request is unsigned, but a lamp that has no stored registration still checks (observed: the task does not test for a certificate). The lamp must have joined Wi-Fi once (credentials in the system config). Untested: boot-loader acceptance, behaviour if the ESPHome build is far larger than the stock one (stock = 0x80000 per sub-image, the slot is 0xE0000), and whether stock re-checks to roll back (the stock server decides; with DNS override it sees nothing).

### 6.8 How the controller chip is updated

- **No firmware passes through the Wi-Fi chip over the UART.** The UART tables (1.2, 1.3) contain no erase/write/verify, version-select or bootloader command, and the OTA image contains only Wi-Fi-chip code (header table at the top). Observed absence.
- The controller's versions are only **reported** to the server (`bleVersionHard/Soft` in 4.3, 6.1), so the server knows them but the Wi-Fi chip cannot install a controller image.
- The controller's own Bluetooth is the likely update route (inferred, as for other Govee lamps whose "BLE" version is the lamp MCU's). A controller DFU tunnelled through MQTT `ptReal` (opaque 20-byte frames, 1.5) cannot be excluded from this image alone, but no such flow exists in the Wi-Fi application's own logic.

---

## 7. Verdict

### 7.1 What an ESPHome external component must implement (to replace this chip)

**Hardware:** UART at 115200 8N1 on PA14 (TX) and PA13 (RX) (2.1). Optional wake pin only if the controller sends 0xCF with the wake-enable byte set.

**Frame:** `55 01 <len u32> <cmd> <payload> <sum8>` (1.1). Receive and send both.

**Minimum UART subset** (section 1 tables):

| Direction | Cmd | What to do |
|---|---|---|
| TX | 0x81 | Send about every 2 s after boot until 0xC0 arrives (identity request) |
| RX | 0xC0 | Store device id, SKU, controller versions (use them for the Home Assistant device info); stop 0x81 |
| TX | 0xA8 | Send versions and the Wi-Fi MAC once after boot and on 0xC8 (36-byte layout in 1.2) |
| TX | 0xAA, 0x23 | Send local time (8 B and 6 B forms) after SNTP, and on 0xCA |
| TX | 0xAC | Send network state 2 ("cloud connected") once ESPHome is online, and on 0xCC and on changes; the controller most likely shows its "online" LED/state from this (inferred) |
| TX | 0x82 | Request the full state (answer 0xC1) at start and periodically |
| TX | 0x83 | Forward 20-byte app frames (scenes, segments, DIY, music) to the controller; frames come back in 0x63/0x64 and inside 0xC1 |
| TX | 0x86 / 0x87 / 0x88 | Turn, brightness, RGB + colour temperature |
| RX | 0xC1 / 0xC2 / 0xC3 | Parse light state (turn, brightness, mode, RGB, colour temperature, pactType/pactCode) |
| RX | 0x63 / 0x64, 0x03 | Pass-through replies and the opaque state blob |
| TX | 0x84 | After a 0x64, send 1 (ok) so the controller does not retry |
| RX | 0xC4, 0xC5, 0xC6, 0xC7, 0xCB | Answer with 0xA4, 0xA5, 0xA6, 0xAB (accept and ignore Wi-Fi credentials; reset can be a no-op) |
| RX | 0xCE, 0xCF | Answer 0xAE (1) and 0xAF (1); store the 0xCF flags |
| RX | 0xD0, 0xD1, 0xF1 | Optional: answer 0x40 (result 2 = fail is acceptable) and 0x41; ignore 0xF1 |

**Behaviour:**

- Keep the **ack/retry** rule (1.4): the controller's replies 0xC1/C2/C3/63/64 clear the pending flags, but in the other direction it expects 0xAx answers; send each reply once per request.
- There is no UART heartbeat. Missing 0xC0 is retried by 0x81.
- Feed a watchdog only if ESPHome enables one (the stock firmware feeds every 2 s).
- Optional LAN API (UDP 4001/4002/4003, section 3) can be reimplemented against the same commands: `turn`/`brightness`/`colorwc` map to 0x86/0x87/0x88, `ptReal` to 0x83, `devStatus` to cached 0xC1 values (no scene/segment read-back exists, 3.4).

### 7.2 What is lost by removing the stock Wi-Fi firmware

| Lost | Note |
|---|---|
| Govee cloud and the Govee app's Wi-Fi control, voice assistants, Matter, scenes synced by the cloud | The cloud connection (section 4) is dropped by design |
| Govee OTA for the Wi-Fi chip (6) | Replaced by ESPHome OTA |
| BLE sensor-gateway role and the Wi-Fi provisioning over BLE (5) | The controller's own Bluetooth (app control by phone) is unaffected |
| GID/UUID and Matter blobs | Not needed locally |
| Stock LAN API | Reimplement if wanted (section 3) |
| Regression path | The Wi-Fi flash can be restored only from a dump or with a Govee OTA image over the same Path B (6.7) |

### 7.3 Open questions / needs hardware

1. **Controller behaviour without the Wi-Fi chip's replies**: does the lamp keep its own behaviour and BLE control working if the Wi-Fi chip never sends 0xAC or 0xA8? Does an unanswered 0x81 loop affect it? (Needs a bench test with the Wi-Fi chip removed or held in reset.)
2. **Is 0xC1 pushed on local changes** (button, BLE app, scene change), or only on 0x82? This decides whether ESPHome must poll.
3. **0xCF wake line**: which controller pin, if any, is wired to which of the eight GPIOs (PA2, 3, 4, 7, 11, 17, 18, 19), and whether the controller sleeps. (Probe with a scope during stock operation; stock sends 0xCF at boot.)
4. **0x83 scene/segment frame compatibility**: confirm that the app frames documented for other Govee lamps (`docs/protocol.md`) work unchanged through 0x83, and whether the answers return inside 0x63/0x64 or in 0xC1.
5. **Razer `BB 00 01 B3 00 09` packet** (1.2): purpose and when the controller needs it.
6. **Boot loader acceptance** (6.7): a harmless first test is the stock image re-served with a higher serial; check serial semantics and rollback.
7. The `0x66` BLE command and the scan-response field `02 88 EC 00 01 01`: only matter for BLE emulation.
8. **GATT UUIDs** for the Wi-Fi chip's BLE (5.3): not in the image; needs a phone BLE scan of a running lamp (advertised name `ihoment_H6072_xxxx`, inferred).
9. **HTTP-upload consumer** (0xF1, 4.7) host and path; the consumer of `s_http_post_queue` was not found.
10. **Cloud-registration state of the actual lamp**: whether the lamps hold a certificate in flash 0x1F3000 (needs a flash dump; the doc deliberately contains no values).
11. **Pin map to the chip package** (which physical pads are PA13/PA14): from the module's board photo, not from firmware.
