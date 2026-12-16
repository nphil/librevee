# Govee lamps (H6072 Lyra, H60B0 Uplighter; H6095 projector, experimental)

Librevee controls these lamps either over Govee's **LAN API** (UDP on stock or custom firmware) or, for lamps running Librevee's ESPHome Wi-Fi firmware, over **encrypted ESPHome native API** (`aioesphomeapi`, instant state push) with optional **fast UDP port-4003 streaming** for high-rate effects. For stock lamps, enable *LAN Control* once in the Govee app. Routine lamp commands require no cloud, firmware change or Bluetooth. Scene and palette downloads, remote artwork and optional non-local AI providers can use the internet. For release status, hardware evidence and open work see the [lighting handoff](HANDOFF.md).

Code: `custom_components/librevee/` (`lan.py`, `esphome_transport.py`, `frames.py`, `lamp.py`, `scenes.py`, `looks.py`, `migration.py`, plus the entity platforms; `ai/` and `palettes/` for generated looks and palette libraries). Protocol background: [`devices/`](devices/README.md).

## Setup

**Settings → Devices & services → Add integration → Librevee → Govee LAN lamp.** Pick a lamp the scan found, or choose "Enter an IP address". One config entry per lamp; the heater hub entry is separate and untouched. The device identifier is the Govee device id from the scan reply.

- **Name:** the device name is what entity ids are made from (`light.<name>`, `select.<name>_scene`, ...). If the old `govee` integration still has a device with the same identifier, its name (user-set name wins), area and any user-set entity names and icons are offered/copied on first setup. This happens once and sends nothing to the lamp.
- **Options:** connection protocol (**Govee LAN (UDP)** or **Librevee ESPHome (encrypted, instant state push)**), status check interval (default 30 s, Govee LAN mode), H6072 segment count (1 to 8, default 8), and for ESPHome mode the API port (default 6053), 32-byte Noise encryption key, and **Fast UDP streaming (port 4003)** toggle (default on). Switching protocols happens in-place without changing `unique_id`, entity IDs, looks, automations, or the Librevee Light Card. Saving ESPHome mode validates the key format and tests the live connection + `lamp_*` actions first.
- **IP changes:** while a lamp is silent in Govee LAN mode, Librevee scans again every 60 s and follows it to a new address (matched by **device id**). In ESPHome mode, `aioesphomeapi.ReconnectLogic` handles automatic reconnection.
- **Entity ids:** they are fixed to the old Govee ones (`light.<name>`, `light.<name>_side`, `switch.<name>_side_light`, ...; `lamp_entity_specs()` in `models.py` is the full list). Librevee creates the registry entries with those ids itself before the platforms add entities, so an assigned area or Home Assistant's newer naming (2026.12 adds the area) never changes them. Ids you rename later are left alone. If an id is still held by something else (typically the old Govee entities), Librevee does **not** fall back to `_2`: it logs a warning, raises a Repairs notice (`entity_ids_taken`) and fixes the id on the next reload once the other entity is gone.
- **Port 4002:** in Govee LAN mode, the shared UDP client opens both sockets or none; if port 4002 cannot be bound, setup retries (`ConfigEntryNotReady`) and discovery reports `cannot_listen`. Lamps in **ESPHome mode** do not bind port 4002 at all (fast UDP streaming sends from an ephemeral socket directly to port 4003).

## H6095 Star Light Projector (experimental)

The H6095 is in `models.py` as `verified=False`, `basic=True`, `colour_temp=False`: researched, never run on a unit ([`devices/h6095.md`](devices/h6095.md)). The config flow lists it as "untested" and adds a note, and setup logs a warning. It gets `light.<name>` (on/off, brightness, RGB only; attribute `experimental`), `binary_sensor.<name>_connected` and the two firmware sensors. It gets **no** scene, look, music, number, switch or refresh button, the scene list is never downloaded, and the `librevee.*` services and the `librevee/ai|effects|preview` WebSocket commands refuse it, because its scenes and zone frames have never been tried on a unit. The scene frames are prepared (`frames.h6095_scene_frames`: `a3` stream opcode `58` plus a `33 05 04 <code> 00 ff` selector, decoded from the app, unused until a hardware test) and the parameter format is decoded as far as the catalogue shows. The light card shows an H6095 as a basic card (power, brightness, colour, an "Untested model" note, no tabs). Options: status interval only (no segment count). Everything below describes the H6072 and H60B0.

## How state works

The lamp only reports power, brightness and colour (`devStatus`), and the H60B0 does so unreliably. So:

- **H6072:** power, brightness and colour follow `devStatus`.
- **H60B0:** everything is "last set" (an optimistic model). `devStatus` is only used to learn the first power state.
- Zones, ripple speed, scene, look, music and segment colours are always "last set". Entities that are last-set report `assumed_state: true` and `state_source: "last_set"`.
- The model is saved in `.storage` and restored after a restart. **Restoring never sends a command to the lamp.**
- Entities are unavailable while the lamp does not answer (3 missed polls); `binary_sensor.<lamp>_connected` always shows the link.

## LAN layer

- **Identity:** a lamp only counts as connected, and receives commands, after a scan reply from its address carried **its own device id** (`devStatus` replies carry no id). Until then only identity probes (unicast scans) and status requests go out and queued commands wait. A reply with another id disconnects the lamp and pauses writes. Every 10th status poll re-checks the id, and a lost lamp must prove itself again.
- One shared client serves all lamps; acquiring/releasing it and creating the looks store are serialised by locks, and the client is published only after it started.
- Discovery: multicast `239.255.255.250:4001` plus unicast scans to known IPs; replies on `4002`.
- Commands go to `<ip>:4003`. One queue per lamp: at least **150 ms** between messages, at most **12 frames** per `ptReal` message (longer lists are split), a newer queued item with the same key replaces the older one (and queues last), so slider drags do not pile up. Keys are per kind of change (colour, brightness, or colour + brightness together, per zone), so a colour-only update never replaces a queued colour + brightness one; changes that include a power frame are never replaced.
- `devStatus` every 30 s and about 1 s after each command.

## Entities

Entity ids come from the device name (`<lamp>` below), HA's `has_entity_name` style.

| Entity | Both | H60B0 only | Notes |
| --- | --- | --- | --- |
| `light.<lamp>` | yes | | Power, brightness, RGB, colour temperature (H6072 2000–9000 K, H60B0 2700–6500 K), `effect` = scene. Attributes: `looks`, `active_look`, `state_source`, `music_on`, `controller_patched`; H6072 also `segment_count`, `segment_colors`; H60B0 also `zones`. On patched ESPHome lamps (`controller_patched: true`): `controller_patch_caps`, `controller_num_pixels`, `last_rf_key`, `microphone_enabled`, `microphone_level`, `microphone_peak`, `microphone_beat` |
| `light.<lamp>_ripple`, `_side`, `_bottom` | | yes | One zone each. Bottom is white (colour temperature) only. Attributes: `zone` (on, brightness, rgb, kelvin); side also `segment_count`, `segment_colors` |
| `switch.<lamp>_ripple_light`, `_side_light`, `_bottom_light` | | yes | Same state model as the zone lights: always agree |
| `number.<lamp>_ripple_flow` | | yes | Ripple speed 0–100 (0 stops it) |
| `select.<lamp>_scene` | yes | | Built-in scenes; attributes `categories` = `{category: [scene names]}` and `icons` = `{scene name: picture URL}` (from the cached catalogue only, nothing is fetched for them; not recorded in history). "None" re-sends colour and brightness |
| `select.<lamp>_diy_scene`, `select.<lamp>_snapshot` | yes | | Saved looks of that kind; attribute `previews` = `{look name: up to 8 [r, g, b]}` (the look's first picture, for the card's tiles) |
| `switch.<lamp>_gradient` | yes | | Smooth colour blend between segments (`33 A3 <0\|1>`); last-set (`assumed_state`). Also toggled inside the card under Studio → Build it by hand |
| `select.<lamp>_music_mode`, `switch.<lamp>_music_mode`, `number.<lamp>_music_sensitivity` | yes | | Music mode (H6072: `33 05 0F` single-frame modes; H60B0: `33 05 13`; untested on hardware, see below) |
| `button.<lamp>_refresh_scenes` | yes | | Re-download the scene list |
| `binary_sensor.<lamp>_connected` | yes | | Link state; attributes: `host`, `transport` (`lan` or `esphome`), and `udp_stream` (when `esphome`) |
| `sensor.<lamp>_wi_fi_firmware`, `_controller_firmware` | yes | | Diagnostic; hardware versions as attributes |

**Two-of-three rule (H60B0).** The lamp lights at most two of ripple, side and bottom. Librevee mirrors the exact rule decoded from controller firmware `1.00.15` (`0x0100B9F4`): when two zones are on and a third is switched on, turning ripple or side on switches bottom off, and turning bottom on switches ripple off. Two zones (for example side + bottom, the grow-light pair) stay on together; the model never shows three zones on.

**Segments.** Index 0 is the top segment everywhere. H60B0 side ring: 8 slots, clockwise. H6072: 8 segments top to bottom (option `segment_count` for fewer).

## Light card and AI looks

- **Card resource.** `librevee-light-card.js` (served from `/librevee/`, like the heater card) is registered as a Lovelace module resource with `?v=<integration version>` the first time a lamp entry loads (storage mode only; otherwise add it by hand). Entries are updated in place on a version change.
- **Card title.** The card shows the lamp's name with its room in front when the name does not already start with it (two "Floor Lamp" devices read "Living Room Floor Lamp" and "Dining Room Floor Lamp"); the card option `name` overrides it. An off lamp's brightness reads "Off". The docked mini preview and the moving artwork resume when Home Assistant re-attaches the card (view switch, layout change).
- **Whole-lamp brightness and colour reach the lit zones (H60B0).** Whole-lamp brightness and white temperature update the model for every lit zone; RGB applies to ripple and side only. White temperature reaching the downlight was observed on hardware. Unlit zones retain their values. The [two-of-three rule](#entities) applies only when a third zone is requested; switching on the side ring alongside the downlight does not by itself drop the downlight.
- **Manual edits clear the active look.** Any change made by hand (brightness, colour, zone, segments, ripple speed, raw frames) clears `active_look`, so `librevee.save_look` with `from_current` saves what is on now, not the scene it started from.
- **Preview.** `librevee/preview/start|keep|stop` plays a scene, look, palette or AI look for 1 to 120 seconds (default 20) and puts the lamp back as it was (including off); any manual change keeps the user's change instead. The light's `preview` attribute is `{name, until}` while one runs. `librevee/effects/frames` returns a loop of colours the card draws for an item (`approximate: true` when it moves); see [`ai-effects.md`](ai-effects.md).
- **Native effects.** An AI look or palette with a motion (`flow`, `breathe`, `twinkle`, `chase`, `step`) is encoded as the lamp's own effect (`effects/encoder.py`) and played with the custom selector `0x0192`; the lamp animates it by itself. The light's `active_look` is then `{kind: "native", name}` and the lamp state keeps the frames, so a preview or undo restores it. See [`ai-effects.md`](ai-effects.md).
- **Zone lights.** Turning on an off zone light enables it with or without a colour. The two-of-three rule only displaces another zone if both others were already lit.
- **AI looks and palettes.** `librevee/ai/*` and `librevee/palettes/*` serve the card; see [AI looks](ai-effects.md) and [palette sources](palette-sources.md). Use **Add integration → Librevee → AI looks** to select an HA AI Task entity or dedicated conversation agent with “Control Home Assistant” off. Creating the agent in HA does not select it in Librevee. Check `librevee/ai/status` for the configured provider. A direct OpenAI-compatible endpoint is optional, not required. Built-in rules work without a provider.

## Scenes

The scene list comes from Govee's public light-effect library (the one the app uses), fetched once per SKU and cached in `.storage/librevee.scenes_<sku>`. Scenes then work **offline from the cache**. When the cache is empty Librevee tries one download in the background; `button.<lamp>_refresh_scenes` re-fetches (on failure the cache is kept). A scene is played by an `a3` data stream followed by `33 05 04 <code>`, sent as one `ptReal` message when it fits. The H6072 stream is opcode `02` with the catalogue parameter; the H60B0 stream is opcode `5a` with the re-packed parameter (effect block, ripple block), as the lamp's firmware expects. An unknown scene name (or one that cannot be built) is rejected with `ServiceValidationError` **before** anything is sent or the lamp is switched on.

## Looks (saved states and DIY effects)

A look is a named list of raw frames, stored in `.storage/librevee.looks` per lamp and kind (`snapshot` or `diy`) and shown in `select.<lamp>_snapshot` / `select.<lamp>_diy_scene` and in the light's `looks` attribute. This is the same idea as the app's snapshot, which is simply a list of ordinary commands.

- **Applying a look updates the model.** The frames are read back into the state (master brightness, zone power with the lamp's two-of-three rule, ripple speed, ring/segment colours, kelvin and brightness, gradient `33 A3`, and music mode; H6072 segment colour/brightness including `33 05 15 03`, H60B0 `33 05 2C 03 03` and `33 05 2C 04`), so the entities show what the look did. Fields a look does not mention keep their value. A frame Librevee cannot read makes the affected state unknown (H60B0 zone power becomes unknown, H6072 segments are cleared) rather than guessed. Scene data frames are ignored.
- **Segments are saved faithfully.** On H60B0, each side-ring segment keeps its own colour *or* colour temperature and its own brightness. On H6072, each of the 8 segments keeps its own RGB colour and brightness, while any Kelvin write clears all RGB segments and drives whole-bar white PWM (matching controller firmware `0x010040EA`). `from_current` rebuilds them: the whole-lamp/zone colour first, then grouped per-segment colour and brightness frames (plus `33 A3` when gradient has been set). A later whole-lamp or whole-zone colour clears the per-segment colours; a zone brightness change clears the per-segment brightness.

## Services (domain `librevee`, target: a lamp light entity)

Each service runs **once per lamp**, however many of its lights are targeted (for example a device target). Targeting the heater's night light gives a `ServiceValidationError`.


| Service | Fields | Does |
| --- | --- | --- |
| `save_look` | `name`; `frames` (hex list) **or** `from_current: true` (the default when no frames are given); `kind` (`snapshot`/`diy`, default snapshot) | Saves a look. `from_current` builds the frames from the last-set zones, segments, colour and brightness |
| `apply_look` | `name`, `kind` | Plays a saved look |
| `rename_look` | `name`, `new_name`, `kind` | Renames |
| `delete_look` | `name`, `kind` | Deletes |
| `set_segments` | `segments` (0-based list), one of `rgb_color` / `color_temp_kelvin`, optional `brightness_pct` | Goes to the lamp's segmented light (H6072: the lamp light; H60B0: the side ring) whichever of the lamp's lights you target |
| `set_eye_protection` | `enabled`, `r`, `g`, `b` (`0–100`) | H6072 only: hardware RGB channel balance (`33 BA 01`, scales each channel by `50 + raw/2` %). Also inside the Light Card under **Routines & lamp settings** |
| `set_wake` | `enabled`, `hour`, `minute`, `final_brightness`, `ramp_minutes`, `repeat_mask` | On-lamp Sunrise Wake routine (`33 12`, model-specific layout for H6072 and H60B0). Also inside **Routines & lamp settings** |
| `set_sleep` | `enabled`, `start_brightness`, `duration_minutes` | On-lamp Sleep Fade routine (`33 11`, model-specific layout for H6072 and H60B0). Also inside **Routines & lamp settings** |
| `sync_hardware` | *(none)* | ESPHome lamps only: queries read-only `AA` frames (`AA A3`, `AA 11`, `AA 12`, plus `AA BA 01` and `AA A5 1..3` on H6072) and updates state from `pt_reply` |
| `set_microphone` | `enabled` (`true`/`false`) | Patched ESPHome lamps only: toggles opt-in hardware microphone reports (`E2`/`E1`). Also inside the Light Card under **Routines & lamp settings → Custom firmware** |
| `set_motor` | `mode` (`stock`/`forward`/`reverse`/`pendulum`), `speed_hz` (`15–180`), `osc_period_s` (`2–60`) | Patched H60B0 ESPHome lamps only: direct ripple projector motor control (`E6`, including reverse, pendulum auto-oscillate, and ultra-slow `15–49 Hz` drift) without interrupting active streams. Also inside the Light Card on the Light tab and Studio |
| `set_power_budget` | `percent` (`100–150`) | Patched H60B0 ESPHome lamps only: opt-in combined 3-zone power budget (`E7`, default `100%` matching stock 24 W PSU; raises combined cap up to `150%` for upgraded power supplies while keeping every individual zone `<= 100%` of its stock hardware ceiling). Also inside **Routines & lamp settings → Custom firmware** |
| `stream_pixels` | `colors` (1–132 `[r, g, b]` triples), `gradient` (default `true`), `warm_white` (`0–100%`), `cold_white` (`0–100%`), `lease_ms` (`50–1000`, default `300`) | Patched H6072 ESPHome lamps only: streams a 132-LED RGB + dual-white PWM frame over `E0`. Fewer than 132 colours are smoothly upsampled across all 132 LEDs (or divided into crisp bands when `gradient: false`) |
| `stop_stream` | *(none)* | Patched ESPHome lamps only: immediately releases an active `E0` pixel stream lease and restores normal lighting mode |
| `sync_stream` | `entity_ids` (2+ patched lamps, or HA target entities/devices/areas), `spec` (or convenience `motion`/`colors`/`speed`/`brightness`), `mode` (`mirror`/`wave`/`complement`, default `mirror`), optional `mic_source`, optional `name` | Cross-room synced HD streaming across 2+ patched lamps (mixed H6072 + H60B0 supported) from one shared master clock; in `sound` motion, shares one lamp's live microphone across all members (auto-enabling/restoring when needed). Also inside Studio (**Sync rooms**) when 2+ patched lamps exist |
| `stop_sync_stream` | optional `entity_id` (or target) | Stops the active cross-room sync group containing that lamp (or all active sync groups when omitted) and restores any auto-enabled shared microphone |
| `send_frames` | `frames` (hex list) | Advanced: send raw frames, paced and batched. A frame is 20 bytes; up to 19 bytes are padded and get the XOR checksum added |

## Events (patched ESPHome lamps)

| Event | Payload fields | Fires when |
| --- | --- | --- |
| `librevee_rf_remote` | `entity_id`, `device_id`, `name`, `key`, `code`, `seq` | Patched H6072: each physical RF remote button press pushed over `E5` (`power`, `brightness_up`, `brightness_down`, `cooler`, `warmer`, `color_cycle`, `music_cycle`, or hex code). Initial cached state on connect/reconnect is skipped; repeated presses of the same button carry a new `seq` and always fire. |
| `librevee_button` | `entity_id`, `device_id`, `name`, `button`, `event`, `btn_id`, `event_id`, `seq` | Patched H60B0: each physical `PB1`/`PB5` button gesture pushed over `E5` (14 gestures: click, double, hold, release, multi-press). Also hands back control immediately by stopping any active stream or preview. |

## Verified and unverified

Verified on real lamps (2026-12-14, LAN `ptReal`): scene streams on both lamps, including a new H60B0 effect and the longest H60B0 scene (“Carnival”, 18 frames in two messages 200 ms apart); replaying the app's 12-frame H60B0 snapshot; H6072 segment colour and mask bit order (bit 7 = top); zone power. Ripple speed and side-segment frames are based on observed app traffic.

The first two-lamp migration retained the existing master light IDs. The Lighting dashboard, grow-light automation, nine script targets/options, HomeKit bridge and external sync configuration were checked in HA. This is not proof of accessory identity in Apple Home or that every consumer has run successfully.

**Not verified on hardware (check before relying on them):**

- **Native motions.** `flow` (H6072) and `breathe` (H60B0) are verified on the lamps. The bytes `effects/encoder.py` builds for `twinkle`, `chase`, `step` and the other lamp/motion pairs follow the firmware reading but are not yet checked (speed, depth, chase direction).
- **Music mode.** Firmware + app analysis (2026-12-15) proved the split and Librevee now sends the firmware-matched command per model: **H6072** uses `33 05 0F <submode> <sensitivity> [extra]` (the 7 single-frame modes: Energic, Dynamic, Calm, Bounce, Hopping, Strike, Vibrate; `h6072-light-controller.md` §5), and **H60B0** uses `33 05 13 <mode> <sensitivity>` (`h60b0-light-controller.md` §3). Neither has been live-tested on hardware yet.
- **Gradient (`33 A3 <0|1>`).** Confirmed in both controller firmwares (`0x010035B3` on H6072, `0x0102BCA8` on H60B0) and exposed as `switch.<lamp>_gradient` (plus a toggle under Studio → Build it by hand); untested on hardware (especially whether H60B0 applies it visibly to the side ring).
- **H60B0 two-of-three drop rule.** Confirmed in controller firmware `1.00.15` (`0x0100B9F4`) to match `models.ZONE_ON_TURNS_OFF`; live observation on hardware is still useful as a sanity check.
- **H6072 segment brightness (`33 05 15 02` / `03`) and whole-bar white (`33 05 15 01` with Kelvin).** Segment count is firmware-capped at 8 (`h6072-light-controller.md`); the per-segment brightness and whole-bar white behaviour match disassembly, untested live.
- **Snapshot content.** `from_current` frames are built from the model; the exact set a given lamp accepts and reproduces has only been proven for the app's own list.
- **H60B0 `devStatus`** reliability (the reason its state is last-set).
- **Other migrations:** verify name and area overrides, missing or conflicting IDs, Repairs, dashboard references and downstream accessory assignments on each installation.
