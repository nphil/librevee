# Study: the `govee` Home Assistant integration (lasswellt/govee-homeassistant v2026.12.1)

Read-only study of the public integration that is installed in Home Assistant as domain `govee`, done 2026-12-14 from a shallow clone of tag `v2026.12.1`, plus the open pull request #333 (H60B0 section lights, batching) and the issue threads #211, #332, #337, #296. Nothing was sent to a lamp. Paths are relative to `custom_components/govee/`; `coord` means `coordinator.py`. Statements are **observed in code** (file and function given) unless marked **inferred**. "Evidence on hardware" always means the integration authors' or reporters' own claim, not ours.

## Learnings for Librevee

1. **The integration has no local protocol of its own beyond four LAN commands.** Its LAN client sends only `scan`, `devStatus`, `turn`, `brightness`, `colorwc`, and (since the H60B0 work) `ptReal`. Everything else (scenes, snapshots, music, DIY lists) is the cloud Developer API. Its "local" scenes do not exist: nobody has shown a catalogue scene or snapshot played from local frames by this project.
2. **Zone frames are confirmed by third parties over LAN `ptReal`** and match our docs byte for byte (`33 30 <1..3> <01/00>`, `33 05 2c 01|02|03 ...`). New facts that we did not have, all from the #211 thread and the community bridge it cites:
   - `33 05 15 ...` (the segment family frames) does nothing on the H60B0. The side ring uses `33 05 2c 02 01|02 ... <2-byte mask>` only.
   - The bottom light's colour-temperature frame has no RGB bytes. Sending RGB bytes, or a temperature outside 2700 to 6500 K, blacks the lamp out until a valid temperature is sent.
   - **Packet limits (LAN `ptReal`):** several frames go in one message's `command` array. 18 frames worked, 24 got the whole message dropped; the community bridge sends at most 12. Separate messages closer than about 150 ms can be dropped (50 ms lost many, 100 ms lost about one in nine). The integration itself only waits 100 ms (see 1.4), so it is on the edge.
   - Any two of ripple, side and bottom can be lit; a third switch-on makes the lamp turn one off (ripple on turns bottom off, bottom on turns ripple off, side on turns bottom off).
3. **Our firmware should do the pacing and batching itself.** The real lamp drops commands that arrive while it is busy; a controller we write can queue frames with at least 150 ms spacing and apply scenes atomically instead of relying on each client to do it.
4. **Copy:** verify-by-read for writes that can be read (power, brightness, colour), a write-suppression cooldown after repeated misses, a "write-only" override for devices that never answer reads, status queries on the push channel instead of polling the cloud, and the `aa 05 <mode> <code lo> <code hi>` report used to learn which scene runs (issues #332, #337). Our ESPHome component can publish that mode report directly because it sees the controller's status frames.
5. **Avoid:** optimistic state for zones that cannot be read back (it drifts; the integration restores "last set" values and mirrors the lamp's own two-of-three rule by hand), trusting HTTP 200 from the cloud (the integration's own docs list many accepted-then-ignored commands), and sending LAN power-off blindly (the H60A6 reboots on it, #308).
6. **Readback differs per transport.** For the H60B0 the integration's own capture shows LAN `devStatus` disagreeing with writes for power, brightness and colour (device catalog, "Rejected or unconfirmed commands"; protocol reference 13.5). Do not treat `devStatus` as truth on these models.
7. **DIY and snapshot local playback is still unsolved upstream.** The integration has an unconfirmed `a3` DIY recipe and a short `33 05 0a` frame (section 3). Snapshot options carry only a name and a number; nothing in the integration turns a snapshot into frames. Our own work (app data, `exampleEffect`, controller flash) is ahead of it here.

## 1. LAN transport

Entry point: `api/lan_client.py` `GoveeLanClient`; scan helpers in `api/lan.py`; command mapping in `api/lan_control.py`; routing in `coord._try_lan_command`, `coord.async_send_raw_ptreal`, `coord._lan_ptreal_ip`.

### 1.1 Messages it sends

| Message | Port | Built in | Notes |
| --- | --- | --- | --- |
| `{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}` | multicast `239.255.255.250:4001`, plus unicast to configured extra targets and directed broadcast addresses | `api/lan.py` `_SCAN_REQUEST`, `_send_scan`, `_send_targets` | Replies are multicast to 4002; the receive socket joins the group on every interface. Re-scan every 300 s (`LAN_RESCAN_INTERVAL`). Scan reply fields kept: `ip`, `device`, `sku`, `bleVersionHard/Soft`, `wifiVersionHard/Soft`. |
| `devStatus` (`data:{}`) | device `:4003` | `GoveeLanClient.async_read_one/async_read_batch` | Reply parsed by `parse_dev_status` into exactly `onOff`, `brightness`, `color{r,g,b}`, `colorTemInKelvin`. A reply missing any of the four is discarded. |
| `turn` `{"value":1/0}` | `:4003` | `api/lan_control.command_to_lan` | Power-off is skipped for `LAN_POWER_OFF_EXCLUDED_SKUS` (H60A6 up to firmware 1.00.48). |
| `brightness` `{"value":0..100}` | `:4003` | same | Device-native range is rescaled to 0 to 100. |
| `colorwc` | `:4003` | same | Colour write sends `colorTemInKelvin: 0`; colour-temperature write sends `color` zeroed (comment: sending both makes the firmware pick one). |
| `ptReal` `{"command":[b64, ...]}` | `:4003` | `coord.async_send_raw_ptreal`; PR #333 adds batches | No `device` or `sku` keys on LAN (the AWS IoT copy adds them). |
| diagnostics probe: `devStatus`, `status`, unicast `scan` | `:4003`, `:4001` | `api/lan.py` `LAN_PROBE_COMMANDS` | Read-only battery used for diagnostics. `status` has a `pt` field upstream libraries never read; no reply content is documented in the repo. No `razer` command exists anywhere in the code (grep, no hits). |

Everything is UDP, fire and forget, from a dedicated ephemeral send socket (`_build_send_socket`), so unicast replies come back to a port only this integration owns. The shared receive socket on 4002 is bound with `SO_REUSEADDR`/`SO_REUSEPORT` so it can sit beside HA's own `govee_light_local`; if the bind fails the client disables itself and the integration carries on with cloud and MQTT (`GoveeLanClient.async_start`).

### 1.2 `ptReal` frames

Frame builder: `api/ble_packet.py` `build_packet`, `calculate_checksum`, `encode_packet_base64`.

- Frame data is padded with zeros to 19 bytes, truncated if longer, and byte 19 is the XOR of bytes 0 to 18. Then base64.
- `coord.async_send_raw_ptreal` accepts 1 to 19 bytes (padded) or exactly 20 bytes (the XOR must already be right, else rejected). Over 20 bytes is rejected.
- A list of frames goes out in **one** message. The docstring says why: the app uploads a scene as an `a3` multi-packet plus its `33 05 04` activation in one message, and frames sent as separate messages make the lamp start the scene without its data (rainbow cycle).
- Multi-packet `a3`: the only builder is `build_diy_effect_packets` (section 3.3). There is no builder for catalogue scenes.
- Kelvin fields are big-endian. Segment masks are little-endian, bit i = segment index i.

### 1.3 Frame table for the H60B0 and H6088 (tag and PR #333)

| Function | Frame data (before pad and XOR) | Builder |
| --- | --- | --- |
| Ripple flow speed | `33 05 2c 01 03 <0..100>` | `build_ripple_flow_ptreal` (in the tag) |
| Ripple colour or temperature | `33 05 2c 01 01 R G B <K hi> <K lo>` (`00 00` for plain colour) | `build_ripple_color_ptreal` (PR) |
| Ripple brightness | `33 05 2c 01 02 <1..100>` | `build_ripple_brightness_ptreal` (PR) |
| Side colour or temperature | `33 05 2c 02 01 R G B <K hi> <K lo> <mask lo> <mask hi>` | `build_side_light_color_ptreal` (PR) |
| Side brightness | `33 05 2c 02 02 <1..100> <mask lo> <mask hi>` | `build_side_light_brightness_ptreal` (PR) |
| Bottom temperature | `33 05 2c 03 01 <K hi> <K lo>`, clamped 2700 to 6500, no RGB | `build_bottom_color_temp_ptreal` (PR) |
| Bottom brightness | `33 05 2c 03 02 <1..100>` | `build_bottom_brightness_ptreal` (PR) |
| Zone on/off (H1252, H60A6 style) | `33 30 <zone> <01/00>` | `build_light_zone_ptreal` (tag; H60B0 on/off still goes through the Developer API toggles) |
| Masked segments (H1232, H1252, H1A42, H7038, H6088) | colour `33 05 15 01 R G B 00 00 00 00 00 <mask 4 bytes LE>`; brightness `33 05 15 02 <pct> <mask 3 bytes LE>`; colour temperature `33 05 15 01 FF FF FF <K hi> <K lo> <white R G B> <mask>` | `build_segment_*_ptreal` |

Mask widths differ by family: 4 bytes for colour in the `15` family (H7038 needs bits up to 29), 3 for its brightness, 2 for the H60B0 side frames (`max_index` 16 in PR `_SEGMENT_FRAMES`).

### 1.4 Pacing, size limits, drops

- **Tag:** no pacing at all on LAN. `_try_lan_command` sends one datagram and reads back; `async_send_raw_ptreal` sends the whole list as one datagram. The only sleeps are REST-side: `SEGMENT_COMMAND_PACING_SECONDS = 0.12` between cloud segment calls under a per-device lock (`coord._dispatch_segment_command`), because Govee drops parallel segment requests (issue #53) and the cloud cap is 100 requests a minute and 10,000 a day.
- **PR #333:** segment changes within `SEGMENT_BATCH_SECONDS = 0.1` are merged (`_async_send_masked_segments`, `_async_publish_segment_batch`): one frame per distinct colour, then one per distinct brightness, all in one `ptReal` message, under the same per-device lock. LAN first (`_lan_ptreal_ip`), else AWS IoT, else REST. The PR text notes the frame-table author found the lamp can drop LAN commands sent less than about 150 ms apart.
- No code checks the frame count per message. The 18 ok / 24 dropped limit appears only in the issue thread and the community bridge (section 5).
- Packet size: every frame is 20 bytes; the datagram is JSON text, so it grows by about 28 base64 characters per frame.

### 1.5 Reading state back

- `devStatus` only (four fields, whole-device). Zone, segment, scene and music state cannot be read over LAN.
- Poll read: `coord` reads all LAN devices at the tail of each poll cycle (`async_read_batch`, shared 1.0 s window, `LAN_READ_WINDOW`). Default cloud poll is 60 s (`DEFAULT_POLL_INTERVAL`, min 30, max 300); a recent LAN or MQTT reading lets the cloud read be skipped up to five cycles in a row (`MAX_LOCAL_FRESH_SKIPS`).
- An unsolicited `devStatus` from an IP with no read in flight is delivered to the push callback (`_handle_datagram`).
- Verify-by-read after each LAN write: `async_read_one` with `LAN_WRITE_CONFIRM_TIMEOUT = 0.5` s (`_try_lan_command` steps 7 and 8). Optimistic state is applied before the wait.

### 1.6 Which transport carries a command

Order in `coord._async_control_device` (README: BLE, then LAN, then MQTT, then cloud):

1. **BLE** only for devices in `BLE_COMMAND_SUPPORTED_MODELS` (H6199, H1270). `api/ble.py` comment (issue #59): H6072, H61E1, H60B0, H612A advertise BLE but silently drop the integration's plaintext writes. Neither lamp ever gets BLE commands.
2. **LAN** for power, brightness, colour, colour temperature only (`command_to_lan`), if the device is correlated by scan, has had a successful LAN read (`TransportHealth`), and writes are not suppressed. `LAN_STALE_SECONDS = 90`; a device silent for `LAN_READ_MISS_DEMOTE_THRESHOLD = 3` polls drops out of the LAN set.
3. Special cases before MQTT: `MusicModeCommand` for `MQTT_MUSIC_MODE_SKUS` (frame `33 05 13`), `ToggleCommand` for `PTREAL_LIGHT_ZONE_SKUS` (`33 30`).
4. **AWS IoT MQTT** for `turn`/`brightness`/`colorwc` when the option is on, MQTT is connected and the device has already answered on MQTT this session (`_mqtt_heard_from`). Some firmware never listens there (H6163, #198).
5. **Cloud REST** (Developer API) for everything else, including all scenes, DIY, snapshots, segments (in the tag), toggles and music.
6. `ptReal` (`async_send_raw_ptreal`, PR batches, ripple flow, DIY effect) prefers LAN when `_lan_ptreal_ip` allows it, else AWS IoT `ptReal`, else the call fails (no REST equivalent).

### 1.7 When the lamp drops packets

- A LAN write whose readback is missing or different counts a miss; `LAN_WRITE_SUPPRESS_THRESHOLD = 3` misses suppress LAN **writes** for `LAN_WRITE_SUPPRESS_SECONDS = 300` s while reads continue (`_note_lan_write_miss`, `_lan_writes_suppressed`). The failed write falls through to MQTT and REST in the same call, so the device is never stranded.
- `ptReal` over LAN cannot be read back, so there is **no** loss detection for zone frames. The LAN read-health gate stands in (docstring of `async_send_raw_ptreal`). A dropped zone frame is silent.
- `govee2mqtt`-style "write-only" override (`device_id=ip!` in the LAN targets option, `_lan_write_only`, issue #164) skips the health gate for devices that never answer reads.
- Optimistic grace: `OPTIMISTIC_GRACE_CAP_SECONDS = 15`; polls do not overwrite optimistic power and brightness inside it.
- Cloud and MQTT writes are checked by `command_confirm.py`: wait for a pushed report, ask for one status query if none came, resend once over REST if the report still shows the old value (lights only, never power-on, budget permitting).

## 2. H60B0 and H6072

There is no per-model code for either lamp beyond the tables below. Entities are built from the Developer API capability list (`models/device.py`, `GoveeDevice`).

### 2.1 Capabilities the API reports (device catalog and protocol reference 8.5 in the repo)

| | H6072 | H60B0 |
| --- | --- | --- |
| `colorTemperatureK` range | **2000 to 9000** | **2700 to 6500** |
| Segment capability | `size.max` 8, `elementRange` 0 to 14 | `size.max` 15 and `elementRange` 0 to 14 on one capture; 8 on newer captures and on the PR author's unit (maintainer: "the count varies by revision") |
| Segment count the integration uses | 8 (clamped to `size.max` in `segment_count_resolution`; no override) | 15 on the old capture; 8 on the PR author's lamp |
| Toggles | `dreamViewToggle`, `gradientToggle` | `rippleLightToggle`, `sideLightToggle`, `bottomLightToggle`, `dreamViewToggle` |
| `musicMode` options | Energic 0, Dynamic 1, Calm 2, Bounce 3, Hopping 4, Strike 5, Vibrate 6, Skittles 7, Torch 8, CandyCrush 9, Fusion 10, Luminous 11, Separation 12; fields `sensitivity` 0 to 100, `autoColor`, `rgb` | DIY 0, Stippling 1, Hopping 2, Flowing Light 3, Luminous 4, Sprouting 5, Rhythm 6, Shiny 7; same fields |
| Dynamic scene instances | `lightScene`, `diyScene`, `snapshot` | same |
| Readback over the Developer API | `brightness`, `colorRgb`, `colorTemperatureK`, `powerSwitch`, `online` are real; `""` for scene, DIY, music, snapshot, DreamView, gradient, segments | everything except `online` is `""` (a capture taken while the lamp was off). Toggles read `""` too |
| AWS IoT push frame headers seen | `aa05`, `aa11`, `aa12`, `aa23`, `aaa5`, `aaba` | `aa05`, `aa11`, `aa12`, `aa23`, `aa41`, `aa42`, `aaa5` (and push keys `brightness`, `color`, `colorTemInKelvin`, `mode`, `onOff`, `result`, `sta`) |

The frame headers match what our two BLE sessions saw (`aa 11`, `aa 12`, `aa 23`, `aa a5`, `aa ba` on the H6072; batch `41`, `42`, `a5`, `11`, `12`, `23` on the H60B0).

### 2.2 Entities (tag v2026.12.1)

| Entity | H6072 | H60B0 | Source |
| --- | --- | --- | --- |
| Main `light` (power, brightness, RGB, colour temperature) | yes | yes | `light.py` |
| Segment lights (default mode "individual"; options disabled, grouped, individual, both) | 8 | 15 or 8 (REST only, one cloud call per command) | `light.py` lines 140 to 170, `platforms/segment.py`, `platforms/grouped_segment.py` |
| `select` scene (`lightScene`) | yes | yes | `select.py` `GoveeSceneSelectEntity` |
| `select` DIY scene (`diyScene`) | yes | yes | `GoveeDIYSceneSelectEntity` |
| `select` snapshot | yes | yes | `GoveeSnapshotSelectEntity` (`select.py` line 694) |
| `select` music mode (struct) plus `number` music sensitivity plus `switch` music mode | yes | yes | `select.py` 225, `number.py` 73, `switch.py` 135 |
| `switch` DreamView | yes (REST-first with BLE passthrough fallback) | yes | `switch.py` 174 |
| `switch` named toggles `ripple_light`, `side_light`, `bottom_light` | no | yes, optimistic and restored (`GoveeNamedLightSwitchEntity`, `NAMED_LIGHT_TOGGLE_SPECS`) | `switch.py` 73 to 100 |
| `number` ripple flow (0 to 100 slider, restored, nothing read back) | no | yes (`RIPPLE_FLOW_SKUS`) | `number.py` `GoveeRippleFlowNumber` |
| `select` light mode (bottom or ripple) | no | yes in the tag; **removed by PR #333** because the lamp can light any two | `select.py` 154, 1070 |
| `gradientToggle` | **no entity at all** (grep: no use of "gradient" in the package) | n/a | |

Ripple colour, side colour, bottom temperature and per-zone brightness are **not** in the tag. PR #333 adds light entities `GoveeRippleLight`, `GoveeSideLight`, `GoveeBottomLight` (`light.py`, base `GoveeSectionLight`), which replace the three switches (setup removes the old registry entries) and the Light mode select. Bottom is colour-temperature only.

### 2.3 Exact bytes

H60B0 (tag): ripple flow only, `33 05 2c 01 03 <speed>`, padded and XOR'd, as one LAN `ptReal` datagram or AWS IoT `ptReal`. The toggles and whole-lamp commands go over REST. Recorded rejections in the repo's catalog for the H60B0: LAN readback disagreed with `powerSwitch`, `brightness`, `colorRgb` writes (issue #83).

H60B0 (PR #333): frames in 1.3. `async_set_side_light` uses `mask = (1 << clamp(segment_count or 8, 1, 16)) - 1` (all segments), then sends colour or colour temperature, then brightness, in one message. Colour temperature frames send the temperature big-endian plus an RGB approximation from Home Assistant's `color_temperature_to_rgb`. Segment lights use `PTREAL_BATCH_SEGMENT_SKUS["H60B0"] = side_light` frames; the comment states the `33 05 15` frames do nothing on this lamp. `max_index` for these masks is 16.

H6072: no lamp-specific bytes anywhere. `SEGMENTED_MODELS` in `api/ble.py` lists H6072 for the BLE segment encoding (`33 05 15 01 RR GG BB 00 00 00 00 00 FF 7F`), but it is not in `BLE_COMMAND_SUPPORTED_MODELS`, so those frames are never sent to it. Segment colour and brightness go through REST (`segmentedColorRgb` value `{"segment":[i,...],"rgb":<int>}`, `segmentedBrightness` value `{"segment":[...],"brightness":n}`, `models/commands.py`). Whole-lamp commands use LAN when healthy. The H6072 sample string in `api/mqtt.py` `_handle_message` is the PCAP-validated push shape: `{"device":..., "sku":"H6072", "state":{"onOff","brightness","color","colorTemInKelvin"}}`.

### 2.4 Quirks and workarounds in the code that touch these lamps

- `const.EXCLUSIVE_LIGHT_TOGGLE_MODES` (H60B0, tag): bottom and ripple exclusive. Replaced in PR #333 by `LIGHT_TOGGLE_LIMITS`: limit 2, switch-on rules ripple turns off bottom, bottom turns off ripple, side turns off bottom; `coord._apply_optimistic_update` mirrors it in `state.toggles` because Govee returns `""` for the toggles.
- Toggles have no readback, so the section entities are `RestoreEntity` and seed `state.toggles` after a restart; first start after upgrading cannot inherit the old switches' state (PR note).
- Music mode exit bug (fixed in v2026.12.0 after a report on an H60B0): exiting music mode by writing back the current brightness went over LAN, read back as "confirmed", HA showed music off while the lamp kept reacting. The exit write now always goes over the cloud API (`coord` around lines 6944 to 7020).
- Issue #196: the `rippleLightToggle` name was missing from the toggle table, so the H60B0 had no ripple switch (the H60B3 calls the same part `nebulaLightToggle`).
- Issue #59 (see 1.6): the H6072 and H60B0 advertise BLE but drop writes; hence no BLE for either.
- `PTREAL_ZONE_MIN_KELVIN/MAX = 2700/6500` (`const.py` 311) clamp every zone colour-temperature frame; this equals the H60B0 range but is narrower than the H6072's 2000 to 9000.

## 3. Scenes, DIY scenes, snapshots and music

### 3.1 Where each list comes from

| List | Endpoint | Auth | Fields used | Code |
| --- | --- | --- | --- | --- |
| Catalogue scenes (`lightScene`) | `POST https://openapi.api.govee.com/router/api/v1/device/scenes`, body `{"requestId", "payload":{"sku","device"}}` | **Developer API key** (header) | `payload.capabilities[]` with type `devices.capabilities.dynamic_scene`; each `parameters.options[]` entry is `{name, value}` where `value` is `{id, paramId}` | `api/client.py` `get_dynamic_scenes`, `scene_cache.py` |
| DIY scenes, Developer list | `POST .../router/api/v1/device/diy-scenes`, same body | Developer API key | same shape; option `value` is the DIY id | `get_diy_scenes` |
| DIY scenes made in the app | `GET https://app2.govee.com/appsku/v1/diys/groups-diys?sku=&goodsType=&device=` | **App account token** (login) plus the app's client headers | `data.diys[]` (groups or flat): `code`/`diyCode`, `name`/`diyName`, `diyOpCodeBase64`/`effectStr`, `effectType` | `api/auth.py` `fetch_diy_groups`, `_parse_account_diys`, `models/account_diy.py`, `scene_cache._account_scenes` |
| Snapshots | **no endpoint**: inline in the device list, capability `dynamic_scene` instance `snapshot`, `parameters.options[]` = `{name, value}` (value an integer id) | Developer API key (`/user/devices`) | name, value | `models/device.py` `get_snapshot_options` (the old `/device/snapshots` endpoint 404s) |
| Music modes | inline in the device capability `music_setting` / `musicMode`: option names and values, `sensitivity` range, `autoColor`, `rgb` | Developer API key | `fields[]` | `models/device.py` `get_music_mode_options`, `get_music_sensitivity_range` |
| Full catalogue with scene codes | `GET https://app2.govee.com/appsku/v1/light-effect-libraries?sku=` | none or app headers (docs and issue #332 show it keyless) | `sceneId`, `sceneName`, `sceneCode`, `lightEffects[].scenceParamId`, `scenceParam` | **not used in the tag**; issues #332 and #337 propose it to map a reported scene code back to a name |

Account login: `POST https://app2.govee.com/account/rest/account/v2/login` (email and password, optional email verification code for 2FA), then `GET /app/v1/account/iot/key` for the broker endpoint plus a certificate and key (PEM or P12), then `POST /device/rest/devices/v1/list` and `/bff-app/v1/device/list` for `deviceExt.deviceSettings.topic` per device. App headers: `appVersion` (7.4.10 in code), `clientId`, `clientType 1`, `iotVersion 0`, `timestamp`, iOS-style `User-Agent`. The client id is derived deterministically from the email (`_derive_client_id`) because the code comment says Govee caches (email, client id) pairs and a changed id can trigger 2FA hardening. No secret values are recorded here.

### 3.2 Developer API selections (scene, snapshot, music): cloud only

- Scene select builds `SceneCommand(scene_id, scene_name, param_id)`; payload `{"type":"devices.capabilities.dynamic_scene","instance":"lightScene","value":{"paramId":..., "id":...}}` (`models/commands.py` `SceneCommand.get_value`). It travels through `_async_control_device`, which has no LAN, MQTT or BLE mapping for it, so it ends at `api/client.py control_device` (REST). LAN carries scenes in no case.
- Snapshot select builds `SnapshotCommand(value)`; the option value is sent verbatim to instance `snapshot`. REST only. The integration cannot turn a snapshot into frames: a snapshot option contains only a name and an id, no data.
- Music: struct music mode is `MusicModeCommand` -> REST `{"musicMode":n,"sensitivity":s,"autoColor":a[,"rgb":c]}`. Exception for `MQTT_MUSIC_MODE_SKUS` (H6022, H612F): `coord._try_mqtt_music_mode` sends the app's frame `33 05 13 <effect> <sensitivity> [00 00 for legacy effects]` as AWS IoT `ptReal`, because the cloud relays the Developer API music call to those lamps as a zeroed `33 05 01` frame and the light goes dark (#186, #215). Effects are matched by name: `api/ble_packet.py` `MUSIC_V3_EFFECT_CODES` (rhythm `03`, spectrum `04`, energic `05`, rolling `06`, bloom `30`, shiny `31`, separation `32`, hopping `33`, pianokeys `34`, fountain `35`, dayandnight `37`); only the four legacy codes `03..06` carry the two extra bytes. Neither the H6072 nor the H60B0 is in `MQTT_MUSIC_MODE_SKUS`, so both use the REST path. The H60B0 name "Shiny" would map to `31` and "Rhythm" to `03`, and several of the lamps' other names have no code in the table.
- Legacy (non-struct) music switch: `build_music_mode_packet`, `33 05 01 <on/off> <sensitivity>`, over AWS IoT `ptReal` (`api/ble_packet.py` 109).
- Where the mode byte is `0x13` the status frame `aa 05 13 ...` confirms music mode.

### 3.3 DIY scenes made in the app (the "Snow effect" and "Indigo's" cases)

- The Developer API list can miss scenes made in the app (#296: an H60B3's `diyScene` options were an empty list while the snapshot list had its entry; #314, #298 similar). The integration therefore adds the account list (`groups-diys`, section 3.1), de-duplicated by code against the Developer list (`scene_cache._account_scenes`).
- `coord._async_send_app_diy` tries up to three ways in order and records the first accepted in `_app_diy_activation`. The code comment says **none is confirmed on hardware**:
  1. `effect`: AWS IoT `ptReal` with `build_diy_effect_packets(code, effect_b64)` (only when MQTT is up and the account list gave `diyOpCodeBase64`).
  2. `rest`: Developer API DIY command with the account code.
  3. `packet`: short AWS IoT frame `33 05 0a <code as 4 bytes LE>` (`build_diy_scene_packet`).
- `build_diy_effect_packets` (`api/ble_packet.py` 433), recipe from the govee-ultimate and ultimate-govee clients, not from hardware: base64-decode the effect; replace its first byte with `01 02 04`; cut into 17-byte chunks; each chunk becomes `a3 <index> <17 bytes>` with index `0, 1, ...` and `ff` on the last; padded to 19 bytes plus XOR. After the chunks come the `33 05 0a <code LE32>` frame and a mode-report request `aa 05 01`. All frames go in ONE message (`async_send_diy_effect`).
- So **yes**, a DIY scene (for example "Snow effect" on the H6072) can in principle be turned into local frames, but only from `diyOpCodeBase64`/`effectStr` of the account list (needs the app account token), and the frame layout is unconfirmed. Our docs already describe the `a3` scene stream as `01 <parts> 02` plus 17-byte parts; the DIY variant here starts `01 02 04`, so the third header byte may differ between scene and DIY, or the "parts" byte may be fixed at 2: open question, test on a lamp before relying on it.
- Over LAN the integration never sends this (the `effect` path needs the MQTT link: `mqtt and diy.effect` in `_async_send_app_diy`), although `async_send_raw_ptreal` could do it. Over LAN our own firmware would send the same frames.
- **Snapshots** (for example "Indigo's" on the H60B0): the only data in the integration is name plus integer id from the device list. There is no endpoint, no frames, and no decoder for it. The H60B3 report in #296 shows the same shape (`{"name":"...","value":4432872}`). A snapshot is app-side saved state (our `govee-app.md` already notes it as app-only), so the lamp cannot be told "play snapshot N" locally from this data. **Inferred:** to recall one locally we would have to read the app's stored copy of the snapshot's frames; not in this integration.

### 3.4 Music mode encodings (summary)

| Mode | Frame | Source |
| --- | --- | --- |
| Legacy music | `33 05 01 <0/1> <sensitivity 0..100>` | `build_music_mode_packet` |
| App music v3 | `33 05 13 <effect code> <sensitivity> [<style> <fixed colour> <R G B>, only for codes 03..06; the code sends `00 00`]` | `build_music_mode_v3_packet`; status confirmation `aa 05 13 31 19` (Shiny, sensitivity 25) on an H612F |
| Developer API | struct `{musicMode, sensitivity, autoColor, rgb}`; the option value is a per-model list position, not a protocol code | `MusicModeCommand` |

## 4. State handling

- **Sources:** cloud poll (`/device/state`, every 60 s default, budget-paced up to 900 s, `request_budget.py`), LAN `devStatus` (poll tail and unsolicited), AWS IoT push, and optimistic updates after commands.
- **Optimistic vs confirmed:** LAN writes are optimistic first and then confirmed by `devStatus`; MQTT and REST writes are optimistic and checked by `command_confirm.py` against the pushed report; segment colours, scene, snapshot, DIY, toggles and zones are optimistic only and restored across restarts (README, "Known limitations": Govee does not report the active scene or per-segment colours).
- **MQTT push (AWS IoT):** `api/mqtt.py`. Broker: the host from the IoT key response (`aqm3wd1qlc3dy-ats.iot.us-east-1.amazonaws.com:8883` default), mutual TLS with the account certificate and key (written to a temporary directory, loaded, and removed), Amazon root CA pinned in the file. Client id format `AP/<accountId>/<uuid>`. It subscribes to the **account topic** taken from the login response (`client_data["topic"]`) at QoS 1 and refuses a SUBACK `0x80`. Commands are published to the per-device topic (field `deviceExt.deviceSettings.topic`; this is the `GD/...` style topic) with envelope `{"msg":{"cmd","data","cmdVersion":0,"transaction":"v_<ms>","type":1}}` at QoS 1 with a 10 s PUBACK timeout. `ptReal` data is `{"command":[b64,...],"device":id,"sku":sku}`. Status queries are `{"msg":{"cmd":"status","cmdVersion":2,"transaction":..,"type":0}}` at QoS 0, every 300 s by default (`DEFAULT_MQTT_STATUS_INTERVAL`, 60 to 3600) and on demand (`govee.request_status` service, bursts up to 120 s with at least 3 s spacing, `status_burst.py`). The inbound push is `{"device","sku","state":{onOff,brightness,color,colorTemInKelvin,...},"op":{"command":[b64 20-byte frames]}}`; `op.command` frames are decoded once and attached as hex (`_op_frames`). Older devices wrap it as a JSON string under `msg` (unwrapped).
- **`GA/` topics:** the integration's `GA/<Developer API key>` is a different channel, Govee's official event stream at `mqtt.openapi.govee.com:8883`, only edge events such as leak sensors (`api/openapi_events.py`). It carries no light state. There is no `GA/` use for the lamps.
- **Per-zone state:** none from the device for H60B0 zones or H6072 segments. Per-segment colours are tracked locally (`coord._segment_colors`, `record_segment_color`) so a whole-device write can restore them. Light-zone and mode frames are decoded only for listed SKUs: `update_light_zones_from_frames` for `LIGHT_ZONE_FRAME_SKUS` (H1252, H60A6, reads `aa 30 <main> <ring>`), DreamView from `aa 05 <mode>` for H66A0 and H6099. Neither lamp is in those sets.
- **Account limits:** one AWS IoT session per account; two installs on one account evict each other (README). MQTT reconnect backoff 5 s to 300 s (`RECONNECT_BASE/MAX`), a session shorter than 60 s counts as a failure.
- **Known limits and bugs relevant here (code, README, issues):**
  - cloud answers HTTP 200 to commands the lamp then ignores (protocol reference 13.5);
  - LAN readback disagrees with H60B0 writes (#83, #333 text);
  - app-started scenes are invisible to HA (issues #332 and #337; proposed fix reads the `aa 05 04 <code lo> <code hi>` report and maps it through `light-effect-libraries`; a scene started from HA reports code 100 instead of its own code, per #332);
  - app-made DIYs missing from the Developer list (#296, #314, #298);
  - open: #330 (scene catalogue fetch can block start-up), #344 (stale-LAN threshold with paced polling);
  - PR #333 was tested only with LAN healthy; the AWS IoT path for H60B0 frames is untested.

## 5. Things not in our docs yet, and what to copy or avoid

New facts versus `docs/devices/*.md` (comparison done by search of our docs for the same terms):

| Item | Where seen | Use for us |
| --- | --- | --- |
| LAN `ptReal` drops separate messages sent closer than about 150 ms; 18 frames per message ok, 24 dropped | issue #211 comment, community bridge README ("Packet size", "Pacing") | Our firmware or bridge: queue at 150 ms or more, at most 12 frames per message. |
| `33 05 15` has no effect on the H60B0; side ring is `2c 02` with a 2-byte mask | tag `const.py`, PR text | Skip the `15` family for the H60B0 controller. |
| Bottom temperature frame with RGB bytes or K outside 2700 to 6500 blacks out the lamp | `ble_packet.build_bottom_color_temp_ptreal` docstring | Enforce in our component, never expose raw writes for this frame. |
| Two-of-three section rule and which switch-off the lamp chooses | `const.LIGHT_TOGGLE_LIMITS`, PR table (the community bridge says "the one on longest", the PR says fixed by switch-on target; they disagree) | Our controller status frames will tell us; do not hard-code until tested. |
| H60B0 segment count varies by unit (15 on one capture, 8 on newer) | device catalog, #211 reply | Read the count from the controller at start-up; our controller map shows 8 side positions. |
| DIY effect recipe `a3` with `01 02 04` prefix replacement, 17-byte chunks, `ff` last, then `33 05 0a <code LE32>`, then `aa 05 01` | `api/ble_packet.build_diy_effect_packets` (unconfirmed) | Candidate for our DIY playback; test, since scene streams use `01 <parts> 02`. |
| App DIY list endpoint `appsku/v1/diys/groups-diys` (needs account token, fields `diyOpCodeBase64`/`effectStr`, `effectType`) | `api/auth.fetch_diy_groups` | Not in our docs; shows where app DIY frames can be fetched. |
| Scene mode report `aa 05 04 <code lo> <code hi>`; code is the catalogue `sceneCode` | issues #332, #337 | Use as the "which scene runs" readback on both lamps. |
| Music v3 effect codes (name to code table) and the zeroed-`33 05 01` cloud bug | `ble_packet.MUSIC_V3_EFFECT_CODES`, protocol reference 13.5 | The codes are from other lamp models; only "Rhythm 03" and "Shiny 31" overlap the H60B0's names. Verify per model. |
| MQTT status query `type:0`, `cmdVersion:2`, QoS 0 asks a device to push its status; app sends it every 30 to 60 s while the list is open | `api/mqtt.async_publish_status_query` | Same idea for our component's push model. |
| `ptReal` over AWS IoT carries `device` and `sku` inside `data` (LAN does not) | `api/mqtt.async_publish_ptreal` | Wire-format detail for a cloud-compatible shim. |
| Device topic only from `deviceExt.deviceSettings.topic` of the account device lists; gateway devices need the gateway's own topic | `api/auth._extract_topics_from_devices`, `async_publish_gateway_ptreal` | Not relevant to the lamps; avoid per-device topic subscriptions (doc: "do not subscribe to device topics"). |
| Account `login` and `iot/key` endpoint chain, client id `AP/<accountId>/<uuid>`, mutual TLS | `api/auth.py` | Confirms the cloud side we would have to speak if we ever keep cloud features. |
| Developer API scene call payload shape (`{id, paramId}`) | `models/commands.SceneCommand` | Relates the Developer API ids to the `sceneId`/`scenceParamId` of the library response (same pair, per #337). |

Good ideas to copy:

- Gate local writes on proven read health, and fall back in the same call; suppress writes (not reads) after repeated misses and re-arm after a cooldown.
- Merge changes arriving within a short window into one message, one frame per distinct value (PR #333), but use 150 ms or more and a frame cap.
- Treat sensitive frames as typed builders with clamps (bottom temperature, ripple speed, section index), not raw bytes.
- Keep a status-query burst to follow a lamp closely after a change.
- Restore "last set" values for write-only settings (ripple speed, zone colours), but show them as assumed, not confirmed.

Things to avoid:

- Reading `devStatus` as the truth for the H60B0 (known disagreement) or sending LAN power-off blindly.
- Relying on optimistic zone state or on cloud success codes.
- Sending separate `ptReal` messages back to back, or one with more than 18 frames.
- Using plaintext BLE writes for these lamps (they are dropped; the H60B0 needs the encrypted channel in our `govee-app.md`).
- Assuming the Developer API lists every DIY scene or any snapshot data.

### Open questions

- Does the DIY `01 02 04` header differ from the scene `01 <parts> 02` header, and does an H6072 or H60B0 accept it? No hardware confirmation upstream.
- Is a snapshot's data stored in the app, the cloud or the lamp? Nothing here decodes a snapshot id.
- Which section does the H60B0 turn off over the two-of-three limit, and does the rule come from the Wi-Fi chip or the controller? The PR and the community bridge differ.
- Does the H60B0 accept the zone frames over AWS IoT? PR #333 did not test it.
- What does LAN `status` return (the `pt` field)? The integration only has a probe for it, with no published result in the repository.
