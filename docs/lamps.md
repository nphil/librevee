# Govee lamps (H6072 Lyra, H60B0 Uplighter; H6095 projector, experimental)

Librevee controls these lamps either over Govee's **LAN API** (UDP on stock or custom firmware) or, for lamps running Librevee's ESPHome Wi-Fi firmware, over **encrypted ESPHome native API** (`aioesphomeapi`, instant state push) with optional **fast UDP port-4003 streaming** for high-rate effects. For stock lamps, enable *LAN Control* once in the Govee app. Routine lamp commands require no cloud, firmware change or Bluetooth. Scene and palette downloads, remote artwork and optional non-local AI providers can use the internet. For release status, hardware evidence and open work see the [lighting handoff](HANDOFF.md).

Code: `custom_components/librevee/` (`lan.py`, `esphome_transport.py`, `frames.py`, `lamp.py`, `scenes.py`, `looks.py`, `migration.py`, plus the entity platforms; `ai/` and `palettes/` for generated looks and palette libraries). Protocol background: [`devices/`](devices/README.md).

## Setup

**Settings → Devices & services → Add integration → Librevee → Govee LAN lamp.** Pick a lamp the scan found, or choose "Enter an IP address". One config entry per lamp; the heater hub entry is separate and untouched. The device identifier is the Govee device id from the scan reply.

- **Name:** the device name is what entity ids are made from (`light.<name>`, `select.<name>_scene`, ...). If the old `govee` integration still has a device with the same identifier, its name (user-set name wins), area and any user-set entity names and icons are offered/copied on first setup. This happens once and sends nothing to the lamp.
- **Options:** connection protocol (**Govee LAN (UDP)** or **Librevee ESPHome (encrypted, instant state push)**), status check interval (default 30 s, Govee LAN mode), H6072 segment count (1 to 8, default 8), and for ESPHome mode the API port (default 6053), 32-byte Noise encryption key, and **Fast UDP streaming (port 4003)** toggle (default on). Switching protocols happens in-place without changing `unique_id`, entity IDs, looks, automations, or the Librevee Light Card. Saving ESPHome mode validates the key format and tests the live connection + `lamp_*` actions first.
- **IP changes:** in Govee LAN mode, Librevee scans every 60 s while a lamp is silent and follows it to its new address (matched by **device id**). In ESPHome mode it matches by the **hardware address (MAC)**, which it learns from the lamp on the first connection (or, for a lamp that is already lost, from Home Assistant's own ESPHome entry with the same address and key) and stores in the entry (`address.py`). Three channels can name a new address:
  1. **DHCP:** Home Assistant hears the lamp ask for an address (same network only).
  2. **mDNS:** the lamp announces itself (`_esphomelib._tcp`; needs firmware with `librevee_ip_guard`, see [`devices/esphome-lamps.md`](devices/esphome-lamps.md)).
  3. **Lookup:** while a lamp is unreachable, one small DDP query is broadcast on UDP 4048, first after 10 s and then every 60 s. It finds a lamp that moved while Home Assistant was off, and works with any `ddp: true` firmware.

  Every candidate is checked first with a short encrypted connection: only a device that accepts the lamp's own key **and** reports its MAC is adopted, so a false announcement cannot take a lamp away. DHCP and the lookup do not cross subnets: a lamp on another subnet can only be followed over mDNS, and only if the router forwards it. A lost lamp is noticed after about 25 s and retried at least every 15 s.
- **Entity ids:** they are fixed to the old Govee ones (`light.<name>`, `light.<name>_side`, `switch.<name>_side_light`, ...; `lamp_entity_specs()` in `models.py` is the full list). Librevee creates the registry entries with those ids itself before the platforms add entities, so an assigned area or Home Assistant's newer naming (2026.12 adds the area) never changes them. Ids you rename later are left alone. If an id is still held by something else (typically the old Govee entities), Librevee does **not** fall back to `_2`: it logs a warning, raises a Repairs notice (`entity_ids_taken`) and fixes the id on the next reload once the other entity is gone.
- **Port 4002:** in Govee LAN mode, the shared UDP client opens both sockets or none; if port 4002 cannot be bound, setup retries (`ConfigEntryNotReady`) and discovery reports `cannot_listen`. Lamps in **ESPHome mode** do not bind port 4002 at all (fast UDP streaming sends from an ephemeral socket directly to port 4003).

## H6095 Star Light Projector (experimental)

The H6095 is in `models.py` as `verified=False`, `basic=True`, `colour_temp=False`: researched, never run on a unit ([`devices/h6095.md`](devices/h6095.md)). The config flow lists it as "untested" and adds a note, and setup logs a warning. It gets `light.<name>` (on/off, brightness, RGB only; attribute `experimental`), `binary_sensor.<name>_connected` and the two firmware sensors. It gets **no** scene, look, music, number, switch or refresh button, the scene list is never downloaded, and the `librevee.*` services and the `librevee/ai|effects|preview` WebSocket commands refuse it, because its scenes and zone frames have never been tried on a unit. The scene frames are prepared (`frames.h6095_scene_frames`: `a3` stream opcode `58` plus a `33 05 04 <code> 00 ff` selector, decoded from the app, unused until a hardware test) and the parameter format is decoded as far as the catalogue shows. The light card shows an H6095 as a basic card (header, power, brightness, colour row with Adjust, an "Untested model" note, no workspaces). Options: status interval only (no segment count). Everything below describes the H6072 and H60B0.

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
- Discovery: multicast `239.255.255.250:4001` plus unicast scans to known IPs; replies on `4002`. A lamp's address is always the **source address of the reply datagram**, never the `ip` field inside it, so a forged reply cannot make Home Assistant adopt another address. Govee LAN has no authentication: a LAN host can still answer a scan with a lamp's device id from its own address (in ESPHome mode the Noise handshake then fails and rediscovery recovers).
- Commands go to `<ip>:4003`. One queue per lamp: at least **150 ms** between messages, at most **12 frames** per `ptReal` message (longer lists are split), a newer queued item with the same key replaces the older one (and queues last), so slider drags do not pile up. Keys are per kind of change (colour, brightness, or colour + brightness together, per zone), so a colour-only update never replaces a queued colour + brightness one; changes that include a power frame are never replaced.
- **Stale commands:** an unsent command that waited more than **10 s** (`lan.QUEUE_TTL_S`; the lamp was away or its identity unproven) is dropped, never sent late. The lamp is then asked for its state and the model follows that report. A batch already started is never cut.
- **ESPHome transport:** the same queue, keys and 12-frame limit, but paced at **40 ms** (`ESPHOME_MESSAGE_INTERVAL_S`) because the firmware queues each action and drains one controller frame per 20–32 ms; the first command of an idle lamp goes out at once. The 150 ms rule above is for the stock UDP transport. A user's call (`light.turn_on`, card, services) waits until the actions are sent and raises `HomeAssistantError` if the lamp refused one; background polls and streams only log (one warning per 30 s).
- **Permissions:** every `librevee/*` WebSocket command and the sync services check the caller's read or control permission on the lamp's light entity (`Unauthorized` otherwise). Calls from automations carry no user and are trusted.
- `devStatus` every 30 s and about 1 s after each command.

## Live streams: colour, brightness and the controller's caps

Patched lamps (`stream_engine.py`: H6072 132 LEDs + two whites at 35 fps, H60B0 ring + ripple + bottom white at 50 fps) are driven by `E0` frames. `stream_pixels`, saved looks with a motion and synced groups all use it.

- **No gamma.** Nothing in the chain applies a gamma curve: the controller outputs linear duty (`duty = ceiling × byte / 255`), and the engine and the card preview blend in sRGB-encoded space. Palette spreading onto static segments (`palettes/layout.py`) blends in OKLab, so a static segment midpoint can differ slightly from the same midpoint in a live stream.
- **Order: caps first, then brightness.** `render_stream_frame` / `render_h60b0_stream_frame` render at 100 %, apply the controller's own power caps (a Python port of the firmware formulas, `h6072_controller_limits` / `h60b0_controller_limits`), then scale every byte by `brightness / 100` (round half up). Brightness is therefore linear below the caps and the bytes sent are already inside them: the controller changes nothing. At 100 % the bytes equal what the controller would have emitted.
- **Previews are uncapped by the backend.** `render_stream_preview_frames` (behind `librevee/effects/frames`) calls the same renderer with `limits=False` and brightness 100, i.e. the intended colours. Whoever draws a lamp preview applies the caps and then the brightness itself.

| Lamp | Caps mirrored from the controller (`stream_engine.py` constants) |
| --- | --- |
| H6072 | per pixel R+G+B ≤ **490** (`H6072_RGB_PIXEL_CAP`); each white channel ≤ **2399**; white pair sum ≤ **3118** (`H6072_WHITE_SUM_CAP`); combined load (RGB share + white share) ≤ **1024** units (`H6072_PSU_CAP_UNITS`), above which everything is scaled down together |
| H60B0 | ring pixel R+G+B ≤ **150** (`H60B0_RING_PIXEL_CAP`); ripple RGB sum ≤ **204**; each white pair (ripple, bottom) sum ≤ **255**; ripple zone ≤ **512** units; combined ≤ **1024** units at a 100 % budget (`H60B0_PSU_CAP_UNITS`; the `E7` power budget raises it to 100–150 %, passed only when the lamp supports it) |

Consequences you can see on the lamp: a white 255 is (163,163,163) on the H6072 and (50,50,50) on the H60B0 ring (ripple (68,68,68)); a ring white therefore reaches its cap at about 20 % of the 8-bit range, and full-drive bottom white next to a full ring and ripple scales all three zones to 2/3.

**H6072 kelvin whites.** A kelvin white look (still, breathe or sound motion; other motions keep their RGB so the motion stays visible) drives the white channels only, with RGB cleared, using the stock mixer (`ai/render.py::h6072_white_mix`, piecewise around 5500 K where both channels sit at 1559 of 2399, i.e. 65 % each, so the pair is not a 100 % split; see [`devices/h6072-light-controller.md`](devices/h6072-light-controller.md)). Sent counts match the stock mixer within the 1 % resolution of the warm/cold fields:

| Kelvin | warm % / cold % | ww / cw sent |
| --- | --- | --- |
| 2700 | 93 / 13 | 2231 / 312 |
| 4000 | 80 / 37 | 1919 / 888 |
| 5500 | 65 / 65 | 1559 / 1559 |
| 6500 | 46 / 75 | 1104 / 1799 |

The H60B0 bottom white maps 2700 / 4000 / 6500 K to 255/0, 168/87, 0/255.

**Motion behaviour.** `step` honours the stop positions (uneven stops show the requested colours). A palette rotate on a live stream wraps the colour curve, so a two-stop gradient keeps its ramp. `chase`, `comet` and `rain` heads are anti-aliased (one-LED tents): between consecutive 1 ms samples no colour byte jumps by more than about 50 levels (about 20 for chase and comet; the rain figure is the physical limit of two fast droplets crossing one LED), where hard-edged heads used to jump 190–215.

**Dropouts.** A lamp that loses its connection during a live look has 60 s to come back (`RESUME_WINDOW_S`): the look then goes on where its clock is by then, in step with synced lamps, and an H60B0 gets its ripple motor setting again. A lamp that comes back switched off stays off. After 60 s the look ends. If a sync listens to that lamp's microphone, it is switched on again (it is off after every lamp reboot).

**When a look ends.** A live look has its own brightness; the lamp underneath keeps the one from before. When the lamp shows its own light again it is given the level Home Assistant shows; a lamp switched off meanwhile gets it when it comes on. A preview goes back to the state before the first preview, also when two are started quickly, and a synced lamp rejoins its group if the other lamps still show the same look. The last lamp of a dissolved `sound` sync keeps the shared microphone until its look ends.

**Known limits.**
- The H6072 brightness floor is **3 %**, not 1 %: the patched controller computes `3 + 97 × brightness / 100`.
- Low levels are quantised: 1 % red is 3 (H6072) or 2 (H60B0); orange at 2 % is about (5,2,0). Dithering would fix it and is not done.
- The H60B0 `still` look samples `i/(n-1)`, so ring pixel 7 equals the last stop (the ring editor's 8 slices rely on it).

## Entities

Entity ids come from the device name (`<lamp>` below), HA's `has_entity_name` style.

| Entity | Both | H60B0 only | Notes |
| --- | --- | --- | --- |
| `light.<lamp>` | yes | | Power, brightness, RGB, colour temperature (H6072 2000–9000 K, H60B0 2700–6500 K), `effect` = scene. Attributes: `looks`, `active_look`, `state_source`, `music_on`, `controller_patched`; H6072 also `segment_count`, `segment_colors`; H60B0 also `zones`. On patched ESPHome lamps (`controller_patched: true`): `controller_patch_caps`, `controller_num_pixels`, `last_rf_key`, `microphone_enabled`. The live sound level is no attribute (each value would be a database row); the card gets it from the `librevee/microphone/subscribe` WebSocket subscription while its meter is on screen |
| `light.<lamp>_ripple`, `_side`, `_bottom` | | yes | One zone each. Bottom is white (colour temperature) only. Attributes: `zone` (on, brightness, rgb, kelvin); side also `segment_count`, `segment_colors` |
| `switch.<lamp>_ripple_light`, `_side_light`, `_bottom_light` | | yes | Same state model as the zone lights: always agree |
| `number.<lamp>_ripple_flow` | | yes | Ripple speed 0–100 (0 stops it) |
| `select.<lamp>_scene` | yes | | Built-in scenes; attributes `categories` = `{category: [scene names]}` and `icons` = `{scene name: picture URL}` (from the cached catalogue only, nothing is fetched for them; not recorded in history). "None" re-sends colour and brightness |
| `select.<lamp>_diy_scene`, `select.<lamp>_snapshot` | yes | | Saved looks of that kind; attribute `previews` = `{look name: up to 8 [r, g, b]}` (the look's first picture, for the card's tiles) |
| `switch.<lamp>_gradient` | yes | | Smooth colour blend between segments (`33 A3 <0\|1>`); last-set (`assumed_state`). Also toggled inside the card under Create → Colours ("Blend segments") |
| `select.<lamp>_music_mode`, `switch.<lamp>_music_mode`, `number.<lamp>_music_sensitivity` | yes | | Music mode (H6072: `33 05 0F` single-frame modes; H60B0: `33 05 13`; untested on hardware, see below) |
| `button.<lamp>_refresh_scenes` | yes | | Re-download the scene list |
| `binary_sensor.<lamp>_connected` | yes | | Link state; attributes: `host`, `transport` (`lan` or `esphome`), and `udp_stream` (when `esphome`) |
| `sensor.<lamp>_wi_fi_firmware`, `_controller_firmware` | yes | | Diagnostic; hardware versions as attributes |

**Two-of-three rule (H60B0).** The lamp lights at most two of ripple, side and bottom. Librevee mirrors the exact rule decoded from controller firmware `1.00.15` (`0x0100B9F4`): when two zones are on and a third is switched on, turning ripple or side on switches bottom off, and turning bottom on switches ripple off. Two zones (for example side + bottom, the grow-light pair) stay on together; the model never shows three zones on.

**Segments.** Index 0 is the top segment everywhere. H60B0 side ring: 8 slots, clockwise. H6072: 8 segments top to bottom (option `segment_count` for fewer).

## The light card

`custom:librevee-light-card` (version `1.0.0`) is one screen with no tabs: header and power; the lamp drawing with one status chip; a brightness bar that names what it controls; for the H60B0 three zone chips (Ripple, Ring, Bottom; a tap toggles, and the card warns when the [two-of-three rule](#entities) would switch another zone off); one colour row (two whites, colours that fit the lamp, "+" opens the inline **Adjust** panel with its target Whole lamp / Ripple / Ring / Bottom, Colour or White, and ripple speed and motor); a scenes rail (Surprise me first, then favourites and recents, All scenes); and a dock with four workspaces.

- **Scenes:** Govee, My looks and Palettes, with search, filters, stars, an "unlocked features" rail and themes. A **Play / Preview** switch decides whether a tap plays the item or previews it for 20 s and puts the lamp back.
- **Create:** Ideas (AI and rule-based looks), Colours (per-layer colours and the "Blend segments" switch), Motion (including the ripple motor) and Rooms (synced multi-lamp effects); each part shows only when it has content. The footer saves a look.
- **Music:** on/off, styles, sensitivity, and for patched lamps the hardware microphone toggle and level meter.
- **Settings:** wake, sleep, eye care, power budget, remote and buttons, and About this lamp.

A workspace is a full-screen sheet on a phone (the real lamp drawing stays in view in a band) and a centred window on wider screens; Escape or the browser's back button closes it. A card at least 620 px wide uses two columns with the lamp on the left. The drawing applies the controller's power caps, so a ring white looks as bright as the lamp can make it. A `tab:` key in old card YAML is accepted and ignored. A failed service call or WebSocket command shows its message in a toast and rolls the control back. The H6095 gets a basic card (header, brightness bar, colour row with Adjust, no workspaces).

## Light card and AI looks

- **Card resource.** `librevee-light-card.js` (served from `/librevee/`, like the heater card) is registered as a Lovelace module resource with `?v=<integration version>` the first time a lamp entry loads (storage mode only; otherwise add it by hand). Entries are updated in place on a version change.
- **Card title.** The card shows the lamp's name with its room in front when the name does not already start with it (two "Floor Lamp" devices read "Living Room Floor Lamp" and "Dining Room Floor Lamp"); the card option `name` overrides it. An off lamp's brightness reads "Off". The moving artwork resumes when Home Assistant re-attaches the card (view switch, layout change).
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
| `save_look` | `name`; `frames` (hex list) **or** `from_current: true` (the default when no frames are given); `kind` (`snapshot`/`diy`, default snapshot) | Saves a look. `from_current` builds the frames from the last-set zones, segments, colour and brightness. A frame list holds at most **1200** frames (about 15 s of pacing) |
| `apply_look` | `name`, `kind` | Plays a saved look |
| `rename_look` | `name`, `new_name`, `kind` | Renames |
| `delete_look` | `name`, `kind` | Deletes |
| `set_segments` | `segments` (0-based list), one of `rgb_color` / `color_temp_kelvin`, optional `brightness_pct` | Goes to the lamp's segmented light (H6072: the lamp light; H60B0: the side ring) whichever of the lamp's lights you target |
| `set_eye_protection` | `enabled`, `r`, `g`, `b` (`0–100`) | H6072 only: hardware RGB channel balance (`33 BA 01`, scales each channel by `50 + raw/2` %). Also inside the Light Card under **Settings** (eye care) |
| `set_wake` | `enabled`, `hour`, `minute`, `final_brightness`, `ramp_minutes`, `repeat_mask` | On-lamp Sunrise Wake routine (`33 12`, model-specific layout for H6072 and H60B0). Also inside the Light Card under **Settings** |
| `set_sleep` | `enabled`, `start_brightness`, `duration_minutes` | On-lamp Sleep Fade routine (`33 11`, model-specific layout for H6072 and H60B0). Also inside the Light Card under **Settings** |
| `sync_hardware` | *(none)* | ESPHome lamps only: queries read-only `AA` frames (`AA A3`, `AA 11`, `AA 12`, plus `AA BA 01` and `AA A5 1..3` on H6072) and updates state from `pt_reply` |
| `set_microphone` | `enabled` (`true`/`false`) | Patched ESPHome lamps only: toggles opt-in hardware microphone reports (`E2`/`E1`). Also inside the Light Card under **Music** (microphone toggle and level meter) |
| `set_motor` | `mode` (`stock`/`forward`/`reverse`/`pendulum`), `speed_hz` (`15–180`), `osc_period_s` (`3–60`) | Patched H60B0 ESPHome lamps only: direct ripple projector motor control (`E6`, including reverse, pendulum auto-oscillate, and ultra-slow `15–49 Hz` drift) without interrupting active streams. Also inside the Light Card: the Adjust panel with Ripple targeted, and Create → Motion |
| `set_power_budget` | `percent` (`100–150`) | Patched H60B0 ESPHome lamps only: opt-in combined 3-zone power budget (`E7`, default `100%` matching stock 24 W PSU; raises combined cap up to `150%` for upgraded power supplies while keeping every individual zone `<= 100%` of its stock hardware ceiling). Also inside the Light Card under **Settings → Power budget** |
| `stream_pixels` | `colors` (1–132 `[r, g, b]` triples), `gradient` (default `true`), `warm_white` (`0–100%`), `cold_white` (`0–100%`), `lease_ms` (`50–1000`, default `300`) | Patched H6072 and H60B0 ESPHome lamps: streams one frame over `E0`. H6072: 132-LED RGB + dual-white PWM. H60B0: the colours are upsampled onto the 8-LED ring and `warm_white`/`cold_white` drive the bottom white. Fewer colours than LEDs are smoothly upsampled (or divided into crisp bands when `gradient: false`) |
| `stop_stream` | *(none)* | Patched ESPHome lamps only: immediately releases an active `E0` pixel stream lease and restores normal lighting mode |
| `sync_stream` | `entity_ids` (2+ patched lamps, or HA target entities/devices/areas), `spec` (or convenience `motion`/`colors`/`speed`/`brightness`), `mode` (`mirror`/`wave`/`complement`, default `mirror`), optional `mic_source`, optional `name` | Cross-room synced HD streaming across 2+ patched lamps (mixed H6072 + H60B0 supported) from one shared master clock; in `sound` motion, shares one lamp's live microphone across all members (auto-enabling/restoring when needed). Also inside the Light Card under Create → Rooms when 2+ patched lamps exist |
| `stop_sync_stream` | optional `entity_id` (or target) | Stops the active cross-room sync group containing that lamp (or all active sync groups when omitted) and restores any auto-enabled shared microphone. If the lamp that owns the microphone was offline (or dropped) at that moment, the restore is owed: it is switched off when that lamp reconnects, unless another group uses it or the user had it on. Reloading or removing a lamp also takes it out of its group and switches such a microphone off |
| `send_frames` | `frames` (hex list) | Advanced: send raw frames, paced and batched. A frame is 20 bytes; up to 19 bytes are padded and get the XOR checksum added. At most **1200** frames per call (a longer list is refused, so it cannot hold a later "turn off" behind it for minutes) |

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
- **Gradient (`33 A3 <0|1>`).** Confirmed in both controller firmwares (`0x010035B3` on H6072, `0x0102BCA8` on H60B0) and exposed as `switch.<lamp>_gradient` (plus the "Blend segments" switch under Create → Colours); untested on hardware (especially whether H60B0 applies it visibly to the side ring).
- **H60B0 two-of-three drop rule.** Confirmed in controller firmware `1.00.15` (`0x0100B9F4`) to match `models.ZONE_ON_TURNS_OFF`; live observation on hardware is still useful as a sanity check.
- **H6072 segment brightness (`33 05 15 02` / `03`) and whole-bar white (`33 05 15 01` with Kelvin).** Segment count is firmware-capped at 8 (`h6072-light-controller.md`); the per-segment brightness and whole-bar white behaviour match disassembly, untested live.
- **Snapshot content.** `from_current` frames are built from the model; the exact set a given lamp accepts and reproduces has only been proven for the app's own list.
- **H60B0 `devStatus`** reliability (the reason its state is last-set).
- **Other migrations:** verify name and area overrides, missing or conflicting IDs, Repairs, dashboard references and downstream accessory assignments on each installation.
