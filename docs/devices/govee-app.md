# Govee Home 7.8.10: H60B0 Uplighter and H6072 Lyra

**Observed:** The Android capture shows an encrypted Bluetooth link for the H60B0 and a plain Bluetooth link for the H6072. The entire H60B0 controller update decodes to the exact 338,444-byte file saved by the app. The H60B0 also returns a batch of live settings over Bluetooth; it does not have to rely on the app remembering the last command.

**Evidence:** `bt/btsnoop_hci_261214_190056.log` (Bluetooth HCI connections 3 and 9 for H60B0, 5 for H6072; confirmed by firmware version replies), `net.pcap`, `logcat.txt`, Android 7.8.10 APKs, and relevant files under `app_data_after.tgz`. These owner captures are private; the examples below omit identifiers and credentials. External observations are attributed to their source and were not repeated on the lamps. **Observed** means recorded in one of these sources; **inferred** means the interpretation or model support still needs checking.

**Scope update (2026-12-15):** the initial package was packed, but selected runtime classes were subsequently available. See the [H6095 study](h6095.md) and [controller comparison](custom-controller-firmware.md) for findings based on those classes. References below to missing code describe gaps in the particular capture, not a need to collect the whole app again.

## 1. Bluetooth transport and updater

### GATT and encryption

**Observed —** attribute discovery and traffic in the HCI capture:

| Purpose | Service / characteristic UUID | Attribute value handle |
| --- | --- | --- |
| Lamp control service, both models | `00010203-0405-0607-0809-0a0b0c0d1910` | Service starts at `0x000e` |
| Control replies, lamp to app | `00010203-0405-0607-0809-0a0b0c0d2b10` | `0x0010`, read + notify |
| Commands, app to lamp | `00010203-0405-0607-0809-0a0b0c0d2b11` | `0x0014`, app uses ATT Write Command (`0x52`) |
| H60B0 OTA service | `02f00000-0000-0000-0000-00000000fe00` | Service starts at `0x0017` |
| H60B0 OTA version information | `02f00000-0000-0000-0000-00000000ff03` | `0x0019`, read |
| H60B0 OTA replies | `02f00000-0000-0000-0000-00000000ff02` | `0x001b`, read + notify |
| H60B0 OTA read characteristic | `02f00000-0000-0000-0000-00000000ff00` | `0x001f`, read |
| H60B0 OTA commands and blocks | `02f00000-0000-0000-0000-00000000ff01` | `0x0021`, write / write without response |

**Observed —** the tablet offered an ATT MTU of 517 bytes; the H60B0 replied with 512, and the H6072 with 247. Use UUID discovery rather than assuming attribute numbers carry over to other firmware. The OTA service UUIDs match the [Freqchip FR801xH SDK, `ota_service.h`](https://github.com/qdfreqchip/FR801xH-SDK/blob/master/components/ble/profiles/ble_ota/ota_service.h); the app's OTA message layout differs from that SDK's example.

**Observed —** the H60B0 frames match [Govee Toolkit's `Codec::apply`, `schedule`, and `session_seed`](https://github.com/damient/govee-toolkit/blob/main/packages/rust/src/ble/encode.rs). For each write or notification value, encrypt each whole 16-byte block with AES-128-ECB and XOR the remaining bytes with the beginning of an RC4 stream using the same 16-byte key. Both stages restart at each attribute value. For regular control traffic, build the 20-byte plaintext first (zero padding; byte 19 is XOR of bytes 0–18), then encode all 20 bytes. The four bytes after the AES block are encrypted payload and checksum, not a separate authentication tag. OTA messages use the same cipher but do not add the 20-byte control checksum.

| Step | Observed plaintext | Key in use |
| --- | --- | --- |
| 1 | App sends `e7 01` plus filler/checksum; lamp replies `e7 01`. Reply bytes 2 through 17 (zero-based) are the 16-byte session key. | Shared bootstrap key, identified by `q()` in Govee Toolkit's `encode.rs` |
| 2 | App sends `e7 02` plus filler/checksum; lamp acknowledges `e7 02`. The full reply is not an echo of the request in this capture. | Bootstrap key, both directions |
| 3 | Normal control values and the OTA service's reads from the notify channel and writes. | Session key directly; no extra hash or mixing step |

**Observed —** all four handshake frames per H60B0 connection and all 66 following control values across both connections pass the plaintext XOR check. The capture covers the H60B0 controller hardware `3.05.01` firmware update `1.00.12` → `1.00.15`; the H6072 on hardware `3.02.00`, controller `2.04.10`, used the same control characteristics with plain checksummed frames and no `e7` exchange. In `files/global/common.preferences_pb`, `global_common_KEY_BLE_ENCRYPT_SUPPORT_CONFIG` contains an empty `encSkuList` despite the observed H60B0 encryption. **Inferred:** this list alone cannot select the codec. Govee Toolkit documents an advertisement flag (`0x40`); its position and applicability to both lamps still need verifying. The capture does not establish a version threshold or all affected SKUs.

### H60B0 OTA sequence, decrypted

**Observed —** HCI connection 9, after enabling notifications on the OTA service. Values below exclude the Bluetooth protocol header. `LE` means least-significant byte first.

| Phase | App write at `0x0021` | Lamp notification at `0x001b` | Meaning and limits |
| --- | --- | --- | --- |
| Prepare | `03 09 00 0c 2a 05 00` | `00 03 04 00 00 30 05 00` | **Observed:** request ends in image size `0x00052a0c` (338,444); response ends in `0x00053000`, the same size rounded up to 4,096 bytes. **Inferred:** prepare/erase the destination. |
| Begin | `04 09 00 0c 2a 05 00` | `00 04 00 00` | **Observed:** repeats the size, then begins streaming. **Inferred:** declare/start the image. |
| Stream | `seq:u16 LE` followed by 220 image bytes | `02 0b 00 00` after every tenth full block (153 times) | **Observed:** sequence 1–1,538; each value is 222 bytes; roughly 13–15 ms between writes. **Inferred:** periodic transfer marker; `02` does not imply a failed update. |
| End of image / check | `f0 ff` followed by the last 84 bytes | `00 05 06 00 00 28 05 00 b8 01` | **Observed:** final value is 86 bytes; reply decodes as result `00`, operation `05`, six bytes of data (`0x00052800`, `0x01b8` in LE). **Inferred:** transfer completion/check report; no separate check request or transmitted hash was seen. |
| Finish | `09` | `00 09 00 00` | **Observed:** final command and result. **Inferred:** finish/reboot, consistent with `OTA_CMD_REBOOT` in [Freqchip `ota.h`](https://github.com/qdfreqchip/FR801xH-SDK/blob/master/components/ble/profiles/ble_ota/ota.h). |

**Observed —** the app sends `09` about 11 ms after the final image write, before either the `05` or `09` notification arrives. A client should not wait for the `05` notification before sending `09` based on this trace.

**Observed —** stripping each two-byte block prefix and concatenating the 1,539 decoded payloads yields a byte-for-byte match to `GoveeHomeHard_H60B0_3.05.01_1.00.15` (SHA-256 `39fdc8b3edd8a24445b90a910e5d44062ffb4ec1231ae8274d848a01ce8e1234`). Other OTA versions and transfer retries are not verified.

## 2. Lamp commands and state readback

**Observed —** the project brief records independently tested H60B0 LAN `ptReal` writes below. Each prefix is padded to 19 bytes and given a final XOR checksum, then base64-encoded. BLE uses the binary value instead; H60B0's observed BLE transport requires encryption. **Inferred:** identical plaintext commands may work over the other transports; a LAN write by itself does not prove the BLE/cloud acknowledgement format.

| Feature | Bytes or request | Evidence and transport |
| --- | --- | --- |
| Whole-lamp power, RGB/white, brightness | `turn` with `value: 0/1`; `colorwc` with RGB and `colorTemInKelvin`; `brightness` with `value: 1..100` | **Observed —** [Govee LAN API](https://app-h5.govee.com/user-manual/wlan-guide); generic raw forms `33 01 <0/1>` and `33 04 <level>` are in [Govee Toolkit, BLE §2](https://github.com/damient/govee-toolkit/blob/main/docs/protocol/ble.md), not seen as writes in these two sessions. |
| H60B0 zone on/off | `33 30 <zone 1..3> <01/00>` | **Observed —** LAN test in project brief. `1` ripple, `2` side, `3` bottom. |
| H60B0 ripple colour / brightness / motor speed | `33 05 2c 01 01 <R G B> <K:u16>`; `33 05 2c 01 02 <1..100>`; `33 05 2c 01 03 <0..100>` | **Observed —** LAN tests in brief; the app writes the same colour and speed frames over BLE (looks capture, below), speed as plain 0–100 (`28` = 40, `64` = 100). The lamp reports speed back in `aa 05`. **Inferred:** Kelvin uses big-endian. |
| H60B0 side colour / brightness | `33 05 2c 02 01 <R G B> <K:u16> <mask:u8>`; `33 05 2c 02 02 <1..100> <mask>`; per-segment `33 05 2c 05 03 <group 1..3> <colours>` and `33 05 2c 05 02 <8 brightness bytes> <01>` | **Observed —** LAN tests in brief; BLE looks capture below proves the one-byte mask: bit *i* is segment slot *i* (bit 0 = top, bit 1 = 2nd clockwise from top), confirmed by the following `aa a5` readback. The per-segment frames come from the snapshot burst. |
| H60B0 bottom white / brightness | `33 05 2c 03 01 <K:u16>`; `33 05 2c 03 02 <1..100>` | **Observed —** LAN tests in brief. **Inferred:** Kelvin uses big-endian, as above. |
| H6072 colour and segments | Plain `33 05 15 01 <R G B> <K:u16 BE> <three white bytes> <mask:u8> 00..`; brightness `33 05 15 02 <level> <mask>` is a family format candidate | **Observed —** the looks capture below: the app wrote `33 05 15 01 ff 00 00 00 00 00 00 00 40` (red) and was acked `33 05 00`; byte 12 is the segment mask. `aa 05 01` returned mode `15 01`. **Inferred:** brightness frame not seen. |
| Colour temperature limits | H60B0: `2700–6500 K`; H6072: `2000–9000 K` | **Observed externally —** published [Developer API capability captures, H60B0 and H6072](https://github.com/lasswellt/govee-homeassistant/blob/main/docs/device-catalog.md). Not a per-zone BLE limit; one H60B0 batch reported `5000 K` values. |
| Scenes and DIY | `a3 <part> <17 data bytes>` stream (last part `ff`) followed by `33 05 04 <scene code LE> 01`; family DIY writes use an `a1` stream and `33 05 0a` | **Observed —** H6072 "Snow effect" DIY in the looks capture below (5 `a3` parts + `33 05 04 92 01`), same selector as the cached `aiConfig.exampleEffect` templates; family DIY in [hobbyquaker/govee2mqtt §2.3](https://github.com/hobbyquaker/govee2mqtt/blob/master/ROADMAP.md#23-ptreal--the-raw-packet-format-ble-att-values-sent-over-the-lan). Effect-program bytes are not decoded; H60B0 scene prefix unverified. |
| Music and snapshots | Account API advertises `musicMode` and `snapshot` on both models; family music commands include `33 05 13` | **Observed —** a snapshot is applied as a burst of ordinary commands (looks capture below). Music: [Developer API capability captures](https://github.com/lasswellt/govee-homeassistant/blob/main/docs/device-catalog.md) and [Govee Toolkit, BLE §2](https://github.com/damient/govee-toolkit/blob/main/docs/protocol/ble.md); music payloads not seen. |
| Clock / settings | `33 09 ...` and `33 09` reply; settings screens `H60B0SettingAc` and `SettingAcH6072` | **Observed —** both BLE sessions and `logcat.txt`. **Inferred:** the set payload is clock setup (compare [Govee Toolkit, BLE §2](https://github.com/damient/govee-toolkit/blob/main/docs/protocol/ble.md)); not evidence of timer programming or its storage. |
| Timers, sleep/wake-up, gradual on/off, power-on memory, do-not-disturb | Exact setters and acknowledgement formats not established | **Observed —** H6072 emits `aa 11` and `aa 12` status replies; H60B0 includes `11` and `12` records in its batch. **Inferred:** these are scheduling-related candidates, not a verified mapping for each settings screen. |
| Device name and other settings | `deviceName` in the device list; settings UI observed | **Observed —** app settings activities in `logcat.txt` and [wez/govee2mqtt `get_device_list`](https://github.com/wez/govee2mqtt/blob/main/src/undoc_api.rs). Neither a BLE rename command nor a write endpoint was tested. |

**Observed externally —** [the H60B0 integration's field notes](https://github.com/lasswellt/govee-homeassistant/blob/main/docs/govee-protocol-reference.md#98-per-sku-workarounds-in-the-integration) report that speed `0` stops the ripple lens, and that the ripple and bottom lights cannot be active together; the side ring works with either. The cloud toggle state is blank in those notes. **Inferred:** present top/bottom as mutually exclusive in a replacement UI; do not infer which is active from the cloud's last requested state alone.

### Looks capture: snapshot, ripple speed, segments, DIY (observed over BLE)

**Observed —** one capture of the app applying saved looks to each lamp; every frame below is a decoded 20-byte value that passes the XOR check. Acks: each write is answered by a notification of the same type with zero data (`33 05 00`, `33 30 00`, `33 04 00`, and `a3 02 00` after the last `a3` part).

| Action | Frames written | Reading |
| --- | --- | --- |
| H60B0 snapshot (one tap) | 12 frames in about 0.2 s: `33 04 <57>`; `33 30 03 00`, `33 30 01 01`, `33 30 02 01`; `33 05 2c 01 03 28`; `33 05 2c 03 01 0a 8c`; `33 05 2c 03 02 64`; `33 05 2c 05 03 01/02 <4 × R G B>` and `03 <R G B>`; `33 05 2c 05 02 <8 × brightness> 01`; `33 05 2c 01 01 <R G B> 0a 8c` | **Several commands, not one effect:** master brightness, zones (bottom off, ripple and side on), ripple speed, bottom white, nine colour slots, nine brightness values, ripple colour. Slots 0–7 are the side segments; slot 8 is a ninth entry. The lamp reads the same values back in `aa 05` and `aa a5 01..03` (slot record `[brightness %, R, G, B]`). The lamp also pushes `ee 20 <brightness>` and `ee 30 01 <state>` events; their meaning is not decoded. |
| H60B0 ripple speed 40 → 100 | `33 05 2c 01 03 64` | One frame, value is the speed 0–100. `aa 05` returns `2c <ripple K:u16> <ripple speed> <bottom K:u16> <bottom brightness>`. |
| H60B0 one side segment red | `33 05 2c 02 01 ff 00 00 00 00 02` | One frame; mask `0x02` turned slot 1 red in the next `aa a5 01` readback while the other slots kept their snapshot colour and 52 % brightness. |
| H6072 DIY "Snow effect" | `a3 00 …`, `a3 01 …`, `a3 02 …`, `a3 03 …`, `a3 ff …` (five 17-byte parts = 85 bytes: `01 <parts=5> 02` then 82 opaque effect bytes), then `33 05 04 92 01` | **One effect:** stream plus selector (six frames, written within 7 ms). The bytes after `01 05 02` are the app's compiled effect program and are not decoded. |
| H6072 segment 2 from top red | `33 05 15 01 ff 00 00 00 00 00 00 00 40` | One frame per colour change; mask `0x40` for the second of eight visible segments. **Inferred:** the mask is MSB-first from the top (bit 7 = top), opposite to the H60B0; only one value was seen and no readback followed, so confirm with a top-segment write. Readback slots (`aa a5 01..03`) hold eight light-green slots plus a ninth `33 64 64 64`. |

### H60B0 batch read

**Observed —** after `33 09`, the app sends `ac 03 04 41 a5 42 2c` (plus padding and checksum). The reply contains eleven `ac <part> <17 data bytes> <xor>` frames, numbered `00` through `09` and `ff`. After concatenating the data, this capture begins `0b 00 10 03 00`; at offset 5 it parses as `<tag> <length> <value>` records. `0b` equals the fragment count in this sample. Do not hardcode the prefix or count for other requests until tested.

| Decoded item | Evidence | Interpretation |
| --- | --- | --- |
| `01 01 00`, `04 01 64` | **Observed —** tags `01` and `04` hold one byte each | **Inferred** from family `aa 01` / `aa 04`: power off and 100% global brightness. |
| `05 07 2c 13 88 28 13 88 64` | **Observed —** 7-byte current-mode record | **Inferred:** `2c` custom zone mode; `13 88` is big-endian 5000 K, and `28` and `64` look like percentage values. Do not assign each field to a slider yet. |
| `a5 11 <group> <four 4-byte records>` | **Observed —** groups `01`, `02`, `03`, each with 16 data bytes after the group. Groups 1–2 contain repeated `[64 ff e7 cc]`; group 3 has one populated record and zero padding. | **Inferred:** groups contain `[brightness, R, G, B]`. Eight populated records in groups 1–2 are consistent with eight side segments; the extra record's mapping is not verified. |
| `41 02 ...`, `42 07 00 13 88 28 13 88 64` | **Observed —** tag lengths 2 and 7 | **Inferred:** additional zone state; the exact toggle and speed mapping is open. |
| `07`, `11`, `12`, `23` | **Observed —** present in the same response | **Inferred:** version/identity and settings-related data. Individual field meanings beyond the version are not established. |

**Observed —** separate requests `ab 01 02`, `ab 01 04`, `ab 01 05` also received indexed `ab` replies. These are not needed for the basic UI state table. The latter replies contain opaque device/account-specific data and are not included here. `aa 00` returned an exact echo.

### H6072 individual reads

**Observed —** plain GATT on connection 5. Every listed response uses the request prefix, padded to 19 bytes plus a checksum. The segment colours are example values from the capture, not default settings.

| Request | Reply prefix and data | Meaning |
| --- | --- | --- |
| `aa 01`; `aa 04` | `aa 01 00`; `aa 04 28` | **Observed:** bytes; **inferred** using family definitions: off, 40% brightness. |
| `aa 05 01` | `aa 05 15 01` | **Observed:** current colour mode matches the segmented family identifier. |
| `aa 06`; `aa 07 03`; `aa 21`; `aa 20` | ASCII `2.04.10`; `03` + `3.02.00`; `2.06.02`; `1.02.00` | **Observed:** controller software, controller hardware, Wi-Fi software, Wi-Fi hardware; matches the SKU version record. |
| `aa a5 <group>` | `aa a5 <group> <three 4-byte records>` for `01`, `02`, `03` | **Observed:** first record in group 1 is `64 66 ff 66`. **Inferred** using family definitions: brightness then RGB. Do not assume three groups are the full range, or equate protocol records with the number of zones exposed in the UI. |
| `aa ba 01`; `aa a3`; `aa 23 ff`; `aa 11`; `aa 12` | `aa ba 01 00 64 64 64`; `aa a3 01`; and non-empty replies to the other three | **Observed & resolved against H6072 controller `2.04.10`:** `ba 01` = **Eye Protection** (`[enable, R_pct, G_pct, B_pct]`, `00 64 64 64` = disabled, 100/100/100%); `a3` = gradient toggle (`01` = on); `23` = four timers; `11` = sleep fade (4 B on H6072); `12` = wake alarm (6 B on H6072). See [`h6072-light-controller.md`](h6072-light-controller.md) §5. |

## 3. Scene, DIY and community data

- **Observed externally —** [wez/govee2mqtt `get_scenes_for_device`](https://github.com/wez/govee2mqtt/blob/main/src/undoc_api.rs) fetches the built-in catalogue with `GET https://app2.govee.com/appsku/v1/light-effect-libraries?sku=<SKU>` and an `AppVersion` header, with no account token. The response is `data.categories[]` (`categoryId`, `categoryName`), with `scenes[]` (`sceneId`, `sceneName`, `sceneCode`, icon URLs, `rule`), and `lightEffects[]` (`scenceParamId`, `scenceParam` base64, `sceneCode`, `sceneType`, `specialEffect`, `speedInfo`, `rules`, `diyEffectCode`, `diyEffectStr`). The spelling `scenceParam` is literal.
- **Observed —** H6072 `shared_prefs/govee_sensor_sp.xml` → `Config4DeiceFucH6072_<id>` → `aiConfig.exampleEffect[].res.opCommands[]` holds ready-to-send base64 `commands[]` and a `respond` value. The two examples decode to `a3 00 01 0b 02 ...` and `a3 00 01 08 02 ...`, followed by 17-byte data pieces with ascending part numbers and `ff` on the final part. Every packet is 20 bytes and passes the XOR check. Each example then selects with `33 05 04 92 01`, zero-padded with checksum. The `respond` prefixes are `a3 02` for the stream and `33 05` for the select; these are cached templates, not captured replies.
- **Inferred** for H6072 standard built-ins, supported by the [external H6072 prefix table discussion](https://github.com/hobbyquaker/govee2mqtt/blob/master/ROADMAP.md#23-ptreal--the-raw-packet-format-ble-att-values-sent-over-the-lan): base64-decode `scenceParam` and prepend `01 <number of 17-byte parts> 02`. Slice that stream into 17-byte parts; prefix `a3 <part>` (`00` for first, `ff` for last), pad the last part and append XOR. Follow with a scene select using the catalogue's `sceneCode` in little-endian order. Some models use different prefixes, flags or speed fields; the H60B0 recipe is not verified.
- **Observed —** the saved web bundle `p__common__ai-conversation__conversationPage__index.62595279.async.js` references `/v1/diys/ai-diy-share`; `p__sharePage__diyVideoPage__index.51e35935.async.js` references `/v1/diy-videos/contents`. The native app declares `ShareDiyVideoAc` and `RelativeDiyAc` in `assets/base2home_config.properties`. [wez/govee2mqtt `get_device_diy_scenes`](https://github.com/wez/govee2mqtt/blob/main/src/platform_api.rs) lists account DIY scenes through the Developer API with a Govee API key. **Inferred:** the native Android community import/auth flow and full DIY editor format are not verified. The keyless public endpoints that were tested are in [Community and shared effects](#community-and-shared-effects) below.

## 4. Firmware endpoints

| Target | Request and response | Evidence |
| --- | --- | --- |
| Wi-Fi module | `POST http://app.govee.com/device/rest/devices/v1/wifiCheckVersion`, with `sku`, `wifiVersionHard`, `wifiVersionSoft`, `device`, `timezoneID`, `yearDST`, `supportDST`. Reply `checkVersion` includes public `downloadUrl`, `size`, `md5`, `versionSoft`, and `needUpdate`. | **Observed —** working no-auth checks and original filenames in [protocol §6](../protocol.md#6-getting-a-devices-stock-wi-fi-firmware-read-only). Both Wi-Fi images already exist; this audit did not re-download them. |
| Controller / BLE | `POST https://app2.govee.com/device/rest/devices/v1/checkVersion`, JSON fields `sku`, `versionHard`, `versionSoft`, `device`. The response `checkVersion` also has `global`, `des`, `time`, `showPopup`, `popUpDes`. | **Observed —** endpoint validates `sku` / `versionHard` and accepts a made-up ID without a token. H6072 `3.02.00` with older soft `2.04.00` and `2.04.09`, and H60B0 `3.05.01` with `1.00.12`, all returned `needUpdate:false`, size 0, empty URL. An empty answer does not tell us whether an account, rollout eligibility, or extra request fields are needed to get an offer. |
| Controller file source | Cached filename pattern `GoveeHomeHard_<sku>_<controller hard>_<controller soft>`; H60B0 example is `GoveeHomeHard_H60B0_3.05.01_1.00.15` (338,444 bytes). | **Observed —** `files/H60B0/` and `net.pcap`: 345,930 bytes received on the large TLS flow to `d1f2504ijhdyjw.cloudfront.net`. **Inferred:** likely the controller download CDN for this transaction. The request path and signed-query requirements (if any) are hidden by TLS. Do not assume filename = URL. |

**Observed (updated 2026-12-15):** the older no-auth `checkVersion` returns an empty record (`needUpdate:false`) for H6072 `3.02.00` at every version tried (`0.00.00`–`2.04.10`) and for H60B0. The app's real controller check is `POST /bff-app/v1/devices/upgrade/ble/check` (also `ble-wifi/check`, `ble-dsp/check`), which requires an account token. On 2026-12-15 with an account login (one-time email code, not stored), `ble/check` returned official `H6072_controller_HW3.02.00_SW2.04.10.bin` (218,772 B); an H6072 unit's 128 KiB boot ROM and full physical 512 KiB flash (Bank A `2.04.05`, Bank B `2.04.10`) were also backed up read-only over plain BLE (`h6072-light-controller.md`).

## 5. Cloud MQTT and LAN

- **Observed —** `logcat.txt` (`AWSIotMqttManager`) and `net.pcap` show TLS to `aqm3wd1qlc3dy-ats.iot.us-east-1.amazonaws.com:8883` and subscription to `GA/<opaque account topic>`. The app has account certificate material under `files/iot/`; the capture does not expose MQTT message bodies.
- **Observed externally —** [wez/govee2mqtt `get_iot_key` and `get_device_list`](https://github.com/wez/govee2mqtt/blob/main/src/undoc_api.rs) show that a bearer-authenticated `GET /app/v1/account/iot/key` supplies the broker endpoint and TLS client certificate container (`p12`, `p12_pass`); the device list supplies the opaque publish topic. In [`src/service/iot.rs`, `send_real`](https://github.com/wez/govee2mqtt/blob/main/src/service/iot.rs), a `ptReal` write publishes `{"msg":{"cmd":"ptReal","data":{"command":["<base64 frame>"]},"cmdVersion":0,"transaction":"<request id>","type":1}}` to that device topic. Their status request includes the account topic so the broker can return state there. This is not Govee's separate API-key event feed.
- **Observed —** the LAN protocol and independently verified zone writes in the project brief use `{"msg":{"cmd":"ptReal","data":{"command":["<base64 frame>"]}}}`. In Govee's LAN API, discovery uses UDP 4001, replies 4002, commands and status requests 4003. `devStatus` provides basic power, brightness, colour and Kelvin, not the rich `ac`/`aa a5` readback above.
- **Observed (decompiled recovered DEX `dex_005`/`dex_006`, 2026-12-15) — app transport routing (`com.govee.ctlchannel.ClientUnionMgr` & `ClientUnionFactory`):** the Govee Home app has **only two control transports** — **`SourceType.BLE`** (`BleClientProxy`) and **`SourceType.IOT`** (`IotClientProxy`, AWS IoT MQTT). **The Govee app does NOT send LAN UDP 4001/4003 commands itself.** Channel priority (`ClientUnionMgr.java:622–679`): `ONLYBLE` forces BLE; `ONLYIOT` forces IoT; `PRIORITY_IOT` tries IoT then BLE; default tries **BLE first** when connected, falling back to **AWS IoT MQTT** (sending the exact same 20-byte frames wrapped in `ptReal`). The app's "LAN Control" toggle (`com.govee.base2light.wlanControl.CmdWlanSwitch` / `WlanController`) sends **`ptIotOp`** over MQTT carrying `E3 01 <0|1> <xor>` (write) or `EA 01 <xor>` (read) purely to turn on the Wi-Fi chip's UDP 4001/4003 server for third-party controllers.
- **Observed (decompiled recovered DEX `dex_003`/`dex_004`/`dex_006`/`dex_025`/`dex_027`, 2026-12-15) — per-model protocol classes:**
  - **H6072 Lyra (`goodsType = 30`, `com.govee.straightfloorlamp.*` & `com.govee.shared.config.h6072.*`):** `MusicModeV1` builds **`33 05 0F <musicCode> <sensitivity> ...`** (single-frame submodes `{0, 2, 4, 6, 7, 8}`, where `4` has an extra sub-param byte before `colorEnable`; multi-packet submodes `{50, 77–81}` send `A3 41` + `33 05 0F`), matching controller `2.04.10` byte-for-byte. `H6072ColorConfig` confirms 8 segments (`H6072` `33 05 15 01`/`02`/`03`).
  - **H60B0 Uplighter (`goodsType = 301`, shared driver with `H60B3` and `R60B3`, `com.govee.h60b0.*`, `com.govee.shared.protocol.h60b0.KmpH60B0Protocol`, `com.govee.shared.config.h60b0.*`):** `BleProtocolH60B0` defines `sub_mode_scenes = 4`, `sub_mode_new_diy = 10`, `sub_mode_color = 13`, `sub_mode_music = 19` (`0x13`), `sub_mode_game = 20`, `sub_mode_operate = 44` (`0x2C`), `sub_switch = 48` (`0x30`), `device_info = 66` (`0x42`), and sub-lights `1` Top/Wave, `2` Side, `3` Bottom, `4` Top+Side with zone activation (`SUB_LIGHT_TOP_SIDE_PLATFORM`), `5` Top+Side keeping active zones (`SUB_LIGHT_TOP_SIDE`). `ControlConfig4H60B0` builds identical BLE frames and `Cmd4PtReal` wrappers for `33 05 2C 01..05` (including 4-segment RGB batch `2C 04/05 03 <chunk>` and 9-segment brightness `2C 04/05 02 <b0..b8>`). `H60B0LightEffectConfig` maps share codes `0x50` → `A3 58` (`H60B0DiyWrlParse` water-ripple DIY), `0x0A`/`0x51` → `A3 5A` (`KmpH60B0Protocol` with `shuiBoWenLiudongSpeed` and `shuiBoWenColorSpeed`), and `diyEffectCode == 979` → scene select `402` (`0x0192`).
- **Inferred:** for a replacement UI, treat LAN zone writes without an acknowledgement as desired state, not proof of the lamp's reported state.

## 6. Replacement UI feature inventory

| UI area | Dependency for a replacement | Evidence / guardrail |
| --- | --- | --- |
| Main detail: power, colour wheel, white, dimmer; H60B0 ripple/side/bottom and speed | Plain lamp commands; encrypted on H60B0 BLE. Local app logic for choosing zones and coalescing slider changes. | **Observed —** `H60B0DetailAC`, per-SKU colour disk config, LAN frames in §2. **Inferred:** keep global controls separate from per-zone values rather than guessing which a `devStatus` update changed. |
| Segment editor and live state | Plain lamp commands plus BLE readback; selection/visual preview is app logic. | **Observed —** captured segment read records in §2. **Inferred:** keep a separate logical-to-physical mapping for each lamp. |
| Preset scenes, DIY, Lighting Bot, share/community | Govee catalogue for the stock preset names/assets; local playback if the frames are already available. Community and AI content are server features. A replacement DIY editor can generate its own effects only after the model-specific format is known. | **Observed —** §3 and cached H6072 example frame data. **Inferred:** keep stock scenes, local DIY and cloud content separate in the UI. |
| Music, saved looks and device options (timers, sleep/wake, fades, power-on memory, do-not-disturb, rename) | Music modes are setting candidates; app-only snapshots and scheduling can be offered separately from any lamp-stored equivalents. | **Observed —** `localSkuComponentConfigs.json` and captured settings activities, cloud capabilities and BLE results in §2. **Inferred:** without testing each setter, do not label a replacement feature as persisting on the lamp. |
| Room/group effects and shortcuts | App logic for a local replacement; no extra lamp protocol needed to save and reapply an already supported set of commands. Original synced data can depend on the Govee account. | **Observed —** `KEY_ROOM_EFFECT_SUPPORT_DEVICE_MAP*` and room effect tables `LightEffectDetailData` / `RoomLightEffectCardData` in application data. **Inferred:** a local store can replace the app's saved recipes without mirroring its cloud. |
| Firmware update; hidden, debug or factory tools | Version check + download service, then local BLE transfer; keep separate from everyday controls. | **Observed —** `OtaUpdateAcV3` in `logcat.txt`; OTA control and otherwise unlabeled `ab` queries in the capture. Debug/factory UI not verified: the floor-lamp app dex files use the `VBPD` packed payload at `0x41c8`, while `base.apk!classes.dex` exposes the native loader stub (`v68ae1757.l68ae1757`, `I68ae1757_00`). No runnable factory feature inferred from the stub. |

### Bluetooth hardware and proxy feasibility

**Observed —** the H60B0 light-controller image contains Freq SDK strings and serves the peripheral (GATT server) side of the phone-to-lamp BLE link; the app is the central (connecting) side. The H6072 likewise serves the BLE control link in this capture. The capture does not identify a scan/central role for either lamp radio, the usable antenna/pins, or a way to forward scanning traffic through the stock Wi-Fi module.

**Inferred:** stock lamp control alone is not a Home Assistant Bluetooth proxy. For a proxy on this hardware, an implementation would need a lamp-side radio able to scan (and act as central for active proxying), a way to carry its events and connection operations over the network, and Home Assistant-compatible forwarding. The stock ESPHome Bluetooth proxy targets ESP32, so it cannot just be enabled on the existing Realtek image; consult the chip-specific analyses for hardware feasibility.

## Community and shared effects

Tested 2026-12-15 with plain unauthenticated GETs only (no account, no login, no writes, nothing sent to a lamp). Only the three saved web views (forum, AI Lighting Bot, DIY-video share page) were examined for this survey. The native gallery's exact requests and sort options remain unverified.

| Source | Request | Auth | What it gives | Local playback |
| --- | --- | --- | --- | --- |
| **Built-in light-effect library** | `GET https://app2.govee.com/appsku/v1/light-effect-libraries?sku=<SKU>` with an `AppVersion` header | **None** (observed, 200) | The whole catalogue for one SKU: categories, scene names, icon URLs, and per-effect `scenceParam` (base64) plus `sceneCode`. No paging or sorting. Today: H6072 has 69 effect rows (48 with data, 20 code-only); H60B0 has 113 (94 with data, 19 code-only). | Code-only rows: yes, selected by code (`33 05 04 <code LE>`). Rows with data: yes on both lamps, verified on hardware 2026-12-14 with the same `a3` + `33 05 04` recipe (H6072 "Sunrise"; H60B0 "Aurora" and "Carnival", the H60B0's `sceneType 6` included). |
| **Shared DIY posts** | `GET https://app2.govee.com/app/v1/diy-videos/contents?videoId=<n>&source=1` | **None** (observed, 200) | One community post by numeric id: text, cover image, mp4, likes and saves, author, and for effect shares a `diyObj` with `effectId`, `sku`, `effectCodes`, preview gif and an import flag. Ids are sequential with gaps; no list, search or sort endpoint exists in the readable code, so a catalogue must be built by crawling ids (about 450,000 exist). | See next row. |
| **Shared effect data** | `GET https://device.govee.com/bff-iot/device/v1/file-big-command?id=<effectId>&type=<5 or 6>` | **None** (observed, 200) | Raw effect bytes by `effectId` (small effects: `type=5` is 67 to 139 bytes). Large matrix/curtain effects carry a GIF-based blob instead. | Inferred: `type=5` has the same shape as a library `scenceParam` of the same SKU family, so the same `a3` route would apply. Not tested on a lamp. |
| **AI Lighting Bot** | `POST https://app2.govee.com/bff-app/ai-robot/*` and `.../robot/h5/*`; share via `POST .../appsku/v1/diys/ai-diy-share` | Account token (inferred; other `bff-app` paths return 401 without it) | Generated effects. The cached H6072 example effects show the cloud returning ready-to-send `a3` frames and a `33 05 04` select, so the bytes arrive in the reply. | Yes in principle (observed frame format); needs a signed-in request, not tested. |
| **Trending / ranking** | `GET https://app2.govee.com/bff-app/v1/device/rank/stat-hot-effect` (also `stat-effect-share`) | Account token (observed 401) | Probably the app's "hot effects" list. Parameters and schema unknown. | Unknown |
| **Account DIYs of one device** | `GET https://app2.govee.com/appsku/v1/diys/groups-diys?sku=&goodsType=&device=` | Account token (observed 401) | The account's own saved DIYs with effect data. External clients parse `diyOpCodeBase64`; no verified response has been published. | Unknown |
| **Developer API** | `POST https://openapi.api.govee.com/router/api/v1/device/diy-scenes` and `/scenes` | Developer API key | The account's own scene and DIY names and numeric values. No raw bytes, no community content. | No (applied by id through Govee's cloud) |

**Per SKU, not shared.** Comparing the library for H6072, H60B0, H6076, H6079, H6057 and H60A1 found no common scene code or identical data between any two SKUs, and each family uses its own `sceneType` format (2, 5 or 6). Shared posts name exactly one SKU. In a sample of about 740 recent shared posts none targeted H6072 or H60B0 (the nearest were H6076 and H60A6 floor lamps), so shared DIY content for these two lamps is scarce. The practical browsable catalogue for them is the built-in library. Cross-SKU reuse would need a translation step that has not been tested.

**Account login shape (from public projects, not from the app).** [lasswellt/govee-homeassistant `api/auth.py`](https://github.com/lasswellt/govee-homeassistant/blob/main/custom_components/govee/api/auth.py) and [wez/govee2mqtt `undoc_api.rs`](https://github.com/wez/govee2mqtt/blob/main/src/undoc_api.rs):

1. Optional: `POST https://app2.govee.com/account/rest/account/v1/verification` with `{"type":8,"email":...}` emails a code.
2. `POST https://app2.govee.com/account/rest/account/v2/login` with JSON `email`, `password`, `client` (a stable 32-character id), `clientType` `"1"`, and `code` if asked. A body `status` of 454 means a code is needed. Success returns a token under `client.token`.
3. Later calls send `Authorization: Bearer <token>` with `appVersion`, `clientId` (the same id as at login, or the token is refused), `clientType: 1`, `iotVersion: 0` and a millisecond `timestamp`.

The older community login host `community-api.govee.com` named in govee2mqtt does not resolve in DNS today. Public projects report logins that start failing without notice, so treat the account path as optional.

## Open questions

1. Both H60B0 (`1.00.15` / `1.00.12`) and H6072 (`2.04.10` / `2.04.05`) controller images and boot ROMs are now backed up and analysed ([`h60b0-light-controller.md`](h60b0-light-controller.md), [`h6072-light-controller.md`](h6072-light-controller.md)). Neither lamp has a proven wireless recovery path.
2. Verify the advertisement rule and firmware cutoff for BLE encoding. Confirm OTA transfer recovery and what the `05` report checks; a successful capture cannot establish failure handling or signature verification.
3. Map remaining H60B0 batch records `41` and `a5` to live hardware responses (`42`, `11`, `12`, `23`, `30`, and `2c 01..05` are now confirmed against both firmware and decompiled app classes). Verify H6072 segment indexing and masks on older hardware revisions.
4. Distinguish known lamp scene payloads from unverified app workflows: full native community browsing and cloud-synced DIY gallery sorting still have gaps.
5. **Resolved (2026-12-15):** Android channel routing is BLE-first → AWS IoT MQTT (`ClientUnionMgr`, §5); the Govee app does not use the LAN UDP API itself. Do not infer a factory command from an unknown opcode.
