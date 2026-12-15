# Govee native lamp-effect format (H6072 sceneType 2, H60B0 sceneType 6)

How the scene data the Govee cloud hands out for the **H6072** light bar (sceneType 2, plus one
legacy sceneType 1 scene) and the **H60B0** ripple projector (sceneType 6) is built, what each byte
does, how it travels to the lamp, and which parts are safe to write ourselves.

Evidence tags used on every claim:

| Tag | Meaning |
|---|---|
| **[FW addr]** | Read in the decompiled **H60B0 firmware 3.05.01** (raw ARM Thumb image, load address `0x01000000`); `addr` is the function. H6072 firmware was **not** analysed. |
| **[HW]** | Seen on real hardware (BLE capture of the app uploading a DIY scene to the H6072). |
| **[CORPUS]** | Statistics over the 143 catalogue scenes that have data (49 H6072, 94 H60B0). |
| **[INFERRED]** | Reasoned from the above; not confirmed by a device. |

Everything not tagged HW is **untested on a lamp**. Visual descriptions are inferences from firmware code.

## 1. What is understood

| Area | State |
|---|---|
| Outer container (both lamps), effect/ripple counts, lengths | **Solved**: all 143 corpus scenes parse and re-encode byte-exactly [CORPUS]. |
| Effect body layout (every byte accounted for) | **Solved** structurally [FW 0x01018158, 0x01016ff8 + CORPUS 325/325 effect bodies]. |
| Colours, brightness envelope, dwell, fade, colour motion types, speed bytes | **Understood** from firmware code; speed bytes confirmed by the app's own speed tables (229 of 231 match, §5.6). |
| Layering of several effects, priority | Understood from firmware [FW 0x01018158]; not tested. |
| Moving window ("area move"), header nibbles `width/start/kind/span` | **Partly** understood: bounds and roles clear, fine behaviour of some modes unknown. |
| H60B0 ripple entries | **Partly**: colours and counts solved; the 7 shape/speed bytes are unnamed. |
| How the H60B0 takes the data (opcode, ack) | **Verified on hardware 2026-12-14**: a new effect that exists in no catalogue (`ring-solid-blue`, selector code `0x0192`) sent with opcode `5a` and the re-packed payload played exactly as designed (steady blue ring, blue ripples). What the older `02` recipe does on this lamp is still unexplained (§7). |
| Bottom light of the H60B0 | Not part of the effect data. Unknown. |

## 2. Where the data comes from and how it is sent

Catalogue entry (`lightEffects[]`): `scenceParam` (base64), `sceneCode`, `sceneType`, `cmdVersion`, `speedInfo`.
The param is the *effect data*. To play it, the app opens a multi-packet stream and then selects the scene:

1. Stream (`a3` frames, 20 bytes each): the byte string `01 <n> <opcode> <payload>` is cut into 17-byte parts. Frame = `a3 <idx> <17 bytes>` + XOR of bytes 0..18; `idx` = `00` for the first part, `ff` for the last, counting up in between; `n` = number of parts; the last part is zero-padded. There is no length field: the lamp parses the payload by its own structure. [HW: the Snow DIY stream reproduces byte-exactly with this rule; FW 0x010064e8 reassembles it the same way: first frame stores bytes 3.. (count at byte 3), later frames bytes 2..18, last frame checks the count.]
2. The lamp answers `a3 <opcode> 00` on success, `a3 <opcode> 01` on failure. [FW 0x0102b7d4: ack byte = `result ^ 1`; H6072 `a3 02 00` seen in the Snow capture HW.]
3. Selector: `33 05 04 <code u16 little-endian>` + zero padding + XOR (e.g. code `0x0192` = `33 05 04 92 01 00 .. a1`). [HW for H6072; FW 0x0102c1cc.]

Opcodes of the `a3` family on the H60B0 [FW 0x0104d56c subtable, handlers named by their log tags]:

| Opcode | Handler | What it takes |
|---|---|---|
| `01`, `02`, `0a` | 0x0102b7d4 | One effect block (§3). `01` = legacy layout (Halloween type), `02` = catalogue layout without the zone section, `0a` = same with explicit zone section. |
| `5a` | 0x0102b824 | "mix": effect block (`0a` layout) **plus** a ripple block (§4). |
| `03` graffiti, `41` DIY, `42`, `58`, `08` | 0x0102b644, 0x0102b314, 0x0102afa0, 0x0102acf4, 0x0102b5f1 | Not part of this format. |

No handler exists for opcode `51` [FW subtable]. Hence the H60B0 catalogue param (which starts with `51`) cannot be streamed as is (§7).

## 3. The effect: one layer

A scene is a list of **layers** ("effects") that play at the same time and are merged per LED
[FW 0x01018158; the scheduler 0x01016ff8 gives every layer "always on" because the group byte is `ff`; CORPUS: all 325 effects have group `ff`].

Effect block = `count(1)` then `count × { len(1) body(len) }`. Limit: **count ≤ 10** [FW validator 0x01016f4c].

Effect body (offsets in bytes; `M` = brightness entries, `K` = colours):

| Offset | Size | Field | Meaning | Evidence |
|---|---|---|---|---|
| 0 | 1 | `h0` | high nibble **width**: LEDs lit at once, `0` = whole strip, clamped to 10; low nibble **start**: first LED, clamped to 9 | [FW 0x01016ff8, 0x01018158 clamps]; CORPUS width 0..10, start 0..8; width 0 in 234 of 325 |
| 1 | 1 | `kind` | 0..3 (validator rejects > 3). `1` = lit span taken from `h3` (clamped to width). 0 is the normal value (CORPUS 213 of 325); 2: 53, 1: 49, 3: 10 | [FW 0x01018158, 0x010180e4]; fine meaning of 2 and 3 unknown |
| 2 | 1 | `h2` | high byte of a u16 with `h3` (FW reads `h2h3` as one big-endian u16); non-zero only when `kind` is 2 or 3 (63 effects) | [FW 0x010165ea]; CORPUS |
| 3 | 1 | `span` (`h3`) | LEDs per colour block for colour motions 2 and 3 (CORPUS 1..66; `1` in 57 of 133 H6072 effects and 113 of 192 H60B0) | [FW 0x01018158 caller of 0x01017bb8] |
| 4 | 1 | `lum` | low nibble brightness mode: `0`, `1`, `3` = brightness over **time** (§5.2); `2` = brightness over **space** (a profile across the LEDs). High nibble easing (0 linear, 1 quadratic, 2 cubic), used by mode 2 only. CORPUS: low nibble 0 or 2, high nibble always 0 | [FW 0x01017570, 0x01016840] |
| 5 | 1 | `M` | number of brightness entries | CORPUS 1..3 |
| 6 | 6·M | entries | `e0 hi, e1 lo, e2 shape, e3 ramp, e4 holdA, e5 holdB` (§5.2) | [FW 0x01017570, 0x01016ff8] |
| 6+6M | 3 | `pre` | `P0, P1, P2`: colour motion (§5.3) | [FW 0x01017970, 0x01017bb8] |
| 9+6M | 1 | `K` | number of colours | CORPUS H6072 1..16, H60B0 1..6 |
| 10+6M | 3·K | colours | RGB, 8 bits per channel | [FW 0x01016622] |
| after colours | 3 | `f_in` | "area in move": a window moving inside the lit area (§5.5) | [FW 0x01016634] |
| +3 | 3 | `f_out` | "area out move": the whole lit area moving (§5.5) | [FW 0x01016650] |
| +6 | 1 | `prio` | layer priority; higher wins per LED, equal priority adds | [FW 0x0101666c, merge loop 0x01018158]; CORPUS 0..5 |
| +7 | 3..5 | `ext` | **zone section**, only in the H60B0 `0a` layout (§3.1) | [FW 0x01016738] |

Fixed size without colours/entries/ext: 5 + 1 + 3 + 1 + 3 + 3 + 1 = 17 bytes. Body length is 26..71 (H6072) and 30..46 (H60B0) in the corpus.

### 3.1 Zone section `ext` (H60B0 only)

`ext = flag(1) n(1) values(min(n,2)) group(1)` → 3, 4 or 5 bytes. [FW 0x01016738]

| Field | Meaning | Evidence |
|---|---|---|
| `flag` | `0`: the effect is laid out over the **concatenation** of the listed zones; `1`: only zone `values[0]` | [FW 0x01016ff8, 0x01018158] |
| `n`, `values` | zone ids, each `< 2` (an id ≥ 2 is treated as zone 1) | [FW 0x01016ff8] |
| `group` | `ff` = layer always on; `00` = layer disabled; other numbers = sequential groups (not seen in the corpus) | [FW 0x01016ff8 scheduler]; CORPUS always `ff` |

Corpus: `00 02 00 01 ff` (both zones as one strip) 78 effects, `01 01 00 ff` (zone 0 only) 94, `01 01 01 ff` (zone 1 only) 14, five others 6 [CORPUS].

Zone sizes are the LED counts of two output channels, divided down so that no more than 150 pixels are used; the effect is rendered over at most 10 logical segments [FW 0x01019930, 0x01018158]. **Which physical LEDs channel 0 and channel 1 are is unknown** (§9).

For opcode `02` the lamp invents `00 02 00 01 ff` for every layer [FW 0x01016738, `param_4 == 2`]. So an H6072-style body works on the H60B0 as a "both zones" layer; `0a` is needed to target one zone.

## 4. Containers

### 4.1 H6072 sceneType 2 (and cmdVersion 0/1)

Param = effect block with no `ext`. 48 of 48 sceneType-2 scenes parse completely [CORPUS]; 133 effects, 1..5 per scene, params 28..181 bytes. The 6 `cmdVersion 1` scenes use the same layout [CORPUS] (what the version changes is unknown). The H6072 stream uses opcode `02` [HW].

### 4.2 H60B0 sceneType 6 (cmdVersion 6)

```
51 | u16 L1 | 0a | EFFECT BLOCK (with ext) | u16 L2 | RIPPLE BLOCK
```

* `L1` = 1 + length of the effect block (it counts the `0a`). `L2` = length of the ripple block. The structure fills the param exactly in all 94 scenes [CORPUS].
* Effect block: §3, every body ends with `ext`. Counts 1..5 in the corpus (38 / 26 / 20 / 8 / 2 scenes).
* **Ripple block** = `count(1)` then `count × { len(1) body }`; count **1..5**, `len ≤ 34` [FW 0x0102272c]. The count equals the effect count in **94 of 94** scenes [CORPUS]: ripple entry *i* belongs with effect *i* [INFERRED]. Keep them equal.
* Ripple body = `r0 r1 r2 r3 r4 r5 r6  w(u16 BE)  K  colour[K]`, `len = 10 + 3·K`, `K ≤ 8` [FW 0x0102272c; CORPUS: 192 entries all fit, K = 0 in 132, 1..4 and 7 elsewhere]. `r1` is not read by the firmware (0 in 191 of 192). `w` is always `0001` [CORPUS].

| Byte | Corpus values (top) | Role (cross-checked against `KmpH60B0Protocol$RippleEffect` in `dex_003` & FW `0x0102272c`) |
|---|---|---|
| `r0` | 1 (136), 2 (31), 3 (22), 4 (3) | Ripple effect style/mode (`RippleEffect.d`, FW `struct[+2]`) |
| `r1..r2` | `r1` = 0 (191/192); `r2` = 1 (165), 10, 5, 15, 60 | 16-bit BE duration/param in app (`RippleEffect.e`); firmware skips `r1` and stores only `r2` at `struct[+8]` |
| `r3` | 0x32 (55), 0x1e, 0x28, 0x3c, … | **Ripple flow / motor speed** (`shuiBoWenLiudongSpeed`, `0..100`, `RippleEffect.f`, FW `struct[+3]`) |
| `r4` | 0x32 (105), 0x64 (63), rare others | Brightness / percentage (`RippleEffect.g`, FW `struct[+4]`) |
| `r5` | 1 (98), 0 (73), 4, 2 | Ripple mode/flag (`RippleEffect.h`, FW `struct[+5]`) |
| `r6` | 0x32 (141), 0, 0x1e, … | **Ripple colour-change speed** (`shuiBoWenColorSpeed`, `0..100`, `RippleEffect.i`, FW `struct[+6]`) |
| `w` (`r7..r8`) | `0001` in corpus | 16-bit BE colour-change time/param (`RippleEffect.j`, FW `struct[+10..11]`) |
| colours | K = 0 in 132 of 192 entries | Ripple palette (`K <= 8`, `3·K` RGB bytes; `K = 0` = no palette of its own) |

Note also from `H60B0LightEffectConfig` & `H60B0DiyWrlParse` (`dex_003`/`dex_027`): standalone H60B0 water-ripple DIY effects use share code `0x50` (`[0x50, mode, submode, speed, color_count, RGB..., flow_p1, flow_p2]`) sent over **`A3 58`** (`0x58` = 88) instead of `A3 5A`, while `0x0A` and `0x51` use **`A3 5A`** (`0x5A` = 90) and `diyEffectCode == 979` selects custom scene code `402` (`0x0192`).

Ripple fields are written verbatim from corpus templates in the test effects (§8); only the palette is changed.

### 4.3 H6072 sceneType 1 (legacy)

One scene (Halloween, code 1017). First byte: bit 7 flag, bits 6..4 layout (0 or 1), bits 3..0 bytes per colour; then `N`, `N × 5` bytes, a repeat count, colour groups. Stream prefix `01` instead of `02`. [FW 0x010173d8; CORPUS 1 scene]. The codec round-trips this one scene (layout 0 only).

## 5. Playback model

All time values are **ticks of 20 ms** [FW 0x01017570: log tag `lum_unify_20ms_cnt`].

### 5.1 Merging layers
Every layer is drawn into its own buffer. Per LED, the lit layer with the highest `prio` wins; layers with equal priority are **added**, saturating at 255 [FW 0x01018158 merge loop; INFERRED reading].

### 5.2 Brightness over time (`lum` low nibble 0, 1, 3)
Entries play one after another and loop. Entry `[e0 hi, e1 lo, e2 shape, e3 ramp, e4 holdA, e5 holdB]` [FW 0x01017570 state machine; 0x01016ff8 for the duration]:

* `e2` shape: `0` hold `hi` for `e4`, ramp down to `lo`, hold `lo` for `e5`; `1` same, then ramp back up and hold; `2` start at `lo`, ramp up, hold `hi`; `3` start at `lo`, up, hold, down, hold. [INFERRED from the state machine]
* `e3` ramp speed: `0xff` = jump (no ramp); `0xc9..0xfe` = `e3 − 199` levels per tick (`0xc9` = 2, `0xca` = 3, ...); below `0xc9` = **one level every `201 − e3` ticks** (`0xc8` = 1 level per tick, `0xc7` = one level per 2 ticks, `0xc1` = one per 8). Whole range 255 levels: `0xc9` about 2.6 s, `0xc8` about 5.1 s, `0xc7` about 10 s. [FW 0x01017570: the counter is incremented first and the level steps once it exceeds `200 − e3`]
* Steady colour at any level: `e0 = e1` (corpus: `ff ff 00 00 00 00`, 105 uses; Snow DIY: `34 34 03 ff 14 14`).

### 5.3 Colour motion (`P0 & 0x0f`)
Colours are stepped one at a time: hold `P2` ticks, then move to the next colour with the fade rule of `P1` (§5.4). [FW 0x01017970 / 0x01017bb8 / dispatch in 0x01018158]

| `P0 & 15` | Look | Evidence |
|---|---|---|
| 0 | the whole lit window shows one colour, which steps through the palette | [FW 0x01017970] CORPUS 76 of 133 (H6072), 53 of 192 (H60B0) |
| 1 | one colour per LED across the window, palette rotates one place per step, hard edges | [FW 0x01017bb8 with block 1, no blend] |
| 2 | blocks of `span` LEDs per colour, hard edges, rotating | [FW 0x01017bb8, block = `h3`, no blend] |
| 3 | blocks of `span` LEDs per colour with **smooth blends** between neighbours, rotating | [FW 0x01017bb8, blend flag set] |

`P0 >> 6` non-zero = rotate the other way [FW 0x01017bb8]; `P0` bits 4..7 are zero in all 325 corpus effects, so reverse motion is never used in the catalogue.

### 5.4 Fade `P1` and dwell `P2`
`P2` = ticks each colour is held (corpus `20` = 0.4 s in 255 of 325 effects, `50` = 1 s, up to 255 = 5.1 s). `P1` (transition between colours) [FW 0x01017970]:

| `P1` | Transition |
|---|---|
| `0x00` | never leaves the first colour (static) |
| `0xff` | hard cut |
| `0xf6..0xfe` | linear fade at `(P1 + 12) & 0xff` levels per tick (2..10; `0xfc` = 8 per tick, about 0.6 s for a full swing) |
| `0x01..0xf5` | wait `0xf5 − P1` ticks, then fade at 1 level per tick (up to 5 s for a full swing) |

Arithmetic from the code; timings derived, not measured. The cycle time of one colour is roughly dwell + fade.

### 5.5 Moving window (`f_in`) and moving area (`f_out`)
Each is `B0 B1 B2` [FW 0x01018158, 0x01016ff8, 0x0101653c]:

* `B0` high nibble: 0 = off (no movement), non-zero = on. `B0` low nibble: mode 0..7; odd modes bounce (there and back, doubled period), even modes sweep one way and wrap [FW 0x01016ff8 duration formula `0xaa`/`0x55` masks]. Modes 4..7 and the difference between 0/2 and 1/3 are not resolved.
* `B1`: positions moved per update, minus 1 (`B1 + 1`) [FW].
* `B2`: update rate. `0xff` = every tick (fastest); lower = slower; `0x80` is the idle default [FW counter limit `0xff − B2`].
* `f_in` moves the lit window inside the area, `f_out` moves the whole lit area. Idle values `00 00 80`: `f_in` in 114 of 325 effects, `f_out` in 223 of 325 [CORPUS].

### 5.6 Speed sliders are byte positions
The catalogue's `speedInfo.config` has one page per effect (`page` = effect index) with arrays of byte values per speed step. The mapping to bytes, tested against the default step on all pages [CORPUS, 229 of 231 exact; the 2 misses are one scene storing the step-0 value]:

| Config key | Byte it sets |
|---|---|
| `moveIn` | `f_in.B2` |
| `moveAll` | `f_out.B2` |
| `color` | `P1` (fade) |
| `bright` (`brightPage` = entry index) | `e3` (ramp) of that entry |

So a speed change is a rewrite of these bytes in the stored param; no extra command exists.

## 6. Limits

| Limit | Value | Evidence |
|---|---|---|
| Effects (layers) per scene | ≤ 10 (corpus max 5) | [FW 0x01016f4c `count < 0xb`] |
| Scene data | ≤ 513 bytes (corpus max 181 H6072, 278 H60B0) | [FW 0x010180e4 copies 0x201 bytes] |
| Stream parts | 2..254 | [FW 0x010064e8] |
| Ripple entries | 1..5, each ≤ 34 bytes, ≤ 8 colours | [FW 0x0102272c] |
| Colours per effect | no firmware cap found; corpus max 16 (H6072), 6 (H60B0) | [CORPUS] |
| Window `width`/`start` | ≤ 10 / ≤ 9 | [FW 0x01016ff8] |
| Rendering resolution | 10 logical segments, scaled to the LED count | [FW 0x01018158] |
| `kind` | ≤ 3 | [FW 0x01016f4c] |

H6072 limits are inferred from the H60B0 engine; the H6072 structure itself matches 133 of 133 effect bodies and the captured upload [CORPUS, HW].

## 7. Wire format per lamp, and the H60B0 problem

**H6072**: opcode `02` + param, then selector [HW]. The effect grammar is §3 with no `ext`.

**H60B0**, from firmware [FW 0x0102b824, 0x0102272c]:

```
a3 stream, opcode 5a, payload =  u16 BE len(effect block) | effect block (0a layout, with ext)
                              |  u16 BE len(ripple block) | ripple block
ack: a3 5a 00 = ok, a3 5a 01 = rejected
```

The catalogue param has the same pieces in a different frame (`51`, `L1` including `0a`). Repacking = drop `51` and `0a`, write `L1 − 1`. [INFERRED: the app's own repacking was not observed; the firmware layout is exact.] Calibration: the repacked catalogue scene "Aurora" (13837) is `002a 01 28 … 000c 01 0a …` and must look like the app's Aurora.

**What the integration does.** `custom_components/librevee/frames.py::scene_frames` streams opcode `02` + the catalogue param for the H6072 (hardware-confirmed) and, for a param that starts with `51` (every H60B0 scene), the repacked `5a` payload (`repack_h60b0`): drop `51` and `0a`, write `L1 − 1`. Saved H60B0 looks that still hold the old `02` upload are rewritten the same way when they are replayed (`frames.upgrade_stream`). A new effect with selector `0x0192` sent as `5a` played exactly as designed on the H60B0 (hardware, 2026-12-14). The integration's own effects (`effects/encoder.py`) use `02` (H6072) and `5a` (H60B0) with that selector.

Why `02` is the wrong opcode for the H60B0, from firmware: the `02` handler reads the first payload byte as the effect count and rejects counts above 10 [FW 0x01016f4c, `count < 0xb`]; the catalogue param starts with `0x51` = 81, so the expected ack is `a3 02 01`. The pending-mode flag is set before parsing [FW 0x0102b7d4], so the selector still goes through and the lamp plays whatever it already held. `docs/devices/README.md` records that "Aurora" and "Carnival" appeared to play with the `02` recipe; that conflicts with this reading and stays unexplained (one idea: the selector code alone picked a built-in copy of the scene). It no longer matters for use.

### Selector and custom codes
`33 05 04 <code>` [FW 0x0102c1cc]:

* If a stream just set the pending mode (7 after `01/02/0a`, 8 after `5a`), the lamp leaves that mode and stores the code **without looking it up** [FW 0x01029d04]. The code is only a label. So **a custom code such as `0x0192` works for new data** as long as the stream was accepted. [FW; HW for H6072 with `0x0192`.]
* With no pending mode the code is looked up in the lamp's built-in scene table [FW 0x01029d64]; unknown codes are rejected. The 19 built-in H60B0 scenes (empty param, codes 1..24) need no stream.
* `33 05 0a <code>` plays a stored DIY [FW 0x01029098]; not part of this format.

## 8. Codec and test effects

The codec is published at `custom_components/librevee/effects/codec.py` (decode/encode, a3 framing and `stream_from_frames`, builders, validators; `decode_*` take `exact=False` for stream padding). `effects/sim.py` draws effects from section 5 for the card (approximate for anything that moves). `effects/encoder.py` turns a look plus a motion (`flow`, `breathe`, `twinkle`, `chase`, `step`) into layers: colour motion 3/2 for flow, brightness entries (shape 1, ramp byte from section 5.2) for breathe and twinkle, colour motion 0 for step, a priority-1 window with `f_out` for chase; H60B0 layers carry `00 02 00 01 ff` and are limited to 5 (one ripple entry each). These timings are derived from sections 5.2 to 5.5, not yet measured on a lamp. Private (git-ignored) in `captures/`, not published:

* `captures/effect-codec/`: the original of the codec above. `roundtrip.py` re-encodes every catalogue scene: **143 of 143 byte-exact** (49 H6072, 94 H60B0), and reproduces the captured Snow DIY frames byte for byte.
* `captures/effect-codec/gen_test_effects.py` → `captures/test-effects.json`: six new effects per lamp as 20-byte frame lists (stream + selector), each with a one-line expected look, plus two H60B0 calibration entries. **Nothing has been sent.**
* Test effects only change fields understood above (colours, dwell, fade, brightness, colour motion type, window speed). Everything else is copied from corpus-proven values.

Suggested order on hardware: (1) H6072 `solid-red`; (2) H60B0 `calib-aurora-5a` (expect `a3 5a 00` and the stock Aurora look) and `calib-aurora-02-cloud` (expect `a3 02 01`); (3) the remaining effects.

## 9. Open questions

1. H60B0 opcode `5a` is hardware-verified with one new effect (2026-12-14); the ack bytes and the unexplained `02` behaviour (§7) are not.
2. Exact visual effect of ripple bytes `r0`, `r2`, `r4`, `r5` (`r3` = ripple flow/motor speed and `r6` = ripple colour speed are now confirmed from `KmpH60B0Protocol`); whether ripples must equal the effect count.
3. Which LEDs are channel 0 and channel 1 (`ext`); the `channel-split-red-blue` test effect answers this.
4. Where the bottom light (`33 30 03`) is addressed: the mix store (`0x20004cc8`, 0x102 bytes, [FW 0x01029530]) may hold it.
5. `kind` 2 and 3, `h2`, area-move modes 4..7, brightness shapes 2/3: described from code, not seen working.
6. H6072 controller `2.04.10` is now analysed ([`h6072-light-controller.md`](h6072-light-controller.md)): `A3 01`/`02` feed `0x01007EF0`, `A3 04` handles DIY, and `A3 41`/`42` handle music/`ab_music`. Fine timing equivalence with H60B0's 20 ms engine is still unmeasured on hardware.
7. Sequential groups (`ext.group` ≠ `ff`): possible timelines, untested.
8. `cmdVersion 1` vs `0` on H6072.

## 10. Prior art

* damient/govee-toolkit, `docs/protocol/ble.md` §6 (chunked `a3` writes, scenes `01`/`02`), `devices/families/scene-rgbic.yaml`: <https://github.com/damient/govee-toolkit>
* AlgoClaw/Govee, `decoded/v1.2/explanation_v1.2.md` and `model_specific_parameters.json` (per-model prefix rewrites; H6072 uses `02` unchanged): <https://github.com/AlgoClaw/Govee>
* wez/govee2mqtt PR 716 (per-model scene prefixes; the generic `02` form to a model expecting another prefix is accepted but ignored): <https://github.com/wez/govee2mqtt/pull/716>
* hobbyquaker/govee2mqtt, ROADMAP/RESEARCH: <https://github.com/hobbyquaker/govee2mqtt>
* egold555/Govee-Reverse-Engineering, `Products/H6199.md`: <https://github.com/egold555/Govee-Reverse-Engineering>
* Galorhallen/govee-local-api, issue 370: <https://github.com/Galorhallen/govee-local-api/issues/370>

None of them decode the effect body; they only package it. The body grammar here comes from the H60B0 firmware and the corpus.

## Appendix: worked examples

**H6072 Snow DIY** (upload seen on hardware [HW]; 73 bytes, 2 layers): `02` | `23` body1 | `23` body2.

| Field | Layer 1 | Layer 2 |
|---|---|---|
| header | `00 02 08 02 00` (kind 2) | `00 00 00 02 00` |
| entries | `ff ff 00 fc 14 14` | `34 34 03 ff 14 14` |
| `P0 P1 P2` | `00 fc 14` (steps, fast fade, 0.4 s) | `03 7f 14` (smooth blocks, slow fade) |
| colours | `9b9bfa 67eeee 6bd8e6 40b9eb` | `d87ed8 6d9ede a3d4ff d87ed8` |
| `f_in f_out prio` | `10 00 fc`, `00 00 80`, `00` (window moves) | `00 00 00`, `00 00 80`, `00` |

**H60B0 Green Reign** (catalogue, 1 effect, 1 ripple): `51 | 002b | 0a | 01 | 28 | 00 00 00 09 00 | 01 | 8b 8b 00 01 14 14 | 02 ef 14 | 04 | 16fe14 000000 ffd340 000000 | 10 00 00 | 00 00 80 | 00 | 00 02 00 01 ff | 000f | 01 | 0d | 01 00 01 32 32 01 32 | 0001 | 01 | 41fe28`: colour motion 2 (blocks of 9), four palette slots (green, black, gold, black), both zones, one ripple with a single green colour.
