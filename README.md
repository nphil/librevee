<p align="center">
  <img src="assets/logo.svg" alt="Librevee" width="320" />
</p>

# Librevee

**100% local control for Govee smart appliances in Home Assistant — with zero disassembly, zero soldering, and zero cloud.**

Librevee pairs local device control with custom Lucent dashboard cards. The lamps use the stock LAN API; the heater has two replacement firmware options. Optional catalogue downloads and remote AI providers are separate from local lamp control.

### Supported Devices

| Model | Device | Firmware Options | Status |
| --- | --- | --- | --- |
| **H7131** | Govee Smart Space Heater | Patched Stock (`1.00.30`) **or** Full ESPHome (`librevee_h7131`) | Supported |
| **H6072** | Govee Lyra floor lamp | Stock firmware (Govee LAN API, see [`docs/lamps.md`](docs/lamps.md)) **or** Full ESPHome (`librevee_lamp`, [`esphome/librevee-h6072.yaml`](esphome/librevee-h6072.yaml)) with encrypted HA backend, fast UDP & direct DDP (`:4048` Hyperion/SignalRGB/LedFX/WLED) streaming, cross-room sync, and A/B OTA rollback | Supported (LAN & ESPHome) |
| **H60B0** | Govee Uplighter floor lamp | Stock firmware (Govee LAN API, see [`docs/lamps.md`](docs/lamps.md)) **or** Full ESPHome (`librevee_lamp` with `model: h60b0`, [`esphome/librevee-h60b0.yaml`](esphome/librevee-h60b0.yaml)) with encrypted HA backend, live `AA 42` zones, fast UDP & direct DDP (`:4048`) streaming, cross-room sync + shared mic, A/B OTA rollback, and optional Patch 2 v2 controller support (3-zone 50 fps streaming, motor control, power budget, cold-start mic) | Supported (LAN & ESPHome) |
| **H6095** | Govee Star Light Projector (Nebula) | Stock firmware, Govee LAN API (see [`docs/devices/h6095.md`](docs/devices/h6095.md)) | **Experimental, untested**: power, brightness, colour only |
| *More coming* | Ambient lights, fans, and additional heaters | Modular layout (`components/librevee_<model>/`, `esphome/`, `custom_components/librevee/`; the lamp builds are [H6072](docs/devices/esphome-lamps.md#h6072-build) and [H60B0](docs/devices/esphome-lamps.md#h60b0-build)) | Extensible platform |

**Lamps (H6072, H60B0; the H6095 projector with fewer features)** need no flashing: switch on *LAN Control* in the Govee app, then **Add integration → Librevee → Govee LAN lamp**. You get the light, scenes (cached, work offline), saved looks, segment control, and for the H60B0 the ripple/side/bottom zones, all on the **Librevee Light Card**: one screen with the lamp, a brightness bar, zone chips, a colour row with an Adjust panel and a scenes rail, plus four workspaces (Scenes, Create, Music, Settings) behind the dock ([`docs/lamps.md`](docs/lamps.md#the-light-card)). The stock UDP path keeps at least 150 ms between messages; the encrypted ESPHome path sends the first command at once and then every 40 ms, drops commands that waited over 10 s while the lamp was away, and reports a refused action as an error. Every `librevee/*` WebSocket command checks the user's permission on the lamp. If your H6072 or H60B0 runs Librevee's ESPHome Wi-Fi firmware, you can switch the same lamp entry in-place under **Configure** to **Librevee ESPHome (encrypted, instant state push)** with optional fast UDP port-4003 streaming — keeping every entity ID, look, automation, and the Librevee Light Card unchanged. Optional: **AI looks** (add "AI looks" from the same menu to use your own model; without it, built-in rules design the looks) and a palette gallery for the Librevee light card. Details, entity list, services and what is still unverified: [`docs/lamps.md`](docs/lamps.md).

**Continuing the lighting work or diving into the firmware?** Start with the [**Lamp Firmware & Platform Architecture Guide**](docs/devices/lamp-firmware-architecture.md) for the complete 4-chip system diagram, verified flash maps, `E0`–`E7` protocol, dual-layer A/B rollback, and codebase map, plus the [lighting handoff](docs/HANDOFF.md) for release boundaries and open decisions. Both the H6072 Lyra and H60B0 Uplighter ESPHome Wi-Fi paths (and optional custom lighting controller firmwares) are live-verified on hardware. The ESPHome lamp YAMLs keep an open fallback hotspot on purpose (the way back in never depends on a remembered password) and set `api: reboot_timeout: 0s` so a Home Assistant or router outage never reboots the lamp towards a stock rollback. The current release and its firmware tags are at the top of the [handoff](docs/HANDOFF.md). The installation and rollback steps below are for the **H7131 heater only**.

---

## Choose Your Firmware Option (H7131)

Both options run **100% locally on your LAN**, work with the **same Librevee Heater Card**, and require **no screwdriver or serial adapter**:

| Feature | Option A: Patched Stock (`1.00.30`) | Option B: Full ESPHome (`librevee_h7131`) |
| --- | --- | --- |
| **Cloud dependency** | None (talks only to Home Assistant over local MQTT `:18883`) | None (native ESPHome encrypted API) |
| **Time to set up** | ~5 minutes (pre-built binary included) | ~10 minutes (compile in ESPHome Device Builder + 1 wireless flash) |
| **Controls** | Power, Low/Med/High/Auto/Fan, Target Temp, Auto Stop, Oscillation, Child Lock, RGB Night Light | Everything in Option A **plus** night mode (all lights off but the red power light), Shutdown Timer (0–1440 min), 24h Cutoff Remaining, external HA room temperature sensor for Auto mode, 60 fps custom multi-colour night-light effects (`Custom` + `Heater Glow` + built-in presets), direct `DDP :4048` low-latency night-light streaming, optional read-only 2 MiB flash backup, light button with single, double and triple press, Panel Interaction events, live fault diagnostics |
| **Future updates** | Local `/ota` endpoint in Librevee | Automatic Wi-Fi updates in **ESPHome Device Builder** |
| **Rollback to stock `1.00.29`** | Supported wirelessly | Supported (keep stock slot or re-flash) |

> **Recommended path:** Flash **Option A (Patched Stock `1.00.30`)** first so your heater immediately drops the Govee cloud and talks to Home Assistant locally. You can stay on Option A indefinitely, or upgrade straight from Option A to **Option B (ESPHome)** wirelessly whenever you want full open-source firmware.

---

## Step 1: Install Librevee in Home Assistant

Install the **Librevee** integration first — it provides both the local MQTT/OTA hub (for Option A) and the bundled **Librevee Heater Card** (for both Option A and Option B).

1. Open **Home Assistant Marketplace** (HACS) -> **Integrations** -> menu (`⋮`) -> **Custom repositories**.
2. Add `https://github.com/nphil/librevee` with category **Integration**.
3. Search for **Librevee**, click **Download**, and restart Home Assistant.
4. Go to **Settings -> Devices & services -> Add integration -> Librevee**.
5. Keep the defaults (`0.0.0.0`, MQTT port `18883`, local `/ota` endpoint enabled) and submit.
   - If you only use **Option B (ESPHome)**, you can uncheck the MQTT hub and OTA endpoint and still keep the bundled **Librevee Heater Card** registered automatically.
   - The local MQTT broker has **no passwords** (the stock heater firmware cannot send any), so keep port `18883` on your trusted LAN. It refuses a second client address while a heater session is live, tracks at most 16 devices, and the `/ota` endpoint accepts at most a 16 KiB request body.

---

## Step 2: Liberate Your H7131 Wirelessly

### Option A: Patched Stock Firmware (`1.00.30`)

Stock firmware `1.00.29` checks `app.govee.com` / `device.govee.com` for updates. A **temporary** local DNS override lets your heater download `H7131_SW1.00.30_LOCAL.bin` over your LAN once — after which it connects directly to your local hostname (`govee-local.nateshome.net:18883` by default, or any LAN hostname you build with [`tools/patch_h7131.py`](tools/patch_h7131.py)).

1. **(Optional) Build for your own LAN hostname** if you are not using `govee-local.nateshome.net`:
   ```bash
   python3 tools/patch_h7131.py \
     --stock firmware/H7131_SW1.00.29_OTA.bin \
     --out firmware/H7131_SW1.00.30_LOCAL.bin \
     --mqtt-host your-ha-host.local \
     --mqtt-port 18883 \
     --ota-url http://your-ha-host.local/ota \
     --serial 10030
   ```
2. **Create a permanent local DNS record** on your router (e.g. UniFi DNS) pointing your local hostname (`govee-local.nateshome.net`) to your **Home Assistant IP**.
3. **Start the temporary flasher** on a machine on your LAN (note its IP, e.g. `192.168.1.75`):
   ```bash
   python3 tools/ota_and_mqtt_server.py \
     --bind-ip 192.168.1.75 \
     --fw firmware/H7131_SW1.00.30_LOCAL.bin
   ```
4. **Add a temporary DNS override** on your router pointing `app.govee.com` (and `device.govee.com` if needed) to the flasher IP (`192.168.1.75`).
5. **Unplug the heater for 5 seconds and plug it back in.** Watch the flasher log:
   - `OTA OFFER -> ... 1.00.29 -> 1.00.30`
   - `OTA DOWNLOAD COMPLETE -> ... 872260/872260 bytes`
   - The heater reboots automatically in ~15 seconds and connects to Home Assistant on port `18883`.
6. **Complete the Temporary DNS Cleanup Checklist below immediately!**

#### Temporary DNS Cleanup Checklist

Leave **zero** temporary changes behind once the heater connects to Home Assistant:

- [ ] Stop `tools/ota_and_mqtt_server.py` (`Ctrl+C`).
- [ ] Delete the temporary `app.govee.com` DNS override on your router.
- [ ] Delete the temporary `device.govee.com` DNS override (if you added one).
- [ ] Verify `nslookup app.govee.com` resolves to public internet again.
- [ ] Confirm your permanent local DNS record (`govee-local.nateshome.net` -> Home Assistant IP) is still in place (needed for Option A; can also be removed once all heaters move to Option B).

---

### Option B: Full Open-Source ESPHome (`librevee_h7131`)

Once your heater is ready (either from stock `1.00.29` or from patched stock `1.00.30`), you can flash full open-source ESPHome wirelessly — **zero wires, zero case opening**:

1. Open **ESPHome Device Builder** in Home Assistant and create a new device using [`esphome/librevee-h7131.yaml`](esphome/librevee-h7131.yaml). Your ESPHome `secrets.yaml` needs `wifi_ssid`, `wifi_password` and `api_encryption_key`; the key protects both control and firmware updates of the heater.
2. Click **Install -> Manual download** to compile and download `firmware.ota1.bin`.
3. Package the compiled binary with [`tools/prepare_esphome_ota.py`](tools/prepare_esphome_ota.py) (bumps `ImageHeader.serial` to `10040`, signs all AmebaZ2 HMAC-SHA256 digests, and appends Govee's trailing `sum32` checksum):
   ```bash
   python3 tools/prepare_esphome_ota.py firmware.ota1.bin \
     --out firmware/librevee-h7131-esphome.ota.bin \
     --serial 10040
   ```
4. Serve `firmware/librevee-h7131-esphome.ota.bin` over local OTA (full step-by-step instructions in [`docs/esphome.md`](docs/esphome.md)).
5. Power-cycle the heater once. It downloads ESPHome, reboots, joins Wi-Fi, and appears automatically in Home Assistant under **Settings -> Devices & services -> ESPHome**!

#### Updating ESPHome Later

Because [`esphome/librevee-h7131.yaml`](esphome/librevee-h7131.yaml) pulls `librevee_h7131` via `external_components` from `https://github.com/nphil/librevee@main`, every future ESPHome or Librevee update is a single click (**Update -> Wirelessly**) inside **ESPHome Device Builder**. You never need `prepare_esphome_ota.py` or temporary DNS again.

The ESPHome firmware is built to fail toward less heat: power OFF is confirmed and repeated, heat is refused without a fresh status from the heater's controller, and Auto mode stops heating when its temperature reading cannot be trusted. See [Safety behavior](docs/esphome.md#safety-behavior).

---

## Step 3: Add the Librevee Heater Card

The Librevee integration automatically registers `/librevee/librevee-heater-card.js` as a Lovelace module resource — no manual resource URL needed.

1. Open any dashboard -> **Edit -> Add card -> Search "Librevee Heater Card"**.
2. Pick your heater's **Climate** entity (works identically for **Option A Patched Stock** and **Option B ESPHome**!).
3. The card auto-discovers all sibling entities (temperature, oscillation, child lock, display sleep, RGB night light, shutdown timer, 24h cutoff, and safety fault alerts) and offers a visual editor for finish (`white` / `black`), custom entity overrides and an optional **Thermostat** section (below). On an ESPHome heater the settings sheet also has **Room temperature sensor**: pick any Home Assistant temperature sensor and Auto mode regulates to it instead of the heater's own sensor (which reads warm while heating). It is a heater setting, so it applies right away on every dashboard; see [`docs/esphome.md`](docs/esphome.md#room-temperature-sensor).
4. The card is one screen, top to bottom: the real H7131 drawing with the room temperature and any fault, notice or offline banner; the name, a plain status line ("Heating on Low", "Cooling down", "Daily limit reached, off until midnight") and a gear button; the run mode (below) or, without a thermostat link, a power row; a **Keep room at** stepper (hold to repeat, one send); the heat level (Auto, Low, Med, High, Fan); an "On today" bar; and tiles for Swing, Night light, Child lock and Timer (a tile for an entity the heater does not have is hidden). The night light and the timer open their own sheets, with one-tap night-light presets and, on ESPHome, an effect picker. There is no "More" button: the gear opens one settings sheet (heater, thermostat limits, safety checks, connection). A card at least about 620 px wide uses two columns.

Or paste minimal YAML:

```yaml
type: custom:librevee-heater-card
entity: climate.space_heater
name: Space Heater
finish: white
```

### Optional: use the card as the face of your own room thermostat

The card can show and drive a room-thermostat automation that **you** keep in Home Assistant. Create an `input_select` with the options `Auto`, `On` and `Off` (the run mode), an `input_number` holding the one temperature to keep, and optionally a sensor (or `input_number`) counting the hours the heater was on today. Your automation does the regulating: it starts the heater below the target, stops a little above it, and applies your limits. The card only switches the mode, sets the target and shows what happens next, for example "Off, back to Auto at 5:30 AM". With the link, the card shows an Auto / On / Off row instead of the plain power row; On starts the heater on Low, also when it was running on its own Auto (pick another level any time), and Off powers it off only if it is running. On is refused while a fault is active or the heater is offline; Off always works. Plan for a power cut: the heater comes back switched off by way of `unavailable`, so a trigger on `on` to `off` never fires. Let your automation go back to `Auto` when the mode has said `On` and the heater has been off for ten minutes. If the heater's own M button should mean the same as the card, let the automation set the mode to `Auto` when the climate entity has been on `heat_cool` for 5 seconds, and to `On` when it has been on `heat` or `fan_only` for 5 seconds; the 5 seconds leave time to cycle past a mode. While the heater is off its M button does nothing, so press its power button first.

```yaml
type: custom:librevee-heater-card
entity: climate.space_heater
name: Space Heater
thermostat:
  mode: input_select.heater_mode          # options: Auto, On, Off
  target: input_number.heater_target      # the temperature to keep
  on_today: sensor.heater_hours_today     # optional: hours on today
  daily_limit_hours: 10                   # optional: shown as status text and in the settings sheet
  max_run_hours: 3                        # optional: On stops after this long
  hold_off_hours: 2                       # optional: Off returns to Auto after this long
  band: 1                                 # optional: degrees above the target where Auto stops
```

Only `mode` and `target` are required; unknown keys are an error. The visual editor adds the block once both are set.

---

## Rolling Back to Stock `1.00.29`

Because the RTL8720CF uses a dual-slot bootloader (`OTA1` and `OTA2`), returning to stock Govee `1.00.29` from patched stock `1.00.30` is completely reversible:

1. Bump the stock image's `ImageHeader.serial` above your currently installed serial (e.g. `10035`) with [`tools/prepare_esphome_ota.py`](tools/prepare_esphome_ota.py):
   ```bash
   python3 tools/prepare_esphome_ota.py firmware/H7131_SW1.00.29_OTA.bin \
     --out firmware/H7131_SW1.00.29_ROLLBACK.bin \
     --serial 10035 \
     --min-serial 10030
   ```
2. Serve `firmware/H7131_SW1.00.29_ROLLBACK.bin` through the local OTA server (temporarily pointing `govee-local.nateshome.net` to your flasher IP, or staging it on the Librevee `/ota` endpoint).
3. Power-cycle the heater. Once it downloads and reboots, remove any temporary DNS overrides and the heater is back on unmodified stock `1.00.29` firmware.

---

## Documentation

- [Lighting handoff](docs/HANDOFF.md) · [LAN integration and card](docs/lamps.md) · [device research index](docs/devices/README.md)
- [AI looks and previews](docs/ai-effects.md) · [palette sources](docs/palette-sources.md) · [lamp ESPHome research](docs/devices/esphome-lamps.md)
- [`docs/architecture.md`](docs/architecture.md) — End-to-end platform architecture (Patched Stock MQTT, ESPHome Native API, dual-backend card auto-discovery, multi-device roadmap)
- [`docs/protocol.md`](docs/protocol.md) — Complete H7131 hardware, RTL8720CF flash map, AmebaZ2 HMAC-SHA256 & `sum32`, all 7 binary patches, Tencent qcloud `CONNECT` quirk, `0x33`/`0x3A`/`0xAA` MQTT frames, and `55 10`/`AA 10` MCU UART protocol
- [`docs/esphome.md`](docs/esphome.md) — Compiling, packaging, wirelessly flashing, and updating ESPHome (`librevee-h7131.yaml`) plus full entity & hardware matrix
- [`AGENTS.md`](AGENTS.md) — Contributor and coding-agent guide
