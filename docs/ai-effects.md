# AI look and effect creator: design

Status: **static looks, native animation, temporary previews and HA model providers are implemented** for H6072 and H60B0. The implementation summary below takes precedence over later design proposals; see the [handoff](HANDOFF.md) for verification limits, [lamp guide](lamps.md) for behaviour and [effect format](devices/effect-format.md) for decoded fields. The experimental H6095 is excluded.

**What is built** (package `custom_components/librevee/ai/`, set up in `__init__.py`):

- Rules engine (`engine.py`, seeded OKLCH harmony palettes, best-of-24, themes, prompt colour words, refine/similar/lock, photo palette via Pillow) and 30 themes (`themes.json`, `themes.py`: date windows, Easter, Diwali/Hanukkah/Lunar New Year/Holi tables for 2025-2030, hemispheres).
- Spec validator and encoder (`spec.py`, `render.py`, `effects/encoder.py`): clamps per lamp (kelvin ranges, 5 % floor, night limits, two-of-three), renders the spec to the lamp's frames through `frames.py` plus the preview the card draws. A still look is colour frames (`engine: static`). A body motion (`flow`, `breathe`, `twinkle`, `chase`, `step`; `wave` and `pulse` are played as `flow` and `breathe` and reported in `approximated`) is encoded by `effects/encoder.py` into the lamp's own effect (`engine: native`, see 5.2); a motion with no native form is shown still and reported. The H60B0 projector keeps its own ripple motion. The model may ask for `none`, `flow`, `breathe`, `twinkle`, `chase` or `step` (`spec.MODEL_MOTIONS`). Hardware-verified (2026-12-14): the upload recipe (H60B0 `5a`, H6072 `02`, custom selector `0x0192`), H6072 `flow` and H60B0 `breathe` (a visible pulse about every 3 s). `twinkle`, `chase`, `step` and the other lamp/motion pairs are not yet checked.
- Providers (`providers/`): (a) any Home Assistant **AI Task** entity (preferred when one exists; `ai_task.generate_data` with a structure; no photos yet); (b) any Home Assistant **conversation agent** (`ha_conversation.py`): `conversation.process` with `agent_id`, a fresh `conversation_id` per call, and our JSON-only prompt flattened into one text; `<think>` blocks are dropped and the first JSON object is read (`parse_model_json`), then validated and clamped, one repair retry, then the rules engine answers. The reply's `response_type` is ignored except `error`: agents without device control also answer plain text with `action_done`. Whether an agent can control the home is read from its entity's `supported_features` (CONTROL bit): the settings form shows a warning, `ai/status` returns `provider.control`, and the first call logs one warning. The default choice is the first `ai_task` entity, else the first conversation agent without CONTROL (never the built-in agent), else none (rules engine). (c) *Advanced*: any OpenAI-compatible endpoint (`json_schema`, else `json_object`, else plain; image input when marked vision-capable). The settings form defaults to the first `ai_task.*` entity, else `conversation.qwen3_vl_4b` if it exists (nothing is enabled until the form is saved). Settings live in the optional singleton config entry "Librevee AI" (its options flow edits it and sends one test request; for a conversation agent the test must come back as JSON). `ai_local` ("runs on my own network") lifts the request limit for AI Task and conversation providers; cloud-like providers are limited to 30 requests an hour and 150 a day (`rate_limited`). Without the entry the rules engine answers and nothing leaves the home.
  - **Control Home Assistant warning.** A conversation agent with "Control Home Assistant" on can call Assist tools from any text it is sent, so in principle a prompt could make it act on devices. Mitigations: the system prompt forbids tools and device changes and says the JSON is the whole answer; the settings form warns when the chosen agent has the CONTROL feature and the default choice avoids such agents. None of this is a guarantee: only an agent without device control (a second, tool-less agent) is safe. Librevee cannot switch the option off per call.
  - **Photos.** A conversation agent (and AI Task) never sees an image: photo to palette uses the local extractor (Pillow), the model only gets the resulting colours as a description.
- One model call per request: the model's answer is turned into each lamp's spec in code. A bad answer gets one repair retry, then the rules engine answers with `fallback_reason`; so does any failure of the AI service itself (unreachable, a conversation agent that is missing or still loading), with the cause in the Home Assistant log. `use_ai: "always"` raises the error instead. A newer request for the same lamp cancels the older one; the same `request_id` and `seed` returns the first result.
- WebSocket (`ai/ws_api.py`): `librevee/ai/status`, `themes`, `generate`, `apply`, `save`, `revert`, `cancel`, `provider/test` (admin), with the shapes in section 11, plus `librevee/effects/frames` and `librevee/preview/start|keep|stop` (below). `generate` also returns `recommended_scenes` (`{entity_id: [scene names]}`, from the theme's `scene_keywords` against the lamp's cached catalogue); `mode: "scene"` plays the first of them. `instant_draft` is not returned. `apply` clamps a spec the card holds for each lamp (`entity_ids`/`pair` supported) and returns `report` per entity with its `engine` (`native` when the lamp plays its own effect, else `static`) and an `undo_token`; `save` stores the rendered frames as a look (name made unique with a number) - the spec sidecar is not kept, and a bad spec is `invalid_format`.
- **Effects frames and preview** (`effects/`, `preview.py`): `librevee/effects/frames {entity_id, item}` returns `{fps, loop_ms, frames: [["#rrggbb" per segment]], ripple?: [[hex]], approximate}`, a loop of at most 10 s at 20 fps for the card to draw. `item.type` is `scene {name}`, `look {name, kind?}`, `palette {colors|stops, motion?, speed?, depth?, dir?, layout?...}`, `spec {spec}` or `active` (what the lamp is playing now). Catalogue scenes and saved effect streams are decoded with the native codec (`effects/codec.py`) and drawn by `effects/sim.py` from the playback model in `docs/devices/effect-format.md` section 5; steady scenes are exact, anything that moves is `approximate: true` (zone sections are ignored, ripple timing is stepped evenly). Palette and spec motions (`flow`, `breathe`, `twinkle`, `chase`, `step`, `wave`, `pulse`) are drawn by decoding the very effect `effects/encoder.py` would send (`ai.render.render` / `render_palette`, then the same drawing as a saved stream), so the card shows what the lamp plays (period 10 s at speed 0 to 3 s at speed 100); a motion with no native form is drawn still. `active` also follows a native look the AI or a palette just played (kept in the lamp state as `active = {kind: "native", name, frames}`, so a preview restores it). Steady looks return one frame (`fps: 1, loop_ms: 1000`). Results are cached per scene code. Errors: `not_found`, `invalid_format`, `not_renderable` (no data, or data that does not decode). The colours are the intended ones: the backend applies no controller power caps to them (the live stream renderer does, see [`lamps.md`](lamps.md#live-streams-colour-brightness-and-the-controllers-caps)); a caller that wants the lamp's real output applies them itself.
- **Preview** (`preview.py`): `librevee/preview/start {entity_id, item, seconds?}` (item as above but not `active`; `seconds` 1 to 120, default 20) keeps a snapshot of the lamp's whole model (power, brightness, colour, segments, zones, scene or look, music), plays the item and arms a Home Assistant timer, so the revert happens even if the browser closes. It returns `{preview_id, until}`. A new start replaces the preview but keeps the ORIGINAL snapshot. `preview/keep` cancels the revert (the item becomes the state), `preview/stop` reverts now. Any change from anywhere (light, select, service, power, a lamp report of a different power after the 5 s grace on the H6072) keeps that change and drops the revert; Home Assistant stopping or the entry unloading reverts first and waits for the commands to leave. A lamp that was off is switched off again. The light has the attribute `preview: {name, until}` (null otherwise). Errors: `not_found`, `invalid_format`, `lamp_unavailable`.
- **Not built yet**: `ai/theme`, `ai/feedback`, `ai/suggest`, `ai/taste/clear`, taste learning, the services (`generate_look`), razer streaming and `ptReal` stepping (the `stream_effects` / `stepped_effects` features stay false; `native_effects` is true), AI Task photos, community commands.

## 0. Summary

**What it is.** A creator inside the light card that makes lamp looks and *animated effects* for both lamps and every part (H6072 bar; H60B0 ripple projector, side ring, bottom light). Four ways in, all ending at the same result strip:

1. **Surprise me**: one tap, controlled randomness, works with no AI configured.
2. **Themes**: browse Christmas, Halloween, Diwali, Romance, Focus, Autumn ... Each theme gives matching built-in Govee scenes, curated palettes, and an AI "generate" button.
3. **Describe it** (text) and **From a photo** (upload, camera, album art): need an AI, or fall back to keyword and algorithmic matching.
4. **For now**: suggestions from time of day, season, weather, upcoming holidays, what is playing.

**The key design choice: the AI is the art director, code is the lighting technician.** The model never writes frames or per-segment RGB. It returns a small, validated **effect spec** (palette, layout, motion, speed, a one-line reason). Deterministic code turns the spec into the lamp's native frames (an encoder), clamps everything to what each lamp can do (a validator), and renders an instant preview in the card. A 4B model can do the art-director job reliably; it cannot do the technician job.

**Decisions (details in the sections):**

| Topic | Decision |
| --- | --- |
| Generation location | Always the integration backend (WS command), never the browser calling an LLM. |
| Provider, v1 | **Direct OpenAI-compatible endpoint** (local server, Ollama, OpenAI, OpenRouter ...) as the main provider, plus **Home Assistant AI Task entity** as the zero-key option. Anthropic native in v2 (reachable in v1 through OpenRouter). Section 9.1. |
| No AI configured | Everything except free text and photo *understanding* still works (rules engine). Free text falls back to a keyword lexicon and says so. |
| Output | One lamp-agnostic **effect spec** (section 5). Static looks are specs with no motion. |
| Animation | Preference order: **native lamp effects** via an encoder (needs `effect-format.md`), then **razer streaming** for live content or what native cannot express, then slow `ptReal` stepping as a last resort; both HA-driven paths are opt-in. A v3 path plays animations locally on our own firmware (section 4.3). |
| Randomness | Seeded sampling inside colour-theory and theme constraints, plus "generate 24, show the best". Section 8.1. |
| Learning | Likes/dislikes bias sampling and are summarised in the prompt. No training, stored locally, clearable. Section 8.4. |
| Apply behaviour | Result plays on the lamp at once (the lamp is the preview) with one-tap Undo. Nothing is saved until asked. |

**Needs a decision:** section 14.

## 1. What other products do (research)

| Product | What it does | Praised | Complained about |
| --- | --- | --- | --- |
| **Govee** AI Lighting Bot (1.0, 2.0), AI picture/GIF effects | Type or speak a prompt, get an animated effect; upload a picture or GIF and the AI turns it into a dynamic effect ([Govee FAQ](https://us.govee.com/support/faqs/how-do-the-ai-generated-lighting-effects-work)). 2.0 is a chat: you refine by text. | Handy when no preset fits ("playful scene using orange and blue" gave a rippling effect, [The Verge](https://www.theverge.com/tech/942467/smart-lighting-backyard-govee-outdoor)). Photos reportedly give better results than text ([Govee community](https://community.govee.com/topics/ai-lighting-bot-20/787)). | Slow cloud round trip (7-10 s on some lights, 20+ s on strips, same thread). Often does not match the request; "translated poorly into lighting effects" ([Matter Alpha](https://www.matteralpha.com/review/govee-lightwall-review)). **No manual edit sliders, only more text**, and users must say "10 times faster" to get a visible change. GIFs do not loop cleanly. Vague prompts ("make something cool") give random results; the community teaches a prompt formula (scene, palette, action, rhythm, details). |
| **Philips Hue** AI assistant / custom AI behaviours | Typed or voice request ("a scene for a garden party"); it either **recommends gallery scenes or creates a new one**, and can adjust current lights ([The Verge](https://www.theverge.com/2025/1/7/24337219/philips-hue-ai-lighting-assistant-smart-lights-home-ces-2025)). 6.4 adds time-of-day scene suggestions and AI automations ([techboys test](https://www.techboys.de/hue-ki-assistent-test)). Photo to scene is an older, non-AI feature ([How-To Geek](https://www.howtogeek.com/313202/how-to-create-a-custom-color-scene-from-a-photo-with-your-philips-hue-lights)). | Messy input is understood; it knows all your scenes better than you do; asks for confirmation before creating. | **Editing means chatting again, no controls**; a raw tool call leaked into the chat once; an empty result card with no error; it silently removed an existing dimmer mapping (warn before overwriting); unclear whether the model runs in the cloud; consent text out of date. |
| **Nanoleaf** AI Magic Scenes, Orchestrator, Light Link | A word or phrase becomes an animated scene with palette and motion; AI music analysis; partner AI that designs from song key, structure and album art. Their stance: AI "enhances, not replaces" the human design ([Nanoleaf](https://nanoleaf.me/en-us/blogs/general/nanoleaf-s-top-4-ai-features)). | Fast, fun, "Halloween" or "cozy winter night" give believable palettes and motion. | "Hit and miss" ([AU Review](https://www.theaureview.com/technology/nanoleaf-matter-smart-multicolour-floor-lamp-review)); typed short phrases only. |
| **Twinkly** AI Studio | Describe, see a live preview, refine with "edit requests", **shake the phone for variations**, download the effect to the lights; it stays yours ([Twinkly](https://twinkly.com/pages/ai-studio)). | Live preview, variations, keeps what you made. | Subscription (EUR 1.99 per week or EUR 9.99 per month; the model and where it runs are not stated, [smarthomeassistent.de](https://www.smarthomeassistent.de/twinkly-ai-studio-ki-lichteffekte)). |
| **HueCommand** AI scene creator (third-party Hue app) | On-device model returns a **name, one colour per light, brightness, static or dynamic plus speed**. **Apply** to try, **Save** to keep ([HueCommand](https://huecommand.com/hue-ai-scenes)). | The try-then-save split; runs on the device. | Paid; to change a result you reword and regenerate. |
| **LIFX** themes | 24 curated themes (Peaceful, Energizing, Halloween, Hanukkah, Holly, Independence Day ...), each a list of 3-7 colours spread across the bulbs ([theme list](https://github.com/wborn/lifx-themes)); Home Assistant exposes them as a service ([HA LIFX](https://www.home-assistant.io/integrations/lifx)). | Themes are the most loved LIFX feature ([Android Authority](https://www.androidauthority.com/lifx-color-light-bulb-review-3033792)). | Some animated themes fail on more than one bulb. |
| **Palette tools** (Coolors, Adobe Color, Khroma, Huemint, Colormind) | Coolors: press space for a new palette, **lock** the colours you like. Adobe Color: harmony rules (analogous, complementary, triad ...) and palette from an image. Khroma: **learns your taste** from colours you pick. Huemint: **creativity and contrast sliders**. Colormind: complete a palette around locked colours ([overview](https://thestudiodesk.com/blog/best-ai-color-palette-generators)). | Fast loop of generate, lock, regenerate. Rules-based generators are predictable. | Swatches alone say little; preview in context. |

**What we adopt:**

- Hue's **recommend existing scenes or create new** (the catalogue is a free asset: 69 rows for the H6072, 113 for the H60B0).
- HueCommand's and Hue's **try, then save**, with the lamp as the preview.
- Twinkly's **variations in one tap** and "keep what you made".
- Coolors' **lock**; Huemint's **one "wildness" control**; Khroma's **taste from likes** (we start with thumbs, no training session).
- LIFX's **themes** as a first-class browse dimension.
- Nanoleaf's rule: **AI proposes, the user edits**.
- Govee/Hue lesson, inverted: **always give real controls** (the manual editor, pre-filled) next to text refinement.

**What we avoid:** slow opaque round trips (instant rules-based draft, hard timeouts, clear fallback text); results nobody can edit; silently overwriting what is on the lamp (Undo token); unclear data flow (the card says where each request goes); paywalls (bring your own model).

## 2. Principles

1. **Simple by default, deep on demand.** One tap gives something good; "Edit" opens Create → Colours with the result pre-filled.
2. **Not too random.** Randomness only inside rules (section 8.1). Every result is reproducible from a seed.
3. **Works without AI.** The AI adds language and photo understanding; it is never required for the core loop.
4. **Honest.** Each result is tagged AI, rules or photo. A fallback says it fell back. Lamp state we cannot read is labelled "last set", as everywhere else in Librevee.
5. **Local first.** The default is a local server; cloud is opt-in; what is sent is minimal and inspectable.
6. **Safe.** No result can strobe, blast full white at night, or break the lamp's two-of-three zone rule.

## 3. Vocabulary

- **Effect spec**: the one lamp-agnostic description of a look or animation (section 5). Produced by the AI, by the rules engine, by the photo extractor, or by the manual editor. Consumed by the preview, the validator and the encoder. A static look is a spec with no motion.
- **Encoder**: spec + lamp model to native frames (the same `a3` stream plus `33 05 04` code format the built-in scenes use, **TBD-FORMAT**), or to static zone frames.
- **Theme**: a named collection (holiday, mood, season) that bundles scenes, palettes and an AI brief (section 6).
- **Look**: a saved list of frames (already in `looks.py`). A saved AI result is a look plus a sidecar with its spec, so "more like this" and Edit still work.
- **Catalogue scene**: a built-in Govee scene, played by name.

## 4. What the lamps can show

### 4.1 Output types

| Rank | Type | How it reaches the lamp | Status |
| --- | --- | --- | --- |
| | **A. Static look** | Zone/segment colour, white, brightness, ripple speed frames (already built in `frames.py`). | Verified building blocks. |
| | **B. Recommend** a built-in scene | `33 05 04 <code>` plus the scene stream. | Verified on both lamps. |
| **1** | **C. Native animated effect** | Encoder writes the lamps' own effect format (`a3` data stream, then select). Plays on the lamp with no network traffic during playback, so it is perfectly smooth. **Preferred path for every AI animation.** | **Blocked on `effect-format.md`.** The scene stream plays (verified), the "Snow effect" DIY on the H6072 has the same shape (`a3 ...` frames then `33 05 04 <code>`). What is not known yet: the layout inside the data, which parts can animate together, colour and stage limits, speed encoding, how many effects the lamp stores. |
| **2** | **D. "Razer" live streaming** | Both lamps accept Govee's streaming mode over LAN UDP: `{"msg":{"cmd":"razer","data":{"pt":"<base64>"}}}`, enable `BB 00 01 B1 01 0A`, colour frames `BB 00 <2+3n> B0 <gradient 0/1> <n> R G B ... <xor>`, exit `BB 00 01 B1 00 0B`. | Measured on the H6072 at 30 and 45 fps with 16 points plus gradient: looks good with **occasional judder**. Cause: our sender is steady (max 36 ms between packets at 45 fps) but the UDP round trip over Wi-Fi is median 57 ms, p90 152 ms, max 449 ms (the lamp's Wi-Fi power-save bursts). Not yet tested on the H60B0, and the mapping of streamed points to its ring, ripple and bottom is unknown. For live and reactive things (music, screen, sync across both lamps) and as a fallback for AI animations native cannot express. |
| **3** | **E. Slow `ptReal` stepping** (last resort) | Integration sends a colour/brightness frame every >= 250 ms. | Possible, with real limits (4.3). Opt-in. |
| **v3** | **F. Local playback on our own firmware** | With Librevee's ESPHome firmware on the lamp's Wi-Fi chip, an animation is uploaded once and the Wi-Fi chip plays it to the light controller over UART at a fixed frame rate, with Wi-Fi power save off. | Removes the network judder entirely and allows effects richer than the native format. Future path; the spec and encoders are the same, a new encoder target. |

### 4.2 Parts and what the spec can say about them

| Part | Lamp | Topology | Colour | Notes |
| --- | --- | --- | --- | --- |
| `body` | H6072 bar | 8 segments, index 0 top | RGB or 2000-9000 K | Segment count option 1-8. |
| `body` | H60B0 side ring | 8 slots clockwise, index 0 top | RGB or 2700-6500 K | |
| `projector` | H60B0 ripple | one source, speed 0-100 | RGB or white | Has its own native ripple motion. |
| `base` | H60B0 bottom | one light | **white only**, 2700-6500 K | Never RGB; kelvin outside range blacks it out. |
| Rule | H60B0 | at most two of `projector`, `body`, `base` on | | Validator picks the best pair; never shows three. |

### 4.3 Honest feasibility of animation

**Order of preference: native (C), then razer streaming (D), then `ptReal` stepping (E).** Native is first because the lamp animates by itself at its own frame rate: no Wi-Fi traffic, no dependence on Home Assistant staying up, no judder. The catalogue itself shows what the format can do: speed is a per-scene concept (`speedInfo.supSpeed` is true for 27 of 69 H6072 rows and 40 of 113 H60B0 rows, with discrete speed levels in the config), and scenes have pages of colours. Exact capabilities come from `effect-format.md`. The native encoder is built (`effects/encoder.py`, 5.2) and is what the creator uses; H6072 `flow` and H60B0 `breathe` are verified on hardware, the rest is not yet. Razer streaming (D) and stepping (E) are not built.

**Razer streaming (D)** is the right tool for *live* content (music, screen, a pair kept in sync) because the lamp renders whatever arrives. The measured limit is the network, not the sender: a round trip of median 57 ms but p90 152 ms and max 449 ms means frames arrive in uneven bursts, so fast motion judders now and then at 30-45 fps. Slow motion (drifts, breathing, sunrise ramps) hides this well and, at 10-20 fps with the gradient flag, should look smoother than stepping. Rules: the card marks it "driven by Home Assistant"; entering the mode sends the enable frame, leaving or any other command sends the exit frame (a stuck stream must be impossible: exit on cancel, on Home Assistant stop, and on a watchdog timeout); never mix with native playback on one lamp; no storage writes or recorder spam (update attributes at most once per second).

**`ptReal` stepping (E)** limits, from the pacing rules (>= 150 ms per message per lamp, <= 12 frames per message): a ceiling of about 6 updates per second per lamp, so default steps of 250-500 ms (2-4 fps). It looks like stepping unless each step is tiny; fine for slow drifts, colour-temperature creep, breathing with periods >= 6 s and sunrise/sunset ramps; poor for anything fast. UDP has no acknowledgement, so a dropped frame is a small glitch. Unknown (verify): whether the lamps cross-fade between colour frames or jump.

**Policy** (the encoder returns which engine it used in `report.engine`): for every spec try native first; if native cannot express it, use the **nearest native approximation** and report it; use razer, then stepping, only when the user allowed "Home Assistant may animate lamps" **and** either the spec needs motion native cannot do or the request is live. Fast motion never goes to stepping. Two engines never run on one lamp at once.

**v3 path: local playback.** With Librevee's own ESPHome firmware on the Wi-Fi chip, an AI animation could be uploaded once and played by the chip over UART at a fixed frame rate with power save disabled. That removes network judder altogether and is the long-term home for animations the native format cannot hold.

## 5. The effect spec

One JSON shape, `v: 1`, lamp-agnostic. Fields marked TBD-FORMAT depend on `effect-format.md` (vocabulary and limits are read from a per-lamp **capabilities** table, section 5.3, not hard-coded in the prompt).

### 5.1 Shape

```json
{
  "v": 1,
  "name": "Ember Evening",
  "reason": "Slow amber embers, dimmed for 22:40.",
  "tags": ["cozy", "warm"],
  "theme": "relax",
  "palette": [
    {"hex": "#FF7A1A", "role": "base"},
    {"hex": "#B3261E", "role": "mid"},
    {"hex": "#FFC46B", "role": "highlight"}
  ],
  "brightness_pct": 35,
  "parts": {
    "body": {
      "on": true,
      "look": {"type": "gradient", "colors": [0, 1, 0], "spread": "along"},
      "motion": {"type": "flow", "speed": 20, "dir": "fwd", "depth": 40}
    },
    "projector": {
      "on": true,
      "look": {"type": "solid", "colors": [2]},
      "motion": {"type": "ripple", "speed": 15}
    },
    "base": {"on": false}
  },
  "stages": null
}
```

| Field | Meaning | Notes |
| --- | --- | --- |
| `palette` | 2-6 colours with roles `base`, `mid`, `accent`, `highlight`. | Layers refer to colours by index. A white is `{"kelvin": 2400}` instead of `hex`. |
| `brightness_pct` | Overall level, 5-100. | Per-part brightness only if the format has it (**TBD-FORMAT**); otherwise baked into colour values. |
| `parts.<part>.on` | Part lit or not. | Omitted part = "leave as is" for live apply, "off" for saved effects. Parts the lamp lacks (`projector`, `base` on the H6072) are ignored, noted in the report. |
| `look.type` | `solid`, `gradient`, `bands`, `spots`, `white`. | Spatial colour layout across the part. |
| `look.spread` | `along` (down the bar / around the ring), `mirror`, `alternate`, `random`. | |
| `motion.type` | `none`, `flow`, `chase`, `breathe`, `twinkle`, `fade_cycle`, `flicker`, `ripple` (projector only). | The prompt only offers what the lamp's capabilities allow. Native availability per part: **TBD-FORMAT**. |
| `motion.speed` | 0-100, abstract. | Encoder maps to the native speed level or value (the catalogue uses discrete levels). |
| `motion.dir` | `fwd`, `back`, `out`, `in`, `alternate`. | Encoder maps: bar `fwd` = down, ring `fwd` = clockwise (**TBD-FORMAT**). |
| `motion.depth` | 0-100, how strongly colour or brightness moves. | Maps to brightness-modulation depth or blend length where supported. |
| `stages` | Optional list of sub-specs with `duration_s` and `transition` (`cut`, `fade`) that the effect cycles through. | Maximum count and durations: **TBD-FORMAT**. `null` = single stage. |

Static looks: all `motion.type` are `none` (or absent), `stages` null. The existing frame builders encode these today.

### 5.2 Encoder and validator contract

**Built.** `effects/encoder.py::encode(sku, motion, colours, stops, ripple)` returns a `Native(opcode, data, approximated)` or None (None: show the look still, reported). `Native.frames()` = `frames.native_frames`: the `a3` stream (H6072 opcode `02` + effect block; H60B0 opcode `5a` + effect block with the both-zones section + ripple block) then the selector `33 05 04 92 01`. Layers and bytes follow `docs/devices/effect-format.md` section 5; speed 0-100 is a period of 10 s down to 3 s (ticks of 20 ms), so nothing changes faster than about 0.33 Hz:

| Motion | Layers |
|---|---|
| `flow` | one layer, colour motion 3 (smooth) or 2 (hard, for `bands`), 10 colour blocks (H60B0: 5 blocks of 2 LEDs), rotating one block per dwell; `dir` ccw/up sets the reverse bit |
| `breathe` | one layer per run of equal colours (at most 10; H60B0 at most 5 because the ripple block needs one entry per layer), each with a brightness swing over the period (depth 0 to 100 maps to a drop of 150 to 235 levels, so it is always clearly visible) |
| `twinkle` | one layer per LED band (10; H60B0 5), each with its own hold times so they drift apart |
| `step` | one whole-strip layer stepping through the palette colours with a hard cut |
| `chase` | a dim base layer plus a 3-LED highlight (priority 1) that the lamp moves along the strip (`f_out`); the direction is not selectable (reported) |
| `wave`, `pulse` | played as `flow`, `breathe`; reported in `approximated` |

The H60B0 ripple block repeats the projector colour for every layer. After the stream, `render` still sends master brightness, zone power and ripple colour and speed, so a part the spec switches off stays off. `report.engine` is `native` or `static`. The sketch below is the original plan; `stream` and `stepped` are not built.

```
validate(spec, lamp_model) -> (clean_spec, report)
encode(clean_spec, lamp_model) -> EncodeResult
   native:  list[str]   frames (hex), ready for the existing paced queue   | None
   stream:  StreamPlan  razer points per frame; only when allowed and native is None | None
   stepped: StepPlan    ptReal steps; last resort, slow motion only         | None
   report:  {engine: "static|native|stream|stepped", clamped: [...], dropped: [...], approximated: [...]}
```

`report` is shown to the user in plain words ("Ring limited to 6 colours on this lamp", "Chase approximated as flow"). Validation, in order:

1. Parse and schema check (section 9.4); unknown keys dropped.
2. Colours: hex normalised, converted to the part's gamut, white kelvin clamped per lamp (H6072 2000-9000 K, H60B0 2700-6500 K, bottom never RGB). On a patched H6072 a kelvin white look drives only the white channels (RGB cleared) for `still`, `breathe` and `sound`, using the stock mixer (piecewise around 5500 K, both channels at 1559 of 2399 at mid kelvin; table in [`lamps.md`](lamps.md#live-streams-colour-brightness-and-the-controllers-caps)); other motions keep their RGB so the motion stays visible. The H60B0 is unchanged.
3. Motion vocabulary and speed snapped to what that part and format support; unsupported motion becomes the nearest supported one (`approximated`).
4. Counts: colours per part, stages, segment count (resample a gradient to the H6072 `segment_count` option) limited to the format maximum (**TBD-FORMAT**).
5. H60B0 two-of-three rule: choose the pair that keeps the most important parts (preference `body` + `projector`, else `body` + `base`, else `projector` + `base`); report the dropped part.
6. **Safety:** no brightness or colour change faster than 2 Hz with depth over 30, never more than three flashes per second (the photosensitivity limit in [WCAG 2.3.1](https://www.w3.org/WAI/WCAG21/Understanding/three-flashes-or-below-threshold.html)); night clamp (sun below horizon or the user's night hours), on looks `generate` makes: brightness the AI invents is at most 40 % (a request that says "brighter" or names a percentage is not limited, and `similar`/`refine` keep the brightness the look already has), no cool white above 4000 K unless the theme is Focus and the user asked. A look the card already holds (apply, save, preview, a palette at the lamp's brightness) plays as it is. Floor of 3 % so a look is never invisible.
7. Frame budget: merge colours closer than a small perceptual distance to save frames; split into messages of at most 12 frames (the queue already does).

Round-trip tests (property tests, no hardware): `decode(encode(spec))` equals `validate(spec)` for 10,000 random specs; every catalogue scene decodes to a valid spec and re-encodes to bytes the lamp already accepts (the decoder is also what makes section 7's "remix a built-in scene" possible).

### 5.3 Capabilities table

Per lamp model, one table, loaded by the validator, the prompt builder (so the model is only offered legal choices), the JSON schema enums, and the card (which motion chips appear):

```
capabilities[H6072].body      = {colors_max: ?, motions: [...], speed_levels: ?, stages_max: ?, dir: [...], ...}   # TBD-FORMAT
capabilities[H60B0].body      = {...}                                                                         # TBD-FORMAT
capabilities[H60B0].projector = {motions: [none, ripple], speed: [0, 100], colors_max: ?, white: true}         # speed verified
capabilities[H60B0].base      = {motions: [none], kelvin: [2700, 6500], rgb: false}                           # verified
```

### 5.4 The model sees a smaller schema

The LLM output schema is the spec minus anything the software can decide: no segment arrays, no frames, no per-part brightness. It is built from the capabilities table, so a 4B model cannot name a motion the lamp lacks. Example of what the model is asked for:

```json
{
  "name": "string, 2-4 words",
  "reason": "string, max 90 characters",
  "palette": ["#RRGGBB", "... 3 to 5 items"],
  "layout": "gradient | bands | spots | solid",
  "energy": "calm | medium | lively",
  "motion": "none | flow | breathe | twinkle | fade_cycle",
  "brightness_pct": 5
}
```

The model names no speed: motion speed follows `energy` (calm 28, medium 50, lively 76). Software then derives `parts`, directions, which H60B0 pair is lit, and roles. (When animated output is on, `motion` options come from capabilities; before the encoder is verified the prompt offers only `none`.)

## 6. Themes

Themes are a first-class browse dimension next to categories. A theme produces three things, on demand:

1. **Matching built-in scenes**, found by name and category in the lamp's own cached catalogue.
2. **Curated algorithmic palettes** (several, with seeds), instantly and offline.
3. **An AI generation** with the theme's brief in the prompt.

Themes with no built-in scenes (for example Diwali, Lunar New Year, Hanukkah, Fourth of July) still work through 2 and 3. Because the real catalogues already have many festival scenes (checked against `captures/scene-catalogue`), a theme page shows those first.

### 6.1 Groups and initial set

| Group | Themes (initial) |
| --- | --- |
| **Holidays** | Christmas, New Year's Eve, Valentine's Day, Easter, Halloween, Diwali, Lunar New Year, Fourth of July, Hanukkah, St Patrick's Day, Thanksgiving, Holi. More are data, not code. |
| **Moods and occasions** | Relax, Cozy, **Romance / Date night**, Party, Focus, Reading, Movie, Dinner, Bedtime (wind-down), Sleep, Morning (energise), Gaming. |
| **Seasons** | Spring, Summer, Autumn, Winter (hemisphere from the Home Assistant latitude). |
| **Moments** (optional) | Sunrise, Golden hour, Sunset, Blue hour, Night. |
| **Mine** (v2) | User-made themes: a name, a few keywords, optional palette. |

### 6.2 Theme record (data file, `themes.json`)

```json
{
  "id": "christmas", "group": "holiday", "name": "Christmas",
  "keywords": ["christmas", "xmas", "holly", "santa", "festive", "noel"],
  "brief": "Traditional Christmas: deep red and pine green with warm candle white and gold. Warm and festive, not neon.",
  "palettes": [
    {"name": "Classic", "colors": ["#C8102E", "#0B6E3A", {"kelvin": 2400}, "#E8B04A"]}
  ],
  "scenes": {"H6072": ["Christmas"], "H60B0": ["Christmas", "Classic Christmas", "Candy Cane", "Christmas Bell", "Christmas Carol", "Cozy Holiday", "Snowing"]},
  "scene_keywords": ["christmas", "snow", "candy"],
  "constraints": {"brightness": [20, 80], "wildness_max": "balanced", "motions": ["none", "twinkle", "flow", "fade_cycle"], "speed_max": 45},
  "when": {"rule": "fixed", "month": 12, "day": 25, "lead_days": 24, "tail_days": 1, "regions": ["*"]}
}
```

- **Scene matching** is resolved at runtime against the lamp's cached catalogue: exact names listed per SKU first, then `scene_keywords` against scene name and category, silently dropping names that do not exist (Govee can rename scenes). Examples from the real catalogues: H60B0 has Christmas, Classic Christmas, Candy Cane, Halloween, Graveyard, Easter, New Years, Valentine's Day, Saint Patrick's Day, Thanksgiving, Candlelight, Heartbeat; H6072 has Christmas, Halloween, Ghost, Easter, Romantic, Tenderness, Warm, Movie, Study, Night Light, Party, Celebration.
- **Dates:** fixed dates, Easter computed by the Gregorian algorithm, nth-weekday rules, and a generated table for lunar and lunisolar holidays (Diwali, Lunar New Year, Hanukkah, Holi) built by a dev script from a standard holiday library and unit-tested; the table covers the next ~10 years and the build fails if it runs out. `regions` limits **automatic suggestions** (Fourth of July suggested in the US, Diwali in India, ...) using the Home Assistant country; any theme can be pinned by the user to always show.
- **Suggestion windows** are per theme (defaults: Christmas 24 days before, Halloween 21, Diwali 10 before to 2 after, Lunar New Year 7 before to 14 after, Valentine's 7, Easter 7, New Year's Eve 3, others 5). Only one holiday chip shows at a time; "Not this year" dismisses it.

### 6.3 Initial palettes

Starting points, tuned later on the real lamps (LED colour is not screen colour, section 13).

| Theme | Colours | Notes |
| --- | --- | --- |
| Christmas | `#C8102E` red, `#0B6E3A` green, 2400 K white, `#E8B04A` gold | Warm, avoid neon green. |
| Halloween | `#FF6A00` orange, `#6B1FB1` purple, `#39B54A` green accent | Flicker allowed, capped. |
| Valentine's | `#D81B60`, `#FF5C8A`, `#8E0E3B`, `#FFB3C6` | |
| New Year's Eve | `#F5C542` gold, `#FFF3D6` champagne, `#0B1B3F` midnight, `#C0C8D8` silver | Twinkle. |
| Diwali | `#FF9F1C` marigold, `#E4572E`, `#C2185B`, `#FFD166`, `#6A1B9A` | Warm, many lights: "diya" glow. |
| Lunar New Year | `#D4001A`, `#F5B800`, `#8E0010`, `#FFE3A3` | |
| Fourth of July | `#B22234`, `#FFFFFF`, `#3C3B6E` | |
| Easter | `#C9B6F2` lilac, `#A8E6CF` mint, `#FFF1A8`, `#FFB7C5` | Pastels need the white LEDs. |
| Hanukkah | `#1E5BFF`, `#9CC3FF`, `#FFFFFF`, `#0B1F66` | |
| Holi | `#FF2E93`, `#FFD400`, `#00B4D8`, `#7B2CBF`, `#2ECC71` | Wild allowed. |
| Autumn | `#B5541C`, `#E0A030`, `#7A3E12`, `#556B2F` | |
| Party | `#FF2E93`, `#00E5FF`, `#FFD400`, `#7C3AED` | Fast motion capped at the safety limit. |
| Focus | 5000-6500 K white, `#CFE8FF` | No motion. |
| Bedtime / Sleep | 2000 K amber, `#FF7A29` at low level | Slowest motion only (breathe period >= 8 s) or none. |

### 6.4 Romance / Date night (tasteful by design)

Theme `romance`, shown as **Romance** and **Date night**; the keyword lexicon also maps "sexy", "sensual", "intimate", "seductive" to it, so typing those words just works. Output is deliberately low and warm:

- Brightness 8-35 %; whites at most 2400 K; hues deep red, wine, magenta, rose, amber; no bright pastels.
- Motion: none, a very slow breathe (period >= 8 s) or ripple speed <= 15; no flicker, no twinkle.
- H6072: gradient from deep red at the bottom to dim amber at the top. H60B0: ring and bottom (no ripple), or ring only.
- It is **never suggested automatically** except inside the Valentine's window. It does not appear in "For now" on Friday evenings; the user must browse to it or pin it.
- The prompt brief asks for "warm, low, intimate, elegant"; the model only returns colours and motion enums, so nothing explicit can come back.

## 7. Feature set, ranked

| # | Feature | Ship | Needs AI | Notes |
| --- | --- | --- | --- | --- |
| 1 | **Surprise me** (seeded, theme-aware, with wildness) | **v1** | No (AI optional for naming/reason) | Core loop. Section 8.1. |
| 2 | **Themes** browse: scenes + palettes + generate | **v1** | No (generate: yes) | Section 6. |
| 3 | **Static looks** from spec, both lamps, every part; Edit opens Create → Colours with the result pre-filled; save with sidecar | **v1** | No | Existing frame builders. |
| 4 | **Text prompt** to spec | **v1** | Yes (keyword fallback without) | |
| 5 | **Recommend built-in scenes** for a prompt or theme | **v1** | Better with AI, works without | The Hue pattern. |
| 6 | **Variations / More like this / lock colours / Refine by text** | **v1** | Variations no; Refine yes (slider fallback) | Section 8.5. |
| 7 | **Like/dislike and taste** | **v1** (counts) | No | Section 8.4. |
| 8 | **Explain in one line** | **v1** | Rules template; AI sentence when available | Same call, no extra cost. |
| 9 | **Both lamps as a pair** (same, complement, echo) | **v1** | No | Section 8.6. |
| 10 | **Photo to palette** (upload, camera, album art) | **v1.1** | No for colours (algorithmic extraction); vision AI for names/roles | Section 8.3. |
| 11 | **For now** contextual suggestions | **v1.1** | No | Section 8.2. |
| 12 | **Animated native effects** from spec | **when encoder verified** (target v1.x) | Spec yes; encoding no | Blocked on `effect-format.md` and hardware tests. |
| 13 | **Remix a built-in scene** (recolour, speed, "more purple Aurora") and use decoded catalogue scenes as AI examples | v2 | Optional | Needs a complete decoder. |
| 14 | **Razer live streaming** for AI animations native cannot express, plus music/screen/pair sync | v2, opt-in | No | Section 4.3. Judder caveat from measurement. |
| 15 | `ptReal` stepping for slow motion (sunrise ramps, slow drift), last resort | v2, opt-in | No | Section 4.3. |
| 16 | Per-user taste, user-made themes, pre-generated nightly ideas, music/media-reactive ideas | v2 | | |
| 17 | **Local playback on ESPHome firmware** (upload once, play at fixed rate) | v3 | | Section 4.3. |
| 18 | Anthropic native provider; automations and a "Surprise at sunset" blueprint | v2 | | |

## 8. Generation engine

### 8.1 Surprise me: controlled randomness (why it is not too random)

Pure random RGB is ugly because it ignores harmony, lightness balance and the lamp. The generator samples a **small, safe space** and then picks the best of many tries.

1. **Seed.** A 32-bit seed per request, shown in the advanced panel and stored with the look. Same seed plus same inputs gives the same spec (the "Another" button just changes the seed).
2. **Anchor hue.** From context, in order: the theme's palette hues; else a time-of-day bias (evening leans warm, morning cool/bright, per the sun elevation); else a taste-weighted random hue.
3. **Harmony template** (Adobe Color style): monochrome, analogous, complementary, split-complementary, triad, tetrad. Which templates are allowed depends on **wildness**:

   | Wildness | Templates | Hue spread | Chroma | Motion speed cap |
   | --- | --- | --- | --- | --- |
   | Calm | mono, analogous | <= 40 degrees | moderate | low |
   | Balanced (default) | + complementary, split | <= 150 degrees | moderate-high | medium |
   | Wild | + triad, tetrad, one deliberate clash accent | any | high | theme cap |

4. **Colour space.** Work in OKLCH (perceptual): choose 3-5 colours by template, then enforce lightness spread (at least one dark base, at most one highlight), chroma ceiling and floor for LEDs (low-chroma colours look washed out on RGB LEDs), a muddy-colour blacklist (high-chroma dull yellow-green and brown), and minimum distance between neighbours so a gradient is smooth or a contrast is intentional.
5. **Roles by the 60-30-10 rule:** base takes most of the surface, mid the next, accent/highlight the small bits (for the H60B0, the ripple takes the highlight or a white).
6. **Layout and motion** from the theme's allowed set and the energy level; the safety rules in section 5.2 always apply.
7. **Best of N.** Generate N = 24 candidates from derived seeds and score them: taste (section 8.4), context fit (theme, time of day), novelty (distance from the last 5 shown), and hard-constraint compliance (rejects outright). Return the best, sampled from the top few by a softmax whose temperature rises with wildness. This is what makes "Another" feel fresh yet never bad.
8. **Cheap and instant:** pure Python colour math (no numpy), well under 50 ms for 24 candidates.

Property tests: 10,000 random seeds per wildness all pass the hard constraints; same seed is reproducible.

### 8.2 For now: contextual suggestions

Inputs, all optional and already inside Home Assistant: time and `sun.sun` elevation, season, weather entity condition and temperature, upcoming holidays (6.2), the lamp's area name (a "bedroom" lamp suggests Bedtime, "dining" suggests Dinner), a `media_player` state, and, if allowed, its title and cover art (section 8.3). Candidates (themes, catalogue scenes, seeded rules specs, the user's saved looks) are scored by context fit, taste, novelty, and a recency penalty; the top 3-6 are shown with a short reason ("Cold and rainy: a warm, slow look"). All of this is rules, so it is instant and free. The AI may be asked to write nicer reasons, never to choose. **Nothing is ever applied automatically in v1.**

### 8.3 Photo to palette

- **Colours** are extracted algorithmically in the integration (downscale, median-cut or k-means in OKLab, drop near-grey and near-black unless dominant, pick 3-5 distinct colours by area and vividness). This is fast, deterministic and private, and works with no AI. (Pillow ships with Home Assistant; confirm it imports in the supported versions.)
- **Meaning** (optional vision model): the same downscaled image (about 512 px, JPEG) goes to the model with the extracted palette, and the model returns the name, reason, mood tags and which colour should be the highlight. A small vision model can do this in about the same time as a text prompt (the maintainer's reference model took about 3 s for a palette request).
- **Sources:** upload from the phone (the browser downscales to <= 768 px and sends a JPEG of roughly 100 KB; Home Assistant limits WebSocket message size, and the backend refuses a photo over 8 MiB or over 24 megapixels before decoding it), a **camera** entity snapshot, an **image** entity, or the **album art** of a `media_player` ("match what is playing").
- **Privacy:** images are processed in memory and never stored; the card shows "stays on your network" for a local provider and "sent to <host>" for a remote one before the first use of a remote provider.

### 8.4 Taste learning

- **Signals:** thumbs up/down (strong); saved (strong up); kept 10 minutes (weak up); undone within 30 s or "Another" immediately (weak down).
- **Features of a spec:** hue histogram (12 bins), average lightness and chroma, warmth, harmony template, layout, motion type and speed band, theme, time-of-day bucket.
- **Model:** exponentially decayed weighted counts per feature (half-life about 60 days), capped at 500 events. No training, no external service. Score = sum of matching feature weights.
- **Use:** (1) bias best-of-N scoring in 8.1; (2) add to the prompt, as plain facts: "Liked palettes: [hex lists]. Disliked: [hex lists]" (at most 3 and 2).
- **Safety valve:** 20 % of picks ignore taste so it never narrows into a rut.
- **Storage and privacy:** `.storage/librevee.taste`, per household in v1; the summary is only added to the prompt for a local provider unless the user enables "Share taste hints with cloud AI"; "Forget my taste" button.

### 8.5 More like this, variations, remix, refine

| Action | What happens | Needs AI |
| --- | --- | --- |
| **Another** | New seed, same inputs. | No |
| **More like this** (from the result, a saved look or a catalogue scene's colours) | Same template and layout, new seed, hue jitter +/- 12 degrees, similar energy. | No |
| **Lock** (Coolors-style) | Tap a swatch to lock it; "Another" keeps locked colours and re-rolls the rest. | No |
| **Remix** | Keep palette change layout/motion, or keep layout and change palette. | No |
| **Refine by text** ("warmer", "less purple", "slower", "darker") | Current spec + instruction go to the model, which returns a modified spec (same schema); the result is diffed and validated. Without an AI, a small lexicon maps common words to deterministic edits (warmer = rotate hue toward amber and lower kelvin, slower = speed times 0.6, darker = brightness times 0.7, and so on). | Better with AI |
| **Edit** | Opens Create → Colours with the spec loaded into its controls. | No |

### 8.6 Both lamps as a pair

One request makes one spec, rendered once per lamp by each lamp's capabilities (the H6072 ignores `projector`/`base`). Pair modes: **Same** (default: shared palette, each lamp lays it out natively), **Complement** (second lamp uses the complementary or the accent-led palette), **Echo** (second lamp mirrors the gradient direction and offsets the motion phase). The lamps share no clock, so animations start within tens of milliseconds of each other, not frame-locked (adequate for ambience). A pair save stores two looks linked by one spec.

## 9. The AI layer

### 9.1 Providers and recommendation

All generation runs **in the integration backend** (WS command and service). The browser never calls an LLM, so keys never reach the card, the work is cancellable and rate-limited in one place, and automations get the same path.

| Provider | How | Strengths | Weaknesses |
| --- | --- | --- | --- |
| **A. Home Assistant AI Task entity** | `ai_task.generate_data` with `structure` (fields with selectors), optional attachments for images; uses the preferred or a chosen entity ([action docs](https://www.home-assistant.io/actions/ai_task.generate_data), [entity docs](https://developers.home-assistant.io/docs/core/entity/ai-task)). | Simplest for most users: reuses the AI they already set up; no keys in Librevee. | Structure is a flat set of selector fields (a palette is awkward); no control over temperature, seed, max tokens, timeouts or `response_format`; Home Assistant adds its own system prompt; availability depends on another integration. A reference system may have only conversation agents and **no AI Task entity**. Conversation agents are not an option: they are tool-calling chat, not structured generation. |
| **B. OpenAI-compatible endpoint** | `POST {base_url}/chat/completions` with model, messages, `response_format` (`json_schema`, else `json_object`), `temperature`, `seed`, `max_tokens`, images as `image_url` data URIs. | Works today with a local server (llama.cpp, llama-swap, Ollama, LM Studio, vLLM), OpenAI, OpenRouter (which also reaches Claude), Google's compatible endpoint. Full control over schema, determinism, timeouts, vision. | Needs a URL (and key for cloud). |
| **C. Anthropic native** | Messages API with a forced tool call for structured output. | Direct Claude access. | Different wire format; the OpenAI-compatible layer exists but ignores strict schema adherence ([docs](https://platform.claude.com/docs/en/api/openai-sdk)). |

**Recommendation for v1: ship B and A; B is the one that must be excellent.** B is the only option that works on the reference setup today and the only one with the control a small model needs (schema enforcement, seed, temperature, token cap, timeout, vision). A costs a few dozen lines and is the easiest path for everyone else, so the setup flow offers it first when an AI Task entity exists ("Use the AI already set up in Home Assistant") and otherwise offers B. C is v2; a user wanting Claude in v1 uses OpenRouter through B.

**Setup flow.** A singleton config entry ("Librevee AI") added from the integration's menu, separate from per-lamp entries: provider type, base URL / entity, model, API key (secret), optional "local server" flag (auto-detected for private addresses). A **Test** step does real calls: lists models, one tiny structured request (measures latency), then probes `json_schema`, `json_object` and vision support, and stores the result as capabilities. The card never handles keys; it links to the integration page. Keys live in the config entry (Home Assistant stores config entries unencrypted on disk) and are redacted from diagnostics.

### 9.2 Prompt design for a small model

Rules for a 4B model: tiny output, enumerated choices, hex colours not prose, a worked example, structured output enforced by the server, and a stable prompt prefix.

- **Order:** (1) fixed system prompt (role, rules, lamp capability summary generated from the capabilities table, forbidden things); (2) two or three fixed worked examples (later: real decoded catalogue scenes nearest to the theme, as authentic examples); (3) the variable tail: theme brief, user text, structured context, taste hints, seed. The fixed part comes first so a local server's prompt cache reuses it on every call.
- **Size:** about 700-900 input tokens, about 150-250 output tokens. A text request is an estimated 3-6 s on a small local model, one to a few seconds on a cloud model.
- **Settings:** `temperature` 0.8 for create, 0.4 for refine, `seed` from the request seed (best effort), `max_tokens` 300, `response_format` `json_schema` if the Test step found it, else `json_object` with the schema in the prompt.
- **Context sent** (coarse): theme and its brief, user text, daypart ("late evening"), season, weather condition word, lamp type and area word, optional media genre/title (off by default). **Never sent:** entity ids, device names of people, coordinates, addresses, tokens.
- **Honesty line:** the system prompt tells the model it chooses colours and mood only and that software places them on the lamp.

### 9.3 Structured output and repair

```
reply -> strip code fences and prose -> parse JSON
      -> on failure: tolerant repair (trailing commas, single quotes, unquoted keys) -> parse
      -> schema validate (types, enums, hex pattern, list lengths)
      -> normalise (colour names to hex through a small name table, clamp numbers, drop unknown keys)
      -> semantic checks (palette has contrast, not all near black, motion legal for the lamp)
      -> ok -> section 5.2 validate/encode
fail at any step -> ONE repair retry: send the model its bad output and the exact error, ask for fixed JSON only
fail again       -> deterministic fallback (rules engine) with the request's keywords, flagged in the result
```

### 9.4 Timeouts, cancellation, concurrency

- Connect timeout 3 s; total 25 s (configurable). A cold model swap on a local server can take longer; the card shows "Waking the AI model..." after 6 s and the first call after a pause may be slow.
- One in-flight generation per lamp: a new request cancels the old one. A global concurrency of 1 for local providers (default; 4 for cloud). Card disconnect cancels the task.
- Non-streaming in v1 (outputs are short). An **instant rules draft** is returned with the AI result when the AI path was requested, so the card can show the draft in under 100 ms and offer the AI version when it arrives, without replacing what is on the lamp unexpectedly.

### 9.5 Caching

- **Idempotency:** same request id plus seed returns the cached result (reconnects, double taps).
- **Scene index:** catalogue names/categories tokenised once per catalogue refresh, used for theme and prompt matching.
- **Prompt prefix:** stable for server-side caching.
- **Optional pre-generation (v2):** warm the next evening's suggestions at an idle time.
- No long-lived cache of AI outputs by prompt text: "Another" must differ.

### 9.6 Cost and privacy

- A request is about 1,000 tokens in plus 200 out, 2-3x more with an image. At small-model cloud prices (illustrative: a few tenths of a dollar per million tokens) that is a fraction of a cent per generation; larger frontier models cost tens of times more per request. A local model costs electricity only. Hosted apps charge for the same idea (Twinkly: EUR 1.99 per week).
- Cloud guard rails: a requests-per-hour and per-day cap (default 60 and 200), a counter of tokens used from the API's `usage`, and a Diagnostics line "estimated spend".
- Data flow stated in the card and the setup flow: "Requests go to <host>." Local-first default; no telemetry; photos not stored; logs never contain prompts above debug level; "Preview what will be sent" in diagnostics.

## 10. Card UX

The card has a dock with four workspaces (Scenes, Create, Music, Settings; see [`lamps.md`](lamps.md#the-light-card)). The creator lives in **Create → Ideas**, with a **Surprise me** shortcut on the card itself and a **Themes** rail in Scenes.

### 10.1 Simple path (at most two taps)

1. **Card:** a single **Surprise me** button first in the scenes rail. One tap: generates, plays on the lamp, shows the result strip. 
2. **Themes:** Scenes, then a theme chip (1 tap) shows its page: *Built-in scenes* (tap to play), *Palettes* (tap to play), *Generate with AI* (tap to create). Second tap plays.
3. **Create → Ideas:** one text field, suggestion chips ("rainy Sunday reading", "dinner party"), a photo button, and a **Wildness** control with three states (Calm, Balanced, Wild). Enter plays the result.

### 10.2 The result strip

After any generation, a strip at the bottom of the card shows: the palette swatches (tap to lock), **name** and a **one-line reason**, a source tag (AI, Rules or Photo), and actions: thumbs up, thumbs down, **Another**, **Edit**, **Save**, **Undo**. The lamp plays it immediately (the lamp is the preview). Undo restores the previous state for 10 minutes using the server-held snapshot. The card also draws the spec itself (colours and the motion, including the ripple animation it already has), so there is a preview even when the lamp is offline.

### 10.3 Deep path

**Edit** opens Create → Colours with the result pre-filled: layers (ripple, side ring, bottom), colours per segment, ripple speed, brightness, and, once native effects exist, motion type, speed and direction per part. A badge says "Started from an AI idea"; changes keep playing live. **Save** stores the frames as a look plus the spec sidecar, with an "AI" mark in My looks; a saved look can be reopened in Create → Colours, remixed, or used for "More like this". The advanced disclosure under Ideas shows: harmony template, palette lock, brightness cap, which lamps (Dining, Living, Both and the pair mode), motion on/off, AI on/off, and the seed (tap to copy, paste to reproduce).

### 10.4 Copy (examples)

| Moment | Text |
| --- | --- |
| Surprise result | "Ember Evening. Slow amber, dimmed for 22:40." (source tag: Rules) |
| Generating (AI) | "Designing..." then after 6 s "Waking the AI model..." |
| AI result | "Harbour Dusk. Teal and warm gold, like a lit harbour at dusk." (tag: AI) |
| Theme page, nothing built in | "No built-in Diwali scenes on this lamp. Here are palettes, or let the AI design one." |
| No AI configured | Text field hint: "Try: rainy Sunday reading. Works best with an AI; without one I match keywords." Link: "Add an AI for descriptions and photos." |
| AI server not answering | "The AI isn't answering (waited 25 s). Here's a look made without it." Button: "Retry with AI". |
| Bad AI answer | "The AI's answer didn't fit this lamp, so I made one without it." |
| Adjusted by validator | "Adjusted for this lamp: ring limited to 6 colours." |
| Lamp offline | "Lamp offline. You can still save this and try it later." (Play disabled) |
| First remote provider use | "Your request goes to <host>. Continue?" |
| Empty taste | Thumbs buttons show a tooltip: "Teach me what you like." |
| Undo | "Back to what was playing." |

## 11. WebSocket commands and services

All commands include `entity_id` of a lamp light entity (as the existing community commands do) unless stated. Any authenticated user may generate and apply (the same permission as `light.turn_on`); provider tests and clearing data require admin. Errors use stable codes: `ai_not_configured` (only when `use_ai: "always"`), `ai_timeout`, `ai_invalid`, `lamp_unavailable`, `image_too_large`, `rate_limited`, `unknown_theme`. Normal failures of the AI path return success with `source: "rules"` and `fallback_reason`.

| Command | Request | Result |
| --- | --- | --- |
| `librevee/ai/status` | none | `{provider: {configured, kind, label, local, model, vision, json_schema, last_ok, last_latency_ms}, features: {text, photo, suggest, taste, native_effects, stream_effects, stepped_effects}, usage: {requests_hour, requests_day, tokens_day}}` |
| `librevee/ai/themes` | `{entity_id}` | `{themes: [{id, group, name, swatch: [hex], scene_count, active: {from, to, days_left} or null, suggested: bool, pinned: bool}]}` |
| `librevee/ai/theme` | `{entity_id, theme_id}` | `{theme: {...}, scenes: {category: [scene names]}, palettes: [{name, spec, preview}], can_generate}` |
| `librevee/ai/generate` | see below | see below |
| `librevee/ai/apply` | `{entity_id, spec, pair?: "same|complement|echo", entity_ids?: [...]}` | `{applied: true, undo_token, report: {entity_id: {clamped, dropped, approximated, engine: "native|stream|stepped|static"}}}` |
| `librevee/ai/revert` | `{undo_token}` | `{reverted: true}` |
| `librevee/ai/save` | `{entity_id, name, spec, kind?: "snapshot"}` | `{saved: true, name}` (frames plus spec sidecar, name de-duplicated) |
| `librevee/ai/feedback` | `{spec, signal: "like|dislike|kept|undone|regenerated|saved"}` | `{ok: true}` |
| `librevee/ai/suggest` | `{entity_id, limit?: 4}` | `{items: [{id, kind: "scene|spec|theme|look", title, reason, colors, theme_id?, scene?, spec?}], context: ["evening","winter","rain"]}` |
| `librevee/ai/cancel` | `{request_id}` | `{cancelled: bool}` |
| `librevee/ai/provider/test` (admin) | draft provider config | `{ok, latency_ms, models?, json_schema, json_object, vision, error?}` |
| `librevee/ai/taste/clear` (admin) | none | `{ok: true}` |

### `librevee/ai/generate`

Request:

```json
{
  "type": "librevee/ai/generate",
  "entity_id": "light.living_room_floor_lamp",
  "entity_ids": ["light.dining_room_floor_lamp"],
  "request_id": "c3f1...",
  "mode": "surprise",
  "prompt": null,
  "theme": null,
  "wildness": "balanced",
  "seed": null,
  "base_spec": null,
  "refine": null,
  "lock": [],
  "image": null,
  "use_ai": "auto",
  "pair": "same",
  "apply": true
}
```

- `mode`: `surprise`, `theme`, `prompt`, `photo`, `similar`, `refine`, `scene` (recolour or remix a catalogue scene, v2).
- `image`: `{source: "upload", data_b64, mime}`, or `{source: "camera|image|media_player", entity_id}`.
- `use_ai`: `auto` (use it when configured and useful), `never`, `always`.
- `apply: true` plays it on the lamp(s) and returns an `undo_token`; `false` only returns the spec and previews. `revert` puts back the lamp's whole state as it was (look, brightness, stream, ripple motor), the same way a preview stop does.

Result:

```json
{
  "request_id": "c3f1...",
  "spec": { "v": 1, "name": "Ember Evening", "...": "..." },
  "source": "rules",
  "provider": null,
  "latency_ms": 38,
  "seed": 2918347711,
  "fallback_reason": null,
  "explanation": "Slow amber embers, dimmed for 22:40.",
  "renders": {
    "light.living_room_floor_lamp": {
      "engine": "static",
      "preview": {
        "body": {"colors": [[255,122,26],"..."], "motion": {"type": "none"}},
        "projector": {"on": false},
        "base": {"on": true, "kelvin": 2400}
      },
      "report": {"clamped": [], "dropped": ["projector"], "approximated": []}
    }
  },
  "instant_draft": null,
  "undo_token": "u_81f0..."
}
```

`source` is `ai`, `rules` or `photo`; `instant_draft` (a spec) is present when the AI path was used and a quick rules draft was also produced.

### Services (for automations)

| Service | Fields | Does |
| --- | --- | --- |
| `librevee.generate_look` (supports response) | target lamp lights; `mode` (`surprise`, `theme`, `prompt`), `theme`, `prompt`, `wildness`, `seed`, `apply` (default true), `use_ai` | Same engine as the WS command; returns the result above. Enables "Christmas look every evening at sunset" automations. |
| `librevee.save_look` (existing) | add `spec` | Saves a spec's frames and sidecar. |

## 12. Code layout, storage, tests

New package `custom_components/librevee/ai/` (lamp code stays in the lamp modules): `spec.py` (schema, validate, clamp), `capabilities.py`, `encode.py` (uses `frames.py`; native encoder from `effect-format.md`), `palette.py` (OKLab/OKLCH, harmony, sampling, extraction), `engine.py` (rules, best-of-N, refine lexicon), `themes.py` + `themes.json`, `context.py`, `taste.py`, `suggest.py`, `providers/{openai_compat,ha_ai_task}.py`, `prompts.py`, `ws_api.py`, `stepper.py` (only if D is built). Storage: `.storage/librevee.taste`, `.storage/librevee.specs` (sidecars keyed by look), the AI settings in the singleton config entry. No new Python dependency (HA's aiohttp session; pure-Python colour math).

Tests (no hardware): palette constraints over many seeds; spec validator golden cases per lamp; encoder round trip; catalogue decode round trip; provider repair (fake server returning fenced, truncated, wrong-enum, non-JSON); fallback path; WS command shapes; two-of-three rule; safety limits; taste scoring; suggestion windows (dates, hemispheres).

## 13. Risks and what must be verified on hardware

| Risk or unknown | Check |
| --- | --- |
| **Native encoder correctness** (the biggest one) | For each part (H6072 bar; H60B0 ring, projector, base) encode a spec, play it, compare with the decoder's prediction; also encode decoded catalogue scenes and confirm they look the same as the original. |
| Which parts can animate at the same time on the H60B0, and the colour, stage and length limits | Per `effect-format.md`; test the maximums. |
| Speed encoding (abstract 0-100 to native levels), direction meaning (bar down vs up; ring clockwise) | Calibrate with visible markers. |
| Does the lamp **store** an uploaded effect (survives power cycle) or hold one buffer? Maximum size? | Upload, power-cycle, replay; upload two in a row. |
| Do colour frames sent while a native effect plays stop it? | Needed for Undo and live Edit. |
| Cross-fade between frames in `ptReal` stepping | Needed before enabling stepping. |
| **Razer streaming** on the H60B0 (only the H6072 was tested), point-to-part mapping, behaviour when a native effect or `ptReal` command arrives mid-stream, exit reliability after a dropped exit frame | Test on both lamps; confirm the lamp leaves the mode by itself if packets stop. |
| Razer judder budget | The measured round trip (median 57 ms, p90 152 ms, max 449 ms) comes from Wi-Fi power save; check whether a different SSID or keeping the lamp awake changes it before promising smoothness. |
| **LED colour is not screen colour**: pastels, deep reds, and low brightness may shift | Render the theme palettes on the real lamps and tune; the lamps have no gamma anywhere (linear duty), so a per-lamp gain table is optional and would change every look. Live-stream brightness is applied after the controller's power caps (H6072 RGB sum ≤ 490 per pixel, H60B0 ring ≤ 150 per pixel), so the brightness control stays linear below them; see [`lamps.md`](lamps.md#live-streams-colour-brightness-and-the-controllers-caps). The H6072 and H60B0 have white LEDs (colour temperature), so pastels may need white mixed in: test whether the colour frame mixes it. |
| H6072 segment count (8 or 10) and the segment brightness frame | Already on the lamps' unverified list. |
| Two-lamp skew | Observe an Echo effect on both lamps. |
| Small-model reliability | Run 200 prompts through the target model; record parse success, repair rate, fallback rate; tune prompt and schema. |
| Latency | Measure p50/p95 on the target model with and without image. |
| Home Assistant limits on WS message size for photos | Test the largest card-side JPEG. |
| Taste feedback quality | Sanity check the learned bias after 30 likes. |
| Holiday table accuracy | Unit tests against a reference library for each holiday and each year. |

## 14. Decisions needed

1. Confirm **B (OpenAI-compatible) plus A (AI Task)** for v1, Anthropic native in v2.
2. **Apply immediately with Undo** (recommended) versus "preview, then confirm".
3. Is **household-level taste** enough for v1, or per Home Assistant user from the start?
4. **Romance / Date night** rules in section 6.4 (never auto-suggested outside Valentine's): agree?
5. Allow **Home Assistant to animate lamps** (razer streaming, then stepping) as an opt-in fallback, or native-only?
6. Saved AI looks as kind `snapshot` with an "AI" mark, or a new kind?
7. Send **media titles** (what is playing) to the AI? Default off.

## Sources

Research links are inline in section 1. Lamp scene counts and names come from the catalogue captures in this repository (`captures/scene-catalogue`). Home Assistant AI Task: [generate data](https://www.home-assistant.io/actions/ai_task.generate_data), [entity developer docs](https://developers.home-assistant.io/docs/core/entity/ai-task).
