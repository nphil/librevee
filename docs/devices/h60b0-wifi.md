# Govee H60B0 Uplighter – Wi-Fi chip firmware (RTL8720CM)

Static analysis of `H60B0_RTL8720CM_HW1.04.01_SW1.06.24_matter1.3_OTA.bin` (the Wi-Fi/Matter chip image; the light-controller chip is a separate Freqchip BLE SoC).

Tags: **observed** = read directly from the binary (address, string offset or decompiled code); **inferred** = reasoned from observed facts, not proven on hardware.
Address spaces used below: *file* = offset in the OTA `.bin`; *VA* = address after load (see section 7.1). No hardware was touched.

## 1. Link to the light-controller chip (UART)

**Observed:** LAN, cloud and Matter light commands leave the Realtek chip over UART. **Inferred:** the separate Freqchip controller owns the physical light outputs; no stock Realtek light-output driver was found.

### 1.1 Port and framing

| Item | Value | Evidence |
|---|---|---|
| UART | UART0 through the Realtek `serial_init` wrapper, started by `HAL_UserConsole_Init` (VA 0x9b03162c), called from `Govee_UartService_Init` (0x9b028b84) | observed |
| Pins | `serial_init(obj, tx=0x0e, rx=0x0d)`, so TX = PA14 and RX = PA13 (the number equals the PA index in the Ameba pin enum) | observed numbers, pin names inferred. Same pins as the heater |
| Baud, format | 115200, 8 data bits, no parity, 1 stop (`serial_format(8,0,1)`) | observed. The heater runs 9600 |
| RX | interrupt callback at 0x9b0287f0 feeds a state machine, then a ring buffer and a semaphore | observed |
| Tasks | `_uart_rx_handle_task` 0x9b0289dc, `_uart_parse_handle_task` 0x9b028a98, parser `Govee_UartProtocol_Parse` 0x9b029c30 | observed |
| TX serialisation | one mutex (0x1001e790) around `Govee_UartResponse_Send` | observed |
| Debug | `uart send:` and `uart recv:` hex dumps when the log flag is on | observed |

### 1.2 Frame format (both directions)

```
55 01 LL LL LL LL CMD PAYLOAD[LL] SUM8
```

| Field | Meaning |
|---|---|
| `55` | start byte (any other first byte is dropped: log `invalid uart msg!!!`) |
| `01` | protocol version byte, must be 1 |
| `LL x4` | payload length, 32-bit little endian. The RX state machine rejects a length of 0x3F8 or more |
| `CMD` | command byte |
| `SUM8` | additive 8-bit sum of every earlier byte of the frame (`uart_protocol_calsum` 0x9b02a9a8; verified in the parser, log `check sum fail`) |

Total frame = payload length + 8 bytes. Builder: `Govee_UartResponse_Send` (0x9b02aabc), observed.

Compared with the heater's `55 10 cmd 00 len payload sum8` this frame has a version byte of 1 instead of 0x10, a 4-byte length in front of the command, and the command byte comes after the length. The heater's `AA 10` reply header does not exist here: replies are normal frames in the same format with a different command byte (controller commands are 0x03-0x6D and 0xC0-0xF1, Wi-Fi commands 0x23-0x99 and 0xA4-0xAF). A heater-style parser cannot be reused unchanged. Observed.

Timing rules (observed):

| Rule | Value |
|---|---|
| Incomplete frame timeout in the RX state machine | 500 ms, then the state machine resets |
| Several frames in one read | handled; a left-over of 8 bytes or more is parsed again (`annother data need to parse`) |
| Heartbeat | none found. There is no periodic ping in either direction. The Wi-Fi side sends `0xAC` (link state) when the Wi-Fi or cloud state changes, and polls with `0x81` / `0x82` only on demand (see 1.5) |
| Controller wake line, when configured | `Govee_UartResponse_Send` (0x9b02aabc) calls `wake_up_ctr` (0x9b02c670) before and after each frame while holding the TX lock. It drives the line low, waits the configured delay, sends the frame, drives the line high, then waits another 50 ms. Valid configured delays are 1–254 ms; fallback is 10 ms. See section 2. |

### 1.3 Acknowledged commands: queues, retries, timeouts (observed)

Commands that need an answer go through `ble_uart_sendQueue_push` (0x9b02af18):

1. The command enters the pending queue (depth 10). If it is full the message is dropped (`pending queue full, drop msg!`, result -1).
2. `try_send_next` (0x9b02ae78) moves one item to the send queue (depth 10) only when the send queue is empty and the busy flag is clear, and sets that command's ack-pending bit. So **only one acknowledged command is on the wire at a time**.
3. The send task (0x9b02b004) sends the frame, then waits up to 20 x 50 ms = **1 s** for the ack bit to clear. On timeout it re-queues via `ble_uart_sendQueue_save` (0x9b02a9e8). At most 3 sends in total, then the command is dropped.
4. The caller waits in `ble_uart_send_wait` (0x9b02aa40) for up to 60 x 50 ms = **3 s**. Result codes: -1003 = timeout (`send timeout!!!`), -1004 = out of memory.

Which controller frame clears which ack bit (`ble_uart_send_check_ack` 0x9b02a900):

| Wi-Fi command | Cleared by controller command |
|---|---|
| 0x81 | 0xC0 |
| 0x82 and 0x86 (share one bit) | 0xC1 |
| 0x87 | 0xC2 |
| 0x88 | 0xC3 |
| 0x83 | 0x63 or 0x64 |
| 0x8a / 0x8b / 0x8c / 0x8d | 0x6a / 0x6b / 0x6c / 0x6d |

Everything else is sent directly (no queue, no ack): the 0xA4-0xAF replies, 0x84, 0x23, 0x30, 0x40, 0x41, 0x43 and 0x72, as well as the LAN fast path (section 3.4) and Matter level/colour (section 1.6).

### 1.4 Commands Wi-Fi chip to controller (observed senders)

| Cmd | Payload | Sent when / meaning |
|---|---|---|
| 0x81 | none | ask for device info. Reply 0xC0. Sent by the 1 s service loop `timer_service_thread_func` (0x9b026210) while the "check dev info" flag is set (after boot / link-up) |
| 0x82 | none | ask for the full state. Reply 0xC1. Sent on cloud/LAN `status` and after a flag set by the service loop |
| 0x83 | N x 20 bytes | raw app frames (base64-decoded `ptReal` frames, concatenated, N up to 200). Acked by 0x63 / 0x64. `Govee_BleUart_SetPt` 0x9b02b3ac (queued) and `Govee_BleUart_SetPtNOWait` 0x9b02b60c (direct, used by LAN) |
| 0x8c | 1 index byte + N x 20 bytes | `Govee_BleUart_SetPtIndex` 0x9b02b4d8, used instead of 0x83 when the controller advertises index mode |
| 0x99 | u16 length, 1 index byte (0,1,2... and 0xFF for the last), up to 400 data bytes | multi-packet ptReal for 21 or more frames, `Govee_BleUart_SetPt_Subcontract` 0x9b02b724. It waits up to 10 s (100 x 100 ms) for the 0x83 ack |
| 0x84 | 1 byte | result of a pt upload to the cloud (ack for controller 0x63/0x64), `FUN_9b02bdd4` |
| 0x86 | 1 byte (0/1) | on/off. Queued with ack (answer 0xC1) |
| 0x87 | 1 byte (1-100) | brightness. Queued from MQTT, direct from LAN and Matter |
| 0x88 | 5 bytes: R, G, B, colour-temperature high, low | colour / white. Same queue rules as 0x87 |
| 0x8a, 0x8b, 0x8d | url/http pt data | large payload download results (senders 0x9b02e2fc, 0x9b02e3ac, 0x9b02e4d8, 0x9b02e948), pairs with controller 0x6a/0x6b/0x6d |
| 0x23 | 6 bytes: epoch (u32), hours, minutes of the zone offset | clock sync after NTP success, only if the controller asked for it in `set_service` |
| 0x30 | raw bytes | LAN `razer` streaming data, base64-decoded and forwarded unchanged, no ack (`Govee_BleUart_SetRazerPt` 0x9b02b91c). `FUN_9b02b9a4` sends the fixed 6 bytes `BB 00 01 B3 00 09` (query razer state) |
| 0x40 | | reply to controller 0xD0 (Matter BLE pt) |
| 0x41 | fragments | Matter commissioning info for the controller (QR code, manual code and so on), see 1.7 |
| 0x43 | 20 bytes: `02 01 <time> chk` or `01 01 <effect> chk` | Matter Identify cluster (`SetIdentifyTimeNoWait` 0x9b02b190, `SetEffectIdentifyNoWait` 0x9b02b1f0) |
| 0x72 | decoded bytes | MQTT `v1/ptreal/ble/common` forwarded raw (the log text says 0x47, the code sends 0x72) |
| 0xA4 | 2 bytes | Wi-Fi status / set-wifi result. Also sent from `_on_wificonfig_event_callback` (0x9b028778), events 0 to 7 |
| 0xA5, 0xA6 | | factory-reset ack and reset status |
| 0xA8 | 0x24 bytes: hardware string, software string, Wi-Fi MAC | version reply. The service loop retries it once per second until it succeeds (fails if the MAC is all zero) |
| 0xAA | 8 bytes | time reply (date, time, zone) |
| 0xAB | | base-url reply |
| 0xAC | 1 byte | link state (0 = no link, 2 = Wi-Fi and cloud up, a value for Wi-Fi only). Re-sent 3 times at 500 ms spacing when it changes |
| 0xAD / 0xAE / 0xAF | `01 02` / `01` / `01` | replies to controller 0xCD / 0xCE / 0xCF |

### 1.5 Commands controller to Wi-Fi chip (observed handlers in `Govee_UartProtocol_Parse` 0x9b029c30)

| Cmd | Meaning and handler |
|---|---|
| 0xC0 | device info reply (UUID string to MAC conversion, device id, sku) |
| 0xC1 | full state: header (byte 0 = header length, byte 1 = report flag, then on/off, brightness, device type, R, G, B, colour temperature) followed by 20-byte frames. `uart_protocol_upload_dev_info` 0x9b029a18 caches the header (RAM struct at 0x1001e760) and publishes MQTT `status` |
| 0xC2 | brightness report `[flag, brightness]` |
| 0xC3 | colour report `[flag, R, G, B, CT high, CT low]` |
| 0x63, 0x64 | pt data to upload: split into 20-byte frames, base64, sent to the cloud as MQTT `ptReal` (`uart_protocol_update_pt` 0x9b029170, `uart_protocol_update_ble_pt` 0x9b02926c). 0x64 has an "upload busy" guard. Both ack the Wi-Fi 0x83 |
| 0x03 | payload becomes the base64 field `pt` of an HTTP post (`ble_uart_packHttpPt_base64` 0x9b028d20, up to 0xC00 bytes) |
| 0x6a, 0x6b, 0x6c, 0x6d | pt-url download / `ptUrl` upload plumbing (`update_wifi_pt` 0x9b0290cc, `FUN_9b029024`, `FUN_9b028f7c`) |
| 0xC4 | set Wi-Fi credentials: ssid length (up to 32), ssid, password length (up to 64), password, extra bytes, Matter network flag. Bad lengths answer 0xA4 with an error |
| 0xC5 | Wi-Fi config helper (`FUN_9b027918`, `FUN_9b0278dc`) |
| 0xC6 | factory reset |
| 0xC7 | set time zone / time (hours x 60 + minutes) |
| 0xC8 / 0xCA / 0xCB / 0xCC / 0xCD / 0xCE | get version (reply 0xA8) / get time (0xAA) / set base url (0xAB) / connection state (0xAC) / capability (0xAD) / (0xAE) |
| 0xCF | `uart_protocol_set_service`, versions 1 to 5 of a service-config record: server selection, wake-pin enable and pin id, wake delay, time-sync request flag, and capability flags for "multi-packet ptReal" (0x99) and "index mode" (0x8c). Reply 0xAF |
| 0xD0 | Matter BLE pt: N x 20-byte frames, `?` (0x3F) header, index byte (0 = first, 0xFF = last), 17 data bytes, XOR in byte 19. Reassembled in `Govee_UartProtocol_MatterPt_Parse` (0x9b0296c8). Used to hand Matter factory/commissioning data to this chip (see section 5) |
| 0xD1 | request for Matter info (`Govee_BleUart_ReqMatter` 0x9b02bb70): XOR checksum in the last payload byte; for `payload[1]=1`, `payload[2]` selects QR code (1), flags (2), manual pairing data (3), GID (4), Matter ID (5), QR manual data (6) or rotating ID (7). `payload[1]=3` asks for a function list. Reply fragments use 0x41 |
| 0xE2 | BLE pt for the cloud: published as `v1/ptreal/ble/common` JSON (cmd, sku, chip, gid, device, firmware versions, transaction `bt_<n>`, data) |
| 0xF1 | HTTP pt: `[type, path length (up to 0x40), path, u16 LE data length, data]` (`uart_protocol_update_pt_http` 0x9b02be6c) |
| 0x13, 0x4a | `FUN_9b0265c4`, `FUN_9b025024` (reply 0xDA), not needed for light control |

Unknown commands are logged as `cmd invaild from ble` and dropped.

### 1.6 How commands from the network and from Matter reach the controller

| Source | Path | Ack / limit |
|---|---|---|
| Cloud MQTT `ptReal` | `Govee_MqttResponse_Submsg` (0x9b024640) decodes the base64 frames. Up to 20 frames: 0x83 (or 0x8c in index mode). 21 frames or more and the controller advertises the capability: 0x99 in 400-byte chunks. Hard limit 200 frames per message | queued, waits for 0x63/0x64 ack (1 s per try, 3 tries, 3 s caller timeout) |
| Cloud MQTT `turn` / `brightness` / `colorwc` | 0x86 / 0x87 / 0x88. Accepted only for request type 1 or 2 | queued with ack |
| LAN `ptReal` | 0x83 sent directly with `SetPtNOWait`, then a 20 ms sleep | no ack, no retry |
| LAN `turn` / `brightness` / `colorwc` | 0x86 / 0x87 / 0x88 sent directly | no ack |
| LAN `razer` | 0x30 | no ack |
| BLE (controller's own radio) | does not pass through this chip, except 0x64 and 0xE2 uploads to the cloud | |
| Matter | see below | |

Status coming back: the controller pushes 0xC1 / 0xC2 / 0xC3 and 0x63 / 0x64. The Wi-Fi chip caches the header (on/off, brightness, RGB, colour temperature) and publishes it to MQTT and to Matter. The 20-byte frames inside 0xC1 and the 0x63/0x64 pt data go to the cloud as `ptReal`/`status`. They are not part of the LAN reply (section 3.3).

**Matter to controller mapping (observed, glue code at 0x9b098990 to 0x9b09a300):**

| Matter attribute | Conversion | UART command |
|---|---|---|
| OnOff | boolean | 0x86 `[0/1]`, queued with ack (thunk 0x9b023c30 to `FUN_9b02b104`) |
| LevelControl CurrentLevel (1 to 254) | `percent = round(level x 100 / 254)`, minimum 1 (0x9b09a0c8) | 0x87 `[1..100]` direct (thunk 0x9b023c34 to 0x9b02b174) |
| ColorControl, colour mode hue/saturation or XY | converted to sRGB (CIE xy matrix code at 0x9b0994e0, driven by `FUN_9b099f20`) | 0x88 `[R,G,B,0,0]` (thunk 0x9b023c38 to 0x9b02b298) |
| ColorControl, colour temperature (mireds) | kelvin = 1,000,000 / mired, clamped to 2000-9000 K; RGB from a 3-byte-per-100 K table at RAM 0x100017e0 | 0x88 `[R,G,B,kelvin high,kelvin low]` |
| Identify | time or effect | 0x43 (see 1.4) |

In the other direction the 1 s service loop compares the cached controller state (on/off, brightness, RGB, colour temperature) with what was last given to Matter and updates the Matter attributes (`FUN_9b09a270` on/off, `FUN_9b09a280` level, `FUN_9b09a298` colour).

**Observed:** Matter only invokes the whole-lamp commands 0x86 / 0x87 / 0x88, not the 20-byte `33 05 2c ...` zone commands (ripple, side ring, bottom). Its glue is wired to one light object (on/off at +4, level at +6/+7, RGB at +8..+10). **Inferred:** the stock lamp exposes a single light endpoint; the exact endpoint descriptor and which zones the controller changes for a global command are not established by that mapping.

### 1.7 Matter data over the same UART

**Observed:** the controller can deliver Matter provisioning records to this chip, and ask for pairing info. The Wi-Fi chip also has its own cloud certificate provisioning path (section 5). `Govee_UartProtocol_MatterCert_Write` (0x9b0293a8) writes provisioning data; `Govee_Uart_CheckCert` (0x9b0295d8) and `Govee_Uart_CheckGID` (0x9b02ba20) compare MD5 values. `FUN_9b02aba4` fragments the info replies: 12 payload bytes in the first fragment and up to 16 in each following fragment, with 10 ms gaps and a 500 ms pause after every five packets.

## 2. Pins and peripherals

| Peripheral | Pin or pin ID | Purpose and evidence |
|---|---|---|
| UART0 TX | PA14 (0x0E) | **Observed** `HAL_UserConsole_Init` (0x9b03162c), first serial pin argument. |
| UART0 RX | PA13 (0x0D) | **Observed** same call, second pin argument. |
| Wake GPIO, output | ID 0–7 selects `2, 3, 4, 7, 11, 17, 18, 19`, respectively | **Observed** table at VA 0x9b80e258; **inferred** Ameba names PA2, PA3, PA4, PA7, PA11, PA17, PA18, PA19. These are alternatives, not eight outputs. Actual pin not established. |
| Light PWM, ADC, I²C, general-purpose SPI | No application-level pin assignment found | **Observed** the Govee application calls its GPIO initializer (0x9b01e130) from `Govee_SystemService_SetWakeUp` (0x9b02c588); no other Govee application initializer for these peripherals was identified. This does not rule out SDK pin use for flash, radio or debug. |

**Observed:** controller command 0xCF configures services. `payload[7]` selects the settings format (versions 1–5); the wake enable and pin ID are at `[9]` and `[10]`, and later fields can set the wake delay. `Govee_SystemService_SetWakeUp` configures one output and idles it high. `Govee_UserConfig_Init` (0x9b02665c) loads the persisted settings: wake enabled at record offset +0x0C, pin ID at +0x10, delay at +0x15, controller time-sync flag at +0x16, multi-packet and indexed passthrough flags at +0x17/+0x18, and LAN enable at +0x3C.

**Inferred:** the controller owns LED drivers, segment effects and the lamp's button handling. No Realtek application assignment for a lamp button, LED output, controller reset, boot strap or power switch was identified. The Realtek chip owns Wi-Fi, cloud and Matter, and has Bluetooth functions of its own (section 6).

## 3. Local network API (UDP)

Source: `Govee_LanService_Init` (0x9b02cf68), `lan_udp_mcast_client_thread_func` (0x9b02cb20), `lan_udp_ucast_client_thread_func` (0x9b02cd44), unpack `Govee_LanJson_Unpack` (0x9b02d024), pack `Govee_LanJson_Pack` (0x9b02d460), dispatcher `lan_ucast_data_handle` (0x9b02c988). All observed.

### 3.1 Sockets and threads

| Item | Value |
|---|---|
| Multicast listener | joins `239.255.255.250`, port 4001, 256-byte receive buffer, 10 s receive timeout |
| Unicast listener | binds `0.0.0.0` port 4003, 1024-byte receive buffer (the datagram is cut at 1023 bytes), 10 s receive timeout |
| Replies | always sent to the sender's IP at port **4002** (the code overwrites the source port with 4002 for both listeners) |
| When it runs | only while Wi-Fi is up, the device is not in provisioning mode, and the "LAN control" flag is on (`FUN_9b0268b8`, config byte). If the flag goes off while razer mode is active the chip sends the exit-razer frame to the controller |
| Threads | 2 threads (stack 0x400 words, priority 3). One datagram is parsed and executed inline in the receive thread; the next datagram is not read before the handler returns |
| Authentication | none found. No key, token or account check on any LAN command. Observed (absence of code in the unpack and dispatch functions) |

### 3.2 Request envelope and commands

Every request is JSON `{"msg":{"cmd":"<name>","data":{...}}}`. Unknown names are logged `unknown cmd`. Observed commands:

| `cmd` | `data` fields | Action |
|---|---|---|
| `scan` | `account_topic` (string, up to 63 chars, stored) | sends the scan reply (3.3) |
| `status` | none | reply with state (3.3) |
| `online` | none | reply with empty data |
| `devStatus` | none | reply with state (3.3) |
| `turn` | `value` (0/1) | UART 0x86 direct |
| `brightness` | `value` (number, sent as one byte; the app range is 1-100) | UART 0x87 direct |
| `colorwc` | `color` {`r`,`g`,`b`}, `colorTemInKelvin` | UART 0x88 direct, 5 bytes R,G,B,kelvin high,kelvin low (byte order inferred) |
| `ptReal` | `command`: array of up to **200** base64 strings (each one 20-byte app frame) | UART 0x83 direct (`SetPtNOWait`), then a 20 ms sleep |
| `razer` | `pt`: one base64 string of raw razer bytes | UART 0x30 direct, no length limit other than the datagram |
| `package_test_sw` | `state` 1 / 0 | start / stop a packet-loss test (logs the drop ratio) |
| `package_test` | `count` | records the received index for the packet-loss test |

Note on the 1024-byte datagram limit: a base64 frame is 28 characters plus quotes and a comma, so one datagram holds about 30 frames. The 200-frame array limit cannot be reached over UDP. Inferred from the buffer size.

### 3.3 Replies

| Reply `cmd` | `data` fields |
|---|---|
| `scan` | `ip`, `device`, `sku`, `bleVersionHard`, `bleVersionSoft`, `wifiVersionHard`, `wifiVersionSoft` |
| `status` | `onOff`, `brightness`, `pt` (a base64 `BB 00 01 B3 00 09` default string, not live zone data) |
| `devStatus` | `onOff`, `brightness`, `color` {`r`,`g`,`b`}, `colorTemInKelvin` |
| `online` | empty |
| `turn`, `brightness`, `colorwc`, `ptReal`, `razer` | **no reply at all** |

**Observed:** `devStatus` is filled from the cached controller header only. **Zone or segment state (ripple, side ring, bottom, per-segment colours) cannot be read back over LAN.** `status.pt` is a fixed default string. In contrast, cloud `status`/`ptReal` can carry controller app frames from 0xC1/0x63/0x64, and the controller's own Bluetooth can report settings (see [app capture](govee-app.md)).

### 3.4 Rate limit and the reported ~150 ms drop

- **Observed:** no 150 ms timer or explicit LAN `ptReal` limiter. The receive task writes one 0x83 UART frame synchronously (`8 + 20 × N` bytes; about 35 ms on the wire for 20 frames at 115200), then sleeps 20 ms. With wake disabled that is roughly 22–56 ms of UART and handler time for 1–20 frames, before scheduler and socket overhead.
- **Observed:** the UDP socket can buffer the next datagram while the receive task is busy. The LAN path does not wait for the controller's UART acknowledgement, and emits no UDP acknowledgement.
- **Observed:** the cloud path is different: one acknowledged command at a time, with up to 1 s to hear back on each try.
- **Observed:** the 200 ms constant in `FUN_9b02c81c` is only the razer statistics counter ("set razer data timeout"); it does not drop data.
- **Inferred:** a busy controller or a full UDP receive queue can explain loss; neither is proven. If the controller enables 0xCF wake, its configured wait and the extra 50 ms are added per frame while holding the UART lock. For example, 45 ms of wake delay plus 50 ms of post-send delay, 35 ms on the wire and the 20 ms LAN sleep total about 150 ms. A UART capture including the wake line would separate these causes. The only limits proved on the Realtek side are the 1,024-byte datagram buffer and 200-frame parse cap.
- **Inferred from the code:** batching frames into one datagram lowers per-datagram overhead, up to the buffer limit. A controller-side cap could still be lower. `razer` is a separate one-way streaming path, not a delivery guarantee.

### 3.5 Razer streaming mode

`razer` data is forwarded unchanged to the controller as 0x30 (no ack, no reply). The chip only watches the pace: every LAN datagram re-arms a 60 s timer (`FUN_9b03e664(timer, 60)`), checked each time the 10 s receive timeout fires. When it has expired, or when LAN control is switched off, the chip sends the exit-razer frame `BB 00 01 B1 00 0B` (base64 `uwABsQAL`) to the controller on its own (observed in `FUN_9b02c894` and the unicast thread). The enable frame (`BB 00 01 B1 01 0A`) and the colour-data layout are controller matters and are not in this chip. [inference] for the enable frame bytes.

## 4. Cloud: MQTT, HTTPS and saved settings

### Broker, topics and messages

- **Observed:** dynamic registration POSTs JSON to `/bff-iot/device/v1/config/endpoint` over HTTPS (`IOT_DynReg_Device`, 0x9b039354). It uses the configured HTTPS base when supplied, otherwise the selected Govee device host. The response parser (0x9b039a24) requires `status: 200`, `data.subscribe.gdTopic`, `data.publish.accountTopic`, `data.certificate.certificatePem` and `data.certificate.privateKey`. It also reads `data.mqttAddress`, `mqttPort`, `urls.otaUrl`, `timeStamp` and `publish.gsTopic` when present, then saves settings.
- **Observed:** the MQTT thread (0x9b023298) uses the stored broker hostname or one of two AWS IoT hostnames selected by environment (strings at VA 0x9b80a56c and 0x9b80a59b). The Qcloud-named client (`IOT_MQTT_Construct`, 0x9b034254) is the MQTT library, not evidence that Tencent operates the broker. The TLS layer loads the registered client certificate and private key (`_mbedtls_client_init`, 0x9b0310a0); the built-in trust data are separate (`FUN_9b03d6e8` returns VA 0x9b814877 for HTTPS).
- **Observed:** subscribes to `gdTopic`; publishes app replies on `accountTopic`; `GA/` is recognized by the incoming dispatcher (0x9b024640). The connection uses `LWT/%s` for the last-will topic (0x9b023298); server reports use `gsTopic` or `RT/thing/server/<gdTopic>/data/report` (0x9b038a10). The BLE gateway report route includes `v1/gw-group/data-report` and raw BLE passthrough can use `v1/ptreal/ble/common`.
- **Observed:** JSON `{ "msg": { "cmd": ..., "type": ..., "transaction": ..., "accountTopic": ..., "redirectTopic": ..., "data": ... } }` is parsed by `Govee_MqttJson_Unpack` (0x9b025888); not every field is needed for every command. In `data`, `turn`/`brightness` read `val`, `colorwc` reads `color` (`r`, `g`, `b`) and `colorTemInKelvin`, and `ptReal`/`ptRedirect` read `command`, an array of base64 app frames. The dispatcher (0x9b024640) handles those plus `status`, `ptUrl`, `log_switch`, `dev_info`, `lan_switch`, `ptIotOp` and `v1/ptreal/ble/common`; `turn`/`brightness`/`colorwc` require type 1 or 2. Reply packing (0x9b025528) includes `cmd`, `type`, `transaction`, `state` and identity/version fields as applicable. The controller's 0xE2 report carries `cmd`, `sku`, `chip`, `gid`, `device`, firmware versions, `transaction` and `data`.
- **Observed:** `ptIotOp` (0x9b024598) handles XOR-checked app frames starting with `E3 01` (set the LAN flag from the next byte) or `EA 01` (query). The byte saved at 0x3AC000 +0x3C decides whether the LAN listeners act on packets; it is not authentication of individual UDP requests.

### HTTP routes

| Path | Purpose and evidence |
|---|---|
| `/bff-iot/device/v1/config/endpoint` | **Observed** dynamic broker and certificate registration (0x9b039354, 0x9b039a24). |
| `/bff-device/v1/device-info/gid` and `/confirm` | **Observed** GID request and confirmation (0x9b039830 and 0x9b039650; the second appends `/confirm` to the first path). |
| `/device/rest/deviceWifi/v1/setWifi` | **Observed** Wi-Fi registration notification (0x9b0390e8). |
| `/bff-device/v1/ota-cert` | **Observed** Matter certificate provisioning, not a firmware download (0x9b023c68). |
| `/device/v1/wifi/setting`, `/device/v1/push/alert`, `/device/v1/wifi/data` | **Observed** default paths at VA 0x9b80dc26, 0x9b80dc3e and 0x9b80dc54. Setting, alerts and data upload are the names implied by the strings; not every path was traced to a runtime caller. |
| `/device/rest/devices/v1/wifiCheckVersion` | **Observed** version check for the Govee updater (0x9b03b4c0; see section 7). |
| `dlog.govee.com`, `/dev-govee-device-logs` | **Observed** log destination (VA 0x9b810305, 0x9b813467; callers 0x9b03389c and 0x9b03a26c). |

### Flash fields used by the cloud client

**Observed:** `IOT_SYSCONFIG_Init` (0x9b0377ac) reads 0x1694 bytes from 0x3AD000. Offsets below are relative to that record. No values from an installed lamp are needed.

| Offset | Field and evidence |
|---|---|
| +0x000 / +0x021 | Wi-Fi SSID and password field (`SetWifiSSID` 0x9b037a8c, `SetWifiPasswd` 0x9b03898c). The password encryption path is AES-ECB with key material derived from device identifiers (`WifiPWDEnc`, 0x9b038704). |
| +0x084 / +0x098 | Time offset and HTTPS host environment (0x9b0379fc / 0x9b037960). |
| +0x09A / +0x0DA | `gdTopic` / `accountTopic` (0x9b037a74 / 0x9b037a7c). |
| +0x11A / +0x91A | `certificatePem` / `privateKey` (0x9b037aec / 0x9b037af4): registration copies PEM strings, up to 2,047 characters each. |
| +0x111A / +0x119C | `mqttAddress` / `mqttPort` (0x9b037be8 / 0x9b037c58). |
| +0x13E9 / +0x15F2 | `otaUrl` / `gsTopic` (0x9b037c84 / 0x9b038a10). |

**Observed:** the GID also has MD5-checked records at 0x3F7000 and backup 0x3FA000 (0x9b0377ac, 0x9b038268). `IOT_DEVCONFIG` at 0x3B2000 includes the controller BLE address used by provisioning. The stock HTTPS request builder `Govee_HttpJson_Pack` (0x9b02c00c) has signing material in firmware; a local light-control implementation does not need it.

**Inferred:** replacing the Realtek application with local-only firmware does not require emulating the Govee broker, registration, GID, credential formats, telemetry or log upload. Keeping the stock firmware and replacing its cloud *would* require endpoint trust, registration and matching topics/message behavior. No such replacement is needed for existing LAN light control.

## 5. Matter: provisioning, storage and OTA

**Observed:** `Govee_DeviceConfig_Init` (0x9b02861c) reads 0xF60 bytes at flash 0x3F8000 into RAM 0x1001d3d0. `FUN_9b028108` writes that record and tracks its MD5 in RAM to detect changes. The UART certificate comparison uses a separate calculated MD5 at RAM 0x1001d3bd (0x9b027e5c / 0x9b0286d0); it is not a field at that offset of the flash record.

| Flash record offset | Matter factory field |
|---|---|
| +0x000 / +0x004 / +0x008 / +0x00C | Record magic, setup discriminator, passcode and SPAKE2+ iteration count, stored in four-byte fields (setters 0x9b028354, 0x9b028390, 0x9b0283cc). |
| +0x010 / +0x090 | SPAKE2+ salt and verifier buffers (RAM pointers 0x1001d3e0 and 0x1001d460; setter/getter anchors in 0x9b02841c–0x9b028474). |
| +0x134 / +0x138 | Device Attestation Certificate (DAC) length and data, up to 0x400 bytes. |
| +0x538 / +0x53C | DAC public key length and data, up to 0x100 bytes. |
| +0x63C / +0x640 | DAC private key length and data, up to 0x100 bytes (`DacPriKey_Get`, 0x9b028268). |
| +0x740 / +0x744 | Product Attestation Intermediate certificate length and data, up to 0x400 bytes. |
| +0xB44 / +0xB48 | Certification declaration length and data, up to 0x400 bytes. |
| +0xF58 / +0xF5C | Secondary magic and Matter product ID. |

**Observed:** controller UART 0xD0 can deliver provisioned fields as type / 16-bit little-endian length / value records (0x9b029854, 0x9b0293a8). Certificate/key fields arrive as hex and are decoded before save. There is a second provisioning path via `/bff-device/v1/ota-cert` (0x9b023c68, parser 0x9b039e74); response fields include `qrCode`, `pinCode`, `iterationCount`, `manualCode`, `dacCert`, `dacPrivateKey`, `dacPublicKey`, `paiCert` and `cdCert`. The 1 s service loop can reboot after certificate provisioning when the lamp is off (0x9b026210).

**Observed:** Matter has persistent namespaces `chip-factory`, `chip-config` and `chip-counters` (VA 0x9b810b1a and the namespace/accessors around 0x9b0bb320). DCT is Realtek's flash key/value store: `matter_kvs1_%d` / `matter_kvs2_%d` at VA 0x9b81561e / 0x9b81566f. Matter also mounts a littlefs volume at 0x3B6000; the `lfs_mount2` message is a retry after formatting the *same* volume (`FUN_9b03fa24`, config at RAM 0x10000720). The DCT erase spans are listed in section 7. The Govee `IOT_MATTERCONFIG` record at 0x3DB000 is independently observed and falls inside the DCT1 *erase span*. That span does not prove exclusive DCT1 ownership or that the record survives that erase. Exact per-key physical sector addresses need a flash read.

**Observed:** Matter's native OTA requestor is separate from Govee's version-check client. References to `DefaultOTARequestor.cpp` and `BDXDownloader.cpp` (VA 0x9b824c30, 0x9b825a48) identify provider announcements and Matter's bulk data transfer. The Ameba image processor consumes the Matter OTA header (0x9b0bf210), stages the Realtek header and writes payload in flash sectors (0x9b0bf2b0, 0x9b03fdf0). It gets the destination from the same other-slot helper as Govee OTA (0x9b03fd7c → 0x9b01e6f4), commits the header via the same Realtek writer (0x9b03ff40 → 0x9b0084dc), and schedules a reboot (0x9b0bf1a4). Abort erases 0x1AC000 bytes from that destination (0x9b03fd0c); that is the Matter cleanup length, **not proof of the physical slot size**.

## 6. Bluetooth hardware and proxy feasibility

- **Observed:** there are two Bluetooth roles on the Realtek side in addition to the Freqchip's separate app radio. The `ble_matter_adapter` tasks (0x9b003114, 0x9b00327c, multi-advertising init 0x9b003848) advertise and handle connections for Matter commissioning. `Govee_BleScan_Start` (0x9b030178) starts a local central scanner; the BLE sensor gateway has filtering/whitelist configuration (`Govee_GatewayConfig`, 0x9b02f244), readings and a cloud report route.
- **Observed:** `ptIotOp` starts that scanner after setting the LAN flag off, and invokes the stop path after setting it on (0x9b024598). **Inferred:** these features are gated against each other in that configuration path; the reason, and whether every startup path behaves the same way, are not proven.
- **Observed:** Realtek-side GATT/configuration handlers include `ble_msg_receive_mult_package` (0x9b036fac) and device-info handlers around 0x9b036f40. BLE provisioning code includes AES-ECB routines (diagnostic at VA 0x9b812405). `hci_uart_rx_disable` and related strings (VA 0x9b8048de) belong to the Realtek BLE stack's host/controller transport; they are not evidence that the Freqchip control UART is an HCI port.
- **Inferred:** the Realtek radio and central scanner make scanning feasible in principle. They do not provide an ESPHome Bluetooth proxy: ESPHome's existing `bluetooth_proxy` targets ESP32. Realtek would need an Ameba BLE integration exposing scan events and, for an active proxy, connections, GATT reads/writes and notifications over the ESPHome API. Wi-Fi coexistence, connection capacity and the supported stack in a replacement build must be measured.

## 7. Firmware image, flash map and update path

### 7.1 Image layout (observed)

| Item | Value |
|---|---|
| File size | 1,543,940 B (0x178F04) |
| Govee version / serial in header | SW 1.06.24, serial 10624 (0x2980 at file 0xF4) |
| Sub-image 0 (RAM image) | file 0xE0 hdr, payload 0x220..0x5260, loads at VA 0x10000480, len 0x5040, type 0x02 |
| Sub-image 1 (XIP code: Realtek SDK, Wi-Fi, Matter, Govee app) | file 0x8000 hdr, payload 0x8140..0x12E960, maps to VA 0x9B000000 + (file − 0x8000), type 0x08, signature string `AmebaZIIRTL8710C` |
| Sub-image 2 (XIP read-only data: strings, certificates, tables) | file 0x130000 hdr, payload 0x130140..0x178EC0, maps to VA 0x9B800000 + (file − 0x130000), type 0x08 |
| Image tail | 32 B of 0x87 padding at file 0x178EE0 + 4-byte sum32 at 0x178F00 (36 B), same scheme as the heater |
| Hash check | per-sub-image HMAC-SHA256 passes with the public default Realtek key (`prepare_esphome_ota.py` reports all three OK) |
| Does it fit the heater's slot? | No. The heater slot is 0xE0000 (917,504 B); this image is 626,436 B larger |

Source: `python3 tools/prepare_esphome_ota.py` output on this image, plus header fields read with `od`.

### 7.2 Physical flash map

**Inferred, high confidence:** nominal flash size is **4 MiB**. Observed records reach 0x3FA000, which rules out a 2 MiB part. Addresses below are flash offsets, with an exclusive end wherever given.

| Offset or span | Size | Use and evidence |
|---|---:|---|
| 0x000000–0x00C000 | 0x00C000 | **Inferred:** reserved low flash/boot area; the Govee updater refuses addresses below 0xC000. The generic AmebaZ2 map has a partition table at 0, system data at 0x1000, calibration at 0x2000 and boot code at 0x4000; the H60B0 boot area itself is absent from this OTA file. |
| 0x00C000–0x3AC000 | 0x3A0000 | **Observed** the Govee updater allows writes only within this window and caps a complete image at 0x1D0000 bytes (0x9b0322bc, 0x9b0323dc). **Inferred** if slots are equal and fill the window: OTA1 at **0x00C000**, OTA2 at **0x1DC000**, each **0x1D0000**. The application actually reads both slot offsets from the boot ROM (below); they are not hard-coded here. |
| 0x3AC000 | 0x5C record | **Observed** `Govee_UserConfig`, wake and LAN flags (0x9b02665c). |
| 0x3AD000 | 0x1694 record | **Observed** `IOT_SYSCONFIG`, Wi-Fi and cloud settings (0x9b0377ac). Ends in the sector starting at 0x3AE000. |
| 0x3AF000 | 0x1000 sector | **Observed** saved logs (`FUN_9b03a6a0` scans until erased bytes, `FUN_9b03a980` reads the used part). |
| 0x3B0000 | 0x90 record | **Observed** `Govee_DstConfig`, time zone/DST settings (0x9b02740c). |
| 0x3B1000 | 0x9C record | **Observed** `Govee_GatewayConfig`, BLE sensor gateway (0x9b02f244). |
| 0x3B2000 | 0x72 record | **Observed** `IOT_DEVCONFIG`, device metadata (0x9b038fac). |
| 0x3B3000–0x3B6000 | 0x3000 | No use established from the application image; not established as free. |
| 0x3B6000–0x3C6000 | 0x10000 | **Observed** Matter littlefs, 16 × 0x1000 blocks (config at RAM 0x10000720, program callback 0x9b01f078). |
| 0x3C6000–0x3E0000 | 0x1A000 | **Observed** DCT1 reset erase span (`FUN_9b03eab0`), `matter_kvs1_%d` (`FUN_9b03f47c`). |
| 0x3DB000 | 0xC4 record | **Observed** `IOT_MATTERCONFIG` (`FUN_9b039038`), within the DCT1 erase span. |
| 0x3E0000–0x3E2000 | 0x2000 | Not covered by the two DCT erase loops; use not established. |
| 0x3E2000–0x3F6000 | 0x14000 | **Observed** DCT2 reset erase span (0x9b03eab0), `matter_kvs2_%d` (0x9b03f47c). |
| 0x3F6000–0x3F7000 | 0x1000 | Use not established. |
| 0x3F7000 | 0x88 record | **Observed** GidV2 (`FUN_9b0377ac`). |
| 0x3F8000 | 0xF60 record | **Observed** Matter factory data (`Govee_DeviceConfig_Init`, 0x9b02861c); section 5. |
| 0x3F9000–0x3FA000 | 0x1000 | Use not established. |
| 0x3FA000 | 0x88 record | **Observed** GID backup (0x9b038268). |
| 0x3FB000–0x400000 | 0x5000 | Use not established. |

### 7.3 Govee updater: download, validation and boot

1. **Observed — version check:** `_ota_check_version_task` (0x9b03b4c0) waits for Wi-Fi. It POSTs to `wifiCheckVersion` or a stored HTTPS `otaUrl`; the factory path is separate and uses HTTP. The JSON includes `chip`, `sku`, `wifiVersionHard`, `wifiVersionSoft`, `bleVersionHard`, `bleVersionSoft`, `device`, `timezoneID`, `yearDST`, `supportDST`, `matterid` and `gid`. A successful response supplies `checkVersion` with `needUpdate`, `versionSoft`, `downloadUrl`, `md5` and `size` (0x9b03a9fc, 0x9b03bccc). The app starts when `needUpdate` is `true` and `size` fits; no local higher-version comparison was found there.
2. **Observed — download:** `process_ota` (0x9b027924) erases the destination in 4 KiB sectors (`HAL_Ota_EraseUpdateRegion`, 0x9b03b264 → 0x9b008460) and streams the file via HTTP(S) with a byte-range request (0x9b03ae8c, format at VA 0x9b813c45). The fetcher hashes downloaded bytes before flash staging (0x9b03afc4). It can resume at the saved byte count; a change of remote version resets progress (0x9b027924). `HAL_Ota_SavaData` (0x9b03b290) writes at the inactive slot plus the byte count. The first 32 bytes are held back from flash until validation succeeds.
3. **Observed — validation:** received byte count is tracked against `size`, the final four bytes carry the little-endian additive checksum, and flash read-back is summed without those four or the held-back 32 header bytes. The same 32 header bytes are subtracted from the expected sum (`HAL_Ota_DoChecksum`, 0x9b03b2f0). The MD5 comparison expects a 16-character field and compares it to positions 8–23 of the 32-character computed MD5 (disassembly at 0x9b03b1e2–0x9b03b218); it does not compare all 32 characters. The 32 × `0x87` pad was observed in this file, not checked separately by this updater.
4. **Observed — commit and reboot:** `HAL_Ota_UpdateSignature` (0x9b03b2c4 → 0x9b0084dc) writes the held-back 32 bytes in two halves, the first half last. This is a header commit, not cryptographic signing on the lamp. The Govee service waits for lamp-off before rebooting (0x9b026210). `HAL_Ota_GetUpdateAddr` (0x9b0323a8) uses `sys_update_ota_prepare_addr` (0x9b01e6f4); the ROM boot-info accessor (0x9b0dce00 → ROM table 0x770+0x14) supplies slot offsets at struct +4/+8, serials at +0x0C/+0x10 and active index at +0x16. Index 1 writes slot 2; index 2 writes slot 1. `HAL_Ota_GetSWVersion` formats the running slot's serial as the software version (0x9b0322f0).

**Inferred:** serials matter to boot selection as on other AmebaZ2 images, but the precise priority rule, failure fallback and any fused minimum version live below this application. The stock file authenticates with the public default Realtek HMAC key. That shows the file's format, **not** the installed lamp's secure-boot or encryption settings. No separate anti-rollback test was found in the application download path. Neither an enabled/disabled secure-boot fuse nor flash encryption can be concluded from this file alone.

### 7.4 Replacement and the controller's own update

- **Observed:** LibreTiny has [`generic-rtl8720cm-4mb-1712k`](https://docs.libretiny.eu/boards/generic-rtl8720cm-4mb-1712k/). It uses OTA1 0x010000, OTA2 0x1BC000, slots of 0x1AC000, and key/value storage from 0x3F8000. That storage address would overlap the stock Matter factory data; the board definition is **not** a drop-in H60B0 flash map. The repo's `prepare_esphome_ota.py` reports this stock image too large because it has the heater's 0xE0000 limit, not because the H60B0 updater rejects it.
- **Inferred:** a board-specific LibreTiny build is plausible if the actual slot addresses, storage placement, boot image format and serial ordering are matched. The same default-key hash and Govee checksum scheme are promising, not proof a custom image boots. An accepted HTTP download is not the same as a recoverable boot. Read the partition metadata and make a recoverable backup before testing installation; do not write the inferred map to a lamp.
- **Observed:** `ptUrl` routes through `Govee_BigDataTransmissionService` (0x9b02ecb4 / 0x9b02ebcc, work loop 0x9b02e948). Its URL/download helpers (0x9b02e704, 0x9b02e338, 0x9b02e3f8) fetch data and forward it over the 0x8A–0x8D controller channel, with controller acknowledgements 0x6A–0x6D. This is a large-data transport, **not evidence of a controller flash or bootloader-update routine** on the Realtek. The [app capture](govee-app.md) independently shows a byte-for-byte controller update directly over the Freqchip's Bluetooth OTA service. No need to reproduce that path in the Realtek lamp-control component.

## 8. Verdict and open questions

**Inferred:** the lowest-risk local option is to keep stock firmware and use LAN `ptReal` for writing zone settings and the controller's Bluetooth for settings the LAN cannot read. A complete ESPHome replacement is feasible in principle, but the boot map and controller wake behavior are still unverified. Replacing the stock Realtek image removes Matter, Govee cloud/app-over-cloud behavior and the Realtek sensor gateway unless separately rebuilt. It does not replace the controller's own firmware or Bluetooth radio.

**Inferred from sections 1–3:** an ESPHome external component would implement:

1. UART0 at 115200 8N1, the `55 01` frame format with four-byte length and sum8, receive timeout/stream parsing, and one acknowledged request at a time. Honor wake configuration from 0xCF and reply 0xAF.
2. Whole-lamp on/off, level and colour via 0x86/0x87/0x88; pass existing 20-byte zone frames through 0x83, and streaming effects through 0x30 if needed. Handle 0x63/0x64 acknowledgements; support indexed/multi-packet mode if the controller advertises it and the component exposes batch transfers.
3. Query device info/status with 0x81/0x82, parse 0xC0 and 0xC1/0xC2/0xC3, and use the controller's updates as the state source. Send Wi-Fi/link status and version (`0xA4`, `0xAC`, `0xA8`); answer time requests with 0xAA and send periodic clock sync via 0x23 only when requested. Do not invent zone read-back when the controller only provided a global state.

### Open questions / needs hardware

- **Unverified:** actual active and alternate slot offsets, boot priorities/fuses and recovery route. Read a known-good unit's flash and boot report before attempting an install.
- **Unverified:** actual 0xCF wake enable, pin and delay, boot handshake and controller-side `ptReal` burst limit. Record UDP arrival, UART bytes, wake and controller response on the same timeline.
- **Unverified:** which physical zones the controller changes for global commands and which reported 20-byte frames carry live state for each zone. Stock Matter's glue only exposes global controls; the actual endpoint descriptor has not been checked on a commissioned lamp.
- **Unverified:** sector ownership at 0x3DB000, and which provisioning/fabric state survives each stock reset. Keep those areas untouched.
- **Unverified:** Realtek BLE scan and GATT capacity while receiving sustained Wi-Fi traffic. Confirm radio coexistence and SDK support before promising a proxy.
