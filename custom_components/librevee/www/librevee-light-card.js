/**
 * Librevee Light Card: zero-dependency ES module for Home Assistant.
 *
 * One card for the Govee floor lamps Librevee controls locally over the LAN:
 *   - H6072 Lyra: a tall corner lamp with one slim segmented light bar.
 *   - H60B0 Uplighter: a pole lamp with a ripple light on the ceiling, a side ring of 8 segments
 *     and a white downlight. The lamp lights at most two of the three zones.
 *
 * Design note (Lucent, Operate mode)
 *   - Job: stop opening the Govee app, and make it better. The card is one screen: header and power,
 *     the lamp, brightness, zones, colours and a few scenes. Four dock buttons (Scenes, Create, Music,
 *     Settings) open a workspace for everything bigger.
 *   - Hero: a hardware-authentic SVG of the real lamp that mirrors live state. It sits on a night-room
 *     stage so light reads the same in light and dark themes. Tapping the drawing selects zones and segments.
 *     H60B0: the head is one parametric model (uplGeom, a surface of revolution measured from the
 *     product photos): edge-lit acrylic diffuser, graphite rim, smoky shell with a flush ripple lens.
 *     Side colours glow through the shell wall, the ripple plays as caustics on the ceiling, and the
 *     downlight (white only, colour from cctTint(kelvin), strength from brightness) draws a cone, a
 *     floor pool, a wash down the pole and a lit base rim, and tints the lower stage through the
 *     registered `--ll-glow-a/b` colour properties so it fades smoothly. Off means no cone at all.
 *   - Segment editor (H60B0 Studio): tapping a segment, or the Side layer, eases the camera (520 ms,
 *     instant with reduced motion) to a three-quarter view from 32 degrees where all 8 segments are
 *     tappable (44px+, keyboard focusable, number on focus or selection, "1 is the top, clockwise" cue).
 *     It leaves by Done, "Whole lamp", a tap on empty stage, Escape or the device back gesture (a
 *     history entry); never on a timer. A one-time hint is remembered in localStorage
 *     (librevee-seg-hint). Edits are live, so Done only closes.
 *   - Selection is shown with light, never boxes: selected segments bloom along their own shape and
 *     breathe (static with reduced motion), the rest dim to ~62% while editing in Studio; Lyra adds
 *     tiny boundary ticks beside the pole. A picked zone blooms briefly with a name pill. Hit areas are
 *     invisible; hover (mouse only) brightens the light under it; a thin ring shows for keyboard focus only.
 *     With the side light off the ring editor shows the segments as dark smoky glass.
 *   - Workspaces: one permanent <dialog class="ll-ws"> opened with showModal(). On a phone it is a full-screen
 *     sheet with the real stage node re-parented into a band under the header; wider than 680 px it is a
 *     centred window with the stage on the left. Opening pushes a history entry (llWs), Escape and the
 *     back gesture close it, focus returns to the dock button. Sheets (previews, palettes) stack above it.
 *   - One accent (the HA theme's primary colour, with a contrast-picked ink) for selection and primary actions; all other colour comes from the lamp. Surfaces, text, borders, radii and blur come from HA theme variables; the card adds no border or shadow of its own.
 *   - The card (depth 0): header with the power button, the stage with one status chip, a fat brightness
 *     bar that names its target, three zone chips (Uplighter), one colour row (two whites, then colours as
 *     wide as the card allows, then "+" Adjust), an inline Adjust panel (target, Colour or White, ripple
 *     speed and motor), a Scenes rail (Surprise me first) and the dock. Wide cards use two columns.
 *   - Scenes workspace: sources Govee, My looks and Palettes, search, one Play or Preview switch, the
 *     Try unlocked features and Themes rails, filter chips, a grid that loads more near its end, stars.
 *   - Create workspace: sub-tabs Ideas, Colours, Motion and Rooms, each shown only when it has content.
 *     Every change plays on the lamp at once (the lamp is the preview). A sticky footer names and saves
 *     the look. Saved looks reopen here and can be saved again.
 *   - Ideas: Surprise me, a mood field, ideas that fit the day and colours from a photo. A result is already
 *     on the lamp, with Save, Try another and Undo. Themes (moods, seasons, holidays) are a rail in Scenes.
 *   - Music and Settings workspaces: music mode, styles, sensitivity and the hardware microphone; then flat
 *     expanding rows for sunrise wake, sleep fade, eye care, power budget, remote and buttons, and About.
 *   - AI is optional. The card asks the integration over WebSocket `librevee/ai/generate` (see
 *     docs/ai-effects.md) with apply: false, mode surprise|theme|prompt, and plays the answer itself
 *     through the same services the editor uses, so it is always editable and undoable. It reads
 *     spec.name, explanation, source (ai|rules|photo) and renders[entity].preview. Without the command
 *     (unknown_command) Surprise me, themes and photos use built-in generators and a typed word falls
 *     back to a theme keyword match, with one honest line saying the assistant is not connected.
 *   - Honest state: the lamp cannot report zones, segments, scenes or looks. These show as "last set"
 *     (dashed swatches and one quiet note), never as an error. Offline dims the lamp and locks controls.
 *   - Two-of-three rule: the layer bar and zone tiles say in advance what will switch off.
 *   - Mobile first: zero horizontal scroll, 44px+ targets, chip rails scroll inside their own strip,
 *     container queries instead of media queries, prefers-reduced-motion respected.
 *
 * Entities are discovered from the lamp's light entity and its device (see ROLE_CANDIDATES); any
 * role can be pinned with `entities:` in the card config.
 * Services used: light.turn_on/turn_off, switch.turn_on/turn_off, select.select_option,
 * number.set_value, button.press, librevee.set_segments, librevee.save_look (from_current),
 * librevee.rename_look, librevee.delete_look. Palettes use the optional WebSocket command
 * librevee/palettes/search (see PALETTES below) plus librevee/ai/apply and librevee/ai/save for motion, and `librevee/ai/generate`.
 *
 * Preview. Explore tiles, saved looks, palettes (with their motion) and AI / theme results have a Preview
 * button. It sends `librevee/preview/start` {entity_id, item: {type: scene|look|palette|spec, ...}, seconds: 20};
 * the integration plays the item on the lamp and puts the lamp back to exactly what it was doing when the time is
 * up (also with the card closed), so the card only shows a slim bar with a countdown ring, Keep
 * (`librevee/preview/keep`) and Stop (`librevee/preview/stop`). The light's `preview: {name, until}` attribute is
 * read as well, so a preview started elsewhere shows the same bar. Previewing something else swaps, never stacks.
 * AI and theme results preview first and are only kept on Keep. Power during a preview stops it and turns the lamp off.
 * Live lamp. While a preview or a scene / look is running, the drawing plays the real colours and motion from
 * `librevee/effects/frames` ({fps, loop_ms, frames: [[hex per segment]], ripple?: [[hex]], approximate}) in one
 * requestAnimationFrame loop (30 fps at most, paused offscreen, one still frame with reduced motion).
 * When either command is missing (unknown_command) Preview is hidden and the drawing stays still.
 * Attributes read: scene select `categories` ({category: [scene names]}) and optional `icons`
 * ({scene name: image url}); look selects optional `previews` ({look name: [[r,g,b], ...]}); the
 * segmented light's `segment_count` and `segment_colors` ([r,g,b] or null per segment).
 */

const CARD_VERSION = "1.1.1";
const CARD_TAG = "librevee-light-card";

const HD_MOTIONS = [
  ["still", "Still"],
  ["flow", "Flow"],
  ["breathe", "Breathe"],
  ["twinkle", "Twinkle"],
  ["chase", "Chase"],
  ["step", "Step"],
  ["comet", "Comet"],
  ["aurora", "Aurora"],
  ["embers", "Embers"],
  ["rain", "Rain"],
  ["prism", "Prism"],
  ["sound", "Sound"],
];
const HD_MOTION_LABELS = Object.fromEntries(HD_MOTIONS);
const HD_MAX_STOPS = 12;

const MOTOR_MODES = [
  ["stock", "Stock"],
  ["forward", "Forward"],
  ["reverse", "Reverse"],
  ["pendulum", "Pendulum"],
];

const SYNC_MODES = [
  ["mirror", "Mirror"],
  ["wave", "Wave"],
  ["complement", "Complement"],
];

function motorSpeedCue(hz) {
  const v = Number(hz) || 0;
  if (v < 50) return "Ultra-slow drift";
  if (v <= 150) return "Standard";
  return "Fast";
}

const RF_KEY_LABELS = {
  power: "Power",
  brightness_up: "Brighter",
  brightness_down: "Dimmer",
  cooler: "Cooler",
  warmer: "Warmer",
  color_cycle: "Color",
  music_cycle: "Music",
};

const BUTTON_LABELS = {
  power: "Power",
  mode: "Mode",
};

const BUTTON_EVENT_LABELS = {
  press: "Press",
  short: "Short",
  double: "Double",
  triple: "Triple",
  long: "Long",
  hold: "Hold",
  release: "Release",
};

function formatButtonEvent(ev) {
  if (!ev || typeof ev !== "object") return "";
  const rawBtn = String(ev.button || "").toLowerCase();
  const rawEvt = String(ev.event || "").toLowerCase();
  const btn = Object.hasOwn(BUTTON_LABELS, rawBtn)
    ? BUTTON_LABELS[rawBtn]
    : rawBtn
      ? rawBtn[0].toUpperCase() + rawBtn.slice(1)
      : "";
  const evt = Object.hasOwn(BUTTON_EVENT_LABELS, rawEvt)
    ? BUTTON_EVENT_LABELS[rawEvt]
    : rawEvt
      ? rawEvt[0].toUpperCase() + rawEvt.slice(1)
      : "";
  if (btn && evt) return `${btn} · ${evt}`;
  return btn || evt;
}

const UNLOCKED_PRESETS = {
  h6072: [
    {
      id: "h6072-comet",
      name: "Single-LED comet",
      sub: "132-LED comet trail",
      icon: "comet",
      colors: ["#00e5ff", "#5c48ff", "#ff2bd6"],
      spec: {
        stops: [
          { pos: 0, color: [0, 229, 255] },
          { pos: 0.5, color: [92, 72, 255] },
          { pos: 1, color: [255, 43, 214] },
        ],
        smooth: true,
        motion: "comet",
        speed: 62,
        warm_white: 0,
        cold_white: 0,
        brightness: 95,
      },
    },
    {
      id: "h6072-aurora",
      name: "Aurora + warm white",
      sub: "Color + warm white LEDs",
      icon: "aurora",
      colors: ["#22f0a8", "#12c6d6", "#8056ff"],
      spec: {
        stops: [
          { pos: 0, color: [34, 240, 168] },
          { pos: 0.5, color: [18, 198, 214] },
          { pos: 1, color: [128, 86, 255] },
        ],
        smooth: true,
        motion: "aurora",
        speed: 42,
        warm_white: 22,
        cold_white: 0,
        brightness: 90,
      },
    },
    {
      id: "h6072-embers",
      name: "Fireplace embers",
      sub: "Warm ember shimmer",
      icon: "flame",
      colors: ["#d63014", "#ff7018", "#ffc440"],
      spec: {
        stops: [
          { pos: 0, color: [214, 48, 20] },
          { pos: 0.52, color: [255, 112, 24] },
          { pos: 1, color: [255, 196, 64] },
        ],
        smooth: true,
        motion: "embers",
        speed: 34,
        warm_white: 20,
        cold_white: 0,
        brightness: 85,
      },
    },
    {
      id: "h6072-rain",
      name: "Midnight rain",
      sub: "Falling pixel drops",
      icon: "rain",
      colors: ["#1638b2", "#24ccff", "#7c5cff"],
      spec: {
        stops: [
          { pos: 0, color: [22, 56, 178] },
          { pos: 0.5, color: [36, 204, 255] },
          { pos: 1, color: [124, 92, 255] },
        ],
        smooth: true,
        motion: "rain",
        speed: 52,
        warm_white: 0,
        cold_white: 0,
        brightness: 88,
      },
    },
    {
      id: "h6072-sound",
      name: "Sound-reactive bar",
      sub: "Live hardware mic",
      icon: "mic",
      needsMic: true,
      colors: ["#ff2d5f", "#ffb820", "#24e8a0", "#3094ff", "#be48ff"],
      spec: {
        stops: [
          { pos: 0, color: [255, 45, 95] },
          { pos: 0.25, color: [255, 184, 32] },
          { pos: 0.5, color: [36, 232, 160] },
          { pos: 0.75, color: [48, 148, 255] },
          { pos: 1, color: [190, 72, 255] },
        ],
        smooth: true,
        motion: "sound",
        speed: 65,
        warm_white: 0,
        cold_white: 0,
        brightness: 95,
      },
    },
    {
      id: "h6072-night",
      name: "1% night-light",
      sub: "Ultra-dim 1% floor",
      icon: "moon",
      colors: ["#ff862a", "#ffb258"],
      spec: {
        stops: [
          { pos: 0, color: [255, 134, 42] },
          { pos: 1, color: [255, 178, 88] },
        ],
        smooth: true,
        motion: "breathe",
        speed: 22,
        warm_white: 15,
        cold_white: 0,
        brightness: 1,
      },
    },
  ],
  h60b0: [
    {
      id: "h60b0-reverse",
      name: "Ultra-slow reverse",
      sub: "22 Hz reverse motor",
      icon: "rotate",
      colors: ["#14d6c6", "#4aa8ff", "#7a5cff"],
      spec: {
        stops: [
          { pos: 0, color: [20, 214, 198] },
          { pos: 0.5, color: [74, 168, 255] },
          { pos: 1, color: [122, 92, 255] },
        ],
        smooth: true,
        motion: "aurora",
        speed: 28,
        warm_white: 0,
        cold_white: 0,
        brightness: 88,
        ripple_color: [74, 168, 255],
        motor_mode: "reverse",
        motor_freq: 22,
      },
    },
    {
      id: "h60b0-pendulum",
      name: "Pendulum nebula",
      sub: "6 s pendulum swing",
      icon: "pendulum",
      colors: ["#4a48ee", "#e042d2", "#30d8ff"],
      spec: {
        stops: [
          { pos: 0, color: [74, 72, 238] },
          { pos: 0.5, color: [224, 66, 210] },
          { pos: 1, color: [48, 216, 255] },
        ],
        smooth: true,
        motion: "prism",
        speed: 38,
        warm_white: 0,
        cold_white: 0,
        brightness: 90,
        ripple_warm_white: 18,
        motor_mode: "pendulum",
        motor_freq: 38,
        motor_osc_s: 6,
      },
    },
    {
      id: "h60b0-rgbw",
      name: "RGB + white ripple",
      sub: "5-ch ceiling projector",
      icon: "wave",
      colors: ["#26d6ff", "#ffc448", "#288cff"],
      spec: {
        stops: [
          { pos: 0, color: [38, 214, 255] },
          { pos: 0.5, color: [255, 196, 72] },
          { pos: 1, color: [38, 214, 255] },
        ],
        smooth: true,
        motion: "flow",
        speed: 40,
        warm_white: 0,
        cold_white: 0,
        brightness: 90,
        ripple_color: [40, 140, 255],
        ripple_warm_white: 35,
      },
    },
    {
      id: "h60b0-cozy",
      name: "All 3 zones cozy",
      sub: "Ring, ripple + downlight",
      icon: "sun",
      colors: ["#ffa440", "#ff625c", "#9c6cff"],
      spec: {
        stops: [
          { pos: 0, color: [255, 164, 64] },
          { pos: 0.5, color: [255, 98, 92] },
          { pos: 1, color: [255, 164, 64] },
        ],
        smooth: true,
        motion: "breathe",
        speed: 26,
        warm_white: 30,
        cold_white: 0,
        brightness: 82,
        ripple_color: [156, 108, 255],
      },
    },
    {
      id: "h60b0-sound",
      name: "Sound-reactive ceiling",
      sub: "Live mic ring + ripple",
      icon: "mic",
      needsMic: true,
      colors: ["#ff3a76", "#ffb830", "#28e0b2", "#4298ff"],
      spec: {
        stops: [
          { pos: 0, color: [255, 58, 118] },
          { pos: 0.33, color: [255, 184, 48] },
          { pos: 0.66, color: [40, 224, 178] },
          { pos: 1, color: [66, 152, 255] },
        ],
        smooth: true,
        motion: "sound",
        speed: 65,
        warm_white: 0,
        cold_white: 0,
        brightness: 95,
        ripple_color: [110, 172, 255],
      },
    },
    {
      id: "h60b0-night",
      name: "2% night-light drift",
      sub: "2% dim + 18 Hz drift",
      icon: "moon",
      colors: ["#ff762a", "#dc4e1c"],
      spec: {
        stops: [
          { pos: 0, color: [255, 118, 42] },
          { pos: 1, color: [220, 78, 28] },
        ],
        smooth: true,
        motion: "still",
        speed: 20,
        warm_white: 18,
        cold_white: 0,
        brightness: 2,
        ripple_warm_white: 18,
        motor_mode: "forward",
        motor_freq: 18,
      },
    },
  ],
};

const MODELS = {
  h6072: { id: "h6072", title: "Lyra floor lamp", kelvin: [2000, 9000], zones: false, segLabel: "Light bar" },
  h60b0: { id: "h60b0", title: "Uplighter floor lamp", kelvin: [2700, 6500], zones: true, segLabel: "Side ring" },
  // Researched, never run on a unit: power, brightness and colour only (no scenes, looks, music or zones).
  h6095: { id: "h6095", title: "Star Light Projector", kelvin: [2000, 9000], zones: false, basic: true },
};

const ZONES = [
  { key: "ripple", label: "Ripple", hint: "Moving light on the ceiling", sw: "swRipple", light: "lRipple", rgb: true },
  { key: "side", label: "Side ring", hint: "Glowing ring around the head", sw: "swSide", light: "lSide", rgb: true },
  { key: "bottom", label: "Bottom", hint: "White light towards the floor", sw: "swBottom", light: "lBottom", rgb: false },
];
const ZONE_SHORT = { ripple: "Ripple", side: "Ring", bottom: "Bottom" };
// When all three would be lit, switching on a zone switches this one off (lamp firmware rule).
const ZONE_LOSER = { ripple: "bottom", side: "bottom", bottom: "ripple" };

// [domain, suffix, optional regex of object ids to skip]: the entity is `<domain>.<lamp>_<suffix>`.
const ROLE_CANDIDATES = {
  scene: ["select", "scene", /diy_scene$/],
  diy: ["select", "diy_scene"],
  looks: ["select", "snapshot"],
  musicMode: ["select", "music_mode"],
  musicSwitch: ["switch", "music_mode"],
  gradient: ["switch", "gradient"],
  musicSens: ["number", "music_sensitivity"],
  refresh: ["button", "refresh_scenes"],
  connected: ["binary_sensor", "connected"],
  speed: ["number", "ripple_flow"],
  swRipple: ["switch", "ripple_light"],
  swSide: ["switch", "side_light"],
  swBottom: ["switch", "bottom_light"],
  lRipple: ["light", "ripple"],
  lSide: ["light", "side"],
  lBottom: ["light", "bottom"],
};
const ROLE_ALIASES = {
  musicMode: ["music_mode", "musicMode"],
  musicSwitch: ["music_switch", "musicSwitch"],
  gradient: ["gradient", "gradientSwitch"],
  musicSens: ["music_sensitivity", "musicSens"],
  swRipple: ["ripple_switch", "swRipple"],
  swSide: ["side_switch", "swSide"],
  swBottom: ["bottom_switch", "swBottom"],
  lRipple: ["ripple_light", "lRipple"],
  lSide: ["side_light", "lSide"],
  lBottom: ["bottom_light", "lBottom"],
};

const SWATCHES = [
  ["Red", "#ff2d2d"],
  ["Orange", "#ff8a1f"],
  ["Amber", "#ffc247"],
  ["Yellow", "#ffe94d"],
  ["Lime", "#9be22f"],
  ["Green", "#27d36a"],
  ["Teal", "#14d2c0"],
  ["Cyan", "#33c6ff"],
  ["Blue", "#2f6bff"],
  ["Violet", "#8a5cff"],
  ["Pink", "#ff4fa3"],
  ["Magenta", "#e83bd2"],
];
// The colour row of the basic card: five picks fit a 320 px card next to the Adjust button.
const BASIC_COLOURS = ["Red", "Orange", "Yellow", "Green", "Blue"].map((n) => SWATCHES.find((s) => s[0] === n));
const WHITES = [
  ["Candle", 2200],
  ["Warm", 2700],
  ["Soft", 3200],
  ["Neutral", 4000],
  ["Daylight", 5000],
  ["Cool", 6500],
  ["Sky", 9000],
];
const GRADIENTS = [
  { name: "Rainbow", stops: ["#ff3b30", "#ff9500", "#ffd60a", "#34c759", "#0a84ff", "#bf5af2"] },
  { name: "Sunset", stops: ["#ffd166", "#ff7a45", "#e5367a", "#6a2c91"] },
  { name: "Ocean", stops: ["#b8f3ff", "#27b5e6", "#1666d6", "#1b2a8a"] },
  { name: "Aurora", stops: ["#5cffb0", "#2ec4b6", "#6a5cff", "#c15cff"] },
  { name: "Forest", stops: ["#d4f26a", "#53c04a", "#17803d", "#0b4d3a"] },
  { name: "Candy", stops: ["#ff7ac6", "#ff9bd7", "#b693ff", "#7fd3ff"] },
];


const ICONS = {
  power: '<path d="M12 3v8M6.4 6.6a8 8 0 1 0 11.2 0"/>',
  star: '<path d="M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.9L12 17l-5.2 2.7 1-5.9L3.5 9.7l5.9-.8z"/>',
  search: '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  music: '<path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6L7 7M17 17l1.4 1.4M5.6 18.4L7 17M17 7l1.4-1.4"/>',
  sparkle: '<path d="M11 3l1.9 5.6L18.5 10.5 12.9 12.4 11 18l-1.9-5.6L3.5 10.5l5.6-1.9z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
  bookmark: '<path d="M7 4h10v16l-5-3.6L7 20z"/>',
  image: '<rect x="4" y="5" width="16" height="14" rx="2.5"/><circle cx="9" cy="10" r="1.6"/><path d="M4.5 17l4.5-4 3.5 3 3-2.5 4.5 3.5"/>',
  chevL: '<path d="M14.5 5.5L8 12l6.5 6.5"/>',
  chevR: '<path d="M9.5 5.5L16 12l-6.5 6.5"/>',
  chevU: '<path d="M5.5 14.5L12 8l6.5 6.5"/>',
  sliders: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  bars: '<path d="M6 5h12v3H6zM6 10.5h12v3H6zM6 16h12v3H6z"/>',
  history: '<circle cx="12" cy="12" r="8"/><path d="M12 7.5V12l3 2"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14-4.5L4 9M4 4v5h5M4 13a8 8 0 0 0 14 4.5L20 15M20 20v-5h-5"/>',
  wave: '<path d="M3 9c3-3 6 3 9 0s6 3 9 0M3 15c3-3 6 3 9 0s6 3 9 0"/>',
  ring: '<ellipse cx="12" cy="11" rx="9" ry="4"/><path d="M3 11v3c0 2.2 4 4 9 4s9-1.8 9-4v-3"/>',
  down: '<path d="M8 4h8l2 4H6zM12 11v2.5M8 15.5l-1.2 2M12 16.5V20M16 15.5l1.2 2"/>',
  offline: '<path d="M3 3l18 18M5 9.5a10 10 0 0 1 4-2.4M19 9.5a10 10 0 0 0-4.5-2.7M8.5 13a5.5 5.5 0 0 1 2.2-1.2M15.5 13a5.5 5.5 0 0 0-1.4-1M12 17.5h.01"/>',
  info: '<circle cx="12" cy="12" r="8"/><path d="M12 11v5M12 8h.01"/>',
  compass: '<circle cx="12" cy="12" r="8.5"/><path d="M15.5 8.5l-2 5-5 2 2-5z"/>',
  brush: '<path d="M4 20c3 0 5-1 5-3.5 0-1.5-1-2.5-2.5-2.5S4 15 4 17z"/><path d="M8.5 14.5L19 4l1 1-10.5 10.5"/>',
  pencil: '<path d="M4 20l1-4 11-11 3 3L8 19z"/><path d="M14 7l3 3"/>',
  trash: '<path d="M5 7h14M10 7V4.5h4V7M7 7l1 13h8l1-13M10 11v6M14 11v6"/>',
  more: '<circle cx="5.5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="18.5" cy="12" r="1.4"/>',
  rotate: '<path d="M19 12a7 7 0 1 1-2.2-5.1M19 4v4h-4"/>',
  flip: '<path d="M4 8h13M13 4l4 4-4 4M20 16H7M11 12l-4 4 4 4"/>',
  distribute: '<path d="M5 5v14M12 7v10M19 5v14"/>',
  globe: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.5 2.6 3.5 5.4 3.5 8.5s-1 5.9-3.5 8.5c-2.5-2.6-3.5-5.4-3.5-8.5s1-5.9 3.5-8.5z"/>',
  palette: '<path d="M12 3.5a8.5 8.5 0 1 0 0 17c1.2 0 1.9-.9 1.9-1.8 0-.5-.2-.9-.5-1.3-.3-.4-.4-.7-.4-1.1 0-.9.7-1.6 1.6-1.6H16.5a4 4 0 0 0 4-4c0-4-3.8-7.2-8.5-7.2z"/><path d="M7.6 11.5h.01M10 7.8h.01M14.4 7.8h.01"/>',
  user: '<circle cx="12" cy="8.5" r="3.5"/><path d="M5 20c.8-3.6 3.6-5.5 7-5.5s6.2 1.9 7 5.5"/>',
  play: '<path d="M8 5.5v13l11-6.5z"/>',
  heart: '<path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.5 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10z"/>',
  download: '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 20h14"/>',
  lamp: '<path d="M9 3h6l2 7H7zM12 10v10M8 20h8"/>',
  comet: '<circle cx="17.5" cy="6.5" r="2.5"/><path d="M15 9L5 19M12.5 7.5L7 13M16.5 11.5L11 17"/>',
  aurora: '<path d="M3 16c3-7 6-7 9-2s6 5 9-3M3 10c3-5 6-5 9-1s6 4 9-2"/>',
  flame: '<path d="M12 3.5c2.2 3 5.5 5.4 5.5 9.8a5.5 5.5 0 1 1-11 0c0-2.5 1.3-4.6 2.8-6.2.1 1.6 1 2.6 2.2 2.9-.5-2.2-.2-4.6.5-6.5z"/>',
  rain: '<path d="M8 5l-2 5M14 4l-2 6M19 6l-2 5M7 14l-2 5M13 13l-2 6M18 14l-2 5"/>',
  mic: '<rect x="9" y="3.5" width="6" height="10" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3M9 21h6"/>',
  moon: '<path d="M19.5 14.5A7.5 7.5 0 1 1 9.5 4.5a6 6 0 0 0 10 10z"/>',
  pendulum: '<path d="M5 9.5a7.5 7.5 0 0 1 14 0M5 9.5l.5-3.5M5 9.5l3.5-.5M19 9.5l-.5-3.5M19 9.5l-3.5-.5M12 11v6.5"/><circle cx="12" cy="19" r="2"/>',
};

function icon(name, size = 20) {
  return `<svg class="ll-i" viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ""}</svg>`;
}

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function clamp(n, min, max) {
  return Math.min(max, Math.max(min, n));
}

function toNum(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function objectId(entityId) {
  const s = String(entityId);
  return s.slice(s.indexOf(".") + 1);
}

function isUsable(st) {
  if (!st) return false;
  const s = String(st.state ?? "").toLowerCase();
  return s !== "" && s !== "unknown" && s !== "unavailable";
}

function isNoneOption(o) {
  return /^(none|off|nothing|-|—)$/i.test(String(o).trim());
}

// ---------- colour helpers ----------

function rgbToHex(rgb) {
  return (
    "#" +
    rgb
      .slice(0, 3)
      .map((v) => clamp(Math.round(Number(v) || 0), 0, 255).toString(16).padStart(2, "0"))
      .join("")
  );
}

function hexToRgb(hex) {
  const clean = String(hex || "").replace(/^#/, "").trim();
  if (clean.length !== 6) return [255, 255, 255];
  const n = Number.parseInt(clean, 16);
  if (!Number.isFinite(n)) return [255, 255, 255];
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

// Black-body approximation (Tanner Helland); good enough for drawing a white light.
function kelvinToRgb(kelvin) {
  const t = clamp(Number(kelvin) || 2700, 1000, 40000) / 100;
  let r;
  let g;
  let b;
  if (t <= 66) {
    r = 255;
    g = 99.4708025861 * Math.log(t) - 161.1195681661;
    b = t <= 19 ? 0 : 138.5177312231 * Math.log(t - 10) - 305.0447927307;
  } else {
    r = 329.698727446 * Math.pow(t - 60, -0.1332047592);
    g = 288.1221695283 * Math.pow(t - 60, -0.0755148492);
    b = 255;
  }
  return [r, g, b].map((v) => Math.round(clamp(v, 0, 255)));
}

function rgbToHsv([r, g, b]) {
  r /= 255;
  g /= 255;
  b /= 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const d = max - min;
  let h = 0;
  if (d) {
    if (max === r) h = ((g - b) / d) % 6;
    else if (max === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    h *= 60;
    if (h < 0) h += 360;
  }
  return [h, max ? d / max : 0, max];
}

function hsvToRgb(h, s, v) {
  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;
  let r = 0;
  let g = 0;
  let b = 0;
  const seg = Math.floor((((h % 360) + 360) % 360) / 60);
  if (seg === 0) [r, g, b] = [c, x, 0];
  else if (seg === 1) [r, g, b] = [x, c, 0];
  else if (seg === 2) [r, g, b] = [0, c, x];
  else if (seg === 3) [r, g, b] = [0, x, c];
  else if (seg === 4) [r, g, b] = [x, 0, c];
  else [r, g, b] = [c, 0, x];
  return [r + m, g + m, b + m].map((n) => Math.round(clamp(n, 0, 1) * 255));
}

// Colours blend in OKLab so a magenta-to-teal gradient does not go muddy in the middle.
function toLab([r, g, b]) {
  const f = (c) => {
    c /= 255;
    return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  };
  [r, g, b] = [f(r), f(g), f(b)];
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s, 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
}

function fromLab([L, a, b]) {
  const l = Math.pow(L + 0.3963377774 * a + 0.2158037573 * b, 3);
  const m = Math.pow(L - 0.1055613458 * a - 0.0638541728 * b, 3);
  const s = Math.pow(L - 0.0894841775 * a - 1.291485548 * b, 3);
  const lin = [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s, -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s];
  return lin.map((c) => {
    c = clamp(c, 0, 1);
    return Math.round(255 * (c <= 0.0031308 ? 12.92 * c : 1.055 * Math.pow(c, 1 / 2.4) - 0.055));
  });
}

function mixRgb(a, b, f) {
  const A = toLab(a);
  const B = toLab(b);
  return fromLab(A.map((c, k) => c + (B[k] - c) * f));
}

// Evenly spaced stops, t from 0 to 1.
function sampleStops(stops, t) {
  if (stops.length === 1) return stops[0];
  const x = clamp(t, 0, 1) * (stops.length - 1);
  const i = Math.min(stops.length - 2, Math.floor(x));
  return mixRgb(stops[i], stops[i + 1], x - i);
}

// Stops with positions: [{p: 0..1, rgb}].
function sampleAt(pts, t) {
  if (t <= pts[0].p) return pts[0].rgb;
  for (let i = 1; i < pts.length; i++) {
    if (t <= pts[i].p) {
      const a = pts[i - 1];
      const b = pts[i];
      return b.p === a.p ? b.rgb : mixRgb(a.rgb, b.rgb, (t - a.p) / (b.p - a.p));
    }
  }
  return pts[pts.length - 1].rgb;
}

// ---------- 132-LED stream helpers (patched H6072) ----------

function sortHdStops(stops) {
  return stops.slice().sort((a, b) => a.pos - b.pos || a.id - b.id);
}

// Matches stream_engine.py `_sample_stops` (linear RGB when smooth, midpoint bands when crisp).
function sampleHdStops(stops, u, smooth) {
  const sorted = sortHdStops(stops);
  const n = sorted.length;
  if (!n) return [255, 255, 255];
  if (n === 1 || u <= sorted[0].pos) return sorted[0].color.slice();
  if (u >= sorted[n - 1].pos) return sorted[n - 1].color.slice();
  if (!smooth) {
    for (let i = 0; i < n - 1; i++) {
      if (u < 0.5 * (sorted[i].pos + sorted[i + 1].pos)) return sorted[i].color.slice();
    }
    return sorted[n - 1].color.slice();
  }
  for (let i = 0; i < n - 1; i++) {
    const p0 = sorted[i].pos;
    const p1 = sorted[i + 1].pos;
    if (u <= p1) {
      const span = p1 - p0;
      const frac = span <= 1e-6 ? 0 : (u - p0) / span;
      const c0 = sorted[i].color;
      const c1 = sorted[i + 1].color;
      return [
        Math.round(c0[0] + (c1[0] - c0[0]) * frac),
        Math.round(c0[1] + (c1[1] - c0[1]) * frac),
        Math.round(c0[2] + (c1[2] - c0[2]) * frac),
      ];
    }
  }
  return sorted[n - 1].color.slice();
}

// Stream stops for a list of colours. A blend runs from end to end; crisp bands change half way between
// two stops, so their stops sit in the band centres (as in palettes/layout.py).
function spreadHdStops(colors, smooth) {
  const n = colors.length;
  return colors.map((c, i) => ({ pos: Number((smooth && n > 1 ? i / (n - 1) : (i + 0.5) / n).toFixed(4)), color: c.slice() }));
}

function hdGradientEntries(stops, smooth) {
  const sorted = sortHdStops(stops);
  const n = sorted.length;
  if (!n) return [{ off: 0, color: [255, 255, 255] }, { off: 1, color: [255, 255, 255] }];
  if (n === 1) return [{ off: 0, color: sorted[0].color }, { off: 1, color: sorted[0].color }];
  if (smooth) return sorted.map((s) => ({ off: clamp(s.pos, 0, 1), color: s.color }));
  const out = [];
  for (let i = 0; i < n; i++) {
    const lo = i === 0 ? 0 : 0.5 * (sorted[i - 1].pos + sorted[i].pos);
    const hi = i === n - 1 ? 1 : 0.5 * (sorted[i].pos + sorted[i + 1].pos);
    out.push({ off: clamp(lo, 0, 1), color: sorted[i].color });
    out.push({ off: clamp(hi, 0, 1), color: sorted[i].color });
  }
  return out;
}

function hdGradientCss(stops, smooth, dir = "to right") {
  const entries = hdGradientEntries(stops, smooth);
  return `linear-gradient(${dir}, ${entries.map((e) => `${cssRgb(e.color)} ${(e.off * 100).toFixed(2)}%`).join(", ")})`;
}

// Ambient wash colour and strength (0..1) for the white-blend pair. The endpoints are the lamp's own warm and
// cold ends (the same kelvinToRgb the rest of the card uses); the strength follows warm + cold together, so
// 100/100 reads brighter than 50/50 while 100/0 and 50/50 read alike.
function hdWhiteBlendWash(warm, cold, range = [2700, 6500]) {
  const w = clamp(Number(warm) || 0, 0, 100);
  const c = clamp(Number(cold) || 0, 0, 100);
  const total = w + c;
  if (total <= 0) return null;
  const ww = kelvinToRgb(range[0]);
  const cw = kelvinToRgb(range[1]);
  const rw = w / total;
  const rc = c / total;
  return {
    rgb: [0, 1, 2].map((k) => Math.round(ww[k] * rw + cw[k] * rc)),
    strength: clamp((total + Math.max(w, c)) / 200, 0, 1),
  };
}

// The controller's own power limits, ported from the integration (integer maths on 0..255 bytes) so the drawing
// shows what the lamp will really emit. Caps come first; brightness is applied afterwards by the stage.
function capPixel(c, cap) {
  const s = c[0] + c[1] + c[2];
  return s > cap ? c.map((v) => Math.floor((v * cap) / s)) : c;
}

// H6072: every pixel at most 490 (r+g+b), then the whole strip is scaled by its total load (pixels plus the
// warm and cold white drives, given here as percentages).
function limitH6072(px, wb) {
  let ww = wb ? Math.min(2399, Math.round(wb.warm * 23.99)) : 0;
  let cw = wb ? Math.min(2399, Math.round(wb.cold * 23.99)) : 0;
  if (ww + cw > 3118) {
    const s = ww + cw;
    ww = Math.floor((ww * 3118) / s);
    cw = Math.floor((cw * 3118) / s);
  }
  let out = px.map((c) => capPixel(c, 490));
  if (out.length === 132) {
    const rgb = out.reduce((t, c) => t + c[0] + c[1] + c[2], 0);
    const load = Math.floor((rgb * 1024) / (132 * 490)) + Math.floor(((ww + cw) * 1024) / 3118);
    if (load > 1024) {
      out = out.map((c) => c.map((v) => Math.floor((v * 1024) / load)));
      ww = Math.floor((ww * 1024) / load);
      cw = Math.floor((cw * 1024) / load);
    }
  }
  return { px: out, wb: wb ? { warm: ww / 23.99, cold: cw / 23.99 } : null };
}

// H60B0: ring pixels at most 150, ripple colour at most 204, then ring, ripple and downlight share the supply
// (the power budget, 100 to 150 percent of the stock 24 W).
function limitH60B0(ring, ripple, bottom, budget) {
  let r = ring.map((c) => capPixel(c, 150));
  let rp = ripple ? ripple.map((c) => capPixel(c, 204)) : null;
  const bw = bottom ? Math.min(255, Math.round((bottom.warm + bottom.cold) * 2.55)) : 0;
  const wRing = Math.floor((r.reduce((t, c) => t + c[0] + c[1] + c[2], 0) * 512) / 1200);
  const wRip = rp ? Math.floor(((rp[0][0] + rp[0][1] + rp[0][2]) * 512) / 204) : 0;
  const total = wRing + wRip + Math.floor((bw * 512) / 255);
  const psu = Math.floor((clamp(budget, 100, 150) * 1024) / 100);
  let k = 1;
  if (total > psu) {
    k = psu / total;
    r = r.map((c) => c.map((v) => Math.floor(v * k)));
    if (rp) rp = rp.map((c) => c.map((v) => Math.floor(v * k)));
  }
  return { ring: r, ripple: rp, bottom: bottom ? { warm: bottom.warm * k, cold: bottom.cold * k } : null };
}

function normHdMotion(m) {
  const s = String(m || "still").toLowerCase();
  if (s === "none" || s === "static") return "still";
  if (s === "wave") return "aurora";
  if (s === "pulse") return "breathe";
  return Object.hasOwn(HD_MOTION_LABELS, s) ? s : "still";
}

// One palette from the integration, whatever the source: {id, title, source, tags, attribution, likes, kind, stops, colors}.
// "gradient" items carry positioned stops; "swatches" are a few flat colours.
function palNorm(it) {
  if (!it || it.id == null) return null;
  const toRgb = (c) => (typeof c === "string" ? hexToRgb(c) : readRgbList(c));
  let stops = (Array.isArray(it.stops) ? it.stops : [])
    .map((s) => (Array.isArray(s) ? { p: Number(s[0]), rgb: toRgb(s[1]) } : { p: Number(s?.pos ?? s?.p), rgb: toRgb(s?.hex ?? s?.color) }))
    .filter((s) => s.rgb && Number.isFinite(s.p))
    .sort((a, b) => a.p - b.p);
  const colors = (Array.isArray(it.colors) ? it.colors : []).map(toRgb).filter(Boolean);
  let kind = "gradient";
  if (stops.length > 1) {
    const lo = stops[0].p;
    const hi = stops[stops.length - 1].p;
    stops = stops.map((s) => ({ p: hi > lo ? (s.p - lo) / (hi - lo) : 0, rgb: s.rgb }));
  } else if (colors.length) {
    kind = "swatches";
    stops = [];
  } else return null;
  return {
    id: String(it.id),
    title: String(it.title || it.name || "Palette").slice(0, 60),
    source: String(it.source || ""),
    tags: (Array.isArray(it.tags) ? it.tags : []).map(String).slice(0, 4),
    attribution: String(it.attribution || ""),
    likes: it.likes != null ? Number(it.likes) : null,
    kind,
    stops,
    colors: kind === "gradient" ? Array.from({ length: 5 }, (_, i) => sampleAt(stops, i / 4)) : colors.slice(0, 8),
  };
}

// The flat colours the lamp is given: a gradient is cut into 8 even stops, swatches stay as they are.
function palStops(p) {
  return p.kind === "gradient" ? Array.from({ length: 8 }, (_, i) => sampleAt(p.stops, i / 7)) : p.colors;
}

// CSS for a tile: a smooth strip for gradients, flat bands for swatches.
function palCss(p) {
  if (p.kind === "gradient") return `linear-gradient(90deg, ${p.stops.map((s) => `${cssRgb(s.rgb)} ${(s.p * 100).toFixed(1)}%`).join(", ")})`;
  const n = p.colors.length;
  return `linear-gradient(90deg, ${p.colors.map((c, i) => `${cssRgb(c)} ${((i / n) * 100).toFixed(2)}% ${(((i + 1) / n) * 100).toFixed(2)}%`).join(", ")})`;
}

function cssRgb(rgb, alpha) {
  const [r, g, b] = rgb;
  return alpha === undefined ? `rgb(${r},${g},${b})` : `rgba(${r},${g},${b},${alpha})`;
}

// Brightness 0..100 to a visual strength; never fully invisible while the light is on.
function glowStrength(pct) {
  return 0.16 + 0.84 * Math.pow(clamp(pct, 0, 100) / 100, 0.8);
}

// The colour of the white downlight at a colour temperature: the same kelvinToRgb as every other white in
// the card (it matches Home Assistant's own conversion). The lamp floors at 2700 K.
function cctTint(kelvin) {
  return kelvinToRgb(clamp(Number(kelvin) || 2700, 2700, 6500));
}
// Downlight opacity: dim at 1%, full at 100% (the other zones keep a higher floor).
function downStrength(pct) {
  return 0.07 + 0.93 * Math.pow(clamp(pct, 0, 100) / 100, 0.8);
}

function readRgbList(value) {
  if (Array.isArray(value) && value.length >= 3 && value.slice(0, 3).every((n) => Number.isFinite(Number(n)))) {
    return value.slice(0, 3).map((n) => clamp(Math.round(Number(n)), 0, 255));
  }
  if (typeof value === "string" && /^#?[0-9a-f]{6}$/i.test(value.trim())) return hexToRgb(value.trim());
  return null;
}

function kelvinOf(attrs) {
  const k = toNum(attrs?.color_temp_kelvin);
  if (k) return k;
  const mired = toNum(attrs?.color_temp);
  return mired ? Math.round(1e6 / mired) : null;
}

// ---------- entity discovery ----------

function hasLampSiblings(states, eid) {
  return Boolean(states[`select.${objectId(eid)}_scene`]);
}

function pickPrimary(hass, config) {
  if (config?.entity) return config.entity;
  const states = hass?.states || {};
  const reg = hass?.entities || {};
  const lights = Object.keys(states)
    .filter((eid) => eid.startsWith("light."))
    .sort();
  const withScenes = lights.filter((eid) => hasLampSiblings(states, eid));
  if (withScenes.length) return withScenes[0];
  const own = lights.filter((eid) => reg[eid]?.platform === "librevee" && !/_(ripple|side|bottom)$/.test(eid));
  return own[0] || "";
}

// Home Assistant shows a device as "Floor Lamp" when its room is implied; two lamp cards on one view
// would then carry the same title. Put the room first unless the name already starts with it.
function lampTitle(hass, eid, name) {
  if (!name) return name;
  const ent = hass?.entities?.[eid];
  const area = hass?.areas?.[ent?.area_id || hass?.devices?.[ent?.device_id]?.area_id]?.name;
  return area && !name.toLowerCase().startsWith(area.toLowerCase()) ? `${area} ${name}` : name;
}

// Map every role to an entity id. Siblings come from exact `<lamp>_<suffix>` ids first, then from the
// lamp's device, so two lamps never mix.
function resolveLampEntities(hass, config, primary) {
  const reg = hass?.entities || {};
  const states = hass?.states || {};
  const overrides = config?.entities || {};
  const prefix = primary ? objectId(primary) : "";
  const deviceId = config?.device_id || (primary ? reg[primary]?.device_id : "") || "";
  const pool = deviceId ? Object.keys(reg).filter((eid) => reg[eid]?.device_id === deviceId && states[eid]) : [];
  const map = { primary: primary || "", deviceId };
  for (const [role, [domain, suffix, skip]] of Object.entries(ROLE_CANDIDATES)) {
    const key = [role, ...(ROLE_ALIASES[role] || [])].find((k) => overrides[k]);
    if (key) {
      map[role] = overrides[key];
      continue;
    }
    if (!prefix) continue;
    const exact = `${domain}.${prefix}_${suffix}`;
    if (states[exact]) {
      map[role] = exact;
      continue;
    }
    const hit = pool
      .filter((eid) => {
        if (!eid.startsWith(`${domain}.`)) return false;
        const obj = objectId(eid);
        if (skip && skip.test(obj)) return false;
        return obj === suffix || obj.endsWith(`_${suffix}`);
      })
      .sort((a, b) => objectId(a).length - objectId(b).length)[0];
    if (hit) map[role] = hit;
  }
  return map;
}

function detectModel(hass, config, map) {
  const forced = String(config?.model || "auto").toLowerCase();
  if (forced === "h6072" || forced === "h60b0" || forced === "h6095") return forced;
  const model = String(hass?.devices?.[map.deviceId]?.model || "");
  if (/6095/i.test(model)) return "h6095";
  if (/60b0/i.test(model)) return "h60b0";
  if (/6072/i.test(model)) return "h6072";
  return map.lRipple || map.swRipple || map.speed ? "h60b0" : "h6072";
}

// Scene categories from the select's `categories` attribute: {name: [scenes]} or [{name, scenes}].
function normalizeCategories(raw, options) {
  let cats = [];
  const names = (list) =>
    (Array.isArray(list) ? list : []).map((s) => (typeof s === "string" ? s : s?.name)).filter(Boolean);
  if (Array.isArray(raw)) cats = raw.map((c) => ({ name: String(c?.name ?? c?.category ?? "Scenes"), scenes: names(c?.scenes) }));
  else if (raw && typeof raw === "object") cats = Object.entries(raw).map(([name, scenes]) => ({ name, scenes: names(scenes) }));
  const known = new Set(options);
  const seen = new Set();
  cats = cats
    .map((c) => ({
      name: c.name,
      scenes: c.scenes.filter((s) => known.has(s) && !seen.has(s) && seen.add(s)),
    }))
    .filter((c) => c.scenes.length);
  const rest = options.filter((o) => !seen.has(o));
  if (rest.length) cats.push({ name: cats.length ? "Other" : "All scenes", scenes: rest });
  return cats;
}

function throttle(fn, ms) {
  let last = 0;
  let timer = null;
  let args = null;
  const run = () => {
    timer = null;
    last = Date.now();
    fn(...args);
  };
  const wrapped = (...a) => {
    args = a;
    const wait = ms - (Date.now() - last);
    if (wait <= 0) {
      window.clearTimeout(timer);
      run();
    } else if (!timer) {
      timer = window.setTimeout(run, wait);
    }
  };
  wrapped.cancel = () => {
    window.clearTimeout(timer);
    timer = null;
  };
  return wrapped;
}

// ---------- hero art ----------
// Colours reach the drawings through CSS variables on the <svg> (--c0.., --rip-a, --bot ...), so a
// state change never rebuilds the markup.

// H6072 Lyra: a very slim black pole with the light strip in a narrow channel, on a round puck base.
// The strip itself is a thin bright line; most of the colour is the soft glow it throws on the wall
// behind. The 8 segments run as one smooth vertical gradient along the line and in the glow.
// `order` "bottom" means segment 1 is at the bottom.
function heroLyra(n, order) {
  const y0 = 30;
  const y1 = 352;
  const h = (y1 - y0) / n;
  let stops = "";
  let hits = "";
  let halos = "";
  let cores = "";
  let ticks = "";
  let lbls = "";
  for (let pos = 0; pos < n; pos++) {
    const i = order === "top" ? pos : n - 1 - pos;
    const y = y0 + pos * h;
    const ys = y.toFixed(2);
    const hs = h.toFixed(2);
    stops += `<stop offset="${(((pos + 0.5) / n) * 100).toFixed(2)}%" style="stop-color:var(--c${i})"/>`;
    hits += `<rect class="ll-hit" data-act="seg" data-i="${i}" x="40" y="${ys}" width="140" height="${hs}"/>`;
    // Selection is drawn with light: the segment's own wall glow swells and its part of the line brightens.
    halos += `<g class="ll-sel" data-sel="${i}"><ellipse cx="110" cy="${(y + h / 2).toFixed(2)}" rx="46" ry="${(h * 0.75).toFixed(2)}" style="fill:var(--c${i})" filter="url(#llSelHalo)" opacity=".85"/></g>`;
    cores += `<g class="ll-sel" data-sel="${i}"><rect x="105" y="${ys}" width="10" height="${hs}" rx="5" style="fill:var(--c${i})" filter="url(#llSelCore)"/><rect x="108" y="${ys}" width="4" height="${hs}" style="fill:var(--c${i})"/><rect x="108.8" y="${ys}" width="2.4" height="${hs}" fill="#fff" opacity=".45"/></g>`;
    if (pos) ticks += `M117 ${ys}H121`;
    lbls += `<text class="ll-lbl" x="130" y="${(y + h / 2 + 3.5).toFixed(2)}">${i + 1}</text>`;
  }
  const floorSeg = order === "top" ? n - 1 : 0;
  return `<svg class="ll-art" viewBox="0 0 220 420" role="img" aria-label="Lyra floor lamp">
  <defs>
    <filter id="llBlur" x="-30%" y="-10%" width="160%" height="120%"><feGaussianBlur stdDeviation="13"/></filter>
    <filter id="llBlurC" x="-20%" y="-10%" width="140%" height="120%"><feGaussianBlur stdDeviation="6"/></filter>
    <filter id="llBlurS" x="-80%" y="-10%" width="260%" height="120%"><feGaussianBlur stdDeviation="5"/></filter>
    <filter id="llSelHalo" x="-80%" y="-200%" width="260%" height="500%"><feGaussianBlur stdDeviation="9"/></filter>
    <filter id="llSelCore" x="-150%" y="-60%" width="400%" height="220%"><feGaussianBlur stdDeviation="3"/></filter>
    <linearGradient id="llLine" gradientUnits="userSpaceOnUse" x1="0" y1="${y0}" x2="0" y2="${y1}">${stops}</linearGradient>
    <linearGradient id="llWallX" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".3" stop-color="#fff" stop-opacity=".22"/><stop offset=".5" stop-color="#fff"/><stop offset=".7" stop-color="#fff" stop-opacity=".22"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
    <mask id="llWallFade"><rect x="0" y="0" width="220" height="420" fill="url(#llWallX)"/></mask>
    <clipPath id="llChan"><rect x="108.4" y="${y0 - 1}" width="3.2" height="${y1 - y0 + 2}" rx="1.6"/></clipPath>
    <linearGradient id="llPoleG" x1="0" x2="1"><stop offset="0" stop-color="#2d333d"/><stop offset=".4" stop-color="#171b22"/><stop offset="1" stop-color="#0a0c10"/></linearGradient>
    <linearGradient id="llPuck" x1="0" x2="1"><stop offset="0" stop-color="#2a303a"/><stop offset=".45" stop-color="#151920"/><stop offset="1" stop-color="#0a0c10"/></linearGradient>
    <linearGradient id="llSheenG" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".75"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
  </defs>
  <g class="ll-room" fill="none" stroke="rgba(255,255,255,.1)" stroke-width="1">
    <path d="M110 0V374"/>
    <path d="M110 374L0 404M110 374L220 404"/>
  </g>
  <ellipse class="ll-lyra-floor" cx="110" cy="384" rx="70" ry="9" style="fill:var(--c${floorSeg});opacity:calc(var(--aura) * .45)" filter="url(#llBlurS)"/>
  <ellipse cx="110" cy="383" rx="42" ry="6" fill="rgba(0,0,0,.5)"/>
  <g class="ll-aura" style="opacity:var(--aura)">
    <rect class="ll-white-wash" x="28" y="${y0 - 12}" width="164" height="${y1 - y0 + 24}" rx="82" style="fill:var(--wb-col, transparent);opacity:var(--wb-op, 0)" filter="url(#llBlur)"/>
    <g mask="url(#llWallFade)"><rect x="6" y="${y0 - 6}" width="208" height="${y1 - y0 + 12}" fill="url(#llLine)" filter="url(#llBlur)"/></g>
    <rect x="95" y="${y0 - 2}" width="30" height="${y1 - y0 + 4}" rx="15" fill="url(#llLine)" filter="url(#llBlurS)"/>
  </g>
  <g class="ll-sels" mask="url(#llWallFade)">${halos}</g>
  <rect x="105.5" y="22" width="9" height="362" rx="4.5" fill="url(#llPoleG)" stroke="rgba(255,255,255,.12)" stroke-width=".8"/>
  <rect x="108" y="${y0 - 2}" width="4" height="${y1 - y0 + 4}" rx="2" fill="#07080b"/>
  <g clip-path="url(#llChan)">
    <g class="ll-segs" style="opacity:var(--bar-op)"><rect x="108" y="${y0 - 2}" width="4" height="${y1 - y0 + 4}" fill="url(#llLine)"/></g>
    <rect class="ll-sheen" x="108" y="${y0}" width="4" height="70" fill="url(#llSheenG)"/>
  </g>
  <g class="ll-sels">${cores}</g>
  <path d="M80 366A30 6 0 0 0 140 366V380A30 6 0 0 1 80 380Z" fill="url(#llPuck)" stroke="rgba(255,255,255,.1)" stroke-width=".8"/>
  <ellipse cx="110" cy="366" rx="30" ry="6" fill="#1b2029" stroke="rgba(255,255,255,.16)" stroke-width=".8"/>
  <ellipse cx="110" cy="366" rx="9" ry="2" fill="#0a0c10"/>
  <path class="ll-ticks" d="${ticks}"/>
  <g class="ll-lbls">${lbls}</g>
  <g class="ll-hd-ind" data-r="hdInd" hidden aria-hidden="true">
    <line x1="118" y1="30" x2="127" y2="30" stroke="rgba(255,255,255,.78)" stroke-width="1.6" stroke-linecap="round"/>
    <circle cx="131" cy="30" r="3.4" style="fill:var(--hd-ind-col, #fff)" stroke="#fff" stroke-width="1.2"/>
  </g>
  <g class="ll-hits">${hits}</g>
</svg>`;
}

// A few soft diagonal caustic streaks for the ripple projection, spread around (cx, cy).
function causticStreaks(seed, count, len, cx, cy, rx, ry) {
  let d = "";
  for (let k = 0; k < count; k++) {
    const t = (k + seed) * 2.399;
    const r = Math.sqrt((k + 0.6) / count);
    const x = cx + Math.cos(t) * r * rx;
    const y = cy + Math.sin(t) * r * ry;
    const a = (-28 + Math.sin(t * 1.7) * 9) * (Math.PI / 180);
    const l = len * (0.7 + 0.5 * Math.abs(Math.cos(t * 0.9)));
    const dx = Math.cos(a) * l;
    const dy = Math.sin(a) * l;
    const bend = Math.sin(t * 2.3) * l * 0.18;
    d += `M${(x - dx).toFixed(1)} ${(y - dy).toFixed(1)}Q${(x + Math.sin(a) * bend).toFixed(1)} ${(y - Math.cos(a) * bend).toFixed(1)} ${(x + dx).toFixed(1)} ${(y + dy).toFixed(1)}`;
  }
  return d;
}

// H60B0 Uplighter, drawn from the product photos (captures/lamp-reference/ANALYSIS.md).
// The head is a surface of revolution, measured as [radius, height] from the bottom face of the
// downlight diffuser up: a thick edge-lit acrylic diffuser disc, a thin graphite rim flange that
// sticks out a little, then ONE smoky translucent shell: a short, slightly convex side wall, a big
// rounded shoulder and a nearly flat top with the ripple lens set flush in the middle. The side
// light glows THROUGH the shell wall (soft, brightest mid-wall) and, seen from above, through the
// shoulder as a ring around the lens. Creative liberty: the head is about 2.4x its real share of
// the height and the base is thicker, so the zones stay readable on a phone.
// Segment i sits at angle i * 45 degrees around the ring, clockwise seen from above, segment 0 at
// the top of the ring (the far side), so the front of the lamp shows segments 3, 4 and 5.
// The same model is drawn at any camera tilt: 4 degrees from above for the normal elevation, 32
// degrees for the segment editor, where all 8 segments are visible (front ones on the wall and
// larger, every one as a sector of the ring around the lens). uplGeom(tilt) returns the
// tilt-dependent attributes; the card tweens the tilt and the viewBox for the camera move.
const DEG = Math.PI / 180;
const UPL = { cx: 160, y0: 160, r: 74, elev: 4, ring: 32 };
const UPL_SHELL = [[74, 9.5], [74.3, 17], [74.2, 25], [73.4, 31.5], [71.6, 36], [68.2, 39.8], [63, 42.4], [56, 43.9], [40, 44.6], [0, 44.8]];
const UPL_RIM = [[76.5, 4], [76.5, 10.5]];
const UPL_DIFF = [[74.5, 0], [74.5, 5]];
const UPL_TOP = 44.8;

// Height of the shell's upper surface at radius r (top face and shoulder).
function uplShellH(r) {
  for (let k = UPL_SHELL.length - 1; k > 0; k--) {
    const [r1, h1] = UPL_SHELL[k];
    const [r0, h0] = UPL_SHELL[k - 1];
    if (r >= r1 && r <= r0) return h1 + ((h0 - h1) * (r - r1)) / (r0 - r1);
  }
  return UPL_SHELL[0][1];
}

function pathOf(pts, close = true) {
  return pts.map((q, j) => `${j ? "L" : "M"}${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join("") + (close ? "Z" : "");
}

// Outline of a convex point cloud (Andrew's monotone chain).
function hullPath(pts) {
  const p = pts.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const half = (list) => {
    const out = [];
    for (const q of list) {
      while (out.length >= 2 && cross(out[out.length - 2], out[out.length - 1], q) <= 0) out.pop();
      out.push(q);
    }
    out.pop();
    return out;
  };
  return pathOf([...half(p), ...half(p.reverse())]);
}

function uplSegRange(i) {
  return [(i * 45 - 22.5) * DEG, (i * 45 + 22.5) * DEG];
}

// Every attribute of the Uplighter drawing that depends on the camera tilt, keyed by data-g.
function uplGeom(tilt) {
  const sn = Math.sin(tilt * DEG);
  const cs = Math.cos(tilt * DEG);
  const k = clamp((tilt - UPL.elev) / (UPL.ring - UPL.elev), 0, 1);
  const persp = 0.1 * k;
  const P = (r, h, a) => {
    const X = r * Math.sin(a);
    const Z = r * Math.cos(a);
    const s = 1 - (persp * Z) / UPL.r;
    return [UPL.cx + X * s, UPL.y0 - h * cs - Z * sn * s];
  };
  const arc = (r, h, a0, a1) => {
    const n = Math.max(2, Math.ceil(Math.abs(a1 - a0) / (3 * DEG)));
    return Array.from({ length: n + 1 }, (_, j) => P(r, typeof h === "function" ? h(r) : h, a0 + ((a1 - a0) * j) / n));
  };
  const hull = (prof) => {
    const pts = [];
    for (const [r, h] of prof) for (let j = 0; j < 96; j++) pts.push(P(r, h, (j * Math.PI) / 48));
    return hullPath(pts);
  };
  // The visible front half of a wall band, left (270 deg) to right (90 deg).
  const band = (r, h0, h1, a0 = 270 * DEG, a1 = 90 * DEG) => pathOf([...arc(r, h0, a0, a1), ...arc(r, h1, a1, a0)]);
  const g = {};
  const shell = hull(UPL_SHELL);
  g.shell = { d: shell };
  g.shellClip = { d: shell };
  g.shellLine = { d: shell };
  g.rim = { d: hull(UPL_RIM) };
  const diff = hull(UPL_DIFF);
  g.diff = { d: diff };
  g.diffGlow = { d: diff };
  const wall = band(74.2, 11, 31.5);
  g.wall = { d: wall };
  g.wallBlur = { d: wall };
  g.wallShadeV = { d: wall };
  g.wallShadeH = { d: wall };
  g.core = { d: band(74.2, 10, 34) };
  g.halo = { d: band(80, 4, 39) };
  g.glow = { opacity: (1 - 0.8 * k).toFixed(3) };
  g.ringSegs = { opacity: (k * k * (3 - 2 * k)).toFixed(3) };
  g.rimEdge = { d: pathOf(arc(76.5, 10.4, 98 * DEG, 262 * DEG), false) };
  g.diffEdge = { d: pathOf(arc(74.5, 2.4, 96 * DEG, 264 * DEG), false) };
  g.diffEdgeLit = { d: g.diffEdge.d };
  g.diffSpill = { d: pathOf(arc(70, 0, 100 * DEG, 260 * DEG), false) };
  // Specular streaks run up the shell (along a meridian) on the left, fainter on the right; one more on the top's far edge.
  const meridian = (a) => pathOf(UPL_SHELL.filter(([, h]) => h > 13 && h < 38).map(([r, h]) => P(r + 0.3, h, a)), false);
  g.hlL = { d: meridian(256 * DEG) };
  g.hlT = { d: pathOf(arc(50, 44.2, 300 * DEG, 404 * DEG), false) };
  g.hlR = { d: meridian(106 * DEG) };
  g.sheenBox = { y: (UPL.y0 - 50 * cs - UPL.r * sn).toFixed(1), height: (56 * cs + 2 * UPL.r * sn).toFixed(1) };
  const topY = UPL.y0 - UPL_TOP * cs;
  for (const [key, r] of [["lensRing", 40], ["lensIn", 31], ["lensLit", 31], ["lensL1", 24], ["lensL2", 16], ["lensL3", 8]]) {
    g[key] = { cy: topY.toFixed(2), ry: Math.max(0.6, r * sn).toFixed(2) };
  }
  g.lensGlow = { cy: (topY - 1.4).toFixed(2), ry: Math.max(1.2, 26 * sn).toFixed(2) };
  g.lensHit = { cy: topY.toFixed(2), ry: Math.max(5, 34 * sn).toFixed(2) };
  // A segment's lit patch runs from the lens ring out over the shoulder and, on the near side, down the wall:
  // its outer edge is the wall's lower edge where the wall faces the camera and the shoulder's rim elsewhere.
  const edge = (a, front) => (front ? P(74.2, 11, a) : P(73, uplShellH(73), a));
  const isFront = (a) => Math.cos(a) < -1e-9;
  for (let i = 0; i < 8; i++) {
    const [a0, a1] = uplSegRange(i);
    const outer = [];
    const n = 15;
    for (let j = 0; j <= n; j++) {
      const a = a1 - ((a1 - a0) * j) / n;
      if (j) {
        const prev = a1 - ((a1 - a0) * (j - 1)) / n;
        for (const b of [270 * DEG, 90 * DEG]) {
          if (prev > b && a < b) outer.push(edge(b, isFront(b + 1e-6)), edge(b, isFront(b - 1e-6)));
        }
      }
      outer.push(edge(a, isFront(a)));
    }
    const d = pathOf([...arc(42, uplShellH, a0, a1), ...outer]);
    let hit = pathOf([P(0, UPL_TOP, 0), ...arc(UPL.r * 1.5, UPL_TOP, a0, a1)]);
    const f0 = Math.max(a0, 90 * DEG);
    const f1 = Math.min(a1, 270 * DEG);
    if (f1 > f0) hit += band(77, -3, 31, f0, f1);
    g[`seg${i}`] = { d };
    g[`sel${i}`] = { d };
    g[`hit${i}`] = { d: hit };
    const [lx, ly] = P(57, uplShellH(57), i * 45 * DEG);
    g[`lbl${i}`] = { x: lx.toFixed(1), y: (ly + 3.4).toFixed(1) };
  }
  const [tx, ty] = P(UPL.r * 1.52, UPL_TOP, 0);
  g.cueTop = { x: tx.toFixed(1), y: (ty - 2).toFixed(1) };
  const turn = arc(UPL.r * 1.3, UPL_TOP, 16 * DEG, 50 * DEG);
  g.cueArc = { d: pathOf(turn, false) };
  const [ex, ey] = turn[turn.length - 1];
  const [px, py] = turn[turn.length - 2];
  const ang = Math.atan2(ey - py, ex - px);
  g.cueHead = { d: pathOf([0, 2.3, -2.3].map((o) => [ex + Math.cos(ang + o) * (o ? 3.6 : 4.4), ey + Math.sin(ang + o) * (o ? 3.6 : 4.4)])) };
  return g;
}

function geomAttrs(a) {
  return Object.entries(a).map(([n, v]) => `${n}="${v}"`).join(" ");
}

function heroUplighter() {
  const g = uplGeom(UPL.elev);
  const at = (key) => `data-g="${key}" ${geomAttrs(g[key])}`;
  // Side-wall gradient: the front segments at their real x positions (6 at the left edge, 4 in front, 2 at the right).
  const wallStops = [[6, 0], [5, 14.6], [4, 50], [3, 85.4], [2, 100]]
    .map(([i, o]) => `<stop offset="${o}%" style="stop-color:var(--c${i})"/>`)
    .join("");
  let segs = "";
  let glass = "";
  let sels = "";
  let hits = "";
  for (let i = 0; i < 8; i++) {
    const front = (1 - Math.cos(i * 45 * DEG)) / 2;
    segs += `<path class="ll-rseg" data-i="${i}" ${at(`seg${i}`)} style="fill:var(--c${i})" opacity="${(0.74 + 0.26 * front).toFixed(2)}"/>`;
    glass += `<path ${at(`seg${i}`)}/>`;
    // Selection is drawn with light: a soft bloom along the segment's own shape, plus (in the editor) a brighter core.
    sels += `<g class="ll-sel" data-sel="${i}"><path ${at(`sel${i}`)} fill="none" style="stroke:var(--c${i})" stroke-width="7" stroke-linejoin="round" filter="url(#llSelHalo)" opacity=".8"/><path ${at(`sel${i}`)} style="fill:var(--c${i})" filter="url(#llSelHalo)" opacity=".8"/><path class="ll-sel-core" ${at(`sel${i}`)} style="fill:var(--c${i})"/><path class="ll-sel-core" ${at(`sel${i}`)} fill="#fff" opacity=".22"/></g>`;
    hits += `<g class="ll-segg" data-seg="${i}"><path class="ll-hit" data-act="seg" data-i="${i}" tabindex="-1" role="button" aria-label="Side segment ${i + 1}" ${at(`hit${i}`)}/><text class="ll-lbl ll-lbl-c" ${at(`lbl${i}`)}>${i + 1}</text></g>`;
  }
  return `<svg class="ll-art" viewBox="0 0 320 520" role="img" aria-label="Uplighter floor lamp">
  <defs>
    <filter id="llBlurB" x="-40%" y="-120%" width="180%" height="340%"><feGaussianBlur stdDeviation="8"/></filter>
    <filter id="llBlurT" x="-20%" y="-30%" width="140%" height="160%"><feGaussianBlur stdDeviation="3.4"/></filter>
    <filter id="llBlurC" x="-20%" y="-10%" width="140%" height="120%"><feGaussianBlur stdDeviation="7"/></filter>
    <filter id="llBlurW" x="-10%" y="-30%" width="120%" height="160%"><feGaussianBlur stdDeviation="2.4"/></filter>
    <filter id="llBlurS" x="-10%" y="-40%" width="120%" height="180%"><feGaussianBlur stdDeviation="2"/></filter>
    <filter id="llSelHalo" x="-60%" y="-200%" width="220%" height="500%"><feGaussianBlur stdDeviation="3.6"/></filter>
    <filter id="llBlurH" x="-30%" y="-150%" width="160%" height="400%"><feGaussianBlur stdDeviation="11"/></filter>
    <filter id="llBlurF" x="-60%" y="-300%" width="220%" height="700%"><feGaussianBlur stdDeviation="10"/></filter>
    <radialGradient id="llFade" cx="50%" cy="50%" r="50%"><stop offset="0" stop-color="#fff"/><stop offset=".55" stop-color="#fff" stop-opacity=".85"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>
    <mask id="llProjMask"><ellipse cx="160" cy="58" rx="152" ry="50" fill="url(#llFade)"/></mask>
    <radialGradient id="llBlobA"><stop offset="0" style="stop-color:var(--rip-a)" stop-opacity=".95"/><stop offset="1" style="stop-color:var(--rip-a)" stop-opacity="0"/></radialGradient>
    <radialGradient id="llBlobB"><stop offset="0" style="stop-color:var(--rip-b)" stop-opacity=".9"/><stop offset="1" style="stop-color:var(--rip-b)" stop-opacity="0"/></radialGradient>
    <radialGradient id="llBlobC"><stop offset="0" style="stop-color:var(--rip-c)" stop-opacity=".85"/><stop offset="1" style="stop-color:var(--rip-c)" stop-opacity="0"/></radialGradient>
    <linearGradient id="llBeamUp" x1="0" y1="1" x2="0" y2="0"><stop offset="0" style="stop-color:var(--rip-a)" stop-opacity=".5"/><stop offset="1" style="stop-color:var(--rip-a)" stop-opacity="0"/></linearGradient>
    <linearGradient id="llBeamDown" x1="0" y1="0" x2="0" y2="1"><stop class="ll-dl" offset="0" style="stop-color:var(--bot)" stop-opacity=".52"/><stop class="ll-dl" offset=".55" style="stop-color:var(--bot)" stop-opacity=".16"/><stop class="ll-dl" offset="1" style="stop-color:var(--bot)" stop-opacity=".07"/></linearGradient>
    <linearGradient id="llConeX" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".3" stop-color="#fff" stop-opacity=".8"/><stop offset=".5" stop-color="#fff"/><stop offset=".7" stop-color="#fff" stop-opacity=".8"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
    <mask id="llConeMask" maskUnits="userSpaceOnUse" x="-80" y="150" width="480" height="370"><rect x="-80" y="150" width="480" height="370" fill="url(#llConeX)"/></mask>
    <linearGradient id="llPoleWash" x1="0" y1="0" x2="0" y2="1"><stop class="ll-dl" offset="0" style="stop-color:var(--bot)" stop-opacity=".95"/><stop class="ll-dl" offset=".45" style="stop-color:var(--bot)" stop-opacity=".45"/><stop class="ll-dl" offset="1" style="stop-color:var(--bot)" stop-opacity=".1"/></linearGradient>
    <linearGradient id="llWall" x1="0" x2="1">${wallStops}</linearGradient>
    <linearGradient id="llShadeV" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#1b1f26" stop-opacity=".7"/><stop offset=".25" stop-color="#1b1f26" stop-opacity=".08"/><stop offset=".6" stop-color="#1b1f26" stop-opacity="0"/><stop offset=".9" stop-color="#1b1f26" stop-opacity=".12"/><stop offset="1" stop-color="#1b1f26" stop-opacity=".4"/></linearGradient>
    <linearGradient id="llShadeH" x1="0" x2="1"><stop offset="0" stop-color="#1b1f26" stop-opacity=".85"/><stop offset=".1" stop-color="#1b1f26" stop-opacity=".2"/><stop offset=".2" stop-color="#1b1f26" stop-opacity="0"/><stop offset=".8" stop-color="#1b1f26" stop-opacity="0"/><stop offset=".9" stop-color="#1b1f26" stop-opacity=".2"/><stop offset="1" stop-color="#1b1f26" stop-opacity=".85"/></linearGradient>
    <linearGradient id="llShell" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#6e7887" stop-opacity=".95"/><stop offset=".3" stop-color="#465060" stop-opacity=".9"/><stop offset=".7" stop-color="#2a3039" stop-opacity=".92"/><stop offset="1" stop-color="#1d2128" stop-opacity=".95"/></linearGradient>
    <linearGradient id="llGlass" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity=".16"/><stop offset=".09" stop-color="#fff" stop-opacity=".03"/><stop offset=".5" stop-color="#fff" stop-opacity="0"/><stop offset=".91" stop-color="#fff" stop-opacity=".03"/><stop offset="1" stop-color="#fff" stop-opacity=".1"/></linearGradient>
    <linearGradient id="llSheenH" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".45"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
    <linearGradient id="llRimG" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3b424e"/><stop offset=".45" stop-color="#191d24"/><stop offset="1" stop-color="#0c0e12"/></linearGradient>
    <linearGradient id="llDiffG" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#aeb6c1"/><stop offset=".5" stop-color="#7d8692"/><stop offset="1" stop-color="#525a65"/></linearGradient>
    <radialGradient id="llLensG" cx="50%" cy="40%" r="60%"><stop offset="0" stop-color="#3a4558"/><stop offset="1" stop-color="#10141b"/></radialGradient>
    <linearGradient id="llCollar" x1="0" x2="1"><stop offset="0" stop-color="#6d737d"/><stop offset=".35" stop-color="#dfe3e8"/><stop offset=".6" stop-color="#9aa0a9"/><stop offset="1" stop-color="#4a4f57"/></linearGradient>
    <linearGradient id="llPole" x1="0" x2="1"><stop offset="0" stop-color="#3a414d"/><stop offset=".4" stop-color="#151920"/><stop offset="1" stop-color="#07090d"/></linearGradient>
    <linearGradient id="llBaseTop" x1="0" x2="1"><stop offset="0" stop-color="#262b33"/><stop offset=".45" stop-color="#3a414c"/><stop offset="1" stop-color="#171b21"/></linearGradient>
    <linearGradient id="llBaseSide" x1="0" x2="1"><stop offset="0" stop-color="#14171c"/><stop offset=".4" stop-color="#242a32"/><stop offset="1" stop-color="#0b0d11"/></linearGradient>
    <clipPath id="llShellClip"><path ${at("shellClip")}/></clipPath>
  </defs>
  <path class="ll-ceil" d="M16 10H304"/>
  <g class="ll-ripple" style="opacity:var(--rip-op)">
    <polygon points="134,115 186,115 262,82 58,82" fill="url(#llBeamUp)" filter="url(#llBlurT)" opacity=".8"/>
    <g mask="url(#llProjMask)">
      <ellipse cx="160" cy="58" rx="152" ry="50" style="fill:var(--rip-a)" opacity=".26"/>
      <circle class="ll-blob b1" cx="92" cy="60" r="58" fill="url(#llBlobA)"/>
      <circle class="ll-blob b2" cx="208" cy="50" r="54" fill="url(#llBlobB)"/>
      <circle class="ll-blob b3" cx="150" cy="72" r="50" fill="url(#llBlobC)"/>
      <g class="ll-waves" filter="url(#llBlurW)">
        <path class="ll-wave w1" stroke-width="2.4" d="${causticStreaks(1, 5, 50, 160, 58, 112, 34)}"/>
        <path class="ll-wave w2" stroke-width="4.2" d="${causticStreaks(4, 4, 64, 160, 60, 104, 32)}"/>
        <path class="ll-wave w3" stroke-width="6.5" d="${causticStreaks(9, 3, 80, 160, 62, 96, 30)}"/>
      </g>
    </g>
  </g>
  <g class="ll-dl" style="opacity:var(--bot-op)">
    <g mask="url(#llConeMask)">
      <polygon points="88,160 232,160 318,500 2,500" fill="url(#llBeamDown)" filter="url(#llBlurC)"/>
      <polygon points="112,162 208,162 252,500 68,500" fill="url(#llBeamDown)" filter="url(#llBlurC)" opacity=".6"/>
    </g>
    <ellipse class="ll-dl" cx="160" cy="500" rx="200" ry="22" style="fill:var(--bot)" opacity=".42" filter="url(#llBlurF)"/>
    <ellipse class="ll-dl" cx="160" cy="499" rx="110" ry="9" style="fill:var(--bot)" opacity=".6" filter="url(#llBlurT)"/>
  </g>
  <ellipse cx="160" cy="501" rx="84" ry="5" fill="#000" opacity=".45" filter="url(#llBlurT)"/>
  <rect x="158.4" y="172" width="3.2" height="320" fill="url(#llPole)"/>
  <rect x="159.3" y="172" width=".7" height="320" fill="#fff" opacity=".18"/>
  <rect class="ll-dl" x="157.6" y="168" width="4.8" height="324" rx="2" fill="url(#llPoleWash)" style="opacity:var(--bot-op)"/>
  <rect x="156.6" y="158" width="6.8" height="16" rx="1.2" fill="url(#llCollar)"/>
  <rect x="157" y="250" width="6" height="13" rx="3" fill="#1a1f28" stroke="rgba(255,255,255,.16)" stroke-width=".6"/>
  <circle cx="160" cy="253.8" r=".95" fill="#fff" opacity=".5"/><circle cx="160" cy="259.2" r=".95" fill="#fff" opacity=".5"/>
  <path d="M82 490A78 5 0 0 0 238 490V498A78 5 0 0 1 82 498Z" fill="url(#llBaseSide)"/>
  <ellipse cx="160" cy="490" rx="78" ry="5" fill="url(#llBaseTop)" stroke="rgba(255,255,255,.18)" stroke-width=".8"/>
  <ellipse class="ll-dl" cx="160" cy="490" rx="78" ry="5" style="fill:var(--bot);opacity:calc(var(--bot-op) * .28)"/>
  <path class="ll-dl" d="M82.4 490.6A78 5 0 0 0 237.6 490.6" fill="none" style="stroke:var(--bot);opacity:var(--bot-op)" stroke-width="1.3"/>
  <ellipse cx="160" cy="489.8" rx="6" ry="1" fill="#0b1019" stroke="rgba(255,255,255,.14)" stroke-width=".7"/>
  <g class="ll-segs ll-bandglow" style="opacity:calc(var(--side-op) * .6)"><path ${at("halo")} fill="url(#llWall)" filter="url(#llBlurH)"/></g>
  <path ${at("diff")} fill="url(#llDiffG)" opacity=".55"/>
  <path ${at("diffGlow")} class="ll-dl" style="fill:var(--bot);opacity:var(--bot-op)"/>
  <path ${at("diffSpill")} class="ll-dl" fill="none" style="stroke:var(--bot);opacity:var(--bot-op)" stroke-width="5" filter="url(#llBlurS)"/>
  <path ${at("diffEdge")} fill="none" stroke="#fff" stroke-width="1" stroke-linecap="round" opacity=".35"/>
  <path ${at("diffEdgeLit")} class="ll-dl" fill="none" stroke="#fff" stroke-width="1.2" stroke-linecap="round" style="opacity:var(--bot-op)"/>
  <path ${at("rim")} fill="url(#llRimG)"/>
  <path ${at("rimEdge")} fill="none" stroke="#fff" stroke-width=".8" stroke-linecap="round" opacity=".28"/>
  <path ${at("shell")} fill="url(#llShell)"/>
  <path ${at("core")} fill="#0f1217" opacity=".5"/>
  <g class="ll-segs ll-wallglow" style="opacity:var(--side-op)">
    <g ${at("glow")}>
      <g clip-path="url(#llShellClip)" opacity=".55"><path ${at("wallBlur")} fill="url(#llWall)" filter="url(#llBlurT)" transform="translate(0 -5)"/></g>
      <path ${at("wall")} fill="url(#llWall)" filter="url(#llBlurS)"/>
      <path ${at("wallShadeV")} fill="url(#llShadeV)"/>
      <path ${at("wallShadeH")} fill="url(#llShadeH)"/>
    </g>
  </g>
  <g class="ll-ringglass"><g ${at("ringSegs")}>${glass}</g></g>
  <g class="ll-ringsegs" style="opacity:var(--side-op)"><g ${at("ringSegs")}>${segs}</g></g>
  <path ${at("shellLine")} fill="url(#llGlass)" stroke="rgba(255,255,255,.2)" stroke-width=".8"/>
  <path ${at("hlL")} fill="none" stroke="#fff" stroke-width="1.6" stroke-linecap="round" opacity=".32"/>
  <path ${at("hlT")} fill="none" stroke="#fff" stroke-width="1" stroke-linecap="round" opacity=".3"/>
  <path ${at("hlR")} fill="none" stroke="#fff" stroke-width="1" stroke-linecap="round" opacity=".2"/>
  <ellipse cx="160" rx="40" ${at("lensRing")} fill="#0a0c10" stroke="rgba(255,255,255,.24)" stroke-width=".6"/>
  <ellipse cx="160" rx="31" ${at("lensIn")} fill="url(#llLensG)"/>
  <ellipse cx="160" rx="31" ${at("lensLit")} style="fill:var(--rip-a);opacity:calc(var(--rip-op) * .85)"/>
  <ellipse cx="160" rx="24" ${at("lensL1")} fill="none" stroke="#fff" stroke-width=".5" opacity=".35"/>
  <ellipse cx="160" rx="16" ${at("lensL2")} fill="none" stroke="#fff" stroke-width=".5" opacity=".35"/>
  <ellipse cx="160" rx="8" ${at("lensL3")} fill="none" stroke="#fff" stroke-width=".5" opacity=".35"/>
  <ellipse cx="160" rx="26" ${at("lensGlow")} style="fill:var(--rip-a);opacity:calc(var(--rip-op) * .7)" filter="url(#llBlurS)"/>
  <g clip-path="url(#llShellClip)"><rect class="ll-sheen ll-sheen-h" x="84" width="40" ${at("sheenBox")} fill="url(#llSheenH)"/></g>
  <g class="ll-sels" style="opacity:calc(.7 + .3 * var(--side-op))">${sels}</g>
  <g class="ll-ringcue" aria-hidden="true">
    <text class="ll-cue" text-anchor="middle" ${at("cueTop")}>1 is the top · clockwise</text>
    <path ${at("cueArc")} fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/>
    <path ${at("cueHead")} fill="currentColor"/>
  </g>
  <g class="ll-hits ll-hits-ring">${hits}</g>
  <g class="ll-zg" data-zone="side"><path class="ll-bloom" ${at("halo")} fill="url(#llWall)" filter="url(#llBlurH)"/></g>
  <g class="ll-zg" data-zone="ripple">
    <ellipse class="ll-bloom" cx="160" cy="58" rx="136" ry="42" style="fill:var(--rip-a)" filter="url(#llBlurF)"/>
    <ellipse class="ll-hit ll-zonehit" data-act="zone" data-zone="ripple" cx="160" rx="34" ${at("lensHit")}/>
    <ellipse class="ll-hit ll-zonehit" data-act="zone" data-zone="ripple" cx="160" cy="58" rx="150" ry="52"/>
  </g>
  <g class="ll-zg" data-zone="bottom">
    <polygon class="ll-bloom" points="96,166 224,166 300,500 20,500" style="fill:var(--bot)" filter="url(#llBlurC)" mask="url(#llConeMask)"/>
    <path class="ll-hit ll-zonehit" data-act="zone" data-zone="bottom" d="M84 160H236V174H270V488H50V174H84Z"/>
  </g>
  <g class="ll-zpill" data-zone="ripple" transform="translate(160 22)" aria-hidden="true"><rect x="-23" y="-8.5" width="46" height="17" rx="8.5"/><text y="3.3" text-anchor="middle">Ripple</text></g>
  <g class="ll-zpill" data-zone="side" transform="translate(266 136)" aria-hidden="true"><rect x="-27" y="-8.5" width="54" height="17" rx="8.5"/><text y="3.3" text-anchor="middle">Side ring</text></g>
  <g class="ll-zpill" data-zone="bottom" transform="translate(252 186)" aria-hidden="true"><rect x="-25" y="-8.5" width="50" height="17" rx="8.5"/><text y="3.3" text-anchor="middle">Bottom</text></g>
</svg>`;
}

// ---------- reusable controls ----------

// After a release a slider ignores the lamp's (still old) value for 1.5 s. A refused command voids those holds,
// so the thumb returns to the real value instead of staying where it was dropped.
let refusals = 0;

function makeSlider({ label, min, max, step = 1, format, cue, onInput, onChange, ms = 170, fat = false }) {
  const el = document.createElement("div");
  el.className = fat ? "ll-slider ll-fat" : "ll-slider";
  // The fat bar draws its label and value twice: once in the text colour on the track, once in the ink colour
  // on the fill, clipped to the fill, so both stay readable at any level.
  el.innerHTML = fat
    ? `<div class="ll-fat-base"><span class="ll-fat-l">${esc(label)}</span><output class="ll-slider-val"></output></div><div class="ll-fat-ink" aria-hidden="true"><span class="ll-fat-l">${esc(label)}</span><output class="ll-fat-v"></output></div><input type="range" min="${min}" max="${max}" step="${step}" aria-label="${esc(label)}">`
    : cue
      ? `<div class="ll-slider-top"><span class="ll-slider-label">${esc(label)}</span><span class="ll-slider-top-r"><span class="ll-slider-cue"></span><output class="ll-slider-val"></output></span></div><input type="range" min="${min}" max="${max}" step="${step}" aria-label="${esc(label)}">`
      : `<div class="ll-slider-top"><span class="ll-slider-label">${esc(label)}</span><output class="ll-slider-val"></output></div><input type="range" min="${min}" max="${max}" step="${step}" aria-label="${esc(label)}">`;
  const input = el.querySelector("input");
  const out = el.querySelector("output");
  const out2 = el.querySelector(".ll-fat-v");
  const cueEl = el.querySelector(".ll-slider-cue");
  let fmt = format || ((v) => String(v));
  let cueFn = cue || null;
  let dragging = false;
  let hold = 0;
  let heldAt = 0;
  const holdIt = () => {
    hold = Date.now() + 1500;
    heldAt = refusals;
  };
  const paint = () => {
    const lo = Number(input.min);
    const hi = Number(input.max);
    const val = Number(input.value);
    const pct = `${hi > lo ? ((val - lo) / (hi - lo)) * 100 : 0}%`;
    input.style.setProperty("--fill", pct);
    if (fat) el.style.setProperty("--fill", pct);
    out.textContent = fmt(val);
    if (out2) out2.textContent = out.textContent;
    if (cueEl && cueFn) cueEl.textContent = cueFn(val);
  };
  const live = throttle((v) => onInput && onInput(v), ms);
  const end = () => {
    dragging = false;
  };
  input.addEventListener("pointerdown", () => {
    dragging = true;
  });
  input.addEventListener("pointerup", end);
  input.addEventListener("pointercancel", end);
  input.addEventListener("blur", end);
  input.addEventListener("input", () => {
    holdIt();
    paint();
    live(Number(input.value));
  });
  input.addEventListener("change", () => {
    holdIt();
    live.cancel();
    paint();
    if (onChange) onChange(Number(input.value));
    dragging = false;
  });
  return {
    el,
    input,
    set(v) {
      if (v === null || v === undefined || dragging || (Date.now() < hold && heldAt === refusals)) return;
      input.value = String(v);
      paint();
    },
    range(lo, hi) {
      if (Number(input.min) !== lo) input.min = String(lo);
      if (Number(input.max) !== hi) input.max = String(hi);
      paint();
    },
    track(css) {
      input.style.setProperty("--track", css);
    },
    disabled(flag) {
      input.disabled = Boolean(flag);
    },
    format(fn) {
      fmt = fn;
      paint();
    },
    label(text) {
      for (const n of el.querySelectorAll(".ll-fat-l")) n.textContent = text;
      input.setAttribute("aria-label", text);
    },
  };
}

// Patched H60B0 ripple motor control: Stock / Forward / Reverse / Pendulum + Hz speed + Flip every.
function makeMotorControl(cb) {
  const el = document.createElement("div");
  el.className = "ll-motor";
  el.hidden = true;
  el.innerHTML = `
    <div class="ll-motor-head"><span class="ll-slider-label">Ripple motor</span></div>
    <div class="ll-switch ll-motor-modes" role="radiogroup" aria-label="Ripple motor mode">
      ${MOTOR_MODES.map(([k, l]) => `<button type="button" role="radio" data-mmode="${k}" aria-checked="${k === "stock"}" class="${k === "stock" ? "is-on" : ""}">${l}</button>`).join("")}
    </div>
    <div class="ll-motor-speed" hidden></div>
    <div class="ll-motor-osc" data-open="0"><div class="ll-motor-osc-in"></div></div>`;
  const speedWrap = el.querySelector(".ll-motor-speed");
  const oscWrap = el.querySelector(".ll-motor-osc");
  const oscIn = el.querySelector(".ll-motor-osc-in");
  const state = { mode: "stock", freq: 60, oscS: 6, disabled: false };
  const emit = (patch, flush) => {
    Object.assign(state, patch);
    paint();
    cb.change({ mode: state.mode, freq: state.freq, oscS: state.oscS }, flush);
  };
  const speed = makeSlider({
    label: "Speed",
    min: 15,
    max: 180,
    step: 1,
    ms: 140,
    format: (v) => `${Math.round(v)} Hz`,
    cue: (v) => motorSpeedCue(v),
    onInput: (v) => emit({ freq: clamp(Math.round(v), 15, 180) }, false),
    onChange: (v) => emit({ freq: clamp(Math.round(v), 15, 180) }, true),
  });
  const osc = makeSlider({
    label: "Flip every",
    min: 3,
    max: 60,
    step: 1,
    ms: 160,
    format: (v) => `${Math.round(v)} s`,
    onInput: (v) => emit({ oscS: clamp(Math.round(v), 3, 60) }, false),
    onChange: (v) => emit({ oscS: clamp(Math.round(v), 3, 60) }, true),
  });
  speedWrap.appendChild(speed.el);
  oscIn.appendChild(osc.el);
  const paint = () => {
    const custom = state.mode !== "stock";
    const pend = state.mode === "pendulum";
    el.querySelectorAll("[data-mmode]").forEach((b) => {
      const on = b.dataset.mmode === state.mode;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-checked", String(on));
      b.disabled = state.disabled;
    });
    speedWrap.hidden = !custom;
    speed.disabled(state.disabled || !custom);
    oscWrap.dataset.open = pend ? "1" : "0";
    oscWrap.setAttribute("aria-hidden", String(!pend));
    osc.disabled(state.disabled || !pend);
  };
  el.addEventListener("click", (e) => {
    const b = e.target.closest("[data-mmode]");
    if (!b || state.disabled) return;
    const next = b.dataset.mmode;
    if (next === state.mode) return;
    emit({ mode: next }, true);
  });
  return {
    el,
    sync({ mode, freq, oscS, disabled }) {
      const m = MOTOR_MODES.some(([k]) => k === mode) ? mode : "stock";
      state.mode = m;
      if (freq != null && freq >= 15) state.freq = clamp(Math.round(freq), 15, 180);
      if (oscS != null) state.oscS = clamp(Math.round(oscS), 3, 60);
      state.disabled = Boolean(disabled);
      speed.set(state.freq);
      osc.set(state.oscS);
      paint();
    },
  };
}

const HUE_TRACK = "linear-gradient(to right,#ff0000,#ffff00,#00ff00,#00ffff,#0000ff,#ff00ff,#ff0000)";

// Colour / white picker. Emits cb.color([r,g,b]) or cb.white(kelvin).
function makePicker(cb, { swatches = true } = {}) {
  const el = document.createElement("div");
  el.className = "ll-picker";
  el.innerHTML = `
    <div class="ll-switch" role="tablist" aria-label="Colour or white">
      <button type="button" role="tab" data-pmode="color">${icon("sparkle", 18)}<span>Colour</span></button>
      <button type="button" role="tab" data-pmode="white">${icon("sun", 18)}<span>White</span></button>
    </div>
    <div class="ll-pmode" data-ppanel="color">
      <div class="ll-hue"></div>
      <div class="ll-sat"></div>
      ${
        swatches
          ? `<div class="ll-swatches" role="group" aria-label="Colours">
        ${SWATCHES.map(([n, hx]) => `<button type="button" class="ll-sw" data-hex="${hx}" style="--sw:${hx}" aria-label="${n}" title="${n}"></button>`).join("")}
        <label class="ll-sw ll-sw-custom" title="Pick any colour"><input type="color" aria-label="Pick any colour" value="#ffffff">${icon("plus", 16)}</label>
      </div>`
          : ""
      }
    </div>
    <div class="ll-pmode" data-ppanel="white" hidden>
      <div class="ll-kelvin"></div>
      <div class="ll-chips ll-whites" role="group" aria-label="White presets"></div>
    </div>`;
  const hue = makeSlider({
    label: "Hue",
    min: 0,
    max: 359,
    format: (v) => `${Math.round(v)}°`,
    onInput: (h) => emitColor(h, sat.input.value),
    onChange: (h) => emitColor(h, sat.input.value),
  });
  hue.track(HUE_TRACK);
  const sat = makeSlider({
    label: "Saturation",
    min: 0,
    max: 100,
    format: (v) => `${Math.round(v)}%`,
    onInput: (s) => emitColor(hue.input.value, s),
    onChange: (s) => emitColor(hue.input.value, s),
  });
  const kel = makeSlider({
    label: "Warmth",
    min: 2000,
    max: 9000,
    step: 50,
    format: (v) => `${Math.round(v)} K`,
    onInput: (k) => cb.white(k),
    onChange: (k) => cb.white(k),
  });
  el.querySelector(".ll-hue").appendChild(hue.el);
  el.querySelector(".ll-sat").appendChild(sat.el);
  el.querySelector(".ll-kelvin").appendChild(kel.el);
  const custom = el.querySelector('input[type="color"]') || document.createElement("input");
  const emitColor = (h, s) => {
    const rgb = hsvToRgb(Number(h), Number(s) / 100, 1);
    self.hsv = [Number(h), Number(s) / 100];
    sat.track(`linear-gradient(to right,#ffffff,${rgbToHex(hsvToRgb(Number(h), 1, 1))})`);
    cb.color(rgb);
  };
  const self = {
    el,
    mode: "color",
    hsv: [30, 1],
    lastDeviceMode: null,
    setMode(mode) {
      self.mode = mode;
      el.querySelectorAll("[data-pmode]").forEach((b) => {
        const on = b.dataset.pmode === mode;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      el.querySelectorAll("[data-ppanel]").forEach((p) => {
        p.hidden = p.dataset.ppanel !== mode;
      });
    },
    // allowColor false: white only (the bottom light).
    sync({ mode, rgb, kelvin, range, allowColor, allowWhite }) {
      const [lo, hi] = range;
      kel.range(lo, hi);
      kel.track(
        `linear-gradient(to right,${[0, 0.2, 0.4, 0.6, 0.8, 1]
          .map((t) => rgbToHex(kelvinToRgb(lo + (hi - lo) * t)))
          .join(",")})`
      );
      if (kelvin) kel.set(clamp(kelvin, lo, hi));
      const whites = WHITES.filter(([, k]) => k >= lo && k <= hi);
      const wEl = el.querySelector(".ll-whites");
      const wSig = whites.map(([, k]) => k).join(",");
      if (wEl.dataset.sig !== wSig) {
        wEl.dataset.sig = wSig;
        wEl.innerHTML = whites
          .map(
            ([n, k]) =>
              `<button type="button" class="ll-chip ll-white" data-k="${k}" style="--sw:${rgbToHex(kelvinToRgb(k))}"><i></i>${n}</button>`
          )
          .join("");
      }
      const near = kelvin ? whites.reduce((b, w) => (Math.abs(w[1] - kelvin) < Math.abs(b[1] - kelvin) ? w : b), whites[0]) : null;
      wEl.querySelectorAll(".ll-white").forEach((b) => {
        b.classList.toggle("is-on", mode === "white" && near && Number(b.dataset.k) === near[1] && Math.abs(near[1] - kelvin) < 120);
      });
      el.querySelector('[data-pmode="color"]').hidden = !allowColor;
      if (allowWhite === false) {
        // a colour-only lamp: no Colour/White switch and no white panel
        el.querySelector(".ll-switch").hidden = true;
        if (self.mode !== "color") self.setMode("color");
      }
      if (!allowColor && self.mode !== "white") self.setMode("white");
      if (self.lastDeviceMode !== mode) {
        self.lastDeviceMode = mode;
        self.setMode(allowWhite === false ? "color" : allowColor ? mode : "white");
      }
      if (rgb && allowColor) {
        const [h, s] = rgbToHsv(rgb);
        if (s > 0.02) self.hsv = [h, s];
        hue.set(Math.round(self.hsv[0]) % 360);
        sat.set(Math.round(self.hsv[1] * 100));
        sat.track(`linear-gradient(to right,#ffffff,${rgbToHex(hsvToRgb(self.hsv[0], 1, 1))})`);
        custom.value = rgbToHex(rgb);
        el.querySelectorAll(".ll-sw[data-hex]").forEach((b) => {
          const c = hexToRgb(b.dataset.hex);
          b.classList.toggle("is-on", mode === "color" && c.every((v, i) => Math.abs(v - rgb[i]) < 6));
        });
      }
    },
    disabled(flag) {
      el.classList.toggle("is-disabled", Boolean(flag));
      el.querySelectorAll("button,input").forEach((n) => {
        n.disabled = Boolean(flag);
      });
    },
  };
  el.addEventListener("click", (e) => {
    const m = e.target.closest("[data-pmode]");
    if (m) {
      self.setMode(m.dataset.pmode);
      return;
    }
    const sw = e.target.closest(".ll-sw[data-hex]");
    if (sw) {
      cb.color(hexToRgb(sw.dataset.hex));
      return;
    }
    const w = e.target.closest(".ll-white");
    if (w) cb.white(Number(w.dataset.k));
  });
  custom.addEventListener("change", () => cb.color(hexToRgb(custom.value)));
  self.setMode("color");
  return self;
}
// The stage's two glows are registered colours so they fade between states instead of jumping.
for (const name of ["--ll-glow-a", "--ll-glow-b"]) {
  try {
    CSS.registerProperty({ name, syntax: "<color>", inherits: false, initialValue: "transparent" });
  } catch {
    // already registered (the card file loaded twice) or no Houdini support: the glows then switch without fading
  }
}

// ---------- styles ----------

const STYLES = `
:host {
  display: block;
  container-type: inline-size;
  --ll-accent: var(--primary-color, #03a9f4);
  --ll-accent-ink: #fff;
  --ll-accent-soft: color-mix(in srgb, var(--ll-accent) 18%, transparent);
  --ll-surface: color-mix(in srgb, var(--primary-text-color, #e5e7eb) 5%, transparent);
  --ll-surface-2: color-mix(in srgb, var(--primary-text-color, #e5e7eb) 9%, transparent);
  --ll-border: color-mix(in srgb, var(--primary-text-color, #e5e7eb) 13%, transparent);
  --ll-track: color-mix(in srgb, var(--primary-text-color, #e5e7eb) 20%, transparent);
  --ll-fg2: color-mix(in srgb, var(--secondary-text-color, #9ca3af) 80%, var(--primary-text-color, #e5e7eb));
  --ll-warn: color-mix(in srgb, var(--warning-color, #f59e0b) 72%, var(--primary-text-color, #e5e7eb));
  --ll-fault: color-mix(in srgb, var(--error-color, #ef4444) 82%, var(--primary-text-color, #e5e7eb));
  --ll-radius: var(--ha-card-border-radius, 12px);
  --ll-r-in: min(var(--ll-radius), 16px);
  --ll-gapc: var(--card-background-color, #1c1c1e);
  --ll-stage-tint: color-mix(in srgb, color-mix(in srgb, var(--primary-color, #03a9f4) 9%, #05060b) 60%, transparent);
  --ll-ease: cubic-bezier(0.16, 1, 0.3, 1);
}
:host([data-theme="light"]) { --ll-stage-tint: color-mix(in srgb, color-mix(in srgb, var(--primary-color, #03a9f4) 9%, #05060b) 80%, transparent); }
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
button { font: inherit; color: inherit; background: none; border: 0; padding: 0; margin: 0; cursor: pointer; -webkit-tap-highlight-color: transparent; }
button:disabled, input:disabled { cursor: default; }
:focus-visible { outline: 2px solid var(--ll-accent); outline-offset: 2px; }
.ll-i { flex: none; display: block; }

ha-card {
  display: block;
  position: relative;
  overflow: clip;
  border-radius: var(--ll-radius);
  font-family: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, Roboto, system-ui, sans-serif));
  color: var(--primary-text-color);
  max-width: 100%;
}
.ll {
  display: grid;
  gap: 12px;
  padding: 14px;
  min-width: 0;
  max-width: 100%;
  overflow-x: clip;
}
.ll-head { display: flex; align-items: center; gap: 12px; min-width: 0; min-height: 52px; }
.ll-title { flex: 1; min-width: 0; }
.ll-title h2 { margin: 0; font-size: 17px; font-weight: 600; line-height: 1.25; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-sub { margin-top: 2px; font-size: 13px; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-sub[data-tone="warn"] { color: var(--ll-warn); }
.ll-power {
  width: 48px; height: 48px; border-radius: 50%; display: grid; place-items: center;
  border: 1.5px solid var(--ll-border); background: var(--ll-surface); color: var(--primary-text-color);
  transition: background 200ms var(--ll-ease), color 200ms var(--ll-ease), border-color 200ms;
}
.ll-power:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-power { transition: background 200ms ease, color 200ms ease, border-color 200ms ease, transform 160ms cubic-bezier(0.2, 0.8, 0.2, 1); }
.ll-power:active:not(:disabled) { transform: scale(0.94); }
.ll-power[aria-pressed="true"] { background: var(--ll-accent); color: var(--ll-accent-ink); border-color: var(--ll-accent); }
.ll-power:disabled { opacity: 0.45; }
.ll-main { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; }
.ll-col-stage { min-width: 0; }
.ll-stage-slot { height: 232px; min-width: 0; }
.ll[data-model="h6072"] .ll-stage-slot { height: 304px; }
.ll-side { display: grid; gap: 12px; min-width: 0; align-content: start; }
.ll-pane.ll-light { gap: 12px; }
@container (min-width: 620px) {
  .ll { padding: 18px; gap: 14px; }
  .ll-main { grid-template-columns: minmax(230px, 0.8fr) minmax(0, 1.2fr); gap: 20px; }
  .ll-main { min-height: 336px; }
  .ll-side { display: flex; flex-direction: column; }
  .ll-side > .ll-pane.ll-light { flex: 1; display: flex; flex-direction: column; }
  .ll-dockslot { margin-top: auto; }
  .ll-col-stage { position: relative; }
  .ll-stage-slot, .ll[data-model="h6072"] .ll-stage-slot { position: absolute; inset: 0; height: auto; }
}

/* Stage */
.ll-stage {
  position: relative; display: flex; align-items: flex-end; justify-content: center;
  height: 100%; min-height: 0; padding: 10px 8px 0; overflow: hidden; border-radius: var(--ll-r-in);
  border: 1px solid var(--ll-border);
  /* a dim room laid over whatever the theme paints: the lamp glows best on dark.
     The upper glow follows the ripple; the lower one is the downlight lighting the floor end of the room. */
  background:
    radial-gradient(ellipse 70% 52% at 50% 36%, var(--ll-glow-a), transparent 74%),
    radial-gradient(ellipse 95% 46% at 50% 100%, var(--ll-glow-b), transparent 80%),
    linear-gradient(var(--ll-stage-tint), var(--ll-stage-tint));
  transition: --ll-glow-a 600ms ease, --ll-glow-b 600ms ease, padding 520ms cubic-bezier(0.65, 0, 0.35, 1);
}
.ll-stage[data-ring="1"] { padding-top: 58px; }
.ll-stage[data-ring="1"][data-hint="1"] { padding-bottom: 44px; }
.ll-stage[data-ring="1"] .ll-stage-top { visibility: hidden; }
.ll-ringbar { position: absolute; top: 8px; left: 8px; right: 8px; display: flex; justify-content: space-between; align-items: center; gap: 8px; z-index: 3; }
.ll-ringbar[hidden], .ll-ring-hint[hidden] { display: none; }
.ll-ring-back { display: inline-flex; align-items: center; gap: 2px; min-height: 44px; padding: 0 14px 0 6px; border-radius: 999px; color: #f1f2f8; background: rgba(255,255,255,0.12); backdrop-filter: blur(6px); font-size: 14px; font-weight: 600; }
.ll-ring-back:hover { background: rgba(255,255,255,0.2); }
.ll-ring-done { min-height: 44px; min-width: 80px; padding: 0 22px; border-radius: 999px; background: var(--ll-accent); color: var(--ll-accent-ink); font-size: 15px; font-weight: 700; box-shadow: 0 4px 14px rgba(0,0,0,0.3); }
.ll-ring-done:hover { filter: brightness(1.08); }
.ll-ring-back:focus-visible, .ll-ring-done:focus-visible { outline: 2px solid var(--ll-accent); outline-offset: 2px; }
.ll-ring-hint { position: absolute; left: 50%; bottom: 8px; transform: translateX(-50%); max-width: calc(100% - 16px); padding: 7px 12px; border-radius: 999px; background: rgba(8,9,14,0.72); color: #f1f2f8; font-size: 12.5px; line-height: 1.3; text-align: center; pointer-events: none; z-index: 3; animation: ll-hint-in 400ms ease both; }
@keyframes ll-hint-in { from { opacity: 0; transform: translate(-50%, 6px); } }
.ll-art .ll-ringcue { color: rgba(241,242,248,0.72); opacity: 0; transition: opacity 300ms ease; pointer-events: none; }
.ll-art.is-ring .ll-ringcue { opacity: 1; transition-delay: 300ms; }
.ll-cue { fill: currentColor; font-size: 8.5px !important; font-weight: 600; }
.ll-art.is-ring .ll-zonehit { display: none; }
.ll-art.is-ring .ll-rseg { stroke: rgba(8,9,14,0.5); stroke-width: 0.7; }
/* Unlit segments in the editor are the smoky shell itself: dark translucent glass with a faint edge. */
.ll-ringglass path { fill: rgba(12,14,19,0.34); stroke: rgba(255,255,255,0.1); stroke-width: 0.5; }
.ll-art.is-ring .ll-segg.is-on .ll-lbl, .ll-art.is-ring .ll-segg:focus-within .ll-lbl { display: block; }
.ll-hit:focus { outline: none; }
/* Keyboard users get a thin ring; touch and mouse never see a shape around a tap target. */
.ll-hit:focus-visible { stroke: var(--ll-accent); stroke-width: 1.2; stroke-opacity: 0.85; }
.ll-art { display: block; height: 100%; width: auto; max-width: 100%; overflow: visible; --aura: 0; --bar-op: 1; --rip-op: 0; --side-op: 0; --bot-op: 0; --rip-dur: 12s; --rip-play: running; }
.ll-art text { font: 600 9.5px var(--ha-font-family-body, system-ui, sans-serif); }
.ll-hit { fill: transparent; pointer-events: all; cursor: pointer; }
/* Selection is light, never a box: the selected segments bloom and breathe, the rest dim a little while editing. */
.ll-sel { display: none; pointer-events: none; }
.ll-sel.is-on, .ll-sel.is-hot { display: block; }
.ll-sel.is-hot:not(.is-on) { opacity: 0.45; }
.ll-sel.is-on { animation: ll-breathe 2.6s ease-in-out infinite alternate; }
@keyframes ll-breathe { from { opacity: 0.72; } to { opacity: 1; } }
.ll-sel-core { display: none; }
.ll-art.is-ring .ll-sel-core { display: block; }
.ll-art.has-sel .ll-rseg:not(.is-sel) { opacity: 0.62; }
.ll-art.has-sel .ll-wallglow { opacity: calc(var(--side-op) * 0.65) !important; }
.ll-stage[data-model="h6072"] .ll-art.has-sel .ll-aura { opacity: calc(var(--aura) * 0.62) !important; }
.ll-stage[data-model="h6072"] .ll-art.has-sel .ll-segs { opacity: calc(var(--bar-op) * 0.62) !important; }
.ll-ticks { stroke: rgba(255,255,255,0.34); stroke-width: 1; stroke-linecap: round; fill: none; display: none; }
.ll-art.show-labels .ll-ticks { display: block; }
/* Zones answer with their own light: a short bloom when picked, a faint one on mouse hover, and a name pill. */
.ll-bloom { opacity: 0; pointer-events: none; transition: opacity 240ms ease; }
.ll-zg.is-hot .ll-bloom { opacity: 0.2; }
.ll-art[data-bloom="ripple"] .ll-zg[data-zone="ripple"] .ll-bloom,
.ll-art[data-bloom="side"] .ll-zg[data-zone="side"] .ll-bloom,
.ll-art[data-bloom="bottom"] .ll-zg[data-zone="bottom"] .ll-bloom { animation: ll-bloom 900ms ease-out; }
@keyframes ll-bloom { 0% { opacity: 0; } 28% { opacity: 0.55; } 100% { opacity: 0; } }
.ll-zpill { opacity: 0; pointer-events: none; transition: opacity 260ms ease; }
.ll-zpill rect { fill: rgba(8,9,14,0.66); stroke: rgba(255,255,255,0.14); stroke-width: 0.6; }
.ll-zpill text { fill: #f1f2f8; font-size: 8.5px !important; }
.ll-art[data-pill="ripple"] .ll-zpill[data-zone="ripple"],
.ll-art[data-pill="side"] .ll-zpill[data-zone="side"],
.ll-art[data-pill="bottom"] .ll-zpill[data-zone="bottom"] { opacity: 1; }
.ll-art.is-ring .ll-zpill { display: none; }
.ll-lbl { fill: #fff; stroke: rgba(8,9,14,0.85); stroke-width: 2.4px; paint-order: stroke; display: none; pointer-events: none; }
.ll-lbl-c { text-anchor: middle; }
.ll-art.show-labels .ll-lbl { display: block; }
.ll-ceil { stroke: rgba(255,255,255,0.12); stroke-width: 1; stroke-dasharray: 3 5; fill: none; }
.ll-art[data-lit="0"] .ll-segs, .ll-art[data-lit="0"] .ll-aura { opacity: 0 !important; }
.ll-art[data-lit="0"] .ll-segs { display: none; }
.ll-art.is-off-hw { filter: saturate(0.2) brightness(0.8); }

.ll-blob { transform-box: fill-box; transform-origin: center; animation: ll-drift var(--rip-dur) ease-in-out infinite alternate; animation-play-state: var(--rip-play); }
.ll-blob.b2 { animation-name: ll-drift-2; animation-duration: calc(var(--rip-dur) * 1.3); }
.ll-blob.b3 { animation-name: ll-drift-3; animation-duration: calc(var(--rip-dur) * 0.8); }
.ll-wave { fill: none; stroke-linecap: round; animation: ll-wave calc(var(--rip-dur) * 0.9) ease-in-out infinite alternate; animation-play-state: var(--rip-play); }
.ll-wave.w1 { stroke: rgba(255,255,255,0.38); }
.ll-wave.w2 { stroke: rgba(255,255,255,0.26); animation-duration: calc(var(--rip-dur) * 1.5); animation-direction: reverse; }
.ll-wave.w3 { stroke: rgba(255,255,255,0.2); animation-duration: calc(var(--rip-dur) * 0.9); }
@keyframes ll-drift { 0% { transform: translate(-30px, 8px) scale(1); } 50% { transform: translate(22px, -10px) scale(1.28); } 100% { transform: translate(-6px, 12px) scale(0.9); } }
@keyframes ll-drift-2 { 0% { transform: translate(26px, -6px) scale(1.1); } 50% { transform: translate(-24px, 10px) scale(0.85); } 100% { transform: translate(14px, 4px) scale(1.25); } }
@keyframes ll-drift-3 { 0% { transform: translate(0, 12px) scale(0.9); } 50% { transform: translate(-16px, -12px) scale(1.2); } 100% { transform: translate(18px, 2px) scale(1); } }
@keyframes ll-wave { from { transform: translate(-16px, 7px); } to { transform: translate(16px, -7px); } }
.ll-dl { transition: opacity 600ms ease, fill 600ms ease, stop-color 600ms ease; }
.ll-sheen { opacity: 0; }
.ll-art.is-scene .ll-sheen { opacity: 0.55; animation: ll-sheen-v 3.2s linear infinite; }
.ll-art.is-scene .ll-sheen-h { animation-name: ll-sheen-h; }
@keyframes ll-sheen-v { from { transform: translateY(-80px); } to { transform: translateY(340px); } }
@keyframes ll-sheen-h { from { transform: translateX(-70px); } to { transform: translateX(220px); } }

.ll-stage-top { position: absolute; top: 10px; left: 10px; right: 10px; display: flex; justify-content: space-between; gap: 8px; z-index: 2; pointer-events: none; }
.ll-chip-stage {
  pointer-events: auto; display: inline-flex; align-items: center; gap: 6px; max-width: 100%; min-height: 30px; padding: 0 12px;
  border-radius: 999px; background: rgba(255,255,255,0.12); color: #f1f2f8; font-size: 12.5px; line-height: 1.2; backdrop-filter: blur(6px);
}
.ll-chip-stage span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.ll-chip-stage button { display: inline-grid; place-items: center; min-width: 34px; min-height: 34px; margin: 0 -8px 0 0; border-radius: 50%; color: inherit; }
.ll-chip-stage button:hover { background: rgba(255,255,255,0.14); }
.ll-chip-stage.is-bad { background: rgba(239,68,68,0.28); }
.ll-live { width: 7px; height: 7px; border-radius: 50%; background: var(--ll-accent); animation: ll-pulse 1.8s ease-in-out infinite; flex: none; }
@keyframes ll-pulse { 50% { opacity: 0.35; transform: scale(0.8); } }
/* Fat brightness bar: the label and value are drawn twice, the second copy clipped to the fill in the ink colour. */
.ll-fat { position: relative; height: 44px; border-radius: 14px; overflow: hidden; background: var(--ll-surface-2); border: 1px solid var(--ll-border); isolation: isolate; }
.ll-fat::before { content: ""; position: absolute; inset: 0 auto 0 0; width: var(--fill, 0%); background: var(--ll-accent); z-index: -1; transition: width 120ms linear; }
.ll-fat-base, .ll-fat-ink { position: absolute; inset: 0; display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 0 16px; font-size: 15px; font-weight: 600; pointer-events: none; }
.ll-fat-ink { color: var(--ll-accent-ink); clip-path: inset(0 calc(100% - var(--fill, 0%)) 0 0); }
.ll-fat .ll-slider-val { color: inherit; font-weight: 600; }
.ll-fat input[type="range"] { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; touch-action: pan-y; }
.ll-fat:has(input:focus-visible) { outline: 2px solid var(--ll-accent); outline-offset: 2px; }
.ll-fat:has(input:disabled) { opacity: 0.5; }

/* Zone chips */
.ll-zones { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.ll-zchip { display: grid; grid-template-columns: auto minmax(0, 1fr); grid-template-rows: auto auto; align-content: center; column-gap: 8px; align-items: center; min-height: 60px; padding: 6px 10px; border-radius: 14px; border: 1px solid var(--ll-border); background: var(--ll-surface); text-align: left; min-width: 0; transition: background 160ms, border-color 160ms; }
.ll-zchip:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-zchip[aria-pressed="true"] { background: var(--ll-accent-soft); border-color: color-mix(in srgb, var(--ll-accent) 65%, transparent); }
.ll-zdot { grid-row: 1 / span 2; width: 16px; height: 16px; border-radius: 50%; background: var(--zc, #888); border: 1.5px dashed color-mix(in srgb, var(--primary-text-color) 50%, transparent); }
ha-card[data-live-zones="1"] .ll-zdot, ha-card[data-live-zones="1"] .ll-layer-dot { border-style: solid; }
.ll-zchip.is-off .ll-zdot { background: transparent; border: 1.5px solid var(--ll-track); }
.ll-zname { font-size: 14px; font-weight: 600; line-height: 1.2; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-zsub { font-size: 12px; line-height: 1.2; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-zchip.is-warn .ll-zsub { color: var(--ll-warn); }
@container (max-width: 360px) { .ll-zchip { padding: 6px 8px; column-gap: 6px; } .ll-zdot { width: 12px; height: 12px; } .ll-zname { font-size: 13.5px; } }

/* Colour row: never wraps; the swatch count adapts to the width and the last button opens Adjust. */
.ll-colrow { display: flex; align-items: center; gap: 8px; padding: 4px; min-width: 0; overflow: hidden; }
.ll-cs { position: relative; flex: none; width: 40px; height: 40px; border-radius: 50%; background: var(--sw, #fff); border: 1px solid color-mix(in srgb, var(--primary-text-color) 25%, transparent); display: grid; place-items: center; transition: transform 160ms var(--ll-ease); }
.ll-cs:active { transform: scale(0.94); }
.ll-cs[aria-pressed="true"] { box-shadow: 0 0 0 2px var(--ll-gapc), 0 0 0 4px var(--ll-accent); }
.ll-cs-adj { background: conic-gradient(#f33, #fc3, #3d6, #3cf, #63f, #f3c, #f33); color: #fff; }
.ll-cs-adj .ll-i { filter: drop-shadow(0 0 2px rgba(0, 0, 0, 0.7)); }
.ll-cs-adj[aria-expanded="true"] { box-shadow: 0 0 0 2px var(--ll-gapc), 0 0 0 4px var(--ll-accent); }
.ll-cs-cur { display: none; position: absolute; right: -2px; top: -2px; width: 14px; height: 14px; border-radius: 50%; background: var(--cur, transparent); border: 2px solid var(--ll-gapc); }
.ll-cs-adj.has-cur .ll-cs-cur { display: block; }
/* White swatches are drawn as pale tints of their kelvin with an inner ring, so they never read as the orange or blue beside them. */
.ll-cs-w { background: color-mix(in srgb, var(--sw) 48%, #fff); }
.ll-cs-w::after { content: ""; width: 16px; height: 16px; border-radius: 50%; border: 2px solid color-mix(in srgb, var(--sw) 75%, #6b5a40); opacity: 0.8; }

/* Inline Adjust panel */
.ll-adjust { display: grid; grid-template-rows: 0fr; margin-top: -12px; transition: grid-template-rows 260ms var(--ll-ease), margin-top 260ms var(--ll-ease); }
.ll-adjust[data-open="1"] { grid-template-rows: 1fr; margin-top: 0; }
.ll-adjust-clip { overflow: hidden; min-height: 0; }
.ll-adjust-in { display: grid; gap: 8px; padding: 8px 12px; border-radius: 14px; background: var(--ll-surface); border: 1px solid var(--ll-border); transition: visibility 0s linear 260ms; }
.ll-adjust-in > div:not(:has(> :not([hidden]))) { display: none; }
.ll-adjust-in .ll-switch button { min-height: 38px; }
.ll-adjust-in .ll-picker { gap: 4px; }
.ll-adjust-in .ll-slider input[type="range"] { height: 36px; }
.ll-adjust-in > .ll-btn { justify-self: end; }
.ll-adjust[data-open="0"] .ll-adjust-in { visibility: hidden; }
.ll-adjust[data-open="1"] .ll-adjust-in { transition-delay: 0s; }
.ll-tsel button { min-height: 40px; font-size: 13px; padding: 0 4px; white-space: nowrap; }
.ll-offer { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 6px 6px 6px 12px; border-radius: 12px; background: var(--ll-accent-soft); font-size: 13px; }

/* Dock */
.ll-dockslot { display: grid; }
.ll-dockslot > * { grid-area: 1 / 1; }
.ll-dockslot .ll-dockpv { align-self: stretch; z-index: 1; }
.ll-dockslot .ll-pvbar { min-height: 0; height: 100%; animation: ll-fade 160ms var(--ll-ease); }
ha-card[data-pv] .ll-dock { visibility: hidden; }
.ll-dock { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 4px; padding: 4px; border-radius: 16px; background: var(--ll-surface); }
.ll-dk { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; min-height: 52px; min-width: 0; border-radius: 12px; font-size: 12.5px; font-weight: 500; color: var(--ll-fg2); transition: background 160ms, color 160ms; }
.ll-dk:hover { background: var(--ll-surface-2); }
.ll-dk.is-open { background: var(--ll-accent-soft); color: var(--primary-text-color); }
.ll-dk-ic { position: relative; display: grid; place-items: center; }
.ll-dk-dot { display: none; position: absolute; top: -1px; right: -4px; width: 9px; height: 9px; border-radius: 50%; background: var(--ll-accent); border: 1.5px solid var(--ll-gapc); }
.ll-dk.is-live .ll-dk-dot { display: block; }
.ll-dk-l { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding: 0 2px; }
@container (min-width: 900px) { .ll-dk { flex-direction: row; gap: 8px; font-size: 14px; } }
.ll-pane { display: grid; gap: 16px; min-width: 0; container-type: inline-size; container-name: llpane; }
.ll-section { display: grid; gap: 10px; min-width: 0; }
.ll-section-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; min-width: 0; }
.ll-section-head h3 { margin: 0; font-size: 14px; font-weight: 600; }
.ll-note { margin: 0; font-size: 12.5px; line-height: 1.45; color: var(--ll-fg2); }
.ll-note.warn { color: var(--ll-warn); }
.ll-last { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; color: var(--ll-fg2); white-space: nowrap; }
.ll-locked { opacity: 0.45; pointer-events: none; }

/* Buttons and chips */
.ll-btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 8px; min-height: 44px; padding: 0 16px; border-radius: 12px;
  border: 1px solid var(--ll-border); background: var(--ll-surface); font-size: 14px; font-weight: 500; transition: background 160ms;
}
.ll-btn:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-btn.primary { background: var(--ll-accent); color: var(--ll-accent-ink); border-color: var(--ll-accent); font-weight: 600; }
.ll-btn.primary:hover:not(:disabled) { background: color-mix(in srgb, var(--ll-accent) 88%, var(--primary-text-color)); }
.ll-btn:disabled { opacity: 0.45; }
.ll-chips { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; }
.ll-chip {
  display: inline-flex; align-items: center; gap: 6px; min-height: 40px; padding: 0 14px; border-radius: 999px; font-size: 13.5px;
  border: 1px solid var(--ll-border); background: var(--ll-surface); white-space: nowrap; transition: background 160ms, border-color 160ms;
}
.ll-chip:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-chip.is-on { background: var(--ll-accent-soft); border-color: color-mix(in srgb, var(--ll-accent) 65%, transparent); font-weight: 600; }
.ll-chip small { color: var(--ll-fg2); font-size: 12px; }
.ll-chip i { width: 14px; height: 14px; border-radius: 50%; background: var(--sw, #fff); border: 1px solid var(--ll-border); }
.ll-rail { --fl-w: 0px; --fr-w: 0px; display: flex; gap: 8px; max-width: 100%; overflow-x: auto; overscroll-behavior-x: contain; scrollbar-width: none; padding: 2px 0; -webkit-mask-image: linear-gradient(to right, transparent, #000 var(--fl-w), #000 calc(100% - var(--fr-w)), transparent); mask-image: linear-gradient(to right, transparent, #000 var(--fl-w), #000 calc(100% - var(--fr-w)), transparent); }
.ll-rail[data-fl="1"] { --fl-w: 28px; }
.ll-rail[data-fr="1"] { --fr-w: 28px; }
.ll-rail::-webkit-scrollbar { display: none; }
.ll-rail .ll-chip { flex: none; }
.ll-more-btn { grid-column: 1 / -1; justify-self: center; }
.ll-searchrow { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 8px; min-width: 0; }
.ll-searchrow .ll-search { flex: 1 1 168px; align-self: flex-end; }
.ll-tapmode { flex: none; display: grid; gap: 2px; }
.ll-tapmode-l { font-size: 11.5px; line-height: 1.2; color: var(--ll-fg2); padding-left: 4px; }
.ll-tapmode .ll-switch button { min-height: 36px; padding: 0 10px; font-size: 13px; }
.ll-switch { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 4px; padding: 3px; border-radius: 12px; background: var(--ll-surface); }
.ll-switch button { display: flex; align-items: center; justify-content: center; gap: 6px; min-height: 42px; border-radius: 9px; font-size: 14px; color: var(--ll-fg2); }
.ll-switch button.is-on, .ll-switch button[aria-selected="true"], .ll-switch button[aria-pressed="true"] { background: var(--ll-accent-soft); color: var(--primary-text-color); font-weight: 600; box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--ll-accent) 55%, transparent); }

/* Sliders */
.ll-slider { display: grid; gap: 0; min-width: 0; }
.ll-slider-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; font-size: 13.5px; }
.ll-slider-top-r { display: inline-flex; align-items: baseline; gap: 8px; min-width: 0; }
.ll-slider-cue { font-size: 12px; color: var(--ll-fg2); white-space: nowrap; }
.ll-slider-label { font-weight: 500; }
.ll-slider-val { color: var(--ll-fg2); font-variant-numeric: tabular-nums; }
.ll-slider input[type="range"] { -webkit-appearance: none; appearance: none; width: 100%; height: 40px; margin: 0; background: transparent; touch-action: pan-y; }
.ll-slider input[type="range"]::-webkit-slider-runnable-track { height: 10px; border-radius: 5px; background: var(--track, linear-gradient(to right, var(--ll-accent) var(--fill, 0%), var(--ll-track) var(--fill, 0%))); }
.ll-slider input[type="range"]::-moz-range-track { height: 10px; border-radius: 5px; background: var(--track, linear-gradient(to right, var(--ll-accent) var(--fill, 0%), var(--ll-track) var(--fill, 0%))); }
.ll-slider input[type="range"]::-webkit-slider-thumb { -webkit-appearance: none; width: 26px; height: 26px; margin-top: -8px; border-radius: 50%; background: #fff; border: 3px solid var(--ll-accent); box-shadow: 0 1px 4px rgba(0,0,0,0.35); }
.ll-slider input[type="range"]::-moz-range-thumb { width: 20px; height: 20px; border-radius: 50%; background: #fff; border: 3px solid var(--ll-accent); box-shadow: 0 1px 4px rgba(0,0,0,0.35); }
.ll-slider input[type="range"]:disabled { opacity: 0.5; }
.ll-slider input[type="range"]::-webkit-slider-runnable-track { box-shadow: inset 0 0 0 1px var(--ll-border); }
.ll-slider input[type="range"]::-moz-range-track { box-shadow: inset 0 0 0 1px var(--ll-border); }

/* Picker */
.ll-picker { display: grid; gap: 10px; min-width: 0; }
.ll-pmode { display: grid; gap: 6px; min-width: 0; }
.ll-swatches { display: grid; grid-template-columns: repeat(auto-fill, minmax(40px, 1fr)); gap: 8px; margin-top: 2px; }
.ll-sw { position: relative; height: 40px; min-width: 0; border-radius: 12px; background: var(--sw, #fff); border: 1px solid color-mix(in srgb, var(--primary-text-color) 22%, transparent); display: grid; place-items: center; cursor: pointer; }
.ll-sw.is-on { box-shadow: 0 0 0 2px var(--ll-gapc), 0 0 0 4px var(--ll-accent); }
.ll-sw-custom { background: conic-gradient(#f33, #fc3, #3d6, #3cf, #63f, #f3c, #f33); color: #fff; }
.ll-sw-custom .ll-i { filter: drop-shadow(0 0 2px rgba(0,0,0,0.7)); }
.ll-sw-custom input { position: absolute; inset: 0; opacity: 0; width: 100%; height: 100%; cursor: pointer; }
.ll-picker.is-disabled { opacity: 0.45; }


/* Segments */
.ll-strip-wrap { display: grid; gap: 4px; min-width: 0; }
.ll-strip { display: grid; grid-template-columns: repeat(var(--cols, 8), minmax(0, 1fr)); gap: 6px; }
.ll-cell { position: relative; height: 48px; min-width: 0; border-radius: 10px; background: var(--c, #666); color: var(--ink, #fff); font-size: 13px; font-weight: 700; display: grid; place-items: center; border: 1px solid color-mix(in srgb, var(--primary-text-color) 20%, transparent); }
.ll-cell.is-unset { border: 1.5px dashed color-mix(in srgb, var(--primary-text-color) 45%, transparent); }
.ll-cell.is-sel { box-shadow: 0 0 0 2px var(--ll-gapc), 0 0 0 4px var(--ll-accent); }
.ll-cell.is-sel::after { content: ""; position: absolute; top: 3px; right: 3px; width: 8px; height: 8px; border-radius: 50%; background: var(--ll-accent); border: 1.5px solid #fff; }
.ll-strip-ends { display: flex; justify-content: space-between; font-size: 12px; color: var(--ll-fg2); }
.ll-palettes { display: grid; grid-template-columns: repeat(auto-fill, minmax(108px, 1fr)); gap: 8px; }
.ll-pal { display: grid; gap: 6px; padding: 8px; border-radius: 12px; border: 1px solid var(--ll-border); background: var(--ll-surface); text-align: left; font-size: 13px; font-weight: 500; min-width: 0; }
.ll-pal:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-pal i { display: block; height: 12px; border-radius: 6px; background: var(--g); }
.ll-pal:disabled { opacity: 0.45; }

/* Scenes */
.ll-search { position: relative; display: flex; align-items: center; min-width: 0; }
.ll-search .ll-i { position: absolute; left: 14px; color: var(--ll-fg2); pointer-events: none; }
.ll-search input { width: 100%; min-height: 46px; padding: 0 44px 0 42px; border-radius: 12px; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--primary-text-color); font: inherit; font-size: 15px; }
.ll-search input::placeholder { color: var(--ll-fg2); }
.ll-search input:focus { outline: 2px solid var(--ll-accent); outline-offset: 0; border-color: transparent; }
.ll-search button { position: absolute; right: 2px; width: 44px; height: 44px; display: grid; place-items: center; color: var(--ll-fg2); border-radius: 50%; }
.ll-group { display: grid; gap: 2px; }
.ll-group-h { display: flex; justify-content: space-between; align-items: baseline; padding: 10px 2px 4px; font-size: 13px; font-weight: 600; color: var(--primary-text-color); }
.ll-group-h small { font-weight: 400; color: var(--ll-fg2); font-size: 12px; }
.ll-rows { display: grid; grid-template-columns: minmax(0, 1fr); gap: 2px; }
.ll-save { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
.ll-save input { min-height: 44px; padding: 0 12px; border-radius: 12px; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--primary-text-color); font: inherit; font-size: 15px; min-width: 0; }
.ll-save input:focus { outline: 2px solid var(--ll-accent); outline-offset: 0; border-color: transparent; }

/* Music */
.ll-toggle-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 52px; padding: 4px 4px 4px 14px; border-radius: 14px; border: 1px solid var(--ll-border); background: var(--ll-surface); }
.ll-set .ll-toggle-row { border: 0; background: none; padding-left: 0; }
.ll-toggle-row > div { min-width: 0; }
.ll-toggle-row b { font-weight: 600; font-size: 14.5px; }
.ll-toggle-row small { display: block; color: var(--ll-fg2); font-size: 12.5px; }
.ll-styles { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); grid-auto-rows: 1fr; gap: 8px; }
.ll-style { display: grid; align-content: center; gap: 2px; min-height: 64px; padding: 10px 14px; text-align: left; border-radius: var(--ll-r-in); border: 1px solid var(--ll-border); background: var(--ll-surface); transition: background 160ms, border-color 160ms, transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1); }
.ll-style:active { transform: scale(0.98); }
.ll-style b { font-size: 14px; font-weight: 600; }
.ll-style small { font-size: 12px; line-height: 1.35; color: var(--ll-fg2); }
.ll-style.is-on { background: var(--ll-accent-soft); border-color: color-mix(in srgb, var(--ll-accent) 65%, transparent); }
.ll-toggle { width: 56px; height: 44px; display: grid; place-items: center; flex: none; }
.ll-toggle i { position: relative; width: 44px; height: 26px; border-radius: 13px; background: var(--ll-track); transition: background 200ms var(--ll-ease); }
.ll-toggle i::after { content: ""; position: absolute; top: 3px; left: 3px; width: 20px; height: 20px; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,0.4); transition: transform 200ms var(--ll-ease); }
.ll-toggle[aria-pressed="true"] i { background: var(--ll-accent); }
.ll-toggle[aria-pressed="true"] i::after { transform: translateX(18px); }

.ll-basic-note { display: flex; gap: 10px; align-items: flex-start; padding: 12px 14px; border-radius: 12px; font-size: 13px; line-height: 1.45; background: color-mix(in srgb, var(--ll-warn) 12%, transparent); border: 1px solid color-mix(in srgb, var(--ll-warn) 35%, transparent); }
.ll-basic-note .ll-i { flex: none; margin-top: 1px; color: var(--ll-warn); }
.ll-basic-glow { height: 120px; border-radius: var(--ll-r-in); border: 1px solid var(--ll-border); background: radial-gradient(ellipse 70% 90% at 50% 55%, var(--bg, transparent), transparent 80%), linear-gradient(var(--ll-stage-tint), var(--ll-stage-tint)); transition: background 300ms ease; }
.ll-offline { padding: 12px 14px; border-radius: 12px; background: color-mix(in srgb, var(--ll-fault) 14%, transparent); border: 1px solid color-mix(in srgb, var(--ll-fault) 40%, transparent); font-size: 13.5px; line-height: 1.45; display: flex; gap: 10px; align-items: flex-start; }
.ll-empty-card { padding: 20px; text-align: center; color: var(--ll-fg2); font-size: 14px; line-height: 1.5; }

/* Explore */
.ll-src { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1.3fr); gap: 4px; padding: 3px; border-radius: 12px; background: var(--ll-surface); }
.ll-src button { display: flex; align-items: center; justify-content: center; gap: 5px; min-height: 44px; padding: 0 4px; border-radius: 9px; font-size: 13.5px; color: var(--ll-fg2); min-width: 0; }
.ll-src button svg { flex: none; }
@container llpane (max-width: 340px) { .ll-src button svg { display: none; } }
.ll-src button span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-src button[aria-selected="true"] { background: var(--ll-accent-soft); color: var(--primary-text-color); font-weight: 600; box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--ll-accent) 55%, transparent); }
.ll-tiles { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
@container llpane (min-width: 560px) { .ll-tiles { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@container llpane (min-width: 760px) { .ll-tiles { grid-template-columns: repeat(4, minmax(0, 1fr)); } }
.ll-tile { position: relative; display: grid; grid-template-rows: auto 1fr; min-width: 0; border-radius: 14px; border: 1px solid var(--ll-border); background: var(--ll-surface); overflow: hidden; transition: border-color 160ms, transform 160ms var(--ll-ease); }
.ll-tile:hover { border-color: color-mix(in srgb, var(--primary-text-color) 28%, transparent); }
.ll-tile.is-active { border-color: var(--ll-accent); box-shadow: 0 0 0 1px var(--ll-accent); }
.ll-tile-hit { display: grid; grid-template-rows: auto 1fr; text-align: left; min-width: 0; border-radius: inherit; }
.ll-tile-hit:active { transform: scale(0.985); }
.ll-tile-art { position: relative; aspect-ratio: 16 / 10; overflow: hidden; background: var(--ta, #223); }
.ll-tile-art img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
.ll-tile-body { display: grid; gap: 1px; padding: 8px 10px 10px; min-width: 0; align-content: start; }
.ll-tile-name { font-size: 13.5px; font-weight: 600; line-height: 1.3; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
.ll-tile-sub { font-size: 12px; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-tile-badge { position: absolute; left: 8px; bottom: 8px; display: inline-flex; align-items: center; gap: 5px; min-height: 22px; padding: 0 9px; border-radius: 999px; background: rgba(8,9,14,0.72); color: #fff; font-size: 11.5px; font-weight: 600; }
.ll-tile-badge .ll-live { background: #b9baff; }
.ll-tile-fab { position: absolute; top: 4px; right: 4px; width: 40px; height: 40px; border-radius: 50%; display: grid; place-items: center; color: #fff; background: rgba(8,9,14,0.46); backdrop-filter: blur(4px); }
.ll-tile-fab:hover { background: rgba(8,9,14,0.66); }
.ll-tile-fab[aria-pressed="true"] { color: #ffc93c; }
.ll-tile-fab[aria-pressed="true"] svg { fill: currentColor; }
.ll-tile-meta { display: flex; gap: 10px; font-size: 12px; color: var(--ll-fg2); }
.ll-tile-meta span { display: inline-flex; align-items: center; gap: 4px; }
.ll-state { display: grid; justify-items: center; gap: 10px; padding: 26px 18px; text-align: center; border-radius: 14px; border: 1px dashed var(--ll-border); }
.ll-state-ic { width: 52px; height: 52px; border-radius: 50%; display: grid; place-items: center; background: var(--ll-accent-soft); color: var(--ll-accent); }
.ll-state h4 { margin: 0; font-size: 15px; font-weight: 600; }
.ll-state p { margin: 0; max-width: 34ch; font-size: 13.5px; line-height: 1.5; color: var(--ll-fg2); }
.ll-skel { aspect-ratio: 16 / 13; border-radius: 14px; background: var(--ll-surface); animation: ll-skel 1.4s ease-in-out infinite; }
@keyframes ll-skel { 50% { opacity: 0.45; } }
.ll-btn.sm { min-height: 36px; padding: 0 12px; font-size: 13px; border-radius: 10px; }
.ll-btn.danger { color: var(--ll-fault); border-color: color-mix(in srgb, var(--ll-fault) 45%, transparent); }
.ll-btn.danger.solid { background: var(--ll-fault); color: #fff; border-color: var(--ll-fault); }
.ll-btn.wide { width: 100%; }

/* Sheet */
.ll-dlg { border: 0; padding: 0; margin: 0; width: 100%; height: 100%; max-width: none; max-height: none; background: transparent; color: var(--primary-text-color); font-family: inherit; }
.ll-dlg[open] { display: grid; align-items: end; }
.ll-dlg::backdrop { background: rgba(6,7,12,0.72); animation: ll-fade 160ms ease-out; }
.ll-sheet { display: grid; gap: 14px; max-height: 88dvh; overflow-y: auto; overscroll-behavior: contain; padding: 16px 16px 24px; border-radius: 16px 16px 0 0; background: var(--ha-dialog-surface-background, var(--card-background-color, #1c1c1e)); border-top: 1px solid var(--ll-border); animation: ll-rise 240ms var(--ll-ease); }
.ll-dlg.is-swap .ll-sheet { animation: none; }
@media (min-width: 640px) {
  .ll-dlg[open] { align-items: center; justify-items: center; }
  .ll-sheet { width: min(440px, 92%); border-radius: 16px; border: 1px solid var(--ll-border); }
}
@keyframes ll-fade { from { opacity: 0; } }
@keyframes ll-rise { from { transform: translateY(24px); opacity: 0; } }
.ll-sheet-head { display: flex; align-items: flex-start; gap: 10px; }
.ll-sheet-head > div { flex: 1; min-width: 0; }
.ll-sheet-head h3 { margin: 0; font-size: 17px; font-weight: 600; line-height: 1.3; overflow-wrap: anywhere; }
.ll-sheet-x { width: 44px; height: 44px; margin: -6px -8px 0 0; border-radius: 50%; display: grid; place-items: center; color: var(--ll-fg2); flex: none; }
.ll-sheet-x:hover { background: var(--ll-surface-2); }
.ll-sheet .ll-tile-art { border-radius: 12px; aspect-ratio: 16 / 8; }
.ll-acts { display: grid; gap: 6px; }
.ll-act { display: flex; align-items: center; gap: 12px; min-height: 48px; padding: 0 14px; border-radius: 12px; border: 1px solid var(--ll-border); background: var(--ll-surface); font-size: 14.5px; text-align: left; }
.ll-act:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-act.primary { background: var(--ll-accent); color: var(--ll-accent-ink); border-color: var(--ll-accent); font-weight: 600; }
.ll-act.danger { color: var(--ll-fault); }
.ll-act:disabled { opacity: 0.45; }
.ll-field { display: grid; gap: 6px; font-size: 13px; }
.ll-field input { width: 100%; min-height: 46px; padding: 0 12px; border-radius: 12px; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--primary-text-color); font: inherit; font-size: 15px; }
.ll-field input:focus { outline: 2px solid var(--ll-accent); outline-offset: 0; border-color: transparent; }
.ll-row2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.ll-psrc { margin-top: -4px; }
.ll-chip-sep { flex: none; width: 1px; height: 22px; align-self: center; margin: 0 2px; background: var(--ll-border); }
.ll-ptiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 14px 10px; }
.ll-pt { display: grid; align-content: start; gap: 6px; min-width: 0; padding: 0; text-align: left; border-radius: 12px; transition: transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1); }
.ll-pt:active { transform: scale(0.97); }
.ll-pt-art { display: block; height: 64px; border-radius: 12px; background: var(--pg); border: 1px solid var(--ll-border); transition: border-color 160ms; }
.ll-pt:hover .ll-pt-art { border-color: color-mix(in srgb, var(--primary-text-color) 38%, transparent); }
.ll-pt-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13.5px; font-weight: 600; }
.ll-pt-sub { display: flex; align-items: center; gap: 4px; min-height: 16px; font-size: 12px; color: var(--ll-fg2); }
.ll-pt-sub span { display: inline-flex; align-items: center; gap: 4px; }
.ll-credit { margin: 14px 0 0; font-size: 12px; line-height: 1.45; color: var(--ll-fg2); text-align: center; }
.ll-state-acts { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; }
.ll-flab { margin-bottom: -6px; font-size: 12.5px; font-weight: 500; color: var(--ll-fg2); }
.ll-opts { display: grid; gap: 6px; }
.ll-opts.n2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.ll-opts.n5 { grid-template-columns: repeat(5, minmax(0, 1fr)); }
.ll-opt { min-height: 44px; padding: 0 2px; border-radius: 12px; border: 1px solid var(--ll-border); background: var(--ll-surface); font-size: 13px; transition: background 160ms, border-color 160ms; }
.ll-opt:hover { background: var(--ll-surface-2); }
.ll-opt[aria-pressed="true"] { background: var(--ll-accent-soft); border-color: color-mix(in srgb, var(--ll-accent) 65%, transparent); font-weight: 600; }
.ll-pv { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; height: 64px; overflow: hidden; border-radius: 12px; border: 1px solid var(--ll-border); }
.ll-pv i { background: var(--c, #444); transition: background-color 0.8s linear, opacity 0.6s ease; }
.ll-pv[data-motion="breathe"] { animation: ll-breathe 5s ease-in-out infinite; }
@keyframes ll-breathe { 50% { opacity: 0.4; } }
.ll-qrail { gap: 8px; scroll-snap-type: x proximity; }
.ll-q { position: relative; flex: none; width: 104px; height: 54px; border-radius: 12px; overflow: hidden; text-align: left; scroll-snap-align: start; border: 1px solid var(--ll-border); background: var(--ll-surface); isolation: isolate; transition: transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1); }
.ll-q:active:not(:disabled) { transform: scale(0.96); }
.ll-q:disabled { opacity: 0.5; }
.ll-q-art { position: absolute; inset: 0; display: grid; place-items: start end; padding: 7px 8px; background: var(--ta, var(--ll-surface-2)); }
.ll-q-art img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
.ll-q-art::after { content: ""; position: absolute; inset: 0; background: linear-gradient(to top, rgba(8, 9, 14, 0.74), rgba(8, 9, 14, 0.04) 72%); }
.ll-q-art .ll-i { position: relative; z-index: 1; }
.ll-q-name { position: absolute; z-index: 1; left: 8px; right: 8px; bottom: 6px; color: #fff; font-size: 12.5px; font-weight: 600; line-height: 1.2; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-q.is-active { border-color: var(--ll-accent); box-shadow: inset 0 0 0 1.5px var(--ll-accent); }
.ll-q-new .ll-q-art { background: var(--ll-accent); color: var(--ll-accent-ink); }
.ll-q-all .ll-q-art { background: var(--ll-surface-2); color: var(--primary-text-color); }
.ll-q-new .ll-q-art::after, .ll-q-all .ll-q-art::after { display: none; }
.ll-q-new .ll-q-name { color: var(--ll-accent-ink); }
.ll-q-all .ll-q-name { color: var(--primary-text-color); }
.ll-q-new.is-busy .ll-q-art { animation: ll-pulse 1s ease-in-out infinite; }
.ll-pane:not([hidden]) { animation: ll-pane-in 280ms cubic-bezier(0.2, 0.8, 0.2, 1); }
@keyframes ll-pane-in { from { opacity: 0; transform: translateY(8px); } }
.ll-toast-wrap { position: sticky; bottom: 14px; z-index: 30; height: 0; pointer-events: none; }
.ll-toast { position: absolute; left: 50%; bottom: 0; transform: translateX(-50%); display: flex; align-items: center; gap: 10px; width: max-content; max-width: calc(100% - 28px); min-height: 44px; padding: 0 8px 0 16px; border-radius: 12px; background: color-mix(in srgb, var(--primary-text-color, #f1f2f8) 90%, var(--primary-background-color, #000)); color: var(--primary-background-color, #1d2030); font-size: 13.5px; border: 1px solid var(--ll-border); box-shadow: 0 6px 22px rgba(0,0,0,0.4); animation: ll-rise 240ms var(--ll-ease); pointer-events: auto; }
.ll-toast button { min-height: 36px; padding: 0 12px; border-radius: 9px; color: inherit; font-weight: 700; text-decoration: underline; text-underline-offset: 3px; }

/* Preview bar: floats at the foot of the card like the toast; inside an open sheet it sits in the sheet instead */
.ll-pv-wrap { position: sticky; bottom: 14px; z-index: 31; height: 0; pointer-events: none; }
.ll-pv-wrap .ll-pvbar { position: absolute; left: 14px; right: 14px; bottom: 0; max-width: 560px; margin-inline: auto; box-shadow: 0 6px 22px rgba(0,0,0,0.35); animation: ll-rise 240ms var(--ll-ease); pointer-events: auto; }
.ll-pvbar { display: flex; align-items: center; gap: 10px; min-height: 60px; padding: 8px 8px 8px 12px; border-radius: 16px; border: 1px solid var(--ll-border); background: color-mix(in srgb, var(--primary-text-color, #f1f2f8) 8%, var(--primary-background-color, #111)); color: var(--primary-text-color); }
.ll-ringw { position: relative; flex: none; width: 36px; height: 36px; display: grid; place-items: center; }
.ll-ring { position: absolute; inset: 0; width: 100%; height: 100%; transform: rotate(-90deg); }
.ll-ring circle { fill: none; stroke-width: 3; }
.ll-ring-bg { stroke: var(--ll-border); }
.ll-ring-fg { stroke: var(--ll-accent); stroke-linecap: round; stroke-dasharray: 100 100; transition: stroke-dashoffset 260ms linear; }
.ll-ring-n { font-size: 12.5px; font-weight: 700; font-variant-numeric: tabular-nums; }
.ll-pvtx { display: grid; flex: 1; min-width: 0; gap: 1px; }
.ll-pvtx small { font-size: 12px; color: var(--ll-fg2); }
.ll-pvtx b { font-size: 14.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-pvbar .ll-btn { padding: 0 14px; }
.ll-pv-slot:empty { display: none; }
.ll-ws-win[data-pv] > .ll-toast-wrap { bottom: 86px; }

/* Studio */
.ll-editing { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 12px; border-radius: 12px; background: var(--ll-accent-soft); border: 1px solid color-mix(in srgb, var(--ll-accent) 45%, transparent); font-size: 13.5px; }
.ll-editing span { min-width: 0; overflow-wrap: anywhere; }
.ll-layers { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.ll-layer { display: grid; align-content: center; gap: 2px; min-height: 56px; padding: 6px 10px; border-radius: 14px; border: 1px solid var(--ll-border); background: var(--ll-surface); text-align: left; min-width: 0; transition: border-color 160ms, background 160ms; }
.ll-layer[aria-selected="true"] { border-color: var(--ll-accent); background: var(--ll-accent-soft); box-shadow: inset 0 0 0 1px var(--ll-accent); }
.ll-layer-top { display: flex; align-items: center; gap: 8px; min-width: 0; width: 100%; }
.ll-layer-dot { width: 16px; height: 16px; border-radius: 50%; flex: none; background: var(--zc, #888); border: 1.5px dashed color-mix(in srgb, var(--primary-text-color) 50%, transparent); }
.ll-layer.is-off .ll-layer-dot { background: transparent; border-style: solid; border-color: var(--ll-track); }
.ll-layer-name { font-size: 14px; font-weight: 600; line-height: 1.2; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-layer-state { padding-left: 24px; font-size: 12px; line-height: 1.2; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-layer-bar { display: grid; gap: 2px; min-height: 0; }
.ll-lb-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.ll-lb-row h3 { margin: 0; display: flex; align-items: center; gap: 10px; font-size: 15px; font-weight: 600; }
.ll-mini-sw { position: relative; flex: none; width: 46px; height: 28px; border-radius: 14px; background: var(--ll-track); transition: background 160ms; }
.ll-mini-sw::before { content: ""; position: absolute; inset: -8px -2px; }
.ll-mini-sw i { position: absolute; top: 3px; left: 3px; width: 22px; height: 22px; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,.35); transition: transform 160ms var(--ll-ease); }
.ll-mini-sw[aria-checked="true"] { background: var(--ll-accent); }
.ll-mini-sw[aria-checked="true"] i { transform: translateX(18px); }
.ll-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.ll-btn.primary:disabled { opacity: 1; background: var(--ll-surface); color: var(--ll-fg2); border-color: var(--ll-border); box-shadow: none; }
.ll-btn.primary:not(:disabled) { box-shadow: none; }
.ll-tools { display: flex; flex-wrap: wrap; gap: 8px; }
.ll-ideas { display: grid; grid-template-columns: repeat(auto-fill, minmax(116px, 1fr)); gap: 8px; }
.ll-subhead { margin: 0; font-size: 12.5px; font-weight: 600; color: var(--ll-fg2); }
.ll-tile-new { border-style: dashed; background: transparent; }
.ll-tile-new .ll-tile-art { display: grid; place-items: center; color: var(--ll-accent); background: var(--ll-accent-soft); }
.ll-btn.ghost { background: transparent; border-color: transparent; color: var(--ll-fg2); }
.ll-chip small { font-size: 11.5px; color: var(--ll-fg2); font-weight: 400; }

/* Quick start */
.ll-surprise { display: flex; align-items: center; gap: 14px; width: 100%; min-height: 68px; padding: 10px 14px; border-radius: 14px; text-align: left; color: var(--ll-accent-ink); background: var(--ll-accent); border: 1px solid var(--ll-accent); transition: transform 160ms var(--ll-ease), background 200ms var(--ll-ease); }
.ll-surprise:hover:not(:disabled) { background: color-mix(in srgb, var(--ll-accent) 88%, var(--primary-text-color)); }
.ll-surprise:active:not(:disabled) { transform: scale(0.985); }
.ll-surprise:disabled { opacity: 0.55; }
.ll-surprise-ic { flex: none; width: 44px; height: 44px; border-radius: 12px; display: grid; place-items: center; background: color-mix(in srgb, var(--ll-accent-ink) 14%, transparent); }
.ll-surprise-tx { display: grid; gap: 2px; min-width: 0; }
.ll-surprise-tx b { font-size: 16px; font-weight: 650; }
.ll-surprise-tx small { font-size: 12.5px; opacity: 0.85; }
.ll-surprise.is-busy .ll-surprise-ic { animation: ll-skel 1.1s ease-in-out infinite; }
.ll-ask { display: grid; grid-template-columns: minmax(0, 1fr) 46px; gap: 8px; }
.ll-ask input { min-height: 46px; padding: 0 12px; border-radius: 12px; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--primary-text-color); font: inherit; font-size: 15px; min-width: 0; }
.ll-ask input::placeholder { color: var(--ll-fg2); }
.ll-ask input:focus { outline: 2px solid var(--ll-accent); outline-offset: 0; border-color: transparent; }
.ll-ask-go { min-height: 46px; border-radius: 12px; display: grid; place-items: center; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--ll-accent); }
.ll-ask-go:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-ask-go:disabled { opacity: 0.45; }
.ll-idea.is-near { border-color: color-mix(in srgb, var(--ll-accent) 60%, transparent); }
.ll-draft { display: grid; gap: 10px; padding: 12px; border-radius: 14px; background: var(--ll-accent-soft); border: 1px solid color-mix(in srgb, var(--ll-accent) 45%, transparent); }
.ll-draft-top { display: flex; align-items: center; gap: 12px; min-width: 0; }
.ll-draft-sw { flex: none; width: 56px; height: 44px; border-radius: 10px; background: var(--g); border: 1px solid var(--ll-border); }
.ll-draft-tx { display: grid; gap: 2px; min-width: 0; }
.ll-draft-tx b { font-size: 15px; overflow-wrap: anywhere; }
.ll-draft-h { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.ll-made { padding: 1px 8px; border-radius: 999px; border: 1px solid var(--ll-border); font-size: 11.5px; color: var(--ll-fg2); }
.ll-draft-tx small { font-size: 12.5px; color: var(--ll-fg2); line-height: 1.4; }
.ll-draft-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.ll-rt-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-width: 0; }
.ll-rt-row label { font-size: 13px; color: var(--ll-fg2); }
.ll-rt-time { min-height: 40px; padding: 0 12px; border-radius: 10px; border: 1px solid var(--ll-border); background: var(--ll-surface); color: inherit; font: inherit; font-size: 14px; font-weight: 600; }
.ll-days { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 5px; min-width: 0; }
.ll-day { min-height: 40px; border-radius: 9px; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--ll-fg2); font: inherit; font-size: 13px; font-weight: 600; cursor: pointer; padding: 0; }
.ll-day.is-on { background: var(--ll-accent); color: var(--ll-accent-ink, #111); border-color: transparent; }
.ll-pills { display: flex; flex-wrap: wrap; gap: 6px; min-width: 0; }
.ll-pill { min-height: 40px; padding: 0 12px; border-radius: 999px; border: 1px solid var(--ll-border); background: var(--ll-surface); color: inherit; font: inherit; font-size: 13px; font-weight: 600; cursor: pointer; }
.ll-pills.eq { display: grid; grid-template-columns: repeat(var(--n, 4), minmax(0, 1fr)); }
.ll-pills.eq .ll-pill { padding: 0 4px; white-space: nowrap; }
.ll-rt-pills { display: grid; gap: 6px; }
.ll-rt-lbl { font-size: 13px; color: var(--ll-fg2); }
.ll-pill.is-on { background: var(--ll-accent); color: var(--ll-accent-ink, #111); border-color: transparent; }
.ll-rgb-gains { display: grid; gap: 8px; min-width: 0; }
.ll-fw-pill { padding: 2px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 600; background: var(--ll-accent-soft); color: var(--primary-text-color); border: 1px solid color-mix(in srgb, var(--ll-accent) 28%, transparent); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-mic-meter { display: flex; align-items: center; gap: 10px; min-width: 0; max-width: 100%; }
.ll-mic-bar { position: relative; flex: 1; min-width: 0; height: 8px; border-radius: 999px; background: var(--ll-track); overflow: hidden; }
.ll-mic-fill { position: absolute; inset: 0 auto 0 0; width: 0%; border-radius: 999px; background: var(--ll-accent); transition: width 90ms linear; }
.ll-mic-peak { position: absolute; top: 0; bottom: 0; width: 2px; left: 0%; background: var(--primary-text-color); opacity: 0.65; transition: left 120ms ease-out; }
.ll-mic-beat { flex: none; padding: 2px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 600; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--ll-fg2); transition: background 100ms ease, color 100ms ease, border-color 100ms ease; }
.ll-mic-beat.is-on { background: var(--ll-accent); color: var(--ll-accent-ink, #111); border-color: transparent; }
.ll-rf-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; min-width: 0; }
.ll-rf-label { font-size: 13px; font-weight: 600; }
.ll-rf-pill { padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--ll-fg2); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-rf-pill.is-set { background: var(--ll-accent-soft); color: var(--primary-text-color); border-color: color-mix(in srgb, var(--ll-accent) 28%, transparent); }

/* 132-LED HD Studio (patched H6072) */
.ll-hd-pane { display: grid; gap: 18px; min-width: 0; max-width: 100%; }
.ll-gbar-wrap { display: grid; gap: 5px; min-width: 0; max-width: 100%; }
.ll-gbar {
  position: relative; width: 100%; max-width: 100%; height: 44px; border-radius: 12px;
  border: 1px solid var(--ll-border); background: var(--ll-surface-2);
  touch-action: none; user-select: none; -webkit-user-select: none; cursor: crosshair;
}
.ll-gbar-stops { position: absolute; inset: 0 14px; pointer-events: none; }
.ll-stop {
  position: absolute; top: 50%; left: 0%; width: 44px; height: 44px;
  transform: translate(-50%, -50%); display: grid; place-items: center;
  border-radius: 50%; pointer-events: auto; cursor: grab; touch-action: none;
  z-index: 1;
}
.ll-stop:active { cursor: grabbing; }
.ll-stop.is-sel { z-index: 2; }
.ll-stop-dot {
  width: 26px; height: 26px; border-radius: 50%; background: var(--sc, #fff);
  box-shadow: 0 0 0 2px #fff, 0 2px 5px rgba(0, 0, 0, 0.42);
  transition: transform 150ms var(--ll-ease), box-shadow 150ms var(--ll-ease);
}
.ll-stop:hover .ll-stop-dot { transform: scale(1.08); }
.ll-stop.is-sel .ll-stop-dot {
  transform: scale(1.12);
  box-shadow: 0 0 0 2px var(--ll-gapc), 0 0 0 4.5px var(--ll-accent);
}
.ll-stop:focus-visible { outline: none; }
.ll-stop:focus-visible .ll-stop-dot {
  box-shadow: 0 0 0 2px var(--ll-gapc), 0 0 0 5px var(--ll-accent);
}
.ll-gbar-ends { display: flex; justify-content: space-between; font-size: 11px; color: var(--ll-fg2); padding: 0 2px; }
.ll-hd-util { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; min-width: 0; max-width: 100%; }
.ll-hd-blend { flex: 1 1 148px; max-width: 200px; }
.ll-hd-blend button { min-height: 36px; font-size: 13px; padding: 0 10px; }
.ll-hd-actions { display: flex; align-items: center; gap: 6px; flex: none; }
.ll-hd-ibtn {
  width: 40px; height: 40px; border-radius: 10px; display: grid; place-items: center;
  border: 1px solid var(--ll-border); background: var(--ll-surface); color: var(--primary-text-color);
  transition: background 150ms var(--ll-ease), color 150ms var(--ll-ease), transform 150ms var(--ll-ease);
}
.ll-hd-ibtn:hover:not(:disabled) { background: var(--ll-surface-2); }
.ll-hd-ibtn:active:not(:disabled) { transform: scale(0.94); }
.ll-hd-ibtn:disabled { opacity: 0.4; }
.ll-hd-ibtn.danger:not(:disabled) { color: var(--ll-fault); }
.ll-hd-mic-note {
  display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  padding: 8px 10px 8px 12px; border-radius: 10px; background: var(--ll-surface-2);
  font-size: 12.5px; color: var(--ll-fg2); min-width: 0; max-width: 100%;
}
.ll-hd-mic-note span { min-width: 0; }
.ll-hd-white-grid { display: grid; gap: 10px; min-width: 0; max-width: 100%; }
.ll-hd-count { font-variant-numeric: tabular-nums; }
.ll-pal-motions { padding: 2px 0 4px; }
.ll-pal-motions .ll-chip { min-height: 38px; padding: 0 13px; font-size: 13px; }

/* Patched H60B0 motor, 3-zone stream & power budget */
.ll-motor { display: grid; gap: 8px; min-width: 0; max-width: 100%; }
.ll-motor-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; font-size: 13.5px; }
.ll-motor-modes button { min-height: 40px; padding: 0 4px; font-size: 12.5px; }
.ll-motor-speed { display: grid; min-width: 0; }
.ll-motor-osc { display: grid; grid-template-rows: 0fr; opacity: 0; transition: grid-template-rows 180ms var(--ll-ease), opacity 180ms ease; }
.ll-motor-osc[data-open="1"] { grid-template-rows: 1fr; opacity: 1; }
.ll-motor-osc-in { overflow: hidden; min-height: 0; }
.ll-upl-stream { display: grid; gap: 16px; padding-top: 12px; border-top: 1px solid var(--ll-border); min-width: 0; max-width: 100%; }
.ll-upl-wb-group { display: grid; gap: 6px; min-width: 0; max-width: 100%; }

/* Cross-room synced effects (2+ patched lamps) */
.ll-sync-sec { display: grid; gap: 10px; padding-top: 12px; border-top: 1px solid var(--ll-border); min-width: 0; max-width: 100%; }
.ll-sync-chips { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; max-width: 100%; }
.ll-sync-chips .ll-chip { min-height: 36px; max-width: 100%; min-width: 0; }
.ll-sync-chips .ll-chip-lbl { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.ll-sync-opts { display: grid; gap: 10px; min-width: 0; max-width: 100%; }
.ll-sync-modes { grid-auto-columns: minmax(0, 1fr); }
.ll-sync-modes button { display: block; text-align: center; line-height: 36px; min-height: 36px; font-size: 13px; padding: 0 8px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-sync-mic { display: grid; gap: 6px; min-width: 0; max-width: 100%; }
.ll-sync-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; min-width: 0; max-width: 100%; }

/* 1-tap unlocked features explorer (patched H6072 + patched H60B0) */
.ll-unlock-wrap { display: grid; min-width: 0; max-width: 100%; }
.ll-unlock-rail { gap: 10px; padding: 2px 0 4px; }
.ll-unlock {
  flex: none; width: 148px; display: grid; gap: 0; padding: 0 0 9px; text-align: left;
  border-radius: 14px; border: 1px solid var(--ll-border); background: var(--ll-surface);
  color: inherit; overflow: hidden; transition: border-color 160ms, transform 160ms var(--ll-ease);
}
.ll-unlock:hover:not(:disabled) { border-color: color-mix(in srgb, var(--primary-text-color) 30%, transparent); }
.ll-unlock:active:not(:disabled) { transform: scale(0.97); }
.ll-unlock:disabled { opacity: 0.45; }
.ll-unlock.is-active { border-color: var(--ll-accent); box-shadow: inset 0 0 0 1px var(--ll-accent); }
.ll-unlock-bar { position: relative; display: flex; align-items: flex-end; justify-content: flex-start; height: 46px; padding: 6px 8px; background: var(--ug); }
.ll-unlock-ic { width: 26px; height: 26px; border-radius: 50%; display: grid; place-items: center; background: rgba(8, 9, 14, 0.56); color: #fff; }
.ll-unlock-name { padding: 7px 10px 0; font-size: 13px; font-weight: 600; line-height: 1.25; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-unlock-sub { padding: 2px 10px 0; font-size: 11.5px; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* Themes */
.ll-themes { display: grid; min-width: 0; }
.ll-theme-rail { gap: 10px; }
.ll-theme { flex: none; width: 120px; display: grid; gap: 2px; text-align: left; padding: 0 0 9px; border-radius: 14px; background: var(--ll-surface); border: 1px solid var(--ll-border); overflow: hidden; color: inherit; transition: transform 160ms var(--ll-ease); }
.ll-theme:active { transform: scale(0.97); }
.ll-theme-art { display: block; height: 60px; background: var(--ta); }
.ll-theme-name { padding: 7px 10px 0; font-size: 13.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-theme small { padding: 0 10px; font-size: 12px; color: var(--ll-fg2); }
.ll-theme.is-near { border-color: color-mix(in srgb, var(--ll-accent) 65%, transparent); }
.ll-theme.is-near small { color: var(--ll-accent); font-weight: 600; }
.ll-theme-page { display: grid; gap: 12px; min-width: 0; }
.ll-back { justify-self: start; }
.ll-theme-hero { position: relative; display: flex; flex-direction: column; justify-content: flex-end; min-height: 112px; padding: 14px; border-radius: 14px; background: var(--ta); overflow: hidden; color: #fff; isolation: isolate; }
.ll-theme-hero::before { content: ""; position: absolute; inset: 0; z-index: -1; background: linear-gradient(to top, rgba(8, 9, 14, 0.74), rgba(8, 9, 14, 0.08) 75%); }
.ll-theme-hero h3 { margin: 0; font-size: 22px; font-weight: 650; }
.ll-theme-hero p { margin: 2px 0 0; font-size: 13px; }
/* Workspaces: one dialog, a centred window on wide screens and a full-screen sheet on phones */
.ll-ws { border: 0; padding: 0; margin: auto; width: min(960px, 94vw); height: min(760px, 90dvh); max-width: none; max-height: none; background: transparent; color: var(--primary-text-color); font-family: inherit; overflow: visible; }
.ll-ws::backdrop { background: rgba(6, 7, 12, 0.72); animation: ll-fade 160ms ease-out; }
.ll-ws[open] { display: block; }
.ll-ws-win { position: relative; display: grid; grid-template-columns: 38% minmax(0, 1fr); width: 100%; height: 100%; border-radius: 18px; overflow: hidden; container-type: inline-size; background: var(--ha-dialog-surface-background, var(--card-background-color, #1c1c1e)); border: 1px solid var(--ll-border); animation: ll-rise 240ms var(--ll-ease); }
.ll-ws-stage { min-width: 0; min-height: 0; display: grid; padding: 12px; }
.ll-ws-main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.ll-ws-head { flex: none; display: flex; align-items: center; gap: 12px; padding: 14px 16px 10px; }
.ll-ws-ttl { flex: 1; min-width: 0; }
.ll-ws-ttl h2 { margin: 0; font-size: 18px; font-weight: 650; line-height: 1.25; }
.ll-ws-lamp { display: block; font-size: 13px; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-ws-done { padding: 0 20px; }
.ll-subtabs { flex: none; display: flex; gap: 4px; margin: 0 16px 4px; padding: 4px; border-radius: 12px; background: var(--ll-surface); }
.ll-subtab { flex: 1 1 0; min-width: 0; min-height: 44px; border-radius: 9px; font-size: 14px; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-subtab[aria-selected="true"] { background: var(--ll-accent-soft); color: var(--primary-text-color); font-weight: 600; box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--ll-accent) 55%, transparent); }
.ll-ws-body { flex: 1; min-height: 0; overflow-x: hidden; overflow-y: auto; overscroll-behavior: contain; padding: 12px 16px 20px; }
.ll-ws-foot { flex: none; display: grid; gap: 8px; padding: 10px 16px calc(12px + env(safe-area-inset-bottom)); border-top: 1px solid var(--ll-border); background: var(--ha-dialog-surface-background, var(--card-background-color, #1c1c1e)); }
.ll-foot-note { margin: 0; font-size: 12.5px; line-height: 1.4; color: var(--ll-fg2); }
.ll-ws-win > .ll-toast-wrap, .ll-ws-win > .ll-pv-wrap, .ll-dlg > .ll-toast-wrap { position: absolute; left: 0; right: 0; bottom: 14px; height: 0; }
.ll-ws-win:has(.ll-ws-foot:not([hidden])) > .ll-pv-wrap, .ll-ws-win:has(.ll-ws-foot:not([hidden])) > .ll-toast-wrap { bottom: 118px; }
@media (max-width: 680px) {
  .ll-ws { width: 100%; height: 100dvh; max-height: 100dvh; margin: 0; }
  .ll-ws-win { display: flex; flex-direction: column; border-radius: 0; border: 0; }
  .ll-ws-main { display: contents; }
  .ll-ws-head { order: 1; padding-top: calc(10px + env(safe-area-inset-top)); }
  .ll-ws-stage { order: 2; flex: none; height: min(22dvh, 170px); padding: 0 12px 8px; transition: height 420ms cubic-bezier(0.65, 0, 0.35, 1); }
  .ll-ws-win[data-grow="1"] .ll-ws-stage { height: 40dvh; }
  .ll-subtabs { order: 3; }
  .ll-ws-body { order: 4; }
  .ll-ws-foot { order: 5; }
}

/* Settings: flat rows that open one at a time */
.ll-set { border-bottom: 1px solid var(--ll-border); }
.ll-set > summary { display: flex; align-items: center; gap: 10px; min-height: 56px; list-style: none; cursor: pointer; border-radius: 10px; }
.ll-set > summary::-webkit-details-marker { display: none; }
.ll-set-t { flex: none; max-width: 60%; font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-set-v { flex: 1; min-width: 0; text-align: right; font-size: 13.5px; color: var(--ll-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ll-set > summary > svg { flex: none; color: var(--ll-fg2); transition: transform 220ms var(--ll-ease); }
.ll-set[open] > summary > svg { transform: rotate(90deg); }
.ll-set-b { display: grid; gap: 14px; min-width: 0; padding: 4px 2px 18px; }

.ll-stage[data-offscreen] *, .ll-stage[data-offscreen] *::before, .ll-stage[data-offscreen] *::after { animation-play-state: paused !important; }
@media (prefers-reduced-motion: reduce) {
  .ll-blob, .ll-wave, .ll-sheen, .ll-live, .ll-skel, .ll-sheet, .ll-toast, .ll-surprise-ic, .ll-pane, .ll-pv, .ll-pvbar, .ll-ring-hint, .ll-sel, .ll-bloom, .ll-ws-win, .ll-ws::backdrop { animation: none !important; }
  * { transition-duration: 0.01ms !important; }
  .ll-tile-hit:active { transform: none; }
  .ll-power:active, .ll-style:active, .ll-pt:active, .ll-q:active, .ll-cs:active, .ll-hd-ibtn:active { transform: none; }
  .ll-theme:active, .ll-surprise:active, .ll-unlock:active { transform: none; }
  .ll-stop:hover .ll-stop-dot, .ll-stop.is-sel .ll-stop-dot { transform: none; }
}
`;

// ---------- the card ----------

const SCENE_CHUNK = 40;
// Invisible marker at the end of a long list: when it scrolls near the view, the next chunk loads.
// The card's own slider markup for the routine inputs: same track, thumb and label + value row as makeSlider.
const rtSlider = (id, key, label, valKey, min, max, extra = "") =>
  `<div class="ll-slider ll-rt-slider"><div class="ll-slider-top"><label class="ll-slider-label" for="${id}">${label}</label><output class="ll-slider-val" data-rt-txt="${valKey}"></output></div><input id="${id}" type="range" min="${min}" max="${max}" ${extra} data-rt="${key}" aria-label="${label}"></div>`;
const rtFill = (el) => {
  const lo = Number(el.min);
  const hi = Number(el.max);
  el.style.setProperty("--fill", `${hi > lo ? ((Number(el.value) - lo) / (hi - lo)) * 100 : 0}%`);
};

// "Show more" stays hidden while scrolling can do the job; _moreCheck reveals it when the list is too short to scroll.
const MORE_MARK = '<button type="button" class="ll-btn ll-more-btn" data-more data-act="more" hidden>Show more</button>';
const PREVIEW_SECONDS = 20;

// The two side colours of a ripple, derived from its main colour (a hue shift, or lighter / darker for greys).
function rippleTriad(base) {
  const [h, s, val] = rgbToHsv(base);
  if (s > 0.12) return [hsvToRgb(h + 38, Math.min(1, s + 0.05), val), hsvToRgb(h - 38, Math.min(1, s), Math.max(0.55, val - 0.1))];
  return [base.map((c) => Math.round(c + (255 - c) * 0.4)), base.map((x) => Math.round(x * 0.72))];
}
// Palettes are free online colour libraries, fetched by the integration (never by the browser):
//   {type: "librevee/palettes/search", source: "colorhunt"|"wled"|"lifx", sort, query, tag, page}
//     -> {has_more: bool, items: [{id, title, colors: ["#rrggbb"], stops?: [{pos, hex}], tags, source, attribution, likes?}]}
// Items with stops are smooth gradients; items with only colours are flat swatches. A motion other than "still" is
// played through librevee/ai/apply (spec docs/ai-effects.md section 5) and saved with librevee/ai/save; when the
// integration lacks them the lamp shows the palette still and the card says so.
const PAL_SOURCES = {
  colorhunt: {
    label: "Color Hunt",
    sorts: [["popular", "Popular"], ["new", "New"]],
    tags: ["pastel", "neon", "sunset", "night", "warm", "cool", "nature"],
    credit: "Palettes from Color Hunt. Each one belongs to everyone.",
  },
  wled: { label: "Gradients", sorts: [], tags: ["colorful", "gradient", "pastel", "monochrome", "striped", "thematic"], credit: "Gradients from cpt-city, collected by the WLED project." },
  lifx: { label: "Moods", sorts: [], tags: [], credit: "Mood palettes from LIFX, MIT licence." },
};
const MUSIC_HINTS = {
  rhythm: "Pulses with the beat",
  spectrum: "Colours follow the pitch",
  energic: "Fast, bright bursts",
  dynamic: "Lively beat-reactive motion",
  calm: "Gentle, softer rhythm",
  bounce: "Jumps along with the music",
  hopping: "Playful stepping colours",
  strike: "Sharp flashes on loud beats",
  vibrate: "Rapid shimmer to the sound",
  rolling: "Slow waves that roll through",
};
const PAL_MOTIONS = [
  ["none", "Still"],
  ["flow", "Flow"],
  ["breathe", "Breathe"],
  ["twinkle", "Twinkle"],
  ["chase", "Chase"],
];

// Deterministic picture for items without an image: two hues from the name, or the look's own colours.
// The integration names saved looks "snapshot" and "diy"; the card says "snap" and "diy".
function wsItem(item) {
  return item?.type === "look" && item.kind === "snap" ? { ...item, kind: "snapshot" } : item;
}

function tileArt(name, colors) {
  if (Array.isArray(colors) && colors.length) {
    const cs = colors.map(readRgbList).filter(Boolean);
    if (cs.length === 1) cs.push(cs[0]);
    if (cs.length > 1) return `linear-gradient(120deg, ${cs.map((c) => cssRgb(c)).join(", ")})`;
  }
  let h = 2166136261;
  for (let i = 0; i < name.length; i++) h = Math.imul(h ^ name.charCodeAt(i), 16777619);
  const hue = (h >>> 0) % 360;
  const hue2 = (hue + 40 + ((h >>> 9) % 60)) % 360;
  const a = hsvToRgb(hue, 0.62, 0.9);
  const b = hsvToRgb(hue2, 0.7, 0.55);
  return `radial-gradient(ellipse at 28% 22%, ${cssRgb(a, 0.95)}, transparent 62%), linear-gradient(135deg, ${cssRgb(b)}, #12141f)`;
}

// Palette ideas built from one colour (analogous, opposite, triad, shades).
function paletteIdeas(base) {
  let [h, s, v] = rgbToHsv(base);
  if (s < 0.12) {
    h = 32;
    s = 0.7;
  }
  v = Math.max(v, 0.85);
  const at = (dh, ss = s, vv = v) => hsvToRgb(h + dh, clamp(ss, 0, 1), clamp(vv, 0, 1));
  return [
    { name: "Neighbours", stops: [at(-32), at(0), at(32)] },
    { name: "Opposites", stops: [at(0), at(180)] },
    { name: "Triad", stops: [at(0), at(120), at(240)] },
    { name: "Shades", stops: [at(0, s, 0.3), at(0, s, 0.62), at(0), at(0, s * 0.4, 1)] },
  ];
}

// ---------- themes ----------
// A theme is a mood, an occasion, a season or a holiday. It brings three things: matching Govee scenes
// (by name keywords or catalogue category), ready-made palettes, and an AI "make me one" action.
// kind "holiday" themes carry a date and are suggested when it is close. Northern-hemisphere seasons.
//   palette = {name, stops: [hex...], arrange: "blend" | "steps", speed?: ripple speed 0-100}

const THEMES = [
  { id: "date", label: "Date night", kind: "mood", cats: [], words: ["romantic", "candle", "rose", "velvet", "dreamy", "cocktail", "warm hug", "valentine", "golden hour"],
    palettes: [
      { name: "Candlelight", stops: ["#ff7a3d", "#ff4d6d", "#7a1f5c"], speed: 20 },
      { name: "Velvet", stops: ["#8a1c4a", "#d6336c", "#ff8fab"], speed: 25 },
      { name: "Rose gold", stops: ["#ffb199", "#ff6b81", "#c44569"], speed: 25 },
    ] },
  { id: "romance", label: "Romance", kind: "mood", cats: [], words: ["romantic", "rose", "love", "dreamy", "sunset", "twilight", "blush"],
    palettes: [
      { name: "Blush", stops: ["#ffc2d1", "#ff758f", "#c9184a"], speed: 25 },
      { name: "Sunset kiss", stops: ["#ff9e7a", "#ff5d8f", "#6a4c93"], speed: 30 },
      { name: "Twilight", stops: ["#4a2c7a", "#c04c8a", "#ffb4a2"], speed: 20 },
    ] },
  { id: "party", label: "Party", kind: "mood", cats: ["Party"], words: ["party", "disco", "club", "neon", "rave", "karaoke", "pulse", "confetti", "dance", "laser", "strobe", "rainbow", "glitter"],
    palettes: [
      { name: "Neon", stops: ["#ff2bd6", "#00e5ff", "#ffe600"], arrange: "steps", speed: 85 },
      { name: "Rave", stops: ["#7a00ff", "#00ff9d", "#ff0055"], arrange: "steps", speed: 90 },
      { name: "Confetti", stops: ["#ff3b3b", "#ffd23b", "#3bff7a", "#3b9bff", "#c13bff"], arrange: "steps", speed: 75 },
    ] },
  { id: "focus", label: "Focus", kind: "mood", cats: [], words: ["focus", "study", "homework", "reading", "work", "energise", "clear"],
    palettes: [
      { name: "Clear mind", stops: ["#dfeaff", "#a8c8ff"], speed: 0 },
      { name: "Deep work", stops: ["#bfe3ff", "#6aa9ff", "#3b5bdb"], speed: 10 },
      { name: "Daylight", stops: ["#fff4e0", "#ffe2b0"], speed: 0 },
    ] },
  { id: "relax", label: "Relax", kind: "mood", cats: [], words: ["calm", "chill", "meditation", "quiet", "tea", "lazy", "cozy", "morning coffee", "housework", "waterfall"],
    palettes: [
      { name: "Unwind", stops: ["#ffb36b", "#ff8f6b", "#c06c84"], speed: 15 },
      { name: "Lagoon", stops: ["#7ee0d3", "#4aa3df", "#355c9a"], speed: 20 },
      { name: "Tea time", stops: ["#ffd9a0", "#e8a76b", "#b56b45"], speed: 10 },
    ] },
  { id: "movie", label: "Movie night", kind: "mood", cats: ["Cinema"], words: ["movie", "cinema", "sci-fi", "horror", "noir", "fantasy", "space", "thriller", "cyberpunk", "western"],
    palettes: [
      { name: "Cinema", stops: ["#1b1f6b", "#5b2a86", "#e04e6a"], speed: 15 },
      { name: "Noir", stops: ["#0d1b4c", "#2d4a8a", "#9fb4e8"], speed: 10 },
      { name: "Popcorn", stops: ["#ffcf5c", "#ff9d3a", "#b5502b"], speed: 15 },
    ] },
  { id: "bedtime", label: "Bedtime", kind: "mood", cats: ["Sleep"], words: ["sleep", "moonlight", "lullaby", "night", "dim", "wind down", "fade", "starry"],
    palettes: [
      { name: "Wind down", stops: ["#ff9a3c", "#ff6b3d", "#7a2d4f"], speed: 10 },
      { name: "Moonlight", stops: ["#2b3a8f", "#6b7fd7", "#c9d3ff"], speed: 10 },
      { name: "Ember", stops: ["#ff6a2b", "#a8321b", "#3b0d0d"], speed: 5 },
    ] },
  { id: "birthday", label: "Birthday", kind: "mood", cats: [], words: ["birthday", "confetti", "happy", "party", "rainbow"],
    palettes: [
      { name: "Candles", stops: ["#ffd23b", "#ff7a3d", "#ff3b7a"], speed: 50 },
      { name: "Balloons", stops: ["#ff5d8f", "#ffd23b", "#3bc8ff", "#7a5cff"], arrange: "steps", speed: 60 },
    ] },
  { id: "spring", label: "Spring", kind: "season", cats: [], words: ["spring", "meadow", "bloom", "fireflies", "rainstorm"],
    palettes: [
      { name: "Blossom", stops: ["#ffc9de", "#ff8fb8", "#b8f0c8"], speed: 20 },
      { name: "Meadow", stops: ["#d4f58a", "#5fd38d", "#2bb3a0"], speed: 25 },
      { name: "Fresh rain", stops: ["#bde0fe", "#a2d2ff", "#cdb4db"], speed: 30 },
    ] },
  { id: "summer", label: "Summer", kind: "season", cats: [], words: ["summer", "tropical", "ocean", "sunrise", "sunset", "breeze", "beach", "waves"],
    palettes: [
      { name: "Sunny day", stops: ["#ffe66d", "#ffb347", "#ff6b6b"], speed: 30 },
      { name: "Beach", stops: ["#00c9ff", "#92fe9d", "#ffe66d"], speed: 35 },
      { name: "Poolside", stops: ["#00e5ff", "#2979ff", "#7cffcb"], speed: 40 },
    ] },
  { id: "autumn", label: "Autumn", kind: "season", cats: [], words: ["autumn", "leaves", "harvest", "campfire", "desert", "thanksgiving", "forest"],
    palettes: [
      { name: "Maple", stops: ["#ff7a18", "#e63946", "#7f2b1d"], speed: 25 },
      { name: "Harvest", stops: ["#f4b942", "#d9822b", "#8c3b1f"], speed: 20 },
      { name: "Woodsmoke", stops: ["#c97c5d", "#8c5e58", "#4a3b47"], speed: 15 },
    ] },
  { id: "winter", label: "Winter", kind: "season", cats: [], words: ["winter", "snow", "frost", "mist", "aurora", "northern lights", "mountain"],
    palettes: [
      { name: "Frost", stops: ["#e8f7ff", "#9bd1ff", "#6c8cff"], speed: 15 },
      { name: "Snowfall", stops: ["#ffffff", "#cfe8ff", "#8fb8ff"], speed: 20 },
      { name: "Fireside", stops: ["#ff8a3c", "#c0392b", "#5a1a1a"], speed: 25 },
    ] },
  { id: "christmas", label: "Christmas", kind: "holiday", date: "12-25", before: 24, after: 1, cats: [], words: ["christmas", "xmas", "snow", "winter", "holly", "santa"],
    palettes: [
      { name: "Classic", stops: ["#e63946", "#2bb673", "#ffffff"], arrange: "steps", speed: 40 },
      { name: "Warm lights", stops: ["#ffcf8b", "#ff9f43", "#e63946"], speed: 25 },
      { name: "Winter wonder", stops: ["#cfe8ff", "#6c8cff", "#e63946"], speed: 25 },
    ] },
  { id: "newyear", label: "New Year", kind: "holiday", date: "01-01", before: 6, after: 2, cats: [], words: ["new year", "countdown", "midnight", "sparkle", "confetti", "glitter"],
    palettes: [
      { name: "Midnight", stops: ["#ffd166", "#6c5ce7", "#0b1d4a"], speed: 30 },
      { name: "Sparkle", stops: ["#ffe066", "#ffffff", "#ffb703"], arrange: "steps", speed: 70 },
      { name: "Countdown", stops: ["#00e5ff", "#ff2bd6", "#ffe600"], arrange: "steps", speed: 80 },
    ] },
  { id: "valentine", label: "Valentine's Day", kind: "holiday", date: "02-14", before: 14, after: 0, cats: [], words: ["valentine", "romantic", "rose", "love", "velvet"],
    palettes: [
      { name: "Be mine", stops: ["#ff4d6d", "#ff8fa3", "#ffccd5"], speed: 25 },
      { name: "Red hot", stops: ["#9d0208", "#e5383b", "#ff758f"], speed: 30 },
      { name: "Sweetheart", stops: ["#ff9ebb", "#c77dff"], speed: 20 },
    ] },
  { id: "stpatrick", label: "St Patrick's Day", kind: "holiday", date: "03-17", before: 10, after: 0, cats: [], words: ["clover", "shamrock", "forest", "meadow", "emerald"],
    palettes: [
      { name: "Shamrock", stops: ["#0f9d58", "#7ed957", "#ffd166"], speed: 30 },
      { name: "Emerald", stops: ["#0b6e4f", "#2bc48a", "#d8f3dc"], speed: 25 },
    ] },
  { id: "easter", label: "Easter", kind: "holiday", date: "easter", before: 10, after: 1, cats: [], words: ["easter", "spring", "bloom", "meadow"],
    palettes: [
      { name: "Pastel", stops: ["#ffc9de", "#fff3b0", "#b8f0c8", "#bde0fe"], arrange: "steps", speed: 25 },
      { name: "Spring garden", stops: ["#ffd6e0", "#b8f0c8"], speed: 20 },
    ] },
  { id: "halloween", label: "Halloween", kind: "holiday", date: "10-31", before: 16, after: 1, cats: [], words: ["halloween", "horror", "spooky", "witch", "thriller"],
    palettes: [
      { name: "Pumpkin", stops: ["#ff7a00", "#7a00cc", "#2b1055"], arrange: "steps", speed: 45 },
      { name: "Spooky", stops: ["#8aff4d", "#7a00cc", "#ff7a00"], speed: 50 },
      { name: "Witching hour", stops: ["#5b0b8a", "#ff6a00"], speed: 35 },
    ] },
  { id: "diwali", label: "Diwali", kind: "holiday", date: "diwali", before: 14, after: 2, cats: [], words: ["diwali", "festival", "candle", "sparkle", "golden hour"],
    palettes: [
      { name: "Diyas", stops: ["#ffb703", "#fb8500", "#e63946"], speed: 35 },
      { name: "Festival", stops: ["#ffd166", "#ff4d9d", "#7a5cff"], arrange: "steps", speed: 55 },
    ] },
];

const DIWALI = { 2025: "10-20", 2026: "11-08", 2027: "10-29", 2028: "10-17", 2029: "11-05", 2030: "10-26" };

function easterDate(y) {
  const a = y % 19;
  const b = Math.floor(y / 100);
  const c = y % 100;
  const d = Math.floor(b / 4);
  const e = b % 4;
  const f = Math.floor((b + 8) / 25);
  const g = Math.floor((b - f + 1) / 3);
  const h = (19 * a + b - d - g + 15) % 30;
  const i = Math.floor(c / 4);
  const k = c % 4;
  const l = (32 + 2 * e + 2 * i - h - k) % 7;
  const m = Math.floor((a + 11 * h + 22 * l) / 451);
  const month = Math.floor((h + l - 7 * m + 114) / 31);
  const day = ((h + l - 7 * m + 114) % 31) + 1;
  return new Date(y, month - 1, day);
}

function holidayDate(t, year) {
  if (t.date === "easter") return easterDate(year);
  const md = t.date === "diwali" ? DIWALI[year] : t.date;
  if (!md) return null;
  const [m, d] = md.split("-").map(Number);
  return new Date(year, m - 1, d);
}

// The holiday closest to now that is inside its own window, as {theme, days} (days < 0: just passed).
function nearHoliday(now) {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  let best = null;
  for (const t of THEMES) {
    if (t.kind !== "holiday") continue;
    for (const y of [now.getFullYear(), now.getFullYear() + 1]) {
      const dt = holidayDate(t, y);
      if (!dt) continue;
      const days = Math.round((dt.getTime() - today) / 86400000);
      if (days >= -t.after && days <= t.before && (!best || Math.abs(days) < Math.abs(best.days))) best = { theme: t, days };
    }
  }
  return best;
}

function daysText(days) {
  if (days === 0) return "Today";
  if (days === 1) return "Tomorrow";
  if (days === -1) return "Yesterday";
  return days > 0 ? `In ${days} days` : `${-days} days ago`;
}

// Themes worth offering right now: the holiday that is close, then moods that fit the hour, then the season.
function themesForNow(now) {
  const byId = (id) => THEMES.find((t) => t.id === id);
  const h = now.getHours();
  const m = now.getMonth();
  const season = m >= 2 && m <= 4 ? "spring" : m >= 5 && m <= 7 ? "summer" : m >= 8 && m <= 10 ? "autumn" : "winter";
  const moods = h >= 5 && h < 11 ? ["focus", "relax"] : h < 17 ? ["focus", "relax", "party"] : h < 21 ? ["relax", "movie", "date"] : ["bedtime", "movie", "date"];
  const hol = nearHoliday(now);
  const ids = [...(hol ? [hol.theme.id] : []), ...moods, season, "party", "romance", "relax"];
  return [...new Set(ids)].map(byId).slice(0, 7);
}

function themeArt(t) {
  const stops = t.palettes[0].stops;
  return `linear-gradient(120deg, ${stops.join(", ")})`;
}

// Scenes from the catalogue that fit a theme: by name keyword, or by category.
function themeScenes(t, cat) {
  const words = t.words.map((w) => w.toLowerCase());
  const out = [];
  for (const name of cat.all) {
    const n = name.toLowerCase();
    const c = cat.catOf.get(name) || "";
    if (t.cats.includes(c) || words.some((w) => n.includes(w))) out.push(name);
  }
  return out;
}

// What a typed word could mean without the AI assistant: first theme whose label or words appear.
function themeFromText(text) {
  const s = ` ${text.toLowerCase()} `;
  const extra = { cozy: "relax", rain: "spring", ocean: "summer", sea: "summer", sleep: "bedtime", night: "bedtime", fire: "autumn", sexy: "date", love: "romance", dinner: "date", work: "focus", study: "focus", dance: "party", film: "movie", cinema: "movie", xmas: "christmas", snow: "winter" };
  for (const t of THEMES) if (s.includes(t.label.toLowerCase().replace("'s day", "").replace(" night", ""))) return t;
  for (const [w, id] of Object.entries(extra)) if (s.includes(w)) return THEMES.find((t) => t.id === id);
  for (const t of THEMES) if (t.words.some((w) => s.includes(` ${w}`))) return t;
  return null;
}

// Palette from a picture: a few dominant, lively colours (small k-means on a thumbnail).
function paletteFromPixels(data, k = 4) {
  const px = [];
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] < 200) continue;
    const [h, s, v] = rgbToHsv([data[i], data[i + 1], data[i + 2]]);
    if (v < 0.18) continue;
    px.push({ c: [data[i], data[i + 1], data[i + 2]], w: 0.25 + s });
  }
  if (!px.length) return [];
  let cs = Array.from({ length: k }, (_, i) => px[Math.floor(((i + 0.5) * px.length) / k)].c.slice());
  for (let it = 0; it < 6; it++) {
    const sum = cs.map(() => [0, 0, 0, 0]);
    for (const p of px) {
      let bi = 0;
      let bd = Infinity;
      cs.forEach((c, i) => {
        const d = (c[0] - p.c[0]) ** 2 + (c[1] - p.c[1]) ** 2 + (c[2] - p.c[2]) ** 2;
        if (d < bd) {
          bd = d;
          bi = i;
        }
      });
      sum[bi][0] += p.c[0] * p.w;
      sum[bi][1] += p.c[1] * p.w;
      sum[bi][2] += p.c[2] * p.w;
      sum[bi][3] += p.w;
    }
    cs = cs.map((c, i) => (sum[i][3] ? [sum[i][0] / sum[i][3], sum[i][1] / sum[i][3], sum[i][2] / sum[i][3]] : c));
  }
  // Lamps wash out dull colours, so lift saturation and brightness a little; order by hue for a smooth blend.
  return cs
    .map((c) => {
      const [h, s, v] = rgbToHsv(c.map(Math.round));
      return { h, rgb: hsvToRgb(h, clamp(s * 1.2 + 0.08, 0, 1), clamp(v * 1.1 + 0.1, 0.7, 1)) };
    })
    .sort((a, b) => a.h - b.h)
    .map((x) => x.rgb);
}

const HUE_WORDS = [[15, "Ember"], [40, "Amber"], [65, "Gold"], [100, "Lime"], [150, "Mint"], [185, "Lagoon"], [215, "Ocean"], [250, "Indigo"], [285, "Violet"], [325, "Orchid"], [345, "Rose"], [361, "Ember"]];
const HUE_SUFFIX = ["glow", "drift", "haze", "dusk", "bloom", "tide"];

class LibreveeLightCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = null;
    this._hass = null;
    this._built = false;
    this._buildKey = "";
    this._map = null;
    this._entRef = null;
    this._model = "h6072";
    this._segN = 8;
    this._tab = "light"; // "light" while the workspace is closed, otherwise the open workspace: scenes, studio, music or settings
    this._ws = { open: false, sub: "ideas", opener: null, hist: 0 };
    this._zone = "all";
    this._layer = "side";
    this._sel = new Set();
    this._opt = {};
    this._optTimer = null;
    this._lastRefs = null;
    this._refEids = [];
    this._r = {};
    this._ui = {
      src: "govee",
      chip: "all",
      q: "",
      limit: SCENE_CHUNK,
      sig: "",
      sheet: null,
      refreshUntil: 0,
      grad: "blend",
      name: "",
      toastTimer: null,
      theme: "",
      busy: "",
      tapMode: "play",
    };
    this._pal = { status: "idle", items: [], source: "colorhunt", sort: "popular", tag: "", page: 1, more: false, req: 0, timer: null };
    this._editing = null;
    this._store = { fav: [], recent: [] };
    this._catMemo = null;
    this._catId = 0;
    this._segQueue = Promise.resolve();
    this._segBri = 100;
    this._draft = null;
    this._attempt = {};
    this._cursor = {};
    this._aiState = "unknown";
    this._ideasKey = "";
    this._reduced = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
    this._phoneMq = typeof matchMedia === "function" ? matchMedia("(max-width: 680px)") : null;
    this._onPhone = () => this._paintArtView();
    this._bindRoot();
    this._hd = null;
    this._hdBeforePreview = undefined;
    this._hdDragging = null;
    this._hdLocalUntil = 0;
    this._lyraHdMode = false;
    this._motorOpt = null;
    this._rtBudgetOpt = null;
    this._sync = { selected: new Set(), mode: "mirror", micSource: null, active: false, groupId: null, fetched: false, fetchSeq: 0, localUntil: 0, lastStreamSig: undefined };
    this._hdApplyThrottled = throttle(() => this._hdApplyNow(), 80);
  }

  static getStubConfig(hass) {
    const primary = pickPrimary(hass || {}, {});
    return primary ? { entity: primary } : {};
  }

  static getConfigElement() {
    return document.createElement(`${CARD_TAG}-editor`);
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  getCardSize() {
    return 9;
  }

  setConfig(config) {
    if (!config || typeof config !== "object" || Array.isArray(config)) throw new Error("Invalid configuration");
    if (config.entity !== undefined && !/^light\.[a-z0-9_]+$/.test(String(config.entity))) {
      throw new Error("entity must be the lamp's light entity, for example light.living_room_floor_lamp");
    }
    const model = String(config.model ?? "auto").toLowerCase();
    if (!["auto", "h6072", "h60b0", "h6095"].includes(model)) throw new Error("model must be auto, h6072, h60b0 or h6095");
    const order = String(config.segment_order ?? "top").toLowerCase();
    if (order !== "bottom" && order !== "top") throw new Error("segment_order must be top or bottom");
    if (config.entities !== undefined && (typeof config.entities !== "object" || config.entities === null || Array.isArray(config.entities))) {
      throw new Error("entities must be a map of role to entity id");
    }
    this._config = { ...config, model, segment_order: order };
    this._map = null;
    this._entRef = null;
    this._built = false;
    this._sel.clear();
    this._opt = {};
    this._editing = null;
    this._rtDraft = null;
    this._rtServerSigs = null;
    this._rtShapeSig = "";
    this._rtServer = null;
    this._hd = null;
    this._hdBeforePreview = undefined;
    this._hdDragging = null;
    this._hdLocalUntil = 0;
    this._hdLastOk = null;
    this._lyraHdMode = false;
    this._motorOpt = null;
    this._rtBudgetOpt = null;
    this._sync = { selected: new Set(), mode: "mirror", micSource: null, active: false, groupId: null, fetched: false, fetchSeq: 0, localUntil: 0, lastStreamSig: undefined };
    this._sibIds = null;
    if (this._hass) this._render(true);
  }

  set hass(hass) {
    this._hass = hass;
    this._render(false);
  }

  // Home Assistant detaches and re-attaches cards (view switch, layout change). disconnectedCallback
  // drops the observers and timers; nothing would bring them back until the lamp's state next changes.
  connectedCallback() {
    this._phoneMq?.addEventListener("change", this._onPhone);
    if (!this._hass || !this._config) return;
    if (this._r.colRow) this._colRo?.observe(this._r.colRow);
    this._render(true);
    this._armOpt();
    if (this._pv && this._r.sheet) this._pvPaint();
    this._observeStage();
  }

  disconnectedCallback() {
    this._phoneMq?.removeEventListener("change", this._onPhone);
    // Closing comes first: it can queue a toast, which the timers cleared below include.
    this._dropWs();
    if (this._ui.sheet) this._closeSheet();
    window.clearTimeout(this._optTimer);
    window.clearTimeout(this._ui.toastTimer);
    window.clearTimeout(this._pal.timer);
    this._hdApplyThrottled?.cancel();
    this._hdDragging = null;
    this._palStop();
    window.clearInterval(this._pvIv);
    this._pvIv = 0;
    this._animStop();
    if (this._anim) this._anim.key = "";
    this._io?.disconnect();
    this._io = null;
    this._colRo?.disconnect();
    this._optTimer = null;
    if (this._onPop) window.removeEventListener("popstate", this._onPop);
    this._onPop = null;
    cancelAnimationFrame(this._cam?.raf || 0);
    this._cam = null;
  }

  // Once for the life of the element: the shadow root survives every rebuild of its content.
  _bindRoot() {
    const root = this.shadowRoot;
    root.addEventListener("click", (e) => (MODELS[this._model].basic ? this._onBasicClick(e) : this._onClick(e)));
    // Desktop hover: the light under the pointer brightens a little. Touch never gets hover state.
    const hot = (e, on) => {
      if (e.pointerType !== "mouse") return;
      if (this._v?.isHd && this._model === "h6072") return;
      const h = e.target.closest?.(".ll-art .ll-hit");
      if (!h) return;
      const q = h.dataset.act === "seg" ? `.ll-sel[data-sel="${h.dataset.i}"]` : `.ll-zg[data-zone="${h.dataset.zone}"]`;
      this._r.art.querySelectorAll(q).forEach((n) => n.classList.toggle("is-hot", on));
    };
    root.addEventListener("pointerover", (e) => hot(e, true));
    root.addEventListener("pointerout", (e) => hot(e, false));
    root.addEventListener("error", (e) => {
      if (e.target instanceof HTMLImageElement) e.target.remove();
    }, true);
    root.addEventListener("keydown", (e) => this._onKey(e));
    // Rails fade at whichever edge still has more to scroll to, so an item is never cut off without a hint.
    root.addEventListener("scroll", (e) => this._fadeRail(e.target), true);
  }

  // Everything tied to the current content, before it is replaced.
  _dropDom() {
    this._dropWs();
    if (this._ui.sheet) this._closeSheet();
    this._hdDragging = null;
    this._animStop();
    if (this._anim) this._anim.key = "";
    this._io?.disconnect();
    this._io = null;
    this._vis = true;
    this._colRo?.disconnect();
    this._colRo = null;
  }

  // Nothing on the drawing moves while it is scrolled out of view: live frames stop, CSS animations pause.
  _observeStage() {
    const stage = this._r.stage;
    if (this._io || !stage || !this.isConnected || typeof IntersectionObserver !== "function") return;
    this._io = new IntersectionObserver((es) => {
      this._vis = es[es.length - 1].isIntersecting;
      stage.toggleAttribute("data-offscreen", !this._vis);
      if (!this._anim) return;
      if (this._vis) this._animLoop();
      else this._animHalt();
    });
    this._io.observe(stage);
  }


  _st(role) {
    const eid = this._map?.[role];
    return eid ? this._hass?.states?.[eid] : undefined;
  }

  // Any CSS colour a theme might use (hex, rgb, hsl, color-mix ...) as [r, g, b], or null.
  _cssRgb(value) {
    const v = String(value || "").trim();
    if (!v) return null;
    const ctx = (this._cv ||= document.createElement("canvas").getContext("2d", { willReadFrequently: true }));
    ctx.clearRect(0, 0, 1, 1);
    ctx.fillStyle = "#010203";
    ctx.fillStyle = v;
    ctx.fillRect(0, 0, 1, 1);
    const d = ctx.getImageData(0, 0, 1, 1).data;
    return d[3] ? [d[0], d[1], d[2]] : null;
  }

  _isDark() {
    const dm = this._hass?.themes?.darkMode;
    if (typeof dm === "boolean") return dm;
    const cs = getComputedStyle(this);
    const fg = this._cssRgb(cs.getPropertyValue("--primary-text-color"));
    if (fg) return (fg[0] * 299 + fg[1] * 587 + fg[2] * 114) / 1000 > 128;
    const bg = this._cssRgb(cs.getPropertyValue("--primary-background-color"));
    return bg ? (bg[0] * 299 + bg[1] * 587 + bg[2] * 114) / 1000 < 140 : true;
  }

  // Text on the accent colour: a theme's --text-primary-color is not always readable on its own
  // --primary-color, so pick black or white by contrast. Redone only when the theme changes.
  _syncTheme() {
    const t = this._hass?.themes;
    const key = `${t?.theme}|${t?.darkMode}`;
    if (key === this._themeKey) return;
    this._themeKey = key;
    const rgb = this._cssRgb(getComputedStyle(this).getPropertyValue("--primary-color")) || [3, 169, 244];
    const lin = rgb.map((c) => {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    const L = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
    this.style.setProperty("--ll-accent-ink", 1.05 / (L + 0.05) >= (L + 0.05) / 0.05 ? "#fff" : "#0b0d12");
  }

  _setOpt(key, value, ref, ms = 3000) {
    this._opt[key] = { value, ref, until: Date.now() + ms };
    this._armOpt();
  }

  // Repaint when the next optimistic value runs out (they last different times, so each one gets its turn).
  _armOpt() {
    window.clearTimeout(this._optTimer);
    const now = Date.now();
    let next = Infinity;
    for (const o of Object.values(this._opt)) if (o.until > now) next = Math.min(next, o.until);
    if (next === Infinity) return;
    this._optTimer = window.setTimeout(() => {
      this._render(true);
      this._armOpt();
    }, next - now + 30);
  }

  // An optimistic value counts until its entity reports something new or the time is up.
  _getOpt(key, current) {
    const o = this._opt[key];
    if (!o) return undefined;
    if (Date.now() > o.until || o.ref !== current) {
      delete this._opt[key];
      return undefined;
    }
    return o.value;
  }

  _segEid() {
    return this._model === "h60b0" ? this._map?.lSide : this._map?.primary;
  }

  _loadStore() {
    try {
      const raw = JSON.parse(localStorage.getItem(`${CARD_TAG}:${this._map.primary}`) || "{}");
      this._store = { fav: Array.isArray(raw.fav) ? raw.fav : [], recent: Array.isArray(raw.recent) ? raw.recent : [] };
    } catch (_e) {
      this._store = { fav: [], recent: [] };
    }
  }

  _saveStore() {
    try {
      localStorage.setItem(`${CARD_TAG}:${this._map.primary}`, JSON.stringify(this._store));
    } catch (_e) {
      /* storage can be blocked; favourites then last for this view only */
    }
  }

  // ----- render pipeline -----

  _render(force) {
    const hass = this._hass;
    if (!hass || !this._config) return;
    // A built card that has been taken off the page is painted again when it comes back.
    if (this._built === true && this._lastRefs && !this.isConnected) return;
    if (!this._map || this._entRef !== hass.entities || !this._map.primary || !hass.states[this._map.primary]) {
      const primary = pickPrimary(hass, this._config);
      this._map = resolveLampEntities(hass, this._config, primary);
      this._entRef = hass.entities;
      this._model = detectModel(hass, this._config, this._map);
      this._refEids = Object.values(this._map).filter((v) => typeof v === "string" && v.includes("."));
    }
    const dark = this._isDark();
    if (this.dataset.theme !== (dark ? "dark" : "light")) this.dataset.theme = dark ? "dark" : "light";
    this._syncTheme();
    if (!this._map.primary || !hass.states[this._map.primary]) {
      this._renderEmpty();
      return;
    }
    if (MODELS[this._model].basic) {
      const bkey = ["basic", this._map.primary, this._model, this._config.name || ""].join("|");
      if (!this._built || bkey !== this._buildKey) {
        this._buildKey = bkey;
        this._buildBasic();
        force = true;
      }
      const brefs = this._refEids.map((e) => hass.states[e]);
      const bsame = this._lastRefs && brefs.length === this._lastRefs.length && brefs.every((r, i) => r === this._lastRefs[i]);
      if (!force && bsame && this._lastDark === dark) return;
      this._lastRefs = brefs;
      this._lastDark = dark;
      this._update();
      return;
    }
    const seg = this._st(this._model === "h60b0" ? "lSide" : "primary");
    // An unavailable lamp has no attributes: keep the last count, a different one would rebuild the card.
    const n = this._model === "h60b0" ? 8 : clamp(Math.round(toNum(seg?.attributes?.segment_count) || this._segN || 8), 1, 16);
    this._segN = n;
    const key = [this._map.primary, this._model, n, this._config.segment_order, this._config.name || ""].join("|");
    if (!this._built || key !== this._buildKey) {
      this._buildKey = key;
      this._build();
      force = true;
    }
    const refs = this._refEids.map((e) => hass.states[e]);
    // The open Create tab also shows the other lamps (the rooms panel).
    if (this._sibIds && this._ws.open && this._tab === "studio") for (const e of this._sibIds) refs.push(hass.states[e]);
    const same = this._lastRefs && refs.length === this._lastRefs.length && refs.every((r, i) => r === this._lastRefs[i]);
    if (!force && same && this._lastDark === dark) return;
    this._lastRefs = refs;
    this._lastDark = dark;
    this._update();
  }

  _renderEmpty() {
    if (this._built === "empty") return;
    this._dropDom();
    this._built = "empty";
    this._buildKey = "";
    this.shadowRoot.innerHTML = `<style>${STYLES}</style><ha-card><div class="ll-empty-card">No Librevee floor lamp found yet.<br>Choose the lamp's light entity in the card settings.</div></ha-card>`;
  }

  // ----- build -----

  // The basic layout of a model with only power, brightness and colour (H6095). No tabs: Explore, Studio
  // and Music would call commands that model refuses.
  _buildBasic() {
    this._dropDom();
    this.shadowRoot.innerHTML = `<style>${STYLES}</style>
    <ha-card>
      <div class="ll ll-basic" data-model="${this._model}">
        <div class="ll-head">
          <div class="ll-title"><h2 data-r="name"></h2><div class="ll-sub" data-r="sub"></div></div>
          <button type="button" class="ll-power" data-act="power" data-r="power" aria-pressed="false" aria-label="Power">${icon("power", 24)}</button>
        </div>
        <div class="ll-main"><div class="ll-side">
          <div data-r="offline"></div>
          <div class="ll-basic-note" role="note">${icon("info", 18)}<span><b>Untested model.</b> This lamp was added from research and has not been run yet. Only power, brightness and colour are sent; scenes, looks and music are not available.</span></div>
          <div class="ll-pane" data-r="body">
            <div class="ll-basic-glow" data-r="glow" aria-hidden="true"></div>
            <div data-r="briSlot"></div>
            <div class="ll-colrow" role="group" aria-label="Colour">
              ${BASIC_COLOURS.map(([n, hx]) => `<button type="button" class="ll-cs" data-act="basic-col" data-hex="${hx}" style="--sw:${hx}" aria-label="${n}" aria-pressed="false"></button>`).join("")}
              <button type="button" class="ll-cs ll-cs-adj" data-act="basic-adjust" aria-expanded="false" aria-label="Adjust colour">${icon("plus", 18)}</button>
            </div>
            <div class="ll-adjust" data-r="adjust" data-open="0">
              <div class="ll-adjust-clip"><div class="ll-adjust-in" data-r="adjustIn" role="group" aria-label="Adjust colour" inert>
                <div data-r="pickSlot"></div>
                <button type="button" class="ll-btn sm" data-act="basic-adjust">Done</button>
              </div></div>
            </div>
          </div>
        </div></div>
      </div>
      <div class="ll-toast-wrap" data-r="toast"></div>
    </ha-card>`;
    const root = this.shadowRoot;
    const q = (sel) => root.querySelector(sel);
    this._r = {
      toast: q('[data-r="toast"]'),
      name: q('[data-r="name"]'),
      sub: q('[data-r="sub"]'),
      power: q('[data-r="power"]'),
      offline: q('[data-r="offline"]'),
      body: q('[data-r="body"]'),
      glow: q('[data-r="glow"]'),
      adjust: q('[data-r="adjust"]'),
      adjustIn: q('[data-r="adjustIn"]'),
    };
    this._briLight = makeSlider({
      label: "Brightness",
      min: 1,
      max: 100,
      fat: true,
      format: (v) => this._briText(v),
      onInput: (v) => this._setBrightness(v),
      onChange: (v) => this._setBrightness(v),
    });
    this._pickLight = makePicker(
      {
        color: (rgb) => this._setColour(rgb, null),
        white: () => {},
      },
      { swatches: false }
    );
    q('[data-r="briSlot"]').appendChild(this._briLight.el);
    q('[data-r="pickSlot"]').appendChild(this._pickLight.el);
    this._built = true;
    this._lastRefs = null;
  }

  _onBasicClick(e) {
    if (e.target.closest('[data-act="power"]')) this._power();
    const col = e.target.closest('[data-act="basic-col"]');
    if (col) this._setColour(hexToRgb(col.dataset.hex), null);
    if (e.target.closest('[data-act="basic-adjust"]')) {
      const open = this._r.adjust.dataset.open !== "1";
      this._r.adjust.dataset.open = open ? "1" : "0";
      this._r.adjustIn.inert = !open;
      this.shadowRoot.querySelector(".ll-cs-adj").setAttribute("aria-expanded", String(open));
    }
  }

  _updateBasic() {
    const v = this._view();
    this._v = v;
    const r = this._r;
    r.name.textContent = v.name;
    r.sub.textContent = v.offline ? "Offline" : v.on ? `On at ${v.bri}%` : "Off";
    r.sub.dataset.tone = v.offline ? "warn" : "";
    r.power.setAttribute("aria-pressed", v.on ? "true" : "false");
    r.power.setAttribute("aria-label", v.on ? "Turn off" : "Turn on");
    r.power.disabled = v.offline;
    r.offline.innerHTML = v.offline
      ? `<div class="ll-offline">${icon("offline", 20)}<span>The lamp is not answering. Controls are paused until it is back.</span></div>`
      : "";
    r.body.classList.toggle("ll-locked", v.offline);
    const lit = v.on && !v.offline;
    r.glow.style.setProperty("--bg", lit ? cssRgb(v.rgb, 0.35 + 0.65 * (v.bri / 100)) : "transparent");
    r.glow.style.setProperty("--glow", lit ? cssRgb(v.rgb, 0.55 * (v.bri / 100)) : "transparent");
    r.glow.classList.toggle("is-off", !lit);
    this._briOff = !v.bri;
    this._briLight.set(v.bri || 1);
    this._pickLight.sync({ mode: "color", rgb: v.rgb, kelvin: null, range: MODELS[this._model].kelvin, allowColor: true, allowWhite: false });
  }

  // An off lamp has no brightness to show; the slider rests at its lowest step and says "Off".
  _briText(v) {
    return this._briOff && v <= 1 ? "Off" : `${Math.round(v)}%`;
  }

  _hasMusic() {
    return Boolean(this._map.musicMode || this._map.musicSwitch);
  }

  _build() {
    const M = MODELS[this._model];
    const n = this._segN;
    this._dropDom();
    // Painted-once markers belong to the old content.
    this._ideasKey = "";
    this._briLbl = undefined;
    this._loadStore();
    const art = this._model === "h60b0" ? heroUplighter() : heroLyra(n, this._config.segment_order);
    const zoneChips = ZONES.map(
      (z) =>
        `<button type="button" class="ll-zchip" data-act="zone-toggle" data-zone="${z.key}" aria-pressed="false"><i class="ll-zdot"></i><span class="ll-zname">${ZONE_SHORT[z.key]}</span><span class="ll-zsub" data-zs></span></button>`
    ).join("");
    const targetBtns = [["all", "Whole lamp"], ...ZONES.map((z) => [z.key, ZONE_SHORT[z.key]])]
      .map(([k, l]) => `<button type="button" data-act="target" data-zone="${k}" aria-pressed="${k === "all"}">${l}</button>`)
      .join("");
    const dock = [
      ["scenes", "Scenes", "compass"],
      ["studio", "Create", "brush"],
      ["music", "Music", "music"],
      ["settings", "Settings", "sliders"],
    ]
      .map(
        ([k, l, ic]) =>
          `<button type="button" class="ll-dk" data-act="ws-open" data-tab="${k}"><span class="ll-dk-ic">${icon(ic, 22)}<i class="ll-dk-dot" aria-hidden="true"></i></span><span class="ll-dk-l">${l}</span></button>`
      )
      .join("");
    const layerTabs = ZONES.map(
      (z) => `
        <button type="button" role="tab" class="ll-layer" data-act="layer" data-layer="${z.key}" aria-selected="false">
          <span class="ll-layer-top"><i class="ll-layer-dot"></i><span class="ll-layer-name">${ZONE_SHORT[z.key]}</span></span>
          <span class="ll-layer-state" data-ls></span>
        </button>`
    ).join("");
    const stripOrder = Array.from({ length: n }, (_, i) => i);
    if (this._model === "h6072" && this._config.segment_order === "bottom") stripOrder.reverse();
    this._stripOrder = stripOrder;
    const cells = stripOrder
      .map((i) => `<button type="button" class="ll-cell" data-act="cell" data-i="${i}" aria-pressed="false" aria-label="Segment ${i + 1}">${i + 1}</button>`)
      .join("");
    const quick = [
      ["all", "All"],
      ["none", "None"],
      ["invert", "Invert"],
      ["odd", "Odd"],
      ["even", "Even"],
      ...(this._model === "h6072" ? [["upper", "Upper half"], ["lower", "Lower half"]] : [["first", "Slices 1 to 4"], ["second", "Slices 5 to 8"]]),
    ]
      .map(([k, l]) => `<button type="button" class="ll-chip" data-act="selq" data-q="${k}">${l}</button>`)
      .join("");
    const pals = GRADIENTS.map(
      (g) =>
        `<button type="button" class="ll-pal" data-act="grad" data-name="${g.name}"><i style="--g:linear-gradient(to right,${g.stops.join(",")})"></i>${g.name}</button>`
    ).join("");
    const srcBtn = (key, ic, label) =>
      `<button type="button" role="tab" data-act="src" data-src="${key}" aria-selected="false">${icon(ic, 18)}<span>${label}</span></button>`;

    this.shadowRoot.innerHTML = `<style>${STYLES}</style>
    <ha-card>
      <div class="ll" data-model="${this._model}">
        <div class="ll-head">
          <div class="ll-title"><h2 data-r="name"></h2><div class="ll-sub" data-r="sub"></div></div>
          <button type="button" class="ll-power" data-act="power" data-r="power" aria-pressed="false" aria-label="Power">${icon("power", 24)}</button>
        </div>
        <div class="ll-main">
          <div class="ll-col-stage">
            <div class="ll-stage-slot" data-r="stageSlot">
              <div class="ll-stage" data-r="stage" data-model="${this._model}">
                <div class="ll-stage-top"><div data-r="chipL"></div><div data-r="chipR"></div></div>
                <div class="ll-ringbar" data-r="ringBar" hidden>
                  <button type="button" class="ll-ring-back" data-act="ring-exit">${icon("chevL", 20)}<span>Whole lamp</span></button>
                  <button type="button" class="ll-ring-done" data-act="ring-exit">Done</button>
                </div>
                <div class="ll-ring-hint" data-r="ringHint" hidden>Tap slices to colour them, then press Done</div>
                ${art}
              </div>
            </div>
          </div>
          <div class="ll-side">
            <div data-r="offline"></div>

            <div class="ll-pane ll-light" data-pane="light">
              <div data-r="briSlot"></div>
              ${M.zones ? `<div class="ll-zones" data-r="zones" role="group" aria-label="Lamp zones">${zoneChips}</div>` : ""}
              <div class="ll-colrow" data-r="colRow" role="group" aria-label="Colour"></div>
              <div class="ll-adjust" data-r="adjust" data-open="0">
                <div class="ll-adjust-clip">
                  <div class="ll-adjust-in" data-r="adjustIn" role="group" aria-label="Adjust colour" inert>
                    ${M.zones ? `<div class="ll-switch ll-tsel" data-r="target" role="group" aria-label="What to change">${targetBtns}</div><div class="ll-offer" data-r="offer" hidden></div>` : ""}
                    <div data-r="pickSlot"></div>
                    ${M.zones ? `<div data-r="speedSlot"></div><div data-r="motorLightSlot"></div>` : ""}
                    <button type="button" class="ll-btn sm" data-act="adjust-close">Done</button>
                  </div>
                </div>
              </div>
              <div class="ll-rail ll-qrail" data-r="qRail" role="group" aria-label="Scenes"></div>
            </div>
            <div class="ll-dockslot"><nav class="ll-dock" data-r="dock" aria-label="Lamp tools">${dock}</nav><div class="ll-dockpv" data-r="dockPv" hidden></div></div>
          </div>
        </div>
      </div>
      <dialog class="ll-ws" data-r="ws" aria-labelledby="ll-ws-title">
        <div class="ll-ws-win" data-r="wsWin">
          <div class="ll-ws-stage" data-r="wsStage"></div>
          <div class="ll-ws-main">
            <header class="ll-ws-head">
              <div class="ll-ws-ttl"><h2 id="ll-ws-title" data-r="wsTitle"></h2><span class="ll-ws-lamp" data-r="wsLamp"></span></div>
              <button type="button" class="ll-btn primary ll-ws-done" data-act="ws-close" autofocus>Done</button>
            </header>
            <div class="ll-subtabs" role="tablist" aria-label="Create" data-r="subTabs" hidden></div>
            <div class="ll-ws-body" data-r="wsBody">

            <div class="ll-pane" data-pane="scenes" hidden>
              <div class="ll-src" role="tablist" aria-label="Where to look">
                ${srcBtn("govee", "sparkle", "Govee")}${srcBtn("looks", "bookmark", "My looks")}${srcBtn("palettes", "palette", "Palettes")}
              </div>
              <div class="ll-src ll-psrc" data-r="palSrc" role="group" aria-label="Palette source" hidden></div>
              <div class="ll-section">
                <div class="ll-searchrow">
                  <div class="ll-search">${icon("search", 20)}<input type="search" data-r="q" placeholder="Search" aria-label="Search scenes" autocomplete="off" enterkeyhint="search"><button type="button" data-act="qclear" aria-label="Clear search" hidden>${icon("close", 18)}</button></div>
                  <div class="ll-tapmode" data-r="tapMode" hidden>
                    <span class="ll-tapmode-l" id="ll-tap-l">Tap a scene to</span>
                    <div class="ll-switch" role="group" aria-labelledby="ll-tap-l">
                      <button type="button" data-act="tapmode" data-v="play" aria-pressed="true" class="is-on">Play</button>
                      <button type="button" data-act="tapmode" data-v="preview" aria-pressed="false" title="Preview for ${PREVIEW_SECONDS} seconds">Preview</button>
                    </div>
                  </div>
                </div>
                <div class="ll-rail" data-r="chips" role="group" aria-label="Filters"></div>
                <div class="ll-unlock-wrap" data-r="unlocked" hidden></div>
                <div class="ll-themes" data-r="themes" hidden></div>
                <div data-r="grid"></div>
                <div data-r="gridFoot"></div>
              </div>
            </div>

            <div class="ll-pane" data-pane="studio" hidden>
              <div class="ll-editing" data-r="editing" hidden></div>
              <div data-sub="ideas">
              <section class="ll-section ll-quick" aria-label="Quick start">
                <div class="ll-section-head"><h3>Start here</h3></div>
                <button type="button" class="ll-surprise" data-act="surprise" data-r="surprise" aria-busy="false">
                  <span class="ll-surprise-ic">${icon("sparkle", 24)}</span>
                  <span class="ll-surprise-tx"><b>Surprise me</b><small data-r="surpriseSub">A fresh look that goes together</small></span>
                </button>
                <div class="ll-ask"><input type="text" data-r="ask" maxlength="200" aria-label="Describe a mood" placeholder="Describe a mood, like rainy Sunday" enterkeyhint="go" autocomplete="off"><button type="button" class="ll-ask-go" data-act="ask" data-r="askBtn" aria-label="Make it">${icon("sparkle", 20)}</button></div>
                <p class="ll-note" data-r="aiNote" hidden>The AI assistant is not connected yet. Words like ocean, party or cozy still pick a ready-made palette.</p>
                <div class="ll-rail" data-r="ideasRail" role="group" aria-label="Ideas for now"></div>
                <button type="button" class="ll-btn wide" data-act="photo" data-r="photoBtn">${icon("image", 18)}Colours from a photo</button>
                <input type="file" accept="image/*" hidden data-r="photo">
                <div class="ll-draft" data-r="draft" hidden>
                  <div class="ll-draft-top"><span class="ll-draft-sw" data-r="draftSw"></span><span class="ll-draft-tx"><span class="ll-draft-h"><b data-r="draftTitle"></b><span class="ll-made" data-r="draftTag"></span></span><small data-r="draftNote"></small></span></div>
                  <div class="ll-save" data-r="draftSaveRow"><input type="text" data-r="draftName" placeholder="Name your look" aria-label="Look name" maxlength="40" autocomplete="off" enterkeyhint="done"><button type="button" class="ll-btn primary" data-act="draft-save">${icon("bookmark", 18)}Save</button></div>
                  <div class="ll-draft-row"><button type="button" class="ll-btn" data-act="again" data-r="again">${icon("refresh", 16)}Try another</button><button type="button" class="ll-btn ghost" data-act="draft-undo" data-r="draftUndo">${icon("history", 16)}Undo</button></div>
                </div>
              </section>
              </div>
              <div data-sub="colours">
              ${
                M.zones
                  ? `<section class="ll-section">
                <div class="ll-layers" role="tablist" aria-label="Lamp layer" data-r="layers">${layerTabs}</div>
                <div class="ll-layer-bar" data-r="layerBar"></div>
              </section>`
                  : ""
              }
              <section class="ll-section" data-r="panelLight" hidden>
                <div class="ll-section-head ll-sr" ><h3 data-r="panelLightTitle">Colour</h3></div>
                <div data-r="lBriSlot"></div>
                <div data-r="lPickSlot"></div>
                <div data-r="lSpeedSlot"></div>
              </section>
              <div class="ll-pane" data-r="panelSeg" style="gap:18px">
                <section class="ll-section">
                  ${M.zones ? "" : `<div class="ll-section-head"><h3>${M.segLabel}</h3><span class="ll-last" title="The lamp cannot report segment colours">${icon("history", 14)}Last set</span></div>`}
                  <p class="ll-note" data-r="segHelp"></p>
                  <div class="ll-strip-wrap">
                    <div class="ll-strip" data-r="strip" style="--cols:${n <= 8 ? n : Math.ceil(n / 2)}">${cells}</div>
                    ${this._model === "h6072" ? '<div class="ll-strip-ends"><span>Top</span><span>Bottom</span></div>' : ""}
                  </div>
                  <div class="ll-rail" role="group" aria-label="Quick selection">${quick}</div>
                  <div data-r="gradRow" hidden></div>
                </section>
                <section class="ll-section" data-r="segColor">
                  <div class="ll-section-head"><h3 data-r="segTitle">Colour</h3></div>
                  <div data-r="segBriSlot"></div>
                  <div data-r="segPickSlot"></div>
                </section>
                <section class="ll-section">
                  <div class="ll-section-head"><h3>Ready-made colours</h3></div>
                  <div class="ll-switch" role="group" aria-label="How colours are spread">
                    <button type="button" data-act="grad-mode" data-mode="blend" class="is-on" aria-pressed="true">Blend</button>
                    <button type="button" data-act="grad-mode" data-mode="steps" aria-pressed="false">Steps</button>
                  </div>
                  <p class="ll-note" data-r="palNote"></p>
                  <div class="ll-palettes">${pals}</div>
                  <p class="ll-subhead" data-r="ideasHead">Ideas from your colour</p>
                  <div class="ll-ideas" data-r="ideas"></div>
                  <div class="ll-tools" role="group" aria-label="Rearrange colours">
                    <button type="button" class="ll-btn sm" data-act="reverse">${icon("flip", 16)}Reverse</button>
                    <button type="button" class="ll-btn sm" data-act="shift">${icon("rotate", 16)}Shift by one</button>
                  </div>
                </section>
              </div>
              <div class="ll-hd-pane" data-r="panelHd" hidden>
                <section class="ll-section">
                  <div class="ll-section-head"><h3>132-LED light bar</h3><span class="ll-last ll-hd-count" data-r="hdCount"></span></div>
                  <p class="ll-note" data-r="hdHelp">Drag handles to blend. Tap the bar to add a stop.</p>
                  <div class="ll-gbar-wrap">
                    <div class="ll-gbar" data-r="hdBar">
                      <div class="ll-gbar-stops" data-r="hdStops"></div>
                    </div>
                    <div class="ll-gbar-ends">${this._config.segment_order === "bottom" ? "<span>Bottom</span><span>Top</span>" : "<span>Top</span><span>Bottom</span>"}</div>
                  </div>
                  <div class="ll-hd-util">
                    <div class="ll-switch ll-hd-blend" role="group" aria-label="Blend mode">
                      <button type="button" data-act="hd-smooth" data-v="1" class="is-on" aria-pressed="true">Smooth</button>
                      <button type="button" data-act="hd-smooth" data-v="0" aria-pressed="false">Crisp</button>
                    </div>
                    <div class="ll-hd-actions" role="group" aria-label="Stop actions">
                      <button type="button" class="ll-hd-ibtn" data-act="hd-reverse" title="Reverse stops" aria-label="Reverse stops">${icon("flip", 18)}</button>
                      <button type="button" class="ll-hd-ibtn" data-act="hd-space" title="Evenly space stops" aria-label="Evenly space stops">${icon("distribute", 18)}</button>
                      <button type="button" class="ll-hd-ibtn danger" data-act="hd-remove" data-r="hdRemove" title="Remove selected stop" aria-label="Remove selected stop">${icon("trash", 18)}</button>
                    </div>
                  </div>
                </section>
                <section class="ll-section">
                  <div class="ll-section-head"><h3 data-r="hdColorTitle">Selected stop</h3></div>
                  <div data-r="hdBriSlot"></div>
                  <div data-r="hdPickSlot"></div>
                </section>
                <section class="ll-section">
                  <div class="ll-section-head"><h3>Ready-made colours</h3></div>
                  <div class="ll-palettes">${GRADIENTS.map((g) => `<button type="button" class="ll-pal" data-act="hd-preset" data-name="${g.name}"><i style="--g:linear-gradient(to right,${g.stops.join(",")})"></i>${g.name}</button>`).join("")}</div>
                </section>
              </div>
              </div>
              <div data-sub="motion">
              <div class="ll-hd-pane" data-r="panelHdMotion" hidden>
                <section class="ll-section">
                  <div class="ll-section-head"><h3>Motion</h3></div>
                  <div class="ll-chips" data-r="hdMotionRail" role="group" aria-label="Motion">
                    ${HD_MOTIONS.map(([k, l]) => `<button type="button" class="ll-chip" data-act="hd-motion" data-v="${k}" aria-pressed="${k === "still"}">${l}</button>`).join("")}
                  </div>
                  <div class="ll-hd-mic-note" data-r="hdMicNote" role="status" hidden>
                    <span>Hardware mic is off</span>
                    <button type="button" class="ll-btn sm" data-act="hd-mic-on">Turn mic on</button>
                  </div>
                  <div data-r="hdSpeedSlot" hidden></div>
                </section>
                <section class="ll-section">
                  <div class="ll-section-head"><h3>White blend</h3></div>
                  <div class="ll-hd-white-grid">
                    <div data-r="hdWarmSlot"></div>
                    <div data-r="hdColdSlot"></div>
                  </div>
                </section>
              </div>
              ${
                M.zones
                  ? `<div class="ll-upl-stream" data-r="panelUplStream" hidden>
                <section class="ll-section">
                  <div class="ll-section-head"><h3>Motion</h3></div>
                  <div class="ll-chips" data-r="uplMotionRail" role="group" aria-label="Motion">
                    ${HD_MOTIONS.map(([k, l]) => `<button type="button" class="ll-chip" data-act="upl-motion" data-v="${k}" aria-pressed="${k === "still"}">${l}</button>`).join("")}
                  </div>
                  <div class="ll-hd-mic-note" data-r="uplMicNote" role="status" hidden>
                    <span>Hardware mic is off</span>
                    <button type="button" class="ll-btn sm" data-act="hd-mic-on">Turn mic on</button>
                  </div>
                  <div data-r="uplSpeedSlot" hidden></div>
                </section>
                <section class="ll-section">
                  <div class="ll-section-head"><h3>White blend</h3></div>
                  <div class="ll-hd-white-grid">
                    <div class="ll-upl-wb-group">
                      <p class="ll-subhead">Ripple projector white</p>
                      <div data-r="uplRipWarmSlot"></div>
                      <div data-r="uplRipColdSlot"></div>
                    </div>
                    <div class="ll-upl-wb-group">
                      <p class="ll-subhead">Bottom downlight white</p>
                      <div data-r="uplBotWarmSlot"></div>
                      <div data-r="uplBotColdSlot"></div>
                    </div>
                  </div>
                </section>
              </div>`
                  : ""
              }
              <section class="ll-section" data-r="motorSec" hidden><div data-r="motorStudioSlot"></div></section>
              </div>
              <div data-sub="rooms">
              <section class="ll-section ll-sync-sec" data-r="syncPanel" hidden>
                <div class="ll-section-head"><h3>Sync rooms</h3><span class="ll-last ll-hd-count" data-r="syncBadge" hidden></span></div>
                <p class="ll-note">Pick the other lamps to copy this lamp's lights and motion to. They follow live until you stop the sync.</p>
                <div class="ll-sync-chips" data-r="syncSiblings" role="group" aria-label="Rooms to sync"></div>
                <div class="ll-sync-opts" data-r="syncOpts" hidden>
                  <div class="ll-switch ll-sync-modes" data-r="syncModes" role="group" aria-label="Sync mode">
                    ${SYNC_MODES.map(([k, l], idx) => `<button type="button" data-act="sync-mode" data-v="${k}" class="${idx === 0 ? "is-on" : ""}" aria-pressed="${idx === 0 ? "true" : "false"}">${l}</button>`).join("")}
                  </div>
                  <div class="ll-sync-mic" data-r="syncMicRow" hidden>
                    <p class="ll-subhead">Mic source</p>
                    <div class="ll-sync-chips" data-r="syncMicRail" role="group" aria-label="Mic source"></div>
                  </div>
                  <div class="ll-sync-foot" data-r="syncFoot" hidden>
                    <span class="ll-note">Live across synced rooms</span>
                    <button type="button" class="ll-btn sm" data-act="sync-stop">Stop sync</button>
                  </div>
                </div>
              </section>
              </div>
            </div>

            <div class="ll-pane" data-pane="music" hidden>
              <section class="ll-section" data-r="musicBody"></section>
              <section class="ll-section" data-r="musicMic" hidden></section>
            </div>
            <div class="ll-pane" data-pane="settings" hidden>
              <div class="ll-rows" data-r="rtBody"></div>
            </div>
            </div>
            <footer class="ll-ws-foot" data-r="wsFoot" hidden>
              <button type="button" class="ll-btn primary wide" data-act="save-changes" data-r="saveChanges" hidden></button>
              <p class="ll-foot-note" data-r="saveNote" id="ll-save-note" hidden></p>
              <div class="ll-save">
                <input type="text" data-r="lookName" placeholder="Name your look" aria-label="Look name" aria-describedby="ll-save-note" maxlength="40" autocomplete="off" enterkeyhint="done">
                <button type="button" class="ll-btn primary" data-act="save-look" data-r="saveBtn">${icon("bookmark", 18)}Save look</button>
              </div>
            </footer>
          </div>
          <div class="ll-pv-wrap" data-r="wsPv" hidden></div>
          <div class="ll-toast-wrap" data-r="wsToast"></div>
        </div>
      </dialog>
      <div data-r="sheet" hidden></div>
      <div class="ll-toast-wrap" data-r="toast"></div>
    </ha-card>`;

    const root = this.shadowRoot;
    const q = (s) => root.querySelector(s);
    this._r = {
      name: q('[data-r="name"]'),
      sub: q('[data-r="sub"]'),
      power: q('[data-r="power"]'),
      stage: q('[data-r="stage"]'),
      art: q(".ll-art"),
      chipL: q('[data-r="chipL"]'),
      chipR: q('[data-r="chipR"]'),
      ringBar: q('[data-r="ringBar"]'),
      ringHint: q('[data-r="ringHint"]'),
      offline: q('[data-r="offline"]'),
      dks: [...root.querySelectorAll(".ll-dk")],
      panes: [...root.querySelectorAll(".ll-ws .ll-pane[data-pane]")],
      ws: q('[data-r="ws"]'),
      wsWin: q('[data-r="wsWin"]'),
      wsStage: q('[data-r="wsStage"]'),
      wsTitle: q('[data-r="wsTitle"]'),
      wsLamp: q('[data-r="wsLamp"]'),
      wsBody: q('[data-r="wsBody"]'),
      wsFoot: q('[data-r="wsFoot"]'),
      subTabs: q('[data-r="subTabs"]'),
      stageSlot: q('[data-r="stageSlot"]'),
      adjust: q('[data-r="adjust"]'),
      adjustIn: q('[data-r="adjustIn"]'),
      offer: q('[data-r="offer"]'),
      colRow: q('[data-r="colRow"]'),
      dock: q('[data-r="dock"]'),
      tapMode: q('[data-r="tapMode"]'),
      panelHdMotion: q('[data-r="panelHdMotion"]'),
      motorSec: q('[data-r="motorSec"]'),
      musicMic: q('[data-r="musicMic"]'),
      zones: q('[data-r="zones"]'),
      layersLast: q('[data-r="layersLast"]'),
      target: q('[data-r="target"]'),
      palSrc: q('[data-r="palSrc"]'),
      qRail: q('[data-r="qRail"]'),
      strip: q('[data-r="strip"]'),
      segHelp: q('[data-r="segHelp"]'),
      segTitle: q('[data-r="segTitle"]'),
      palNote: q('[data-r="palNote"]'),
      ideas: q('[data-r="ideas"]'),
      ideasHead: q('[data-r="ideasHead"]'),
      editing: q('[data-r="editing"]'),
      layers: q('[data-r="layers"]'),
      layerBar: q('[data-r="layerBar"]'),
      panelLight: q('[data-r="panelLight"]'),
      panelLightTitle: q('[data-r="panelLightTitle"]'),
      panelSeg: q('[data-r="panelSeg"]'),
      panelHd: q('[data-r="panelHd"]'),
      panelUplStream: q('[data-r="panelUplStream"]'),
      syncPanel: q('[data-r="syncPanel"]'),
      syncBadge: q('[data-r="syncBadge"]'),
      syncSiblings: q('[data-r="syncSiblings"]'),
      syncOpts: q('[data-r="syncOpts"]'),
      syncModes: q('[data-r="syncModes"]'),
      syncMicRow: q('[data-r="syncMicRow"]'),
      syncMicRail: q('[data-r="syncMicRail"]'),
      syncFoot: q('[data-r="syncFoot"]'),
      uplMotionRail: q('[data-r="uplMotionRail"]'),
      uplMicNote: q('[data-r="uplMicNote"]'),
      uplSpeedSlot: q('[data-r="uplSpeedSlot"]'),
      hdBar: q('[data-r="hdBar"]'),
      hdStops: q('[data-r="hdStops"]'),
      hdCount: q('[data-r="hdCount"]'),
      hdHelp: q('[data-r="hdHelp"]'),
      hdRemove: q('[data-r="hdRemove"]'),
      hdColorTitle: q('[data-r="hdColorTitle"]'),
      hdMotionRail: q('[data-r="hdMotionRail"]'),
      hdMicNote: q('[data-r="hdMicNote"]'),
      hdSpeedSlot: q('[data-r="hdSpeedSlot"]'),
      hdInd: q('[data-r="hdInd"]'),
      lyraGrad: q("#llLine"),
      lyraFloor: q(".ll-lyra-floor"),
      gradRow: q('[data-r="gradRow"]'),
      rtBody: q('[data-r="rtBody"]'),
      saveNote: q('[data-r="saveNote"]'),
      saveChanges: q('[data-r="saveChanges"]'),
      saveBtn: q('[data-r="saveBtn"]'),
      lookName: q('[data-r="lookName"]'),
      q: q('[data-r="q"]'),
      qclear: q('[data-act="qclear"]'),
      chips: q('[data-r="chips"]'),
      grid: q('[data-r="grid"]'),
      gridFoot: q('[data-r="gridFoot"]'),
      srcBtns: [...root.querySelectorAll("[data-src]")],
      sheet: q('[data-r="sheet"]'),
      toast: q('[data-r="toast"]'),
      dockPv: q('[data-r="dockPv"]'),
      wsPv: q('[data-r="wsPv"]'),
      wsToast: q('[data-r="wsToast"]'),
      draftSaveRow: q('[data-r="draftSaveRow"]'),
      draftUndo: q('[data-r="draftUndo"]'),
      musicBody: q('[data-r="musicBody"]'),
      unlocked: q('[data-r="unlocked"]'),
      themes: q('[data-r="themes"]'),
      searchRow: q(".ll-search"),
      surprise: q('[data-r="surprise"]'),
      surpriseSub: q('[data-r="surpriseSub"]'),
      ask: q('[data-r="ask"]'),
      askBtn: q('[data-r="askBtn"]'),
      aiNote: q('[data-r="aiNote"]'),
      ideasRail: q('[data-r="ideasRail"]'),
      photoBtn: q('[data-r="photoBtn"]'),
      photo: q('[data-r="photo"]'),
      draft: q('[data-r="draft"]'),
      draftSw: q('[data-r="draftSw"]'),
      draftTitle: q('[data-r="draftTitle"]'),
      draftTag: q('[data-r="draftTag"]'),
      draftNote: q('[data-r="draftNote"]'),
      draftName: q('[data-r="draftName"]'),
      again: q('[data-r="again"]'),
    };

    // Light card: whole lamp or one zone. The fat bar names what it changes.
    this._briLight = makeSlider({
      label: "Brightness",
      min: 1,
      max: 100,
      fat: true,
      format: (v) => this._briText(v),
      onInput: (v) => this._setBrightness(v),
      onChange: (v) => this._setBrightness(v),
    });
    this._pickLight = makePicker(
      {
        color: (rgb) => this._setColour(rgb, null),
        white: (k) => this._setColour(null, k),
      },
      { swatches: false }
    );
    q('[data-r="briSlot"]').appendChild(this._briLight.el);
    q('[data-r="pickSlot"]').appendChild(this._pickLight.el);

    const speedSlider = () =>
      makeSlider({
        label: "Ripple speed",
        min: 0,
        max: 100,
        format: (v) => (v <= 0 ? "Stopped" : `${Math.round(v)}%`),
        onInput: (v) => this._setSpeed(v),
        onChange: (v) => this._setSpeed(v),
      });
    if (M.zones) {
      this._speed = speedSlider();
      q('[data-r="speedSlot"]').appendChild(this._speed.el);
      this._speedStudio = speedSlider();
      q('[data-r="lSpeedSlot"]').appendChild(this._speedStudio.el);
      this._motorLight = makeMotorControl({ change: (m, flush) => this._setMotor(m, flush) });
      this._motorStudio = makeMotorControl({ change: (m, flush) => this._setMotor(m, flush) });
      q('[data-r="motorLightSlot"]')?.appendChild(this._motorLight.el);
      q('[data-r="motorStudioSlot"]')?.appendChild(this._motorStudio.el);
      this._uplSpeed = makeSlider({
        label: "Speed",
        min: 1,
        max: 100,
        ms: 80,
        format: (v) => `${Math.round(v)}%`,
        onInput: (v) => this._uplSetField("speed", Math.round(clamp(v, 1, 100)), false),
        onChange: (v) => this._uplSetField("speed", Math.round(clamp(v, 1, 100)), true),
      });
      this._uplRipWarm = makeSlider({
        label: "Warm white",
        min: 0,
        max: 100,
        ms: 80,
        format: (v) => `${Math.round(v)}%`,
        onInput: (v) => this._uplSetField("ripple_warm_white", Math.round(clamp(v, 0, 100)), false),
        onChange: (v) => this._uplSetField("ripple_warm_white", Math.round(clamp(v, 0, 100)), true),
      });
      this._uplRipCold = makeSlider({
        label: "Cool white",
        min: 0,
        max: 100,
        ms: 80,
        format: (v) => `${Math.round(v)}%`,
        onInput: (v) => this._uplSetField("ripple_cold_white", Math.round(clamp(v, 0, 100)), false),
        onChange: (v) => this._uplSetField("ripple_cold_white", Math.round(clamp(v, 0, 100)), true),
      });
      this._uplBotWarm = makeSlider({
        label: "Warm white",
        min: 0,
        max: 100,
        ms: 80,
        format: (v) => `${Math.round(v)}%`,
        onInput: (v) => this._uplSetField("warm_white", Math.round(clamp(v, 0, 100)), false),
        onChange: (v) => this._uplSetField("warm_white", Math.round(clamp(v, 0, 100)), true),
      });
      this._uplBotCold = makeSlider({
        label: "Cool white",
        min: 0,
        max: 100,
        ms: 80,
        format: (v) => `${Math.round(v)}%`,
        onInput: (v) => this._uplSetField("cold_white", Math.round(clamp(v, 0, 100)), false),
        onChange: (v) => this._uplSetField("cold_white", Math.round(clamp(v, 0, 100)), true),
      });
      q('[data-r="uplSpeedSlot"]')?.appendChild(this._uplSpeed.el);
      q('[data-r="uplRipWarmSlot"]')?.appendChild(this._uplRipWarm.el);
      q('[data-r="uplRipColdSlot"]')?.appendChild(this._uplRipCold.el);
      q('[data-r="uplBotWarmSlot"]')?.appendChild(this._uplBotWarm.el);
      q('[data-r="uplBotColdSlot"]')?.appendChild(this._uplBotCold.el);
    } else {
      this._speed = null;
      this._speedStudio = null;
      this._motorLight = null;
      this._motorStudio = null;
      this._uplSpeed = null;
      this._uplRipWarm = null;
      this._uplRipCold = null;
      this._uplBotWarm = null;
      this._uplBotCold = null;
    }

    // Studio: ripple or bottom layer.
    this._briLayer = makeSlider({
      label: "Brightness",
      min: 1,
      max: 100,
      format: (v) => `${Math.round(v)}%`,
      onInput: (v) => this._layerBrightness(v),
      onChange: (v) => this._layerBrightness(v),
    });
    this._pickLayer = makePicker({
      color: (rgb) => this._layerColour(rgb, null),
      white: (k) => this._layerColour(null, k),
    });
    q('[data-r="lBriSlot"]').appendChild(this._briLayer.el);
    q('[data-r="lPickSlot"]').appendChild(this._pickLayer.el);

    // Studio: segments.
    this._briSeg = makeSlider({
      label: "Brightness",
      min: 1,
      max: 100,
      format: (v) => `${Math.round(v)}%`,
      onInput: (v) => this._segBrightness(v),
      onChange: (v) => this._segBrightness(v),
    });
    this._pickSeg = makePicker({
      color: (rgb) => this._segColour(rgb, null),
      white: (k) => this._segColour(null, k),
    });
    q('[data-r="segBriSlot"]').appendChild(this._briSeg.el);
    q('[data-r="segPickSlot"]').appendChild(this._pickSeg.el);

    // Studio: 132-LED HD controls (patched H6072 only; hidden on stock lamps).
    this._briHd = makeSlider({
      label: "Brightness",
      min: 1,
      max: 100,
      ms: 80,
      format: (v) => `${Math.round(v)}%`,
      onInput: (v) => this._hdSetBrightness(v, false),
      onChange: (v) => this._hdSetBrightness(v, true),
    });
    this._pickHd = makePicker({
      color: (rgb) => this._hdSetStopColor(rgb),
      white: (k) => this._hdSetStopColor(kelvinToRgb(k)),
    });
    this._hdSpeed = makeSlider({
      label: "Speed",
      min: 1,
      max: 100,
      ms: 80,
      format: (v) => `${Math.round(v)}%`,
      onInput: (v) => this._hdSetField("speed", Math.round(clamp(v, 1, 100)), false),
      onChange: (v) => this._hdSetField("speed", Math.round(clamp(v, 1, 100)), true),
    });
    this._hdWarm = makeSlider({
      label: "Warm white",
      min: 0,
      max: 100,
      ms: 80,
      format: (v) => `${Math.round(v)}%`,
      onInput: (v) => this._hdSetField("warm_white", Math.round(clamp(v, 0, 100)), false),
      onChange: (v) => this._hdSetField("warm_white", Math.round(clamp(v, 0, 100)), true),
    });
    this._hdCold = makeSlider({
      label: "Cool white",
      min: 0,
      max: 100,
      ms: 80,
      format: (v) => `${Math.round(v)}%`,
      onInput: (v) => this._hdSetField("cold_white", Math.round(clamp(v, 0, 100)), false),
      onChange: (v) => this._hdSetField("cold_white", Math.round(clamp(v, 0, 100)), true),
    });
    q('[data-r="hdBriSlot"]').appendChild(this._briHd.el);
    q('[data-r="hdPickSlot"]').appendChild(this._pickHd.el);
    q('[data-r="hdSpeedSlot"]').appendChild(this._hdSpeed.el);
    q('[data-r="hdWarmSlot"]').appendChild(this._hdWarm.el);
    q('[data-r="hdColdSlot"]').appendChild(this._hdCold.el);
    this._bindHdBar(this._r.hdBar);

    // Events (the ones on the shadow root itself are bound once, in _bindRoot).
    this._r.q.addEventListener("input", () => {
      this._ui.q = this._r.q.value;
      this._ui.limit = SCENE_CHUNK;
      if (this._ui.src === "palettes") this._queuePalettes();
      else this._updateExplore(this._v, true);
    });
    this._r.wsBody.addEventListener("scroll", () => this._moreCheck(true), { passive: true });
    this._r.lookName.addEventListener("focus", () => this._updateSave());
    this._r.lookName.addEventListener("blur", () => this._updateSave());
    this._r.lookName.addEventListener("input", () => {
      this._ui.name = this._r.lookName.value;
      this._updateSave();
    });
    this._r.draftName.addEventListener("input", () => {
      this._ui.name = this._r.draftName.value;
      this._updateSave();
    });
    this._r.photo.addEventListener("change", () => this._photo(this._r.photo.files?.[0]));
    this._r.ws.addEventListener("cancel", (e) => {
      e.preventDefault();
      if (this._ui.sheet) return;
      if (this._ring) this._setRing(false);
      else this._closeWs();
    });
    this._r.subTabs.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      const tabs = [...this._r.subTabs.querySelectorAll('[role="tab"]')];
      const i = tabs.indexOf(e.target.closest('[role="tab"]'));
      if (i < 0) return;
      const next = tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
      this._setSub(next.dataset.sub);
      next.focus();
    });
    this._colRo = typeof ResizeObserver === "function" ? new ResizeObserver(() => this._fitColRow()) : null;
    this._colRo?.observe(this._r.colRow);
    this._rtShapeSig = "";
    this._r.rtBody.addEventListener("input", (e) => {
      const inp = e.target?.closest?.("[data-rt]");
      if (inp) this._onRoutineInput(inp, false);
    });
    this._r.rtBody.addEventListener("change", (e) => {
      const inp = e.target?.closest?.("[data-rt]");
      if (inp) this._onRoutineInput(inp, true);
    });
    this._built = true;
    this._ui.sig = "";
    this._musicSig = "";
    this._lastRefs = null;
    if (this._pv) this._pvPaint();
    this._observeStage();
  }

  _onKey(e) {
    if (e.key === "Escape" && this._ring && !this._ui.sheet) {
      e.preventDefault();
      this._setRing(false);
    }
    if (e.key === "Escape" && this._ui.sheet) this._closeSheet();
    if ((e.key === "Enter" || e.key === " ") && e.target.closest?.(".ll-art [data-act]")) {
      e.preventDefault();
      this._onClick(e);
    }
    if (e.key === "Enter" && e.target === this._r.lookName) {
      e.preventDefault();
      this._saveLook(false);
    }
    if (e.key === "Enter" && e.target === this._r.ask) {
      e.preventDefault();
      this._ask();
    }
    if (e.key === "Enter" && e.target === this._r.draftName) {
      e.preventDefault();
      this._saveLook(false);
    }
  }

  _zoneView(z, lampOn) {
    const sw = this._st(z.sw);
    const light = this._st(z.light);
    const a = light?.attributes || {};
    const real = sw ? sw.state === "on" : light?.state === "on";
    const opt = this._getOpt(`zone:${z.key}`, sw || light);
    const on = opt !== undefined ? opt : real;
    const mode = !z.rgb || a.color_mode === "color_temp" ? "white" : "color";
    const kelvin = kelvinOf(a) || 2700;
    const rgb = readRgbList(a.rgb_color) || (mode === "white" ? kelvinToRgb(kelvin) : [255, 180, 90]);
    const bri = a.brightness != null ? Math.round((Number(a.brightness) / 255) * 100) : 100;
    return { key: z.key, on, mode, kelvin, rgb, bri, display: mode === "white" ? kelvinToRgb(kelvin) : rgb, has: Boolean(sw || light), lamp: lampOn };
  }

  _view() {
    const main = this._st("primary");
    const conn = this._st("connected");
    const offline = !main || main.state === "unavailable" || conn?.state === "off";
    const a = main?.attributes || {};
    const optPower = this._getOpt("power", main);
    const realOn = main?.state === "on";
    const on = !offline && (optPower !== undefined ? optPower : realOn);
    const kelvin = kelvinOf(a) || 2700;
    const mode = a.color_mode === "color_temp" ? "white" : "color";
    const rgb = readRgbList(a.rgb_color) || kelvinToRgb(kelvin);
    const bri = a.brightness != null ? Math.round((Number(a.brightness) / 255) * 100) : on ? 100 : 0;
    const zones = {};
    if (MODELS[this._model].zones) for (const z of ZONES) zones[z.key] = this._zoneView(z, on);
    const sceneSt = this._st("scene");
    const optScene = this._getOpt("scene", sceneSt);
    const sceneRaw = optScene !== undefined ? optScene : sceneSt?.state;
    const scene = isUsable({ state: sceneRaw }) && !isNoneOption(sceneRaw) ? sceneRaw : "";
    const segSt = this._st(this._model === "h60b0" ? "lSide" : "primary");
    const rawCols = Array.isArray(segSt?.attributes?.segment_colors) ? segSt.attributes.segment_colors : [];
    const fallback = this._model === "h60b0" ? zones.side?.display || rgb : rgb;
    const cols = [];
    for (let i = 0; i < this._segN; i++) {
      const o = this._getOpt(`seg:${i}`, segSt);
      const real = readRgbList(rawCols[i]);
      const c = o || real;
      cols.push({ rgb: c || fallback, known: Boolean(c) });
    }
    const name = this._config.name || lampTitle(this._hass, this._map.primary, a.friendly_name) || MODELS[this._model].title;
    const isUpl = this._model === "h60b0";
    const isHd = Boolean(a.controller_patched && Number(a.controller_num_pixels) === 132);
    const isHdUpl = Boolean(isUpl && a.controller_patched && Number(a.controller_num_pixels) === 8);
    const activeStream = (isHd || isHdUpl) && a.active_stream && typeof a.active_stream === "object" ? a.active_stream : null;
    const micEnabled = Boolean(a.microphone_enabled);
    const liveZones = Boolean(isUpl && a.state_source === "esphome_push");
    const supportsMotor = Boolean(isHdUpl && a.supports_motor_control);
    const supportsPowerBudget = Boolean(isHdUpl && a.supports_power_budget);
    const mOpt = this._motorOpt && Date.now() < this._motorOpt.until ? this._motorOpt : null;
    const motorMode = supportsMotor
      ? mOpt
        ? mOpt.mode
        : typeof a.motor_mode === "string"
          ? a.motor_mode
          : "stock"
      : "stock";
    const motorFreq = supportsMotor
      ? mOpt
        ? mOpt.freq
        : (toNum(a.motor_freq_hz) ?? 0)
      : 0;
    const motorOscS = supportsMotor
      ? mOpt
        ? mOpt.oscS
        : clamp(Math.round(toNum(a.motor_osc_period_s) ?? 6), 3, 60)
      : 6;
    const motorDir = supportsMotor ? (toNum(a.motor_dir) ?? 0) : 0;
    const powerBudgetPct = supportsPowerBudget ? clamp(Math.round(toNum(a.power_budget_pct) ?? 100), 100, 150) : 100;
    const lastButtonEvent = isHdUpl && a.last_button_event && typeof a.last_button_event === "object" ? a.last_button_event : null;
    return {
      main,
      offline,
      on,
      bri,
      kelvin,
      mode,
      rgb,
      zones,
      scene,
      cols,
      fallback,
      name,
      isUpl,
      isHd,
      isHdUpl,
      activeStream,
      micEnabled,
      liveZones,
      supportsMotor,
      supportsPowerBudget,
      motorMode,
      motorFreq,
      motorOscS,
      motorDir,
      powerBudgetPct,
      lastButtonEvent,
    };
  }

  // ----- update -----

  // ----- update -----

  _activeLook() {
    for (const [role, kind] of [["looks", "snap"], ["diy", "diy"]]) {
      const st = this._st(role);
      if (!st) continue;
      const o = this._getOpt(`look:${kind}`, st);
      const val = o !== undefined ? o : st.state;
      if (isUsable({ state: val }) && !isNoneOption(val)) return { kind, name: val };
    }
    return null;
  }

  _update() {
    if (MODELS[this._model].basic) {
      this._updateBasic();
      return;
    }
    const v = this._view();
    v.look = this._activeLook();
    this._v = v;
    // A stream that ended (stopped elsewhere, a scene, power off) takes the card's unsent gradient edits with it.
    const streaming = Boolean(v.activeStream);
    if (this._wasStreaming && !streaming && this._hd && !this._hdDragging) this._hd.dirty = false;
    this._wasStreaming = streaming;
    const r = this._r;
    r.name.textContent = v.name;
    let sub = "Off";
    let tone = "";
    if (v.offline) {
      sub = "Offline";
      tone = "warn";
    } else if (v.on) {
      sub = `On at ${v.bri}%`;
      if (v.scene) sub += `, scene ${v.scene}`;
      else if (v.look) sub += `, look ${v.look.name}`;
    }
    r.sub.textContent = sub;
    r.sub.dataset.tone = tone;
    r.power.setAttribute("aria-pressed", v.on ? "true" : "false");
    r.power.setAttribute("aria-label", v.on ? "Turn off" : "Turn on");
    r.power.disabled = v.offline;

    r.offline.innerHTML = v.offline
      ? `<div class="ll-offline">${icon("offline", 20)}<span>The lamp is not answering. Controls are paused until it is back.</span></div>`
      : "";
    this.shadowRoot.querySelectorAll(".ll-pane").forEach((p) => p.classList.toggle("ll-locked", v.offline));
    r.ws.parentElement.dataset.liveZones = v.liveZones ? "1" : "0";
    if (r.layersLast) r.layersLast.hidden = v.liveZones;

    this._pvSync();
    this._syncReconcileStream(v);
    this._paintStage(v);
    this._paintChips(v);
    this._paintWs();
    this._updateLight(v);
    this._rtState(v);
    this._updateQuickScenes(v);
    if (this._ws.open) this._updateWs(v, false);
    this._animSync();
  }

  // Dock, workspace title, sub-tabs and which pane shows. Cheap and signature-guarded; runs on every update.
  _paintWs() {
    const r = this._r;
    const v = this._v;
    const open = this._ws.open;
    const tab = this._tab;
    let shown = 0;
    for (const b of r.dks) {
      const k = b.dataset.tab;
      const gone = k === "music" && !this._hasMusic();
      b.hidden = gone;
      if (!gone) shown++;
      b.classList.toggle("is-open", open && tab === k);
      b.classList.toggle("is-live", Boolean(v && ((k === "music" && this._musicIsOn()) || (k === "studio" && (v.activeStream || this._sync.active)))));
    }
    r.dock.dataset.n = String(shown);
    this._micWatch();
    if (!open) return;
    r.wsTitle.textContent = { scenes: "Scenes", studio: "Create a look", music: "Music", settings: "Settings" }[tab];
    r.wsLamp.textContent = v?.name || "";
    for (const p of r.panes) p.hidden = p.dataset.pane !== tab;
    r.wsFoot.hidden = tab !== "studio";
    const subs = tab === "studio" ? this._subTabs(v) : [];
    if (tab === "studio" && !subs.some(([k]) => k === this._ws.sub)) this._ws.sub = "ideas";
    const sig = `${tab}|${this._ws.sub}|${subs.map(([k]) => k).join(",")}`;
    if (r.subTabs.dataset.sig !== sig) {
      r.subTabs.dataset.sig = sig;
      r.subTabs.hidden = tab !== "studio";
      r.subTabs.innerHTML = subs
        .map(([k, l]) => `<button type="button" role="tab" class="ll-subtab" data-act="sub" data-sub="${k}" aria-selected="${k === this._ws.sub}" tabindex="${k === this._ws.sub ? 0 : -1}">${l}</button>`)
        .join("");
      for (const s of r.wsBody.querySelectorAll("[data-sub]")) s.hidden = s.dataset.sub !== this._ws.sub;
    }
    r.stage.dataset.tab = tab;
    // Lyra's numbers show over the drawing in Create > Colours on stock lamps; HD lamps use the continuous stop bar instead.
    r.art.classList.toggle("show-labels", tab === "studio" && this._ws.sub === "colours" && !MODELS[this._model].zones && !v?.isHd);
  }

  // The sub-tabs Create offers for this lamp: only those with something to show.
  _subTabs(v) {
    const M = MODELS[this._model];
    const out = [["ideas", "Ideas"], ["colours", "Colours"]];
    if (v && ((v.isHd && !M.zones) || v.isHdUpl || v.supportsMotor)) out.push(["motion", "Motion"]);
    if (v && (v.isHd || v.isHdUpl) && this._syncSiblings().length) out.push(["rooms", "Rooms"]);
    return out;
  }

  _setSub(sub) {
    if (this._ws.sub === sub) return;
    this._ws.sub = sub;
    if (sub !== "colours") this._setRing(false);
    this._paintWs();
    if (this._v) {
      this._updateStudio(this._v);
      this._paintLyraHdIndicator(this._v);
    }
    this._updateSave();
    this._r.wsBody.scrollTop = 0;
    this._scanRails();
  }

  // Only the open workspace is kept current. Opening one refreshes it (force).
  _updateWs(v, force) {
    switch (this._tab) {
      case "studio":
        this._updateStudio(v);
        break;
      case "scenes":
        this._updateExplore(v, force);
        break;
      case "music":
        this._updateMusic(v);
        this._renderRoutines(v);
        break;
      case "settings":
        this._renderRoutines(v);
        break;
    }
  }

  _paintChips(v) {
    const r = this._r;
    const clear = (kind) => `<button type="button" data-act="clear-effect" data-kind="${kind}" aria-label="Stop">${icon("close", 16)}</button>`;
    let html = "";
    if (v.offline) html = `<div class="ll-chip-stage is-bad">${icon("offline", 16)}<span>Offline</span></div>`;
    else if (v.on && v.scene) html = `<div class="ll-chip-stage"><i class="ll-live"></i><span>Scene: ${esc(v.scene)}</span>${clear("scene")}</div>`;
    else if (v.on && v.look) html = `<div class="ll-chip-stage"><i class="ll-live"></i><span>Look: ${esc(v.look.name)}</span>${clear(v.look.kind)}</div>`;
    else if (v.on && (v.isHd || v.isHdUpl) && v.activeStream) {
      const m = normHdMotion(v.activeStream.motion);
      const label = HD_MOTION_LABELS[m] || "Still";
      const prefix = v.isHdUpl ? "3-zone stream" : "132-LED";
      html = `<div class="ll-chip-stage"><i class="ll-live"></i><span>${prefix}: ${esc(label)}</span>${clear("stream")}</div>`;
    } else if (v.on && this._tab === "studio") html = `<div class="ll-chip-stage"><i class="ll-live"></i><span>Live on the lamp</span></div>`;
    if (r.chipL.dataset.h !== html) {
      r.chipL.dataset.h = html;
      r.chipL.innerHTML = html;
    }
  }

  _restoreLyraStockGrad() {
    if (!this._lyraHdMode || this._model !== "h6072") return;
    this._lyraHdMode = false;
    const grad = this._r.lyraGrad;
    const n = this._segN;
    const order = this._config.segment_order;
    if (grad) {
      let stops = "";
      for (let pos = 0; pos < n; pos++) {
        const i = order === "top" ? pos : n - 1 - pos;
        stops += `<stop offset="${(((pos + 0.5) / n) * 100).toFixed(2)}%" style="stop-color:var(--c${i})"/>`;
      }
      grad.innerHTML = stops;
    }
    const floorSeg = order === "top" ? n - 1 : 0;
    if (this._r.lyraFloor) this._r.lyraFloor.style.fill = `var(--c${floorSeg})`;
  }

  // Paint `<linearGradient id="llLine">` with continuous multi-stop SVG stops (or crisp band stops).
  // `entries`: [{off: 0..1 (top=0, bottom=1), color: [r,g,b]}].
  _paintLyraHdEntries(entries) {
    const grad = this._r.lyraGrad;
    if (!grad || !entries.length) return;
    this._lyraHdMode = true;
    const inv = this._config.segment_order === "bottom";
    const mapped = inv
      ? entries.map((e) => ({ off: 1 - e.off, color: e.color })).reverse()
      : entries;
    const ns = "http://www.w3.org/2000/svg";
    let nodes = grad.children;
    if (nodes.length !== mapped.length) {
      const frag = document.createDocumentFragment();
      for (let i = 0; i < mapped.length; i++) frag.appendChild(document.createElementNS(ns, "stop"));
      grad.replaceChildren(frag);
      nodes = grad.children;
    }
    for (let i = 0; i < mapped.length; i++) {
      const st = nodes[i];
      const off = `${(clamp(mapped[i].off, 0, 1) * 100).toFixed(2)}%`;
      const col = cssRgb(mapped[i].color);
      if (st.getAttribute("offset") !== off) st.setAttribute("offset", off);
      if (st.style.stopColor !== col) st.style.stopColor = col;
    }
    const bottomColor = cssRgb(mapped[mapped.length - 1].color);
    if (this._r.lyraFloor && this._r.lyraFloor.style.fill !== bottomColor) {
      this._r.lyraFloor.style.fill = bottomColor;
    }
  }

  _paintLyraWhiteWash(warm, cold, st, lit) {
    const art = this._r.art;
    const wash = lit ? hdWhiteBlendWash(warm, cold, MODELS[this._model].kelvin) : null;
    if (!wash) {
      art.style.setProperty("--wb-col", "transparent");
      art.style.setProperty("--wb-op", "0");
      return null;
    }
    art.style.setProperty("--wb-col", cssRgb(wash.rgb));
    art.style.setProperty("--wb-op", (0.28 * wash.strength * st).toFixed(3));
    return wash;
  }

  _paintLyraHdIndicator(v) {
    const ind = this._r.hdInd;
    if (!ind) return;
    const show = Boolean(v.isHd && this._model === "h6072" && this._tab === "studio" && this._ws.sub === "colours" && this._hd?.stops?.length);
    ind.hidden = !show;
    if (!show) return;
    const sel = this._hd.stops.find((s) => s.id === this._hd.selectedId) || this._hd.stops[0];
    const t = this._config.segment_order === "bottom" ? 1 - sel.pos : sel.pos;
    const y = (30 + clamp(t, 0, 1) * (352 - 30)).toFixed(1);
    const line = ind.querySelector("line");
    const dot = ind.querySelector("circle");
    if (line) {
      line.setAttribute("y1", y);
      line.setAttribute("y2", y);
    }
    if (dot) dot.setAttribute("cy", y);
    ind.style.setProperty("--hd-ind-col", cssRgb(sel.color));
  }

  _paintStage(v) {
    const r = this._r;
    const art = r.art;
    this._paintArtView();
    const lit = v.on || this._pvActive();
    art.dataset.lit = lit ? "1" : "0";
    art.classList.toggle("is-off-hw", v.offline);
    art.classList.toggle("is-scene", Boolean(v.scene) && lit && !this._anim?.data);
    const set = (k, val) => art.style.setProperty(k, val);
    let glowA = "transparent";
    let glowB = "transparent";
    if (this._model === "h6072") {
      const st = glowStrength(v.bri);
      v.cols.forEach((c, i) => set(`--c${i}`, cssRgb(c.rgb)));
      set("--bar-op", lit ? String(st) : "1");
      set("--aura", lit ? String(0.6 * st) : "0");
      const hdSrc = v.isHd
        ? this._hdDragging || (this._tab === "studio" && this._hd && (this._hd.dirty || v.activeStream))
          ? this._hd
          : v.activeStream
        : null;
      const animHd = Boolean(v.isHd && !this._hdDragging && this._anim?.data?.frames?.[0]?.length > 8);
      if (hdSrc && !animHd) {
        const stops = (Array.isArray(hdSrc.stops) ? hdSrc.stops : [])
          .map((s, idx) => ({ id: s.id ?? idx, pos: clamp(Number(s.pos) || 0, 0, 1), color: readRgbList(s.color) || v.rgb }))
          .filter(Boolean);
        if (stops.length) {
          this._paintLyraHdEntries(hdGradientEntries(stops, hdSrc.smooth !== false));
          const wash = this._paintLyraWhiteWash(hdSrc.warm_white, hdSrc.cold_white, st, lit);
          if (lit) {
            const avg = [0, 1, 2].map((k) => Math.round(stops.reduce((acc, s) => acc + s.color[k], 0) / stops.length));
            const top = wash ? mixRgb(avg, wash.rgb, clamp(wash.strength * 0.45, 0, 0.55)) : avg;
            glowA = cssRgb(top, clamp(0.28 * st + (wash ? 0.06 * wash.strength * st : 0), 0, 0.38));
            glowB = cssRgb(top, clamp(0.32 * st + (wash ? 0.06 * wash.strength * st : 0), 0, 0.4));
          }
        } else {
          this._restoreLyraStockGrad();
          this._paintLyraWhiteWash(0, 0, st, false);
        }
      } else if (!animHd) {
        this._restoreLyraStockGrad();
        this._paintLyraWhiteWash(0, 0, st, false);
        if (lit) {
          const avg = [0, 1, 2].map((k) => Math.round(v.cols.reduce((s, c) => s + c.rgb[k], 0) / v.cols.length));
          glowA = cssRgb(avg, 0.3 * st);
          glowB = cssRgb(avg, 0.34 * st);
        }
      }
      this._paintLyraHdIndicator(v);
    } else {
      const zr = v.zones.ripple;
      const zs = v.zones.side;
      const zb = v.zones.bottom;
      const uplSrc = this._uplStreamSource(v);
      const uplStreamLit = Boolean(lit && uplSrc);
      const ringCols = this._uplRingCols(v);
      const ripWash = uplStreamLit ? hdWhiteBlendWash(uplSrc.ripple_warm_white, uplSrc.ripple_cold_white, MODELS[this._model].kelvin) : null;
      const ripColor = uplStreamLit && uplSrc.ripple_color ? uplSrc.ripple_color : zr.display;
      const ripBase = ripWash ? mixRgb(ripColor, ripWash.rgb, clamp(ripWash.strength * 0.5, 0, 0.6)) : ripColor;
      const ripOn = lit && (zr.on || uplStreamLit);
      const ripBri = uplStreamLit ? clamp(uplSrc.brightness ?? v.bri, 1, 100) : zr.bri;
      const [b, c] = rippleTriad(ripBase);
      set("--rip-a", cssRgb(ripBase));
      set("--rip-b", cssRgb(b));
      set("--rip-c", cssRgb(c));
      set("--rip-op", ripOn ? String(glowStrength(ripBri)) : "0");
      const speed = toNum(this._st("speed")?.state);
      const sp = speed === null ? 40 : speed;
      const customMotor = v.supportsMotor && v.motorMode !== "stock";
      const ripDur = customMotor
        ? (28 - 24.5 * clamp((v.motorFreq - 15) / (180 - 15), 0, 1)).toFixed(1)
        : (26 - (23 * clamp(sp, 0, 100)) / 100).toFixed(1);
      const ripStopped = customMotor ? v.motorFreq <= 0 : sp <= 0;
      set("--rip-dur", `${ripDur}s`);
      set("--rip-play", ripStopped || !ripOn || this._reduced ? "paused" : "running");
      ringCols.forEach((col, i) => set(`--c${i}`, cssRgb(col.rgb)));
      const sideOn = lit && (zs.on || uplStreamLit);
      const sideBri = uplStreamLit ? clamp(uplSrc.brightness ?? v.bri, 1, 100) : zs.bri;
      set("--side-op", sideOn ? String(glowStrength(sideBri)) : "0");
      const botWash = uplStreamLit ? hdWhiteBlendWash(uplSrc.warm_white, uplSrc.cold_white, MODELS[this._model].kelvin) : null;
      const botOn = lit && (zb.on || Boolean(botWash));
      // The downlight is white only (2700-6500 K), so its glow always follows the zone's colour temperature.
      const botRgb = botWash ? botWash.rgb : cctTint(zb.kelvin);
      const botBri = botWash ? Math.round(botWash.strength * (uplSrc.brightness ?? v.bri)) : zb.bri;
      set("--bot", cssRgb(botRgb));
      set("--bot-op", botOn ? String(downStrength(botBri)) : "0");
      if (ripOn) glowA = cssRgb(ripBase, 0.3 * glowStrength(ripBri));
      if (botOn) glowB = cssRgb(botRgb, 0.34 * downStrength(botBri));
      else if (sideOn) glowB = cssRgb([0, 1, 2].map((ch) => Math.round(ringCols.reduce((s, c) => s + c.rgb[ch], 0) / ringCols.length)), 0.26 * glowStrength(sideBri));
    }
    r.stage.style.setProperty("--ll-glow-a", glowA);
    r.stage.style.setProperty("--ll-glow-b", glowB);
    if (!this._hdDragging) this._animApply();
    const editing = this._tab === "studio" && this._ws.sub === "colours" && !v.isHd && this._sel.size > 0;
    r.wsWin.dataset.grow = this._ring || editing ? "1" : "0";
    art.classList.toggle("has-sel", editing);
    art.querySelectorAll(".ll-sel").forEach((n) => n.classList.toggle("is-on", !v.isHd && this._sel.has(Number(n.dataset.sel))));
    art.querySelectorAll(".ll-rseg").forEach((n) => n.classList.toggle("is-sel", this._sel.has(Number(n.dataset.i))));
    art.querySelectorAll(".ll-segg").forEach((n) => n.classList.toggle("is-on", this._sel.has(Number(n.dataset.seg))));
  }

  _willTurnOff(key, zones) {
    const others = ZONES.filter((z) => z.key !== key).every((z) => zones[z.key]?.on);
    return others && !zones[key].on ? ZONE_LOSER[key] : null;
  }

  _target() {
    return MODELS[this._model].zones ? this._zone : "all";
  }

  _updateLight(v) {
    const M = MODELS[this._model];
    const r = this._r;
    const t = this._target();
    if (M.zones) {
      for (const z of ZONES) {
        const zv = v.zones[z.key];
        const chip = r.zones.querySelector(`.ll-zchip[data-zone="${z.key}"]`);
        const loser = this._willTurnOff(z.key, v.zones);
        chip.style.setProperty("--zc", cssRgb(zv.display));
        chip.classList.toggle("is-off", !zv.on);
        chip.classList.toggle("is-warn", Boolean(loser));
        chip.setAttribute("aria-pressed", zv.on ? "true" : "false");
        chip.disabled = !zv.has || v.offline;
        const sub = loser ? `Drops ${ZONE_SHORT[loser]}` : zv.on ? "On" : "Off";
        const subEl = chip.querySelector("[data-zs]");
        if (subEl.textContent !== sub) subEl.textContent = sub;
        const full = `${ZONE_SHORT[z.key]}, ${zv.on ? "on" : "off"}${loser ? `. Switching it on turns off ${ZONE_SHORT[loser]}` : ""}`;
        chip.setAttribute("aria-label", full);
        chip.title = full;
      }
      for (const b of r.target.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.zone === this._zone));
      const off = t !== "all" && !v.zones[t].on;
      const offer = off ? `<span>${ZONE_SHORT[t]} is off.</span><button type="button" class="ll-btn sm" data-act="zone-toggle" data-zone="${t}">Switch on</button>` : "";
      if (r.offer.dataset.h !== offer) {
        r.offer.dataset.h = offer;
        r.offer.innerHTML = offer;
        r.offer.hidden = !offer;
      }
      const customMotor = v.supportsMotor && v.motorMode !== "stock";
      if (this._motorLight) {
        this._motorLight.el.hidden = !(v.supportsMotor && t === "ripple");
        if (v.supportsMotor) {
          this._motorLight.sync({ mode: v.motorMode, freq: v.motorFreq, oscS: v.motorOscS, disabled: v.offline });
        }
      }
      this._speed.set(toNum(this._st("speed")?.state));
      this._speed.disabled(!this._map.speed);
      this._speed.el.hidden = t !== "ripple" || !this._map.speed || customMotor;
    }
    const tv = t === "all" ? { on: v.on, bri: v.bri, mode: v.mode, rgb: v.rgb, kelvin: v.kelvin } : v.zones[t];
    const lbl = t === "all" ? "Brightness" : `${ZONE_SHORT[t]} brightness`;
    if (this._briLbl !== lbl) {
      this._briLbl = lbl;
      this._briLight.label(lbl);
    }
    this._briOff = !tv.bri;
    this._briLight.set(tv.bri || 1);
    const range = M.kelvin;
    const allowColor = t === "all" || ZONES.find((z) => z.key === t).rgb;
    this._pickLight.sync({
      mode: tv.mode,
      rgb: tv.rgb,
      kelvin: tv.kelvin,
      range,
      allowColor,
    });
    this._paintColRow(v, tv, allowColor);
  }

  // The colour row: two whites, then colours, then "Adjust". It never wraps: _fitColRow hides what does not fit.
  _paintColRow(v, tv, allowColor) {
    const r = this._r;
    if (!r.colRow.firstChild) {
      const [lo, hi] = MODELS[this._model].kelvin;
      const whites = [["Warm white", clamp(2700, lo, hi)], ["Daylight", clamp(5000, lo, hi)]];
      const cols = ["Red", "Orange", "Yellow", "Green", "Cyan", "Blue", "Violet", "Pink"].map((n) => SWATCHES.find((s) => s[0] === n));
      r.colRow.innerHTML =
        whites.map(([n, k]) => `<button type="button" class="ll-cs ll-cs-w" data-act="col" data-k="${k}" style="--sw:${rgbToHex(kelvinToRgb(k))}" aria-label="${n} ${k} K" title="${n} ${k} K" aria-pressed="false"></button>`).join("") +
        cols.map(([n, hx]) => `<button type="button" class="ll-cs" data-act="col" data-hex="${hx}" style="--sw:${hx}" aria-label="${n}" title="${n}" aria-pressed="false"></button>`).join("") +
        `<button type="button" class="ll-cs ll-cs-adj" data-act="adjust" aria-expanded="false" aria-label="Adjust colour"><span class="ll-cs-cur"></span>${icon("plus", 18)}</button>`;
      this._colSw = [...r.colRow.querySelectorAll(".ll-cs:not(.ll-cs-adj)")];
      this._fitColRow();
    }
    let active = -1;
    this._colSw.forEach((b, i) => {
      let on = false;
      if (b.dataset.k) on = tv.mode === "white" && Math.abs(Number(b.dataset.k) - tv.kelvin) < 150;
      else if (tv.mode === "color" && tv.rgb) on = hexToRgb(b.dataset.hex).every((c, j) => Math.abs(c - tv.rgb[j]) < 6);
      if (on) active = i;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
      b.disabled = v.offline || (!b.dataset.k && !allowColor);
    });
    const adj = r.colRow.querySelector(".ll-cs-adj");
    adj.disabled = v.offline;
    adj.style.setProperty("--cur", cssRgb(tv.mode === "white" ? kelvinToRgb(tv.kelvin) : tv.rgb || [255, 255, 255]));
    this._colActive = active;
    adj.classList.toggle("has-cur", active < 0 || this._colSw[active].hidden);
  }

  _fitColRow() {
    const row = this._r?.colRow;
    if (!row || !this._colSw?.length || !row.clientWidth) return;
    const n = clamp(Math.floor((row.clientWidth - 8 - 40 - 8) / 48), 2, this._colSw.length);
    this._colSw.forEach((b, i) => {
      b.hidden = i >= n;
    });
    row.querySelector(".ll-cs-adj")?.classList.toggle("has-cur", this._colActive < 0 || this._colActive >= n);
  }

  _setAdjust(open, zone) {
    const r = this._r;
    if (zone && MODELS[this._model].zones) this._zone = zone;
    r.adjust.dataset.open = open ? "1" : "0";
    r.adjustIn.inert = !open;
    r.colRow.querySelector(".ll-cs-adj")?.setAttribute("aria-expanded", String(open));
    if (this._v) this._updateLight(this._v);
    if (open) window.requestAnimationFrame(() => r.adjust.scrollIntoView?.({ block: "nearest", behavior: this._reduced ? "auto" : "smooth" }));
  }

  // Edge fades for horizontal rails: a hint on whichever side has more to scroll to.
  _fadeRail(el) {
    if (!el?.classList?.contains("ll-rail")) return;
    const max = el.scrollWidth - el.clientWidth;
    el.dataset.fl = el.scrollLeft > 2 ? "1" : "0";
    el.dataset.fr = max > 2 && el.scrollLeft < max - 2 ? "1" : "0";
  }

  _scanRails() {
    window.requestAnimationFrame(() => this.shadowRoot?.querySelectorAll(".ll-rail").forEach((el) => this._fadeRail(el)));
  }

  // ----- studio -----

  _layerZone() {
    return ZONES.find((z) => z.key === this._layer);
  }

  _lookNames(kind) {
    const st = this._st(kind === "diy" ? "diy" : "looks");
    return (st?.attributes?.options || []).filter((o) => !isNoneOption(o));
  }

  _updateStudio(v) {
    const M = MODELS[this._model];
    const r = this._r;
    const hasSvc = Boolean(this._hass.services?.librevee?.set_segments);

    if (this._editing) {
      r.editing.hidden = false;
      const sig = `${this._editing.name}`;
      if (r.editing.dataset.sig !== sig) {
        r.editing.dataset.sig = sig;
        r.editing.innerHTML = `<span>Editing <b>${esc(this._editing.name)}</b>. Changes show on the lamp as you make them.</span><button type="button" class="ll-btn sm" data-act="stop-edit">Done</button>`;
      }
    } else {
      r.editing.hidden = true;
      r.editing.dataset.sig = "";
    }

    this._updateQuick(v);
    const hdStudio = Boolean(v.isHd && !M.zones);
    if (r.panelHd) r.panelHd.hidden = !hdStudio;
    if (r.panelHdMotion) r.panelHdMotion.hidden = !hdStudio;
    let segVisible = !hdStudio;
    if (M.zones) {
      const layer = this._layer;
      const lz = this._layerZone();
      const zv = v.zones[layer];
      segVisible = layer === "side";
      for (const b of r.layers.querySelectorAll(".ll-layer")) {
        const k = b.dataset.layer;
        const z = v.zones[k];
        b.setAttribute("aria-selected", k === layer ? "true" : "false");
        b.classList.toggle("is-off", !z.on);
        b.style.setProperty("--zc", cssRgb(z.display));
        b.querySelector("[data-ls]").textContent = z.on ? (v.on ? "On" : "On with lamp") : "Off";
      }
      const loser = this._willTurnOff(layer, v.zones);
      const hint = loser && !zv.on ? `Switching it on turns off ${ZONES.find((z) => z.key === loser).label}.` : layer === "side" ? "" : layer === "ripple" ? "Colour and speed of the ripple." : "The white downlight.";
      const bar = `<div class="ll-lb-row"><h3>${lz.label}${v.liveZones ? "" : `<span class="ll-last" title="The lamp cannot report zone states">${icon("history", 14)}Last set</span>`}</h3><button type="button" class="ll-mini-sw" role="switch" aria-checked="${zv.on}" aria-label="${lz.label} ${zv.on ? "on" : "off"}" data-act="zone-toggle" data-zone="${layer}"><i></i></button></div>${hint ? `<p class="ll-note">${hint}</p>` : ""}`;
      if (r.layerBar.dataset.h !== bar) {
        r.layerBar.dataset.h = bar;
        r.layerBar.innerHTML = bar;
      }
      r.panelLight.hidden = segVisible;
      r.panelSeg.hidden = !segVisible;
      if (!segVisible) {
        r.panelLightTitle.textContent = layer === "ripple" ? "Ripple colour and speed" : "Bottom white";
        const uplSrc = this._uplStreamSource(v);
        if (uplSrc) {
          this._briLayer.set(clamp(uplSrc.brightness ?? v.bri, 1, 100));
          if (layer === "ripple") {
            const ripRgb = readRgbList(uplSrc.ripple_color) || zv.rgb;
            this._pickLayer.sync({ mode: "color", rgb: ripRgb, kelvin: zv.kelvin, range: M.kelvin, allowColor: lz.rgb });
          } else {
            const ww = Number(uplSrc.warm_white) || 0;
            const cw = Number(uplSrc.cold_white) || 0;
            const [lo, hi] = M.kelvin;
            const k = ww + cw > 0 ? Math.round(lo + (hi - lo) * (cw / (ww + cw))) : zv.kelvin;
            this._pickLayer.sync({ mode: "white", rgb: zv.rgb, kelvin: k, range: M.kelvin, allowColor: lz.rgb });
          }
        } else {
          this._briLayer.set(zv.bri || 1);
          this._pickLayer.sync({ mode: zv.mode, rgb: zv.rgb, kelvin: zv.kelvin, range: M.kelvin, allowColor: lz.rgb });
        }
        const customMotor = layer === "ripple" && v.supportsMotor && v.motorMode !== "stock";
        this._speedStudio.el.hidden = layer !== "ripple" || !this._map.speed || customMotor;
        if (layer === "ripple") {
          this._speedStudio.set(toNum(this._st("speed")?.state));
          this._speedStudio.disabled(!this._map.speed);
        }
      }
      if (r.motorSec) r.motorSec.hidden = !v.supportsMotor;
      if (this._motorStudio && v.supportsMotor) {
        this._motorStudio.sync({ mode: v.motorMode, freq: v.motorFreq, oscS: v.motorOscS, disabled: v.offline });
      }
      if (r.panelUplStream) {
        r.panelUplStream.hidden = !v.isHdUpl;
        if (v.isHdUpl) this._uplUpdateStudio(v);
      }
    } else {
      r.panelSeg.hidden = hdStudio;
    }

    if (hdStudio) {
      this._hdUpdateStudio(v);
    } else if (segVisible) {
      const sel = this._sel;
      const segCols = this._uplRingCols(v);
      const uplSrc = this._uplStreamSource(v);
      r.segHelp.textContent = !hasSvc
        ? "Segment control needs the latest Librevee update."
        : sel.size
          ? `${sel.size} of ${this._segN} selected. Colours apply right away.`
          : this._model === "h60b0"
            ? "Tap slices here or on the ring in the picture, then choose a colour."
            : "Tap segments here or on the light bar in the picture, then choose a colour.";
      r.strip.querySelectorAll(".ll-cell").forEach((cell) => {
        const i = Number(cell.dataset.i);
        const c = segCols[i];
        const lum = (c.rgb[0] * 299 + c.rgb[1] * 587 + c.rgb[2] * 114) / 1000;
        cell.style.setProperty("--c", cssRgb(c.rgb));
        cell.style.setProperty("--ink", lum > 150 ? "#101114" : "#ffffff");
        cell.classList.toggle("is-sel", sel.has(i));
        cell.classList.toggle("is-unset", !c.known);
        cell.setAttribute("aria-pressed", sel.has(i) ? "true" : "false");
      });
      const first = [...sel].sort((a, b) => a - b)[0];
      const sc = first !== undefined ? segCols[first] : null;
      r.segTitle.textContent = sel.size ? `Colour for ${sel.size} selected` : "Colour";
      const active = sel.size > 0 && hasSvc;
      this._pickSeg.disabled(!active);
      this._briSeg.disabled(!active);
      this._briSeg.set(uplSrc ? clamp(uplSrc.brightness ?? this._segBri, 1, 100) : this._segBri);
      this._pickSeg.sync({ mode: "color", rgb: sc ? sc.rgb : null, kelvin: null, range: M.kelvin, allowColor: true });
      this._pickSeg.el.closest("section").classList.toggle("ll-locked", !active);
      for (const b of this.shadowRoot.querySelectorAll(".ll-pal")) b.disabled = !hasSvc;
      r.palNote.textContent = sel.size
        ? "Spreads across the selected segments."
        : "Spreads across every segment. Select some first to limit it.";
      for (const b of this.shadowRoot.querySelectorAll("[data-act='grad-mode']")) {
        const on = b.dataset.mode === this._ui.grad;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      }
      // Palette ideas follow the colour of the first selected (or first) segment.
      const baseIdx = first !== undefined ? first : this._stripOrder[0];
      const base = segCols[baseIdx]?.rgb || [255, 160, 60];
      const key = base.join(",");
      if (this._ideasKey !== key) {
        this._ideasKey = key;
        this._ideas = paletteIdeas(base);
        r.ideas.innerHTML = this._ideas
          .map(
            (p, i) =>
              `<button type="button" class="ll-pal" data-act="idea" data-i="${i}"><i style="--g:linear-gradient(to right,${p.stops.map((c) => cssRgb(c)).join(",")})"></i>${p.name}</button>`
          )
          .join("");
      }
      r.ideasHead.textContent = sel.size ? "Ideas from the first selected colour" : "Ideas from the first segment";
      if (r.gradRow) {
        const gsw = this._st("gradient");
        r.gradRow.hidden = !gsw;
        if (gsw) {
          const optG = this._getOpt("gradient", gsw);
          const known = optG !== undefined || gsw.state === "on" || gsw.state === "off";
          const gOn = optG !== undefined ? optG : gsw.state === "on";
          const gKey = `${known}|${gOn}`;
          if (r.gradRow.dataset.sig !== gKey) {
            r.gradRow.dataset.sig = gKey;
            const sub = !known ? "Tap to choose smooth or sharp edges" : gOn ? "Smooth colour blend between segments" : "Sharp edges between segments";
            r.gradRow.innerHTML = `<div class="ll-toggle-row"><div><b>Blend segments</b><small>${sub}</small></div><button type="button" class="ll-toggle" data-act="gradient-toggle" aria-pressed="${gOn}" aria-label="Blend segments"><i></i></button></div>`;
          }
        }
      }
    }
    this._syncUpdateUi(v);
    this._updateSave();
  }

  // ----- 132-LED HD studio (patched H6072) -----

  _hdHydrate(raw, markDirty = false, hydratedFrom = "") {
    const fallbackRgb = this._v?.rgb || [255, 160, 80];
    const fallbackBri = clamp(Math.round(this._v?.bri || 100), 1, 100);
    const rawStops = Array.isArray(raw?.stops) ? raw.stops : [];
    const rawCols = !rawStops.length && Array.isArray(raw?.colors) ? raw.colors : [];
    let nextId = (this._hd?.nextId || 1);
    const stops = [];
    if (rawStops.length) {
      for (const s of rawStops.slice(0, HD_MAX_STOPS)) {
        const c = readRgbList(s?.color ?? s?.hex ?? (Array.isArray(s) ? s[1] : null));
        const p = Number(s?.pos ?? s?.p ?? (Array.isArray(s) ? s[0] : 0));
        if (c && Number.isFinite(p)) stops.push({ id: nextId++, pos: clamp(p, 0, 1), color: c });
      }
    } else if (rawCols.length) {
      const list = rawCols.map(readRgbList).filter(Boolean).slice(0, HD_MAX_STOPS);
      const denom = Math.max(1, list.length - 1);
      list.forEach((c, i) => stops.push({ id: nextId++, pos: list.length === 1 ? 0.5 : i / denom, color: c }));
    }
    if (!stops.length) {
      stops.push(
        { id: nextId++, pos: 0, color: fallbackRgb.slice() },
        { id: nextId++, pos: 1, color: fallbackRgb.slice() }
      );
    }
    stops.sort((a, b) => a.pos - b.pos);
    const prevSelIdx = this._hd
      ? Math.max(0, sortHdStops(this._hd.stops).findIndex((s) => s.id === this._hd.selectedId))
      : 0;
    const selectedId = stops[Math.min(prevSelIdx, stops.length - 1)].id;
    const rawMotorFreq = raw?.motor_freq != null ? toNum(raw.motor_freq) : null;
    const rawMotorOsc = raw?.motor_osc_s != null ? toNum(raw.motor_osc_s) : null;
    const v = this._v;
    const useLiveMotor = !markDirty && Boolean(v?.isHdUpl && v.supportsMotor && typeof v.motorMode === "string");
    const motorMode = useLiveMotor
      ? v.motorMode === "stock"
        ? null
        : v.motorMode
      : typeof raw?.motor_mode === "string"
        ? raw.motor_mode
        : null;
    const motorFreq = useLiveMotor
      ? v.motorMode === "stock"
        ? null
        : clamp(Math.round(v.motorFreq || rawMotorFreq || 60), 15, 180)
      : rawMotorFreq != null
        ? clamp(Math.round(rawMotorFreq), 0, 180)
        : null;
    const motorOscS = useLiveMotor
      ? v.motorMode === "pendulum"
        ? clamp(Math.round(v.motorOscS || rawMotorOsc || 6), 3, 60)
        : null
      : rawMotorOsc != null
        ? clamp(Math.round(rawMotorOsc), 3, 60)
        : null;
    this._hd = {
      stops,
      selectedId,
      smooth: raw?.smooth !== false,
      motion: normHdMotion(raw?.motion),
      speed: clamp(Math.round(toNum(raw?.speed) ?? 50), 1, 100),
      warm_white: clamp(Math.round(toNum(raw?.warm_white) ?? 0), 0, 100),
      cold_white: clamp(Math.round(toNum(raw?.cold_white) ?? 0), 0, 100),
      brightness: clamp(Math.round(toNum(raw?.brightness) ?? fallbackBri), 1, 100),
      ripple_color: readRgbList(raw?.ripple_color) || null,
      ripple_warm_white: clamp(Math.round(toNum(raw?.ripple_warm_white) ?? 0), 0, 100),
      ripple_cold_white: clamp(Math.round(toNum(raw?.ripple_cold_white) ?? 0), 0, 100),
      motor_mode: motorMode,
      motor_freq: motorFreq,
      motor_osc_s: motorOscS,
      nextId,
      hydratedFrom: hydratedFrom || (markDirty ? "" : JSON.stringify(raw || {})),
      dirty: Boolean(markDirty),
    };
    // What the lamp really shows: a rejected apply puts the editor back here.
    if (!markDirty) this._hdLastOk = JSON.stringify(this._hd);
  }

  _hdRollback() {
    refusals++;
    if (!this._hdLastOk) return;
    this._hd = JSON.parse(this._hdLastOk);
    this._hdLocalUntil = 0;
    this._hdPaintBar?.();
    this._update();
  }

  _uplStreamSource(v) {
    if (!v?.isHdUpl) return null;
    if (this._hd && (this._hd.dirty || (this._tab === "studio" && v.activeStream))) return this._hd;
    return v.activeStream || null;
  }

  _uplRingCols(v) {
    const src = this._uplStreamSource(v);
    if (!src || !Array.isArray(src.stops) || !src.stops.length) return v.cols;
    const stops = src.stops
      .map((s, idx) => ({
        id: s.id ?? idx,
        pos: clamp(Number(s?.pos ?? s?.p) || 0, 0, 1),
        color: readRgbList(s?.color ?? s?.hex) || v.rgb,
      }))
      .filter(Boolean);
    if (!stops.length) return v.cols;
    const n = this._segN;
    const denom = Math.max(1, n - 1);
    const smooth = src.smooth !== false;
    return Array.from({ length: n }, (_, i) => ({
      rgb: sampleHdStops(stops, n > 1 ? i / denom : 0.5, smooth),
      known: true,
    }));
  }

  _hdEnsureInit(v) {
    if (!v) return;
    const srv = v.activeStream;
    if (srv && !this._hdDragging && Date.now() > (this._hdLocalUntil || 0)) {
      const sig = JSON.stringify(srv);
      if (!this._hd || this._hd.hydratedFrom !== sig) {
        this._hdHydrate(srv, false, sig);
        return;
      }
    }
    if (!this._hd) {
      const cols = v.cols.map((c) => c.rgb);
      if (v.isHdUpl) {
        const denom = Math.max(1, cols.length - 1);
        const stops = cols.map((c, idx) => ({ pos: cols.length > 1 ? idx / denom : 0.5, color: c.slice() }));
        const zr = v.zones?.ripple;
        const seed = {
          stops,
          smooth: true,
          motion: "still",
          speed: 50,
          warm_white: 0,
          cold_white: 0,
          brightness: v.bri || 100,
          ripple_color: zr?.on && zr.mode === "color" ? zr.rgb.slice() : null,
          ripple_warm_white: 0,
          ripple_cold_white: 0,
          ...(v.supportsMotor && v.motorMode !== "stock"
            ? {
                motor_mode: v.motorMode,
                motor_freq: v.motorFreq,
                ...(v.motorMode === "pendulum" ? { motor_osc_s: v.motorOscS } : {}),
              }
            : {}),
        };
        this._hdHydrate(seed, false, "");
        return;
      }
      const allSame = cols.every((c) => c[0] === cols[0][0] && c[1] === cols[0][1] && c[2] === cols[0][2]);
      const seed = allSame
        ? { stops: [{ pos: 0, color: v.rgb }, { pos: 1, color: v.rgb }], smooth: true, motion: "still", speed: 50, warm_white: 0, cold_white: 0, brightness: v.bri || 100 }
        : {
            stops: [0, 3, 7].filter((i) => i < cols.length).map((idx, k, arr) => ({
              pos: arr.length > 1 ? k / (arr.length - 1) : 0.5,
              color: cols[this._stripOrder[idx] ?? idx],
            })),
            smooth: true,
            motion: "still",
            speed: 50,
            warm_white: 0,
            cold_white: 0,
            brightness: v.bri || 100,
          };
      this._hdHydrate(seed, false, "");
    }
  }

  _hdSpec() {
    const hd = this._hd;
    if (!hd) return null;
    const sorted = sortHdStops(hd.stops);
    const out = {
      stops: sorted.map((s) => ({ pos: Number(clamp(s.pos, 0, 1).toFixed(4)), color: s.color.slice() })),
      smooth: Boolean(hd.smooth),
      motion: normHdMotion(hd.motion),
      speed: clamp(Math.round(hd.speed), 1, 100),
      warm_white: clamp(Math.round(hd.warm_white), 0, 100),
      cold_white: clamp(Math.round(hd.cold_white), 0, 100),
      brightness: clamp(Math.round(hd.brightness), 1, 100),
    };
    if (this._v?.isHdUpl) {
      if (hd.ripple_color) out.ripple_color = hd.ripple_color.slice();
      if (hd.ripple_warm_white > 0) out.ripple_warm_white = clamp(Math.round(hd.ripple_warm_white), 0, 100);
      if (hd.ripple_cold_white > 0) out.ripple_cold_white = clamp(Math.round(hd.ripple_cold_white), 0, 100);
      if (hd.motor_mode && hd.motor_mode !== "stock") {
        out.motor_mode = hd.motor_mode;
        if (hd.motor_freq != null) out.motor_freq = clamp(Math.round(hd.motor_freq), 0, 180);
        if (hd.motor_mode === "pendulum" && hd.motor_osc_s != null) out.motor_osc_s = clamp(Math.round(hd.motor_osc_s), 3, 60);
      }
    }
    return out;
  }

  _hdSelectedStop() {
    if (!this._hd?.stops?.length) return null;
    return this._hd.stops.find((s) => s.id === this._hd.selectedId) || this._hd.stops[0];
  }

  async _hdApplyNow(name) {
    if ((!this._v?.isHd && !this._v?.isHdUpl) || this._v.offline || typeof this._hass?.callWS !== "function") return false;
    const spec = this._hdSpec();
    if (!spec) return false;
    this._hd.dirty = true;
    this._hdLocalUntil = Date.now() + 2500;
    // What a refusal of a later change goes back to: exactly what is being sent now, once it is accepted.
    const sent = JSON.stringify({ ...this._hd, dirty: false });
    const companions = this._syncSelectedList();
    if (companions.length > 0) {
      const entityIds = [this._map.primary, ...companions];
      const payload = {
        type: "librevee/stream/sync",
        entity_ids: entityIds,
        spec,
        mode: this._sync.mode || "mirror",
        ...(name ? { name: String(name).slice(0, 60) } : {}),
      };
      if (spec.motion === "sound") {
        const micSrc = this._syncMicSource(entityIds);
        if (micSrc) payload.mic_source = micSrc;
      }
      this._sync.localUntil = Date.now() + 2500;
      try {
        const res = await this._hass.callWS(payload);
        this._hdLastOk = sent;
        this._sync.active = true;
        this._sync.groupId = res?.group_id || null;
        if (this._v && this._tab === "studio") this._syncUpdateUi(this._v);
        return true;
      } catch (err) {
        this._toast(this._errText(err, "Could not sync the rooms."));
        this._hdRollback();
        return false;
      }
    }
    try {
      await this._hass.callWS({
        type: "librevee/stream/apply",
        entity_id: this._map.primary,
        spec,
        ...(name ? { name: String(name).slice(0, 60) } : {}),
      });
      this._hdLastOk = sent;
      return true;
    } catch (err) {
      this._toast(this._errText(err, "Could not update the lamp."));
      this._hdRollback();
      return false;
    }
  }

  async _hdStopStream() {
    if (typeof this._hass?.callWS !== "function") return false;
    this._hdLocalUntil = Date.now() + 1500;
    if (this._hd) this._hd.dirty = false;
    if (this._sync.active === true) {
      this._sync.localUntil = Date.now() + 2000;
      this._sync.active = false;
      this._sync.groupId = null;
      this._sync.selected.clear();
      try {
        await this._hass.callWS({ type: "librevee/stream/sync_stop", entity_id: this._map.primary });
        if (this._v && this._tab === "studio") this._syncUpdateUi(this._v);
        return true;
      } catch (err) {
        this._toast(this._errText(err, "Could not stop syncing the rooms."));
        return false;
      }
    }
    try {
      await this._hass.callWS({ type: "librevee/stream/stop", entity_id: this._map.primary });
      return true;
    } catch (err) {
      this._toast(this._errText(err, "Could not stop the effect."));
      return false;
    }
  }

  _hdTrackPos(clientX) {
    const track = this._r.hdStops || this._r.hdBar;
    const rect = track.getBoundingClientRect();
    if (rect.width <= 0) return 0;
    return Number(clamp((clientX - rect.left) / rect.width, 0, 1).toFixed(3));
  }

  _bindHdBar(bar) {
    if (!bar) return;
    bar.addEventListener("pointerdown", (e) => {
      if (!this._v?.isHd || this._v.offline || e.button > 0) return;
      this._hdEnsureInit(this._v);
      const hd = this._hd;
      const btn = e.target.closest?.(".ll-stop");
      if (btn) {
        e.preventDefault();
        const id = Number(btn.dataset.stopId);
        hd.selectedId = id;
        // Only selecting a stop changes nothing on the lamp; moving it does.
        this._hdDragging = { id, pointerId: e.pointerId, el: btn, changed: false };
        btn.setPointerCapture?.(e.pointerId);
        btn.focus({ preventScroll: true });
        this._hdPaintBar(true);
        this._hdSyncSelectedUi();
        if (this._v) this._paintStage(this._v);
        return;
      }
      e.preventDefault();
      const pos = this._hdTrackPos(e.clientX);
      if (hd.stops.length >= HD_MAX_STOPS) {
        const nearest = hd.stops.reduce((best, s) => (Math.abs(s.pos - pos) < Math.abs(best.pos - pos) ? s : best), hd.stops[0]);
        hd.selectedId = nearest.id;
        this._hdPaintBar(false);
        this._hdSyncSelectedUi();
        this._toast(`Up to ${HD_MAX_STOPS} colour stops.`);
        return;
      }
      const color = sampleHdStops(hd.stops, pos, hd.smooth);
      const id = hd.nextId++;
      hd.stops.push({ id, pos, color });
      hd.selectedId = id;
      hd.dirty = true;
      this._hdLocalUntil = Date.now() + 2500;
      this._hdPaintBar(false);
      const newEl = this._r.hdStops.querySelector(`.ll-stop[data-stop-id="${id}"]`);
      if (newEl) {
        this._hdDragging = { id, pointerId: e.pointerId, el: newEl, changed: true };
        newEl.setPointerCapture?.(e.pointerId);
        newEl.focus({ preventScroll: true });
      }
      this._hdSyncSelectedUi();
      if (this._v) this._paintStage(this._v);
      this._hdApplyThrottled();
    });

    bar.addEventListener("pointermove", (e) => {
      const drag = this._hdDragging;
      if (!drag || e.pointerId !== drag.pointerId || !this._hd) return;
      const stop = this._hd.stops.find((s) => s.id === drag.id);
      if (!stop) return;
      const pos = this._hdTrackPos(e.clientX);
      if (pos === stop.pos) return;
      stop.pos = pos;
      drag.changed = true;
      this._hd.dirty = true;
      this._hdLocalUntil = Date.now() + 2500;
      drag.el.style.left = `${(pos * 100).toFixed(2)}%`;
      drag.el.setAttribute("aria-valuenow", String(Math.round(pos * 100)));
      this._r.hdBar.style.background = hdGradientCss(this._hd.stops, this._hd.smooth);
      if (this._v) this._paintStage(this._v);
      this._hdSyncTitleOnly();
      this._hdApplyThrottled();
    });

    const endDrag = (e) => {
      const drag = this._hdDragging;
      if (!drag || (e.pointerId != null && e.pointerId !== drag.pointerId)) return;
      drag.el?.releasePointerCapture?.(drag.pointerId);
      this._hdDragging = null;
      this._hdApplyThrottled.cancel();
      this._hdPaintBar(false);
      this._hdSyncSelectedUi();
      if (drag.changed) this._hdApplyNow();
      if (this._v) this._paintStage(this._v);
    };
    bar.addEventListener("pointerup", endDrag);
    bar.addEventListener("pointercancel", endDrag);

    bar.addEventListener("keydown", (e) => {
      const btn = e.target.closest?.(".ll-stop");
      if (!btn || !this._hd || !this._v?.isHd || this._v.offline) return;
      const id = Number(btn.dataset.stopId);
      const stop = this._hd.stops.find((s) => s.id === id);
      if (!stop) return;
      const step = e.shiftKey ? 0.1 : 0.02;
      if (e.key === "ArrowLeft" || e.key === "ArrowDown") {
        e.preventDefault();
        stop.pos = Number(clamp(stop.pos - step, 0, 1).toFixed(3));
      } else if (e.key === "ArrowRight" || e.key === "ArrowUp") {
        e.preventDefault();
        stop.pos = Number(clamp(stop.pos + step, 0, 1).toFixed(3));
      } else if (e.key === "Home") {
        e.preventDefault();
        stop.pos = 0;
      } else if (e.key === "End") {
        e.preventDefault();
        stop.pos = 1;
      } else if (e.key === "Delete" || e.key === "Backspace") {
        e.preventDefault();
        if (this._hd.stops.length > 1) {
          this._hd.selectedId = id;
          this._hdRemoveSelected(true);
        }
        return;
      } else {
        return;
      }
      this._hd.selectedId = id;
      this._hd.dirty = true;
      this._hdLocalUntil = Date.now() + 2500;
      this._hdPaintBar(false);
      this._hdSyncSelectedUi();
      if (this._v) this._paintStage(this._v);
      this._hdApplyThrottled();
    });
  }

  _hdSyncTitleOnly() {
    const hd = this._hd;
    const sel = this._hdSelectedStop();
    if (!hd || !sel || !this._r.hdColorTitle) return;
    const sorted = sortHdStops(hd.stops);
    const rank = sorted.findIndex((s) => s.id === sel.id) + 1;
    this._r.hdColorTitle.textContent = `Color stop ${rank} of ${sorted.length} · ${Math.round(sel.pos * 100)}%`;
  }

  _hdSyncSelectedUi() {
    const hd = this._hd;
    const sel = this._hdSelectedStop();
    if (!hd || !sel) return;
    this._hdSyncTitleOnly();
    this._briHd.set(hd.brightness);
    this._pickHd.sync({
      mode: "color",
      rgb: sel.color,
      kelvin: null,
      range: MODELS[this._model].kelvin,
      allowColor: true,
    });
  }

  _hdPaintBar(inPlaceOnly) {
    const r = this._r;
    const hd = this._hd;
    if (!r.hdBar || !r.hdStops || !hd) return;
    r.hdBar.style.background = hdGradientCss(hd.stops, hd.smooth);
    const sorted = sortHdStops(hd.stops);
    const rankOf = new Map(sorted.map((s, idx) => [s.id, idx + 1]));
    const total = sorted.length;
    if (r.hdCount) r.hdCount.textContent = `${total} ${total === 1 ? "stop" : "stops"}`;
    if (r.hdRemove) r.hdRemove.disabled = total <= 1;

    if (!inPlaceOnly) {
      const existing = new Map([...r.hdStops.querySelectorAll(".ll-stop")].map((el) => [Number(el.dataset.stopId), el]));
      const keepIds = new Set(hd.stops.map((s) => s.id));
      for (const [id, el] of existing) {
        if (!keepIds.has(id)) el.remove();
      }
      for (const s of hd.stops) {
        let el = existing.get(s.id);
        if (!el) {
          el = document.createElement("button");
          el.type = "button";
          el.className = "ll-stop";
          el.setAttribute("role", "slider");
          el.setAttribute("tabindex", "0");
          el.setAttribute("aria-valuemin", "0");
          el.setAttribute("aria-valuemax", "100");
          el.dataset.stopId = String(s.id);
          el.innerHTML = '<span class="ll-stop-dot"></span>';
          r.hdStops.appendChild(el);
        }
        el.style.left = `${(clamp(s.pos, 0, 1) * 100).toFixed(2)}%`;
        el.style.setProperty("--sc", cssRgb(s.color));
        el.classList.toggle("is-sel", s.id === hd.selectedId);
        const pct = Math.round(clamp(s.pos, 0, 1) * 100);
        el.setAttribute("aria-valuenow", String(pct));
        el.setAttribute("aria-label", `Color stop ${rankOf.get(s.id)} of ${total}`);
      }
    } else {
      r.hdStops.querySelectorAll(".ll-stop").forEach((el) => {
        el.classList.toggle("is-sel", Number(el.dataset.stopId) === hd.selectedId);
      });
    }
  }

  _hdUpdateStudio(v) {
    this._hdEnsureInit(v);
    const r = this._r;
    const hd = this._hd;
    if (!hd) return;
    if (!this._hdDragging) {
      this._hdPaintBar(false);
      this._hdSyncSelectedUi();
    }
    for (const b of r.panelHd.querySelectorAll('[data-act="hd-smooth"]')) {
      const on = (b.dataset.v === "1") === Boolean(hd.smooth);
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
    }
    for (const b of r.hdMotionRail.querySelectorAll('[data-act="hd-motion"]')) {
      const on = b.dataset.v === hd.motion;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
    }
    const syncing = this._syncSelectedList().length > 0;
    if (r.hdMicNote) r.hdMicNote.hidden = !(hd.motion === "sound" && !v.micEnabled && !syncing);
    if (r.hdSpeedSlot) r.hdSpeedSlot.hidden = hd.motion === "still";
    this._hdSpeed.set(hd.speed);
    this._hdWarm.set(hd.warm_white);
    this._hdCold.set(hd.cold_white);
    this._paintLyraHdIndicator(v);
  }

  _hdSetStopColor(rgb) {
    if (!this._v?.isHd) return;
    this._hdEnsureInit(this._v);
    const sel = this._hdSelectedStop();
    if (!sel) return;
    sel.color = rgb.slice();
    this._hd.dirty = true;
    this._hdLocalUntil = Date.now() + 2500;
    this._hdPaintBar(false);
    if (this._v) this._paintStage(this._v);
    this._hdApplyThrottled();
  }

  _hdSetBrightness(pct, flush) {
    if (!this._v?.isHd) return;
    this._hdEnsureInit(this._v);
    this._hd.brightness = clamp(Math.round(pct), 1, 100);
    this._hd.dirty = true;
    this._hdLocalUntil = Date.now() + 2500;
    if (flush) {
      this._hdApplyThrottled.cancel();
      this._hdApplyNow();
    } else {
      this._hdApplyThrottled();
    }
  }

  _hdSetField(key, val, flush) {
    if (!this._v?.isHd) return;
    this._hdEnsureInit(this._v);
    this._hd[key] = val;
    this._hd.dirty = true;
    this._hdLocalUntil = Date.now() + 2500;
    if (this._v) {
      this._paintStage(this._v);
      if (key === "motion") {
        this._hdUpdateStudio(this._v);
        this._syncUpdateUi(this._v);
      }
    }
    if (flush) {
      this._hdApplyThrottled.cancel();
      this._hdApplyNow();
    } else {
      this._hdApplyThrottled();
    }
  }

  _hdReverseStops() {
    if (!this._v?.isHd) return;
    this._hdEnsureInit(this._v);
    for (const s of this._hd.stops) s.pos = Number(clamp(1 - s.pos, 0, 1).toFixed(3));
    this._hd.dirty = true;
    this._hdPaintBar(false);
    this._hdSyncSelectedUi();
    if (this._v) this._paintStage(this._v);
    this._hdApplyNow();
  }

  _hdEvenlySpaceStops() {
    if (!this._v?.isHd) return;
    this._hdEnsureInit(this._v);
    const sorted = sortHdStops(this._hd.stops);
    const n = sorted.length;
    if (n === 1) sorted[0].pos = 0.5;
    else sorted.forEach((s, i) => { s.pos = Number((i / (n - 1)).toFixed(3)); });
    this._hd.dirty = true;
    this._hdPaintBar(false);
    this._hdSyncSelectedUi();
    if (this._v) this._paintStage(this._v);
    this._hdApplyNow();
  }

  _hdRemoveSelected(refocus = false) {
    if (!this._v?.isHd || !this._hd || this._hd.stops.length <= 1) return;
    const sorted = sortHdStops(this._hd.stops);
    const idx = sorted.findIndex((s) => s.id === this._hd.selectedId);
    this._hd.stops = this._hd.stops.filter((s) => s.id !== this._hd.selectedId);
    const rem = sortHdStops(this._hd.stops);
    const next = rem[Math.min(Math.max(idx, 0), rem.length - 1)];
    this._hd.selectedId = next.id;
    this._hd.dirty = true;
    this._hdPaintBar(false);
    this._hdSyncSelectedUi();
    if (refocus) this._r.hdStops.querySelector(`.ll-stop[data-stop-id="${next.id}"]`)?.focus();
    if (this._v) this._paintStage(this._v);
    this._hdApplyNow();
  }

  _hdApplyPreset(name) {
    const g = GRADIENTS.find((x) => x.name === name);
    if (!g || !this._v?.isHd) return;
    this._hdEnsureInit(this._v);
    const stops = g.stops.map((hx, i) => ({
      pos: g.stops.length > 1 ? i / (g.stops.length - 1) : 0.5,
      color: hexToRgb(hx),
    }));
    this._hdHydrate({ ...this._hdSpec(), stops }, true);
    this._hdUpdateStudio(this._v);
    this._paintStage(this._v);
    this._hdApplyNow(name);
  }

  _hdHandlePoleClick(e) {
    const art = this._r.art;
    if (!art || !this._v?.isHd || this._v.offline) return;
    const rect = art.getBoundingClientRect();
    let t = 0.5;
    if (rect.height > 0 && Number.isFinite(e.clientY)) {
      const svgY = ((e.clientY - rect.top) / rect.height) * 420;
      t = clamp((svgY - 30) / (352 - 30), 0, 1);
    }
    const pos = Number((this._config.segment_order === "bottom" ? 1 - t : t).toFixed(3));
    if (this._tab !== "studio" || this._ws.sub !== "colours") this._selectTab("studio", "colours");
    this._hdEnsureInit(this._v);
    const hd = this._hd;
    const nearest = hd.stops.reduce((best, s) => (Math.abs(s.pos - pos) < Math.abs(best.pos - pos) ? s : best), hd.stops[0]);
    if (Math.abs(nearest.pos - pos) <= 0.08 || hd.stops.length >= HD_MAX_STOPS) {
      hd.selectedId = nearest.id;
      this._hdUpdateStudio(this._v);
      this._paintStage(this._v);
      return;
    }
    const color = sampleHdStops(hd.stops, pos, hd.smooth);
    const id = hd.nextId++;
    hd.stops.push({ id, pos, color });
    hd.selectedId = id;
    hd.dirty = true;
    this._hdUpdateStudio(this._v);
    this._paintStage(this._v);
    this._hdApplyNow();
  }

  async _hdTurnMicOn() {
    if (!this._v?.isHd && !this._v?.isHdUpl) return;
    this._rtMicOpt = { val: true, until: Date.now() + 2500 };
    if (this._rtFw) this._rtFw.micEnabled = true;
    this._patchRoutinesDom();
    if (this._r.hdMicNote) this._r.hdMicNote.hidden = true;
    if (this._r.uplMicNote) this._r.uplMicNote.hidden = true;
    this._r.sheet?.querySelector('[data-r="palMicNote"]')?.setAttribute("hidden", "");
    const ok = await this._call("librevee", "set_microphone", {
      entity_id: this._map.primary,
      enabled: true,
    });
    if (ok) {
      this._toast("Hardware microphone turned on");
    } else {
      this._rtMicOpt = null;
      if (this._v) this._update();
    }
  }

  // ----- Patched H60B0 3-zone stream & motor helpers -----

  _uplUpdateStudio(v) {
    this._hdEnsureInit(v);
    const r = this._r;
    const hd = this._hd;
    if (!hd || !r.panelUplStream) return;
    if (v.supportsMotor && typeof v.motorMode === "string" && Date.now() > (this._hdLocalUntil || 0)) {
      hd.motor_mode = v.motorMode === "stock" ? null : v.motorMode;
      hd.motor_freq = v.motorMode === "stock" ? null : clamp(Math.round(v.motorFreq || hd.motor_freq || 60), 15, 180);
      hd.motor_osc_s = v.motorMode === "pendulum" ? clamp(Math.round(v.motorOscS || hd.motor_osc_s || 6), 3, 60) : null;
    }
    for (const b of r.uplMotionRail.querySelectorAll('[data-act="upl-motion"]')) {
      const on = b.dataset.v === hd.motion;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
    }
    const syncing = this._syncSelectedList().length > 0;
    if (r.uplMicNote) r.uplMicNote.hidden = !(hd.motion === "sound" && !v.micEnabled && !syncing);
    if (r.uplSpeedSlot) r.uplSpeedSlot.hidden = hd.motion === "still";
    this._uplSpeed?.set(hd.speed);
    this._uplRipWarm?.set(hd.ripple_warm_white);
    this._uplRipCold?.set(hd.ripple_cold_white);
    this._uplBotWarm?.set(hd.warm_white);
    this._uplBotCold?.set(hd.cold_white);
  }

  _uplSyncRingStops(cols) {
    if (!this._hd || !Array.isArray(cols) || !cols.length) return;
    const denom = Math.max(1, cols.length - 1);
    let nextId = this._hd.nextId || 1;
    this._hd.stops = cols.map((c, idx) => ({
      id: nextId++,
      pos: cols.length > 1 ? idx / denom : 0.5,
      color: c.slice(),
    }));
    this._hd.nextId = nextId;
    this._hd.selectedId = this._hd.stops[0].id;
  }

  _uplSetField(key, val, flush) {
    if (!this._v?.isHdUpl) return;
    const wasFresh = !this._hd || (!this._hd.dirty && !this._v.activeStream);
    this._hdEnsureInit(this._v);
    if (wasFresh) {
      this._uplSyncRingStops(this._v.cols.map((c) => c.rgb));
      const zr = this._v.zones?.ripple;
      if (zr?.on && zr.mode === "color") this._hd.ripple_color = zr.rgb.slice();
    }
    this._hd[key] = val;
    this._hd.dirty = true;
    this._hdLocalUntil = Date.now() + 2500;
    this._uplUpdateStudio(this._v);
    if (key === "motion") this._syncUpdateUi(this._v);
    this._paintStage(this._v);
    this._updateSave();
    if (flush) {
      this._hdApplyThrottled.cancel();
      this._hdApplyNow();
    } else {
      this._hdApplyThrottled();
    }
  }

  _setMotor({ mode, freq, oscS }, flush) {
    if (!this._v?.supportsMotor || this._v.offline) return;
    const m = MOTOR_MODES.some(([k]) => k === mode) ? mode : "stock";
    const hz = clamp(Math.round(freq || 60), 15, 180);
    const osc = clamp(Math.round(oscS || 6), 3, 60);
    this._motorOpt = { mode: m, freq: m === "stock" ? 0 : hz, oscS: osc, until: Date.now() + 2500 };
    if (this._hd && this._v.isHdUpl) {
      this._hd.motor_mode = m === "stock" ? null : m;
      this._hd.motor_freq = m === "stock" ? null : hz;
      this._hd.motor_osc_s = m === "pendulum" ? osc : null;
    }
    const payload = { entity_id: this._map.primary, mode: m };
    if (m !== "stock") payload.speed_hz = hz;
    if (m === "pendulum") payload.osc_period_s = osc;
    this._update();
    this._call("librevee", "set_motor", payload);
  }

  // ----- Cross-room synced effects (2+ patched lamps) -----

  _syncSiblings() {
    const states = this._hass?.states;
    const primary = this._map?.primary;
    if (!states || !primary) return [];
    // Asked several times per repaint, and it walks every entity in the house: once per states object.
    const memo = this._sibMemo;
    if (memo && memo.states === states && memo.primary === primary) return memo.out;
    const out = [];
    for (const entity_id in states) {
      const st = states[entity_id];
      const attrs = st?.attributes;
      if (
        entity_id.startsWith("light.") &&
        attrs?.controller_patched === true &&
        (attrs?.controller_patch_caps == null || (Number(attrs.controller_patch_caps) & 0x01) !== 0) &&
        entity_id !== primary
      ) {
        out.push({
          entity_id,
          name: String(attrs.friendly_name || entity_id),
          offline: st.state === "unavailable" || st.state === "unknown",
        });
      }
    }
    out.sort((a, b) => a.name.localeCompare(b.name));
    this._sibMemo = { states, primary, out };
    this._sibIds = out.map((s) => s.entity_id);
    return out;
  }

  _syncSelectedList() {
    if (!this._sync?.selected?.size) return [];
    const available = new Set(this._syncSiblings().filter((s) => !s.offline).map((s) => s.entity_id));
    return [...this._sync.selected].filter((eid) => available.has(eid));
  }

  _syncHasMic(eid) {
    const attrs = this._hass?.states?.[eid]?.attributes;
    if (!attrs) return false;
    return attrs.controller_patch_caps == null || (Number(attrs.controller_patch_caps) & 0x02) !== 0;
  }

  _syncMicSource(entityIds) {
    const capable = entityIds.filter((eid) => this._syncHasMic(eid));
    if (!capable.length) return "";
    const cur = this._sync?.micSource;
    if (cur && capable.includes(cur)) return cur;
    return capable[0];
  }

  _syncReconcileStream(v) {
    if (!this._sync) return;
    const sig = v?.activeStream ? JSON.stringify(v.activeStream) : null;
    const prev = this._sync.lastStreamSig;
    this._sync.lastStreamSig = sig;
    if (Date.now() < (this._sync.localUntil || 0)) return;
    if (sig === null) {
      if (this._sync.active) {
        this._sync.active = false;
        this._sync.groupId = null;
        this._sync.selected.clear();
      }
      return;
    }
    if (prev !== undefined && sig !== prev && (v.isHd || v.isHdUpl) && this._syncSiblings().length > 0) {
      this._syncFetchStatus();
    }
  }

  async _syncFetchStatus() {
    if (!this._map?.primary || typeof this._hass?.callWS !== "function") return;
    if (!this._v?.isHd && !this._v?.isHdUpl) return;
    if (this._syncSiblings().length === 0) return;
    const seq = ++this._sync.fetchSeq;
    this._sync.fetched = true;
    try {
      const res = await this._hass.callWS({
        type: "librevee/stream/sync_status",
        entity_id: this._map.primary,
      });
      if (seq !== this._sync.fetchSeq || Date.now() < (this._sync.localUntil || 0)) return;
      if (res?.active && Array.isArray(res.groups) && res.groups.length) {
        const g = res.groups[0];
        const primary = this._map.primary;
        this._sync.selected = new Set((g.entity_ids || []).filter((e) => e && e !== primary));
        this._sync.mode = SYNC_MODES.some(([k]) => k === g.mode) ? g.mode : "mirror";
        this._sync.micSource = g.mic_source || primary;
        this._sync.active = true;
        this._sync.groupId = g.group_id || null;
      } else {
        if (this._sync.active) this._sync.selected.clear();
        this._sync.active = false;
        this._sync.groupId = null;
      }
      if (this._v && this._tab === "studio") {
        this._syncUpdateUi(this._v);
        if (this._v.isHd && !MODELS[this._model].zones) this._hdUpdateStudio(this._v);
        else if (this._v.isHdUpl) this._uplUpdateStudio(this._v);
      }
    } catch (_e) {
      // Backend may be older or unreachable; fail silently without disrupting Studio.
    }
  }

  _syncUpdateUi(v) {
    const r = this._r;
    if (!r.syncPanel) return;
    const canStream = Boolean(v && (v.isHd || v.isHdUpl));
    const siblings = canStream ? this._syncSiblings() : [];
    if (!canStream || siblings.length === 0) {
      r.syncPanel.hidden = true;
      return;
    }
    r.syncPanel.hidden = false;
    if (!this._sync.fetched && this._tab === "studio") this._syncFetchStatus();

    const validSet = new Set(siblings.map((s) => s.entity_id));
    for (const eid of [...this._sync.selected]) {
      if (!validSet.has(eid)) this._sync.selected.delete(eid);
    }

    const sibSig = siblings
      .map((s) => `${s.entity_id}|${s.name}|${s.offline ? 1 : 0}|${this._sync.selected.has(s.entity_id) ? 1 : 0}`)
      .join(";;");
    if (r.syncSiblings.dataset.sig !== sibSig) {
      r.syncSiblings.dataset.sig = sibSig;
      r.syncSiblings.innerHTML = siblings
        .map((s) => {
          const on = this._sync.selected.has(s.entity_id);
          return `<button type="button" class="ll-chip${on ? " is-on" : ""}" data-act="sync-lamp" data-eid="${esc(s.entity_id)}" aria-pressed="${on}"${s.offline ? " disabled" : ""}><span class="ll-chip-lbl">${esc(s.name)}</span></button>`;
        })
        .join("");
    }

    const chosen = this._syncSelectedList();
    const hasChosen = chosen.length > 0;
    if (r.syncBadge) {
      r.syncBadge.hidden = !hasChosen;
      if (hasChosen) r.syncBadge.textContent = `${chosen.length + 1} rooms`;
    }
    if (r.syncOpts) r.syncOpts.hidden = !hasChosen;
    if (!hasChosen) return;

    if (r.syncModes) {
      for (const b of r.syncModes.querySelectorAll('[data-act="sync-mode"]')) {
        const on = b.dataset.v === this._sync.mode;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-pressed", String(on));
      }
    }

    const isSound = this._hd?.motion === "sound";
    if (isSound && r.syncMicRail) {
      const entityIds = [this._map.primary, ...chosen];
      const nameByEid = new Map(siblings.map((s) => [s.entity_id, s.name]));
      const micChoices = [
        { eid: this._map.primary, label: "This lamp" },
        ...chosen.map((eid) => ({ eid, label: nameByEid.get(eid) || eid })),
      ].filter((c) => this._syncHasMic(c.eid));
      const activeMic = this._syncMicSource(entityIds);
      if (r.syncMicRow) r.syncMicRow.hidden = micChoices.length === 0;
      const micSig = micChoices.map((c) => `${c.eid}|${c.label}|${c.eid === activeMic ? 1 : 0}`).join(";;");
      if (r.syncMicRail.dataset.sig !== micSig) {
        r.syncMicRail.dataset.sig = micSig;
        r.syncMicRail.innerHTML = micChoices
          .map((c) => {
            const on = c.eid === activeMic;
            return `<button type="button" class="ll-chip${on ? " is-on" : ""}" data-act="sync-mic" data-eid="${esc(c.eid)}" aria-pressed="${on}"><span class="ll-chip-lbl">${esc(c.label)}</span></button>`;
          })
          .join("");
      }
    } else if (r.syncMicRow) {
      r.syncMicRow.hidden = true;
    }
    if (r.syncFoot) r.syncFoot.hidden = !(this._sync.active || Boolean(v.activeStream));
  }

  _syncToggleLamp(eid) {
    if (!eid || (!this._v?.isHd && !this._v?.isHdUpl) || this._v.offline) return;
    if (this._sync.selected.has(eid)) this._sync.selected.delete(eid);
    else this._sync.selected.add(eid);
    this._sync.localUntil = Date.now() + 2500;
    this._hdEnsureInit(this._v);
    this._syncUpdateUi(this._v);
    if (this._v.isHd && !MODELS[this._model].zones) this._hdUpdateStudio(this._v);
    else if (this._v.isHdUpl) this._uplUpdateStudio(this._v);
    if (this._syncSelectedList().length > 0) {
      this._hdApplyNow();
    } else if (this._sync.active) {
      this._hdStopStream().then(() => this._update());
    }
  }

  _syncSetMode(mode) {
    if (!SYNC_MODES.some(([k]) => k === mode)) return;
    this._sync.mode = mode;
    this._sync.localUntil = Date.now() + 2500;
    if (this._v) this._syncUpdateUi(this._v);
    if (this._syncSelectedList().length > 0) {
      this._hdEnsureInit(this._v);
      this._hdApplyNow();
    }
  }

  _syncSetMicSource(eid) {
    if (!eid) return;
    this._sync.micSource = eid;
    this._sync.localUntil = Date.now() + 2500;
    if (this._v) this._syncUpdateUi(this._v);
    if (this._syncSelectedList().length > 0 && this._hd?.motion === "sound") {
      this._hdApplyNow();
    }
  }

  _updateSave() {
    const r = this._r;
    if (!r.saveBtn) return;
    const name = this._ui.name.trim();
    const isHd = Boolean(this._v?.isHd && !MODELS[this._model].zones);
    const isUplStream = Boolean(this._v?.isHdUpl && (this._v.activeStream || this._hd?.dirty));
    const useStreamSave = isHd || isUplStream;
    const existingNames = useStreamSave ? this._lookNames("diy") : this._lookNames("snap");
    const exists = Boolean(name) && existingNames.some((n) => n.toLowerCase() === name.toLowerCase());
    const ed = this._editing;
    const hasSvc = useStreamSave ? typeof this._hass?.callWS === "function" : Boolean(this._hass.services?.librevee?.save_look);
    r.saveNote.textContent = hasSvc
      ? isHd
        ? "Saves your 132-LED gradient, motion and white blend to My looks."
        : isUplStream
          ? "Saves your 3-zone colours, motion, white blend and motor to My looks."
          : this._model === "h60b0"
            ? "Saves what the lamp shows now: layers, colours and ripple speed."
            : "Saves what the lamp shows now: every segment colour."
      : "Saving looks needs the latest Librevee update.";
    r.saveNote.hidden = !(name || this.shadowRoot.activeElement === r.lookName);
    r.saveChanges.hidden = !ed;
    if (ed) r.saveChanges.textContent = `Save changes to “${ed.name}”`;
    r.saveBtn.innerHTML = `${icon("bookmark", 18)}${exists ? "Replace look" : ed ? "Save as new" : "Save look"}`;
    r.saveBtn.disabled = !hasSvc || !name;
    r.saveChanges.disabled = !hasSvc;
    r.saveBtn.classList.toggle("primary", !ed);
    if (document.activeElement !== r.lookName && this.shadowRoot.activeElement !== r.lookName && r.lookName.value !== this._ui.name) {
      r.lookName.value = this._ui.name;
    }
    if (document.activeElement !== r.draftName && this.shadowRoot.activeElement !== r.draftName && r.draftName.value !== this._ui.name) {
      r.draftName.value = this._ui.name;
    }
  }

  async _saveLook(overwrite) {
    const ed = this._editing;
    const raw = overwrite && ed ? ed.name : this._ui.name.trim();
    const name = raw.trim();
    if (!name || isNoneOption(name) || name.length > 40) {
      this._toast(name.length > 40 ? "Please keep the name under 40 characters." : "Give your look a name first.");
      this._r.lookName.focus();
      return;
    }
    const useStreamSave =
      typeof this._hass?.callWS === "function" &&
      ((this._v?.isHd && !MODELS[this._model].zones) || (this._v?.isHdUpl && (this._v.activeStream || this._hd?.dirty)));
    if (useStreamSave) {
      this._hdEnsureInit(this._v);
      const spec = this._hdSpec();
      try {
        await this._hass.callWS({ type: "librevee/stream/save", entity_id: this._map.primary, name, spec });
      } catch (err) {
        this._toast(`Could not save look${err?.message ? `: ${err.message}` : ""}`);
        return;
      }
      this._toast(overwrite && ed ? `Saved changes to “${name}”` : `Saved “${name}” to My looks`);
      if (!overwrite) {
        this._ui.name = "";
        this._editing = null;
        this._draft = null;
        this._r.draft.dataset.sig = "reset";
      }
      this._ui.sig = "";
      this._update();
      return;
    }
    const ok = await this._call("librevee", "save_look", { entity_id: this._map.primary, name, kind: "snapshot", from_current: true });
    if (ok === false) return;
    this._toast(overwrite && ed ? `Saved changes to “${name}”` : `Saved “${name}” to My looks`);
    if (!overwrite) {
      this._ui.name = "";
      this._editing = null;
      this._draft = null;
      this._r.draft.dataset.sig = "reset";
    }
    this._ui.sig = "";
    this._update();
  }

  // ----- quick start: drafts -----
  // A draft is a whole look in one object. It is applied to the lamp right away (Studio is a live preview),
  // so the manual editor below always shows it and can change it.
  //   {name, note, segments: [rgb x n], zones?: {ripple|side|bottom: {on, rgb?, kelvin?, brightness_pct?}}, ripple_speed?}

  _enqueue(fn) {
    this._segQueue = this._segQueue.then(fn);
  }

  _captureDraft() {
    const v = this._v;
    const d = { segments: v.cols.map((c) => c.rgb) };
    if (v.isHd || v.isHdUpl) {
      d.stream_spec = v.activeStream ? JSON.parse(JSON.stringify(v.activeStream)) : null;
      d.had_stream = Boolean(v.activeStream);
    }
    if (MODELS[this._model].zones) {
      d.zones = {};
      for (const z of ZONES) {
        const zv = v.zones[z.key];
        d.zones[z.key] = { on: zv.on, ...(zv.mode === "white" ? { kelvin: zv.kelvin } : { rgb: zv.rgb }), brightness_pct: zv.bri };
      }
      const sp = toNum(this._st("speed")?.state);
      if (sp != null) d.ripple_speed = sp;
    }
    return d;
  }

  // Spread a few colours over the lamp: a blend (closed loop on the ring) or hard steps.
  _draftFromStops(stops, o = {}) {
    stops = stops.filter(Boolean);
    const n = this._segN;
    const order = this._stripOrder;
    const loop = this._model === "h60b0" && o.arrange !== "steps" && stops.length > 1;
    const pts = loop ? [...stops, stops[0]] : stops;
    const segments = Array(n);
    order.forEach((idx, k) => {
      segments[idx] =
        o.arrange === "steps"
          ? stops[Math.min(stops.length - 1, Math.floor((k * stops.length) / n))]
          : sampleStops(pts, loop ? k / n : n > 1 ? k / (n - 1) : 0);
    });
    const d = { name: o.name || "", note: o.note || "", source: o.source || "rules", arrange: o.arrange, stops, segments };
    if (MODELS[this._model].zones) {
      d.zones = this._defaultZones(stops[Math.min(1, stops.length - 1)] || stops[0]);
      d.ripple_speed = o.speed ?? 40;
    }
    return d;
  }

  // Ripple and side ring on, bottom off: always allowed, and the most colourful pair.
  _defaultZones(accent) {
    const [h, s, v] = rgbToHsv(accent);
    return {
      ripple: { on: true, rgb: hsvToRgb(h, clamp(s, 0.5, 1), Math.max(v, 0.85)), brightness_pct: 85 },
      side: { on: true, brightness_pct: 100 },
      bottom: { on: false, kelvin: 2700, brightness_pct: 60 },
    };
  }

  // The integration answers librevee/ai/generate (docs/ai-effects.md, apply: false): spec {name, reason, palette},
  // explanation, source ai|rules|photo and renders[entity_id].preview {body:{colors}, projector:{on,color,speed},
  // base:{on,kelvin}}. Nothing here is trusted blindly: colours are re-read and the zone rule is re-applied.
  _normalizeDraft(res) {
    if (!res || typeof res !== "object") return null;
    const n = this._segN;
    const spec = res.spec && typeof res.spec === "object" ? res.spec : {};
    const renders = res.renders && typeof res.renders === "object" ? res.renders : {};
    const renderObj = renders[this._map.primary] || Object.values(renders)[0] || {};
    const pv = renderObj.preview || null;
    const streamSpec = renderObj.engine === "stream" && renderObj.stream_spec && typeof renderObj.stream_spec === "object" ? renderObj.stream_spec : null;
    const streamColors = Array.isArray(streamSpec?.stops) ? streamSpec.stops.map((s) => readRgbList(s?.color ?? s?.hex)).filter(Boolean) : [];
    const stops = (Array.isArray(spec.palette) ? spec.palette : [])
      .map((c) => (typeof c === "string" ? hexToRgb(c) : c?.hex ? hexToRgb(c.hex) : c?.kelvin ? kelvinToRgb(Number(c.kelvin)) : null))
      .filter(Boolean);
    const o = {
      name: String(spec.name || "").trim().slice(0, 40),
      note: String(res.explanation || spec.reason || "").trim().slice(0, 140),
      source: ["ai", "rules", "photo"].includes(res.source) ? res.source : "rules",
      speed: toNum(pv?.projector?.motion?.speed ?? pv?.projector?.speed) ?? undefined,
    };
    const cols = Array.isArray(pv?.body?.colors) ? pv.body.colors.map(readRgbList) : [];
    const valid = cols.filter(Boolean);
    let d = null;
    if (valid.length === n && cols.length === n) d = { ...o, stops: stops.length ? stops : valid, segments: cols };
    else if (valid.length || stops.length || streamColors.length) d = this._draftFromStops(valid.length ? valid : stops.length ? stops : streamColors, o);
    if (!d) return null;
    d.name = o.name;
    d.note = o.note;
    d.source = o.source;
    if (res.spec && typeof res.spec === "object") d.spec = res.spec;
    if (streamSpec) d.stream_spec = streamSpec;
    if (MODELS[this._model].zones) {
      const base = this._defaultZones(d.stops?.[0] || d.segments.find(Boolean) || [255, 160, 60]);
      if (pv) {
        const colour = readRgbList(pv.projector?.color || pv.projector?.colors?.[0]);
        d.zones = {
          ripple: { ...base.ripple, on: Boolean(pv.projector?.on), ...(colour ? { rgb: colour } : {}) },
          side: { ...base.side, on: pv.body?.on !== false },
          bottom: { ...base.bottom, on: Boolean(pv.base?.on), kelvin: toNum(pv.base?.kelvin) ?? base.bottom.kelvin },
        };
      } else d.zones = base;
      d.ripple_speed = o.speed ?? d.ripple_speed ?? 40;
    }
    return d;
  }

  // Ask the integration's AI generator. Resolves null when it is not there; the caller then builds the
  // look itself. Other errors (ai_timeout, ai_invalid, ...) are thrown.
  async _ai(payload) {
    if (typeof this._hass?.callWS !== "function") {
      this._aiState = "none";
      return null;
    }
    try {
      const res = await this._hass.callWS({
        type: "librevee/ai/generate",
        entity_id: this._map.primary,
        request_id: `ll-${Date.now().toString(36)}`,
        use_ai: "auto",
        apply: false,
        seed: Math.floor(Math.random() * 2147483647),
        ...payload,
      });
      this._aiState = "ok";
      return this._normalizeDraft(res);
    } catch (err) {
      if (err?.code === "unknown_command" || err?.code === "not_loaded") {
        this._aiState = "none";
        return null;
      }
      throw err;
    }
  }

  // Apply a draft to the lamp: zones first (off before on, never more than two), then segments, then speed.
  _applyDraft(d) {
    const v = this._v;
    const M = MODELS[this._model];
    if (v?.isHd || v?.isHdUpl) {
      if (d.stream_spec) {
        this._hdHydrate(d.stream_spec, true);
        this._hdApplyNow(d.name || undefined);
        this._update();
        return;
      }
      if (d.had_stream === false) {
        this._hdStopStream();
      }
    }
    if (!v.on) this._enqueue(() => this._call("light", "turn_on", { entity_id: this._map.primary }));
    if (M.zones && d.zones) {
      const keep = new Set(ZONES.map((z) => z.key).filter((k) => d.zones[k]?.on).slice(0, 2));
      for (const pass of ["off", "on"]) {
        for (const z of ZONES) {
          const w = d.zones[z.key];
          if (!w) continue;
          const on = keep.has(z.key);
          if ((pass === "on") !== on) continue;
          const ref = this._st(z.sw) || this._st(z.light);
          this._setOpt(`zone:${z.key}`, on, ref, 4000);
          const swEid = this._map[z.sw];
          const lEid = this._map[z.light];
          if (!on) {
            this._enqueue(() => (swEid ? this._call("switch", "turn_off", { entity_id: swEid }) : lEid ? this._call("light", "turn_off", { entity_id: lEid }) : null));
          } else if (lEid && (w.rgb || w.kelvin || w.brightness_pct)) {
            const data = { entity_id: lEid };
            if (w.brightness_pct) data.brightness_pct = Math.round(clamp(w.brightness_pct, 1, 100));
            if (w.rgb && z.rgb) data.rgb_color = w.rgb;
            else if (w.kelvin || !z.rgb) data.color_temp_kelvin = Math.round(clamp(w.kelvin || 2700, ...M.kelvin));
            this._enqueue(() => this._call("light", "turn_on", data));
          } else if (swEid) {
            this._enqueue(() => this._call("switch", "turn_on", { entity_id: swEid }));
          }
        }
      }
    }
    if (Array.isArray(d.segments)) {
      const pairs = d.segments.map((c, i) => [i, readRgbList(c)]).filter((p) => p[1]).slice(0, this._segN);
      this._paintSegments(pairs);
    }
    if (M.zones && d.ripple_speed != null && this._map.speed) {
      this._enqueue(() => this._call("number", "set_value", { entity_id: this._map.speed, value: Math.round(clamp(d.ripple_speed, 0, 100)) }));
    }
    this._update();
  }

  // Run a generator, land its result in the editor and remember how to undo and how to try again.
  async _makeDraft(kind, run, opts = {}) {
    if (this._ui.busy || !this._v || this._v.offline) return;
    this._ui.busy = kind;
    this._ui.sig = "";
    this._refreshBusy();
    const attempt = (this._attempt[kind] = (this._attempt[kind] || 0) + 1);
    try {
      const d = await run(attempt);
      if (!d) return;
      const willPreview = opts.apply !== true && this._pvOk();
      if (this._v?.isHd || this._v?.isHdUpl) {
        if (!d.stream_spec && this._v.isHd && !MODELS[this._model].zones && Array.isArray(d.stops) && d.stops.length) {
          const smooth = d.arrange !== "steps";
          d.stream_spec = {
            stops: spreadHdStops(d.stops.slice(0, HD_MAX_STOPS), smooth),
            smooth,
            motion: "still",
            speed: 50,
            warm_white: 0,
            cold_white: 0,
            brightness: clamp(Math.round(this._v.bri || 100), 1, 100),
          };
        }
        if (d.stream_spec) {
          if (willPreview && this._hdBeforePreview === undefined) {
            this._hdBeforePreview = this._hd ? JSON.parse(JSON.stringify(this._hd)) : null;
          }
          this._hdHydrate(d.stream_spec, true);
        }
      }
      const prev = this._draft?.prev || this._captureDraft();
      const old = this._draft;
      const draft = { ...d, prev, again: () => this._makeDraft(kind, run, { go: false }) };
      this._draft = draft;
      this._ui.name = d.name || this._ui.name;
      if (opts.go) this._selectTab("studio");
      if (willPreview) {
        // preview first: nothing is kept until the person says Keep
        draft.pending = true;
        const res = await this._pvStart(this._pvItemFromDraft(d), d.name || "New look", { draft: true });
        if (res === true) return;
        if (res === false) {
          this._draft = old;
          return;
        }
        draft.pending = false;
        this._hdBeforePreview = undefined;
        this._draft = draft;
      } else {
        this._hdBeforePreview = undefined;
      }
      this._applyDraft(d);
      if (kind === "surprise" && this._tab !== "studio") this._toast(`${d.name || "A new look"} is on`, { act: "draft-undo", label: "Undo" });
    } catch (err) {
      this._toast(`The assistant did not answer${err?.message ? `: ${err.message}` : ""}`);
    } finally {
      this._ui.busy = "";
      this._ui.sig = "";
      this._refreshBusy();
      this._update();
    }
  }

  _refreshBusy() {
    if (this._v) {
      this._updateQuickScenes(this._v);
      this._updateQuick(this._v);
      if (this._tab === "scenes") this._updateExplore(this._v, true);
    }
  }

  _surprise() {
    return this._makeDraft("surprise", async () => {
      let d = null;
      try {
        d = await this._ai({ mode: "surprise" });
      } catch (_e) {
        d = null;
      }
      return d || this._localSurprise();
    });
  }

  // Controlled randomness: one harmony rule, lively but not garish colours, always a smooth spread.
  _localSurprise() {
    const h = Math.random() * 360;
    const s = 0.62 + Math.random() * 0.33;
    const schemes = [
      [0, 35, 70],
      [0, 150, 210],
      [0, 28, 330],
      [0, 180],
      [0, 60, 120],
    ];
    const hues = schemes[Math.floor(Math.random() * schemes.length)];
    const stops = hues.map((dh, i) => hsvToRgb(h + dh, clamp(s - i * 0.04, 0.45, 1), 0.88 + Math.random() * 0.12));
    const word = HUE_WORDS.find(([max]) => h < max)[1];
    const name = `${word} ${HUE_SUFFIX[Math.floor(Math.random() * HUE_SUFFIX.length)]}`;
    return this._draftFromStops(stops, { name, note: "A fresh blend. Try another, or fine-tune it below.", speed: 25 + Math.round(Math.random() * 40) });
  }

  _themeDraft(t, i, vary = false) {
    const pal = t.palettes[((i % t.palettes.length) + t.palettes.length) % t.palettes.length];
    let stops = pal.stops.map(hexToRgb);
    if (vary) {
      const dh = (Math.random() - 0.5) * 40;
      stops = stops.map((c) => {
        const [h, s, v] = rgbToHsv(c);
        return hsvToRgb(h + dh, s, v);
      });
    }
    return this._draftFromStops(stops, { name: pal.name, note: `${t.label} palette. Tweak it below or save it as it is.`, arrange: pal.arrange, speed: pal.speed });
  }

  _pickTheme(id) {
    const t = THEMES.find((x) => x.id === id);
    if (!t) return;
    const cur = (this._cursor[id] = (this._cursor[id] ?? -1) + 1);
    this._makeDraft("idea", async () => this._themeDraft(t, cur));
  }

  _makeForTheme(t, go) {
    this._makeDraft(
      "theme",
      async (i) => {
        let d = null;
        try {
          d = await this._ai({ mode: "theme", theme: t.id });
        } catch (_e) {
          d = null;
        }
        return d || this._themeDraft(t, Math.floor(Math.random() * t.palettes.length) + i, true);
      },
      { go }
    );
  }

  _ask() {
    const text = this._r.ask.value.trim();
    if (!text) {
      this._r.ask.focus();
      return;
    }
    this._makeDraft("ask", async () => {
      const d = await this._ai({ mode: "prompt", prompt: text.slice(0, 200) });
      if (d) return d;
      const t = themeFromText(text);
      if (t) return { ...this._themeDraft(t, this._cursor[t.id] || 0), note: `Matched “${t.label}”. The AI assistant is not connected, so this is a ready-made palette.` };
      this._toast("I need the AI assistant to understand that. Try an idea below, or words like ocean, party or cozy.");
      return null;
    });
  }

  _photo(file) {
    if (!file) return;
    this._makeDraft("photo", async (i) => {
      const bmp = await createImageBitmap(file);
      const c = document.createElement("canvas");
      c.width = 40;
      c.height = 40;
      const ctx = c.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(bmp, 0, 0, 40, 40);
      bmp.close?.();
      let stops = paletteFromPixels(ctx.getImageData(0, 0, 40, 40).data, 4);
      if (!stops.length) throw new Error("that photo is too dark to take colours from");
      const r = (i - 1) % stops.length;
      stops = [...stops.slice(r), ...stops.slice(0, r)];
      return this._draftFromStops(stops, { name: "From your photo", note: "Colours picked from your photo. Try another to start the blend somewhere else.", speed: 30, source: "photo" });
    });
    this._r.photo.value = "";
  }

  // Light tab: one rail with the things people reach for most. Surprise me first, then the running scene,
  // favourites, recent scenes and a spread of the catalogue.
  _updateQuickScenes(v) {
    const r = this._r;
    const st = this._st("scene");
    const cat = st ? this._catalogue(st) : null;
    const busy = this._ui.busy === "surprise";
    const sig = [v.scene || "", busy, v.offline, cat?.id, this._pvSupported, this._store.fav.join("\u0001"), this._store.recent.join("\u0001")].join("|");
    if (r.qRail.dataset.sig === sig) return;
    r.qRail.dataset.sig = sig;
    const keep = r.qRail.scrollLeft;
    const names = [];
    const add = (n) => {
      if (n && cat && cat.catOf.has(n) && !names.includes(n)) names.push(n);
    };
    add(v.scene);
    this._store.fav.forEach(add);
    this._store.recent.forEach(add);
    if (cat && names.length < 8) {
      const step = Math.max(1, Math.floor(cat.all.length / 8));
      for (let i = 0; i < cat.all.length && names.length < 8; i += step) add(cat.all[i]);
    }
    const icons = st?.attributes?.icons && typeof st.attributes.icons === "object" ? st.attributes.icons : {};
    const lead = `<button type="button" class="ll-q ll-q-new${busy ? " is-busy" : ""}" data-act="surprise" ${busy || v.offline ? "disabled" : ""} aria-busy="${busy}"><span class="ll-q-art">${icon("sparkle", 26)}</span><span class="ll-q-name">${busy ? "Working on it" : "Surprise me"}</span></button>`;
    const tiles = names
      .map((n) => {
        const on = n === v.scene;
        const img = icons[n] ? `<img src="${esc(icons[n])}" alt="" loading="lazy" decoding="async" draggable="false">` : "";
        return `<button type="button" class="ll-q${on ? " is-active" : ""}" data-act="tile" data-src="govee" data-name="${esc(n)}" aria-pressed="${on}" aria-label="${esc(n)}${on ? ", running" : ""}"><span class="ll-q-art" style="--ta:${esc(tileArt(n))}">${img}</span><span class="ll-q-name">${esc(n)}</span></button>`;
      })
      .join("");
    const all = cat ? `<button type="button" class="ll-q ll-q-all" data-act="ws-open" data-tab="scenes"><span class="ll-q-art">${icon("compass", 24)}</span><span class="ll-q-name">All scenes</span></button>` : "";
    r.qRail.innerHTML = lead + tiles + all;
    r.qRail.scrollLeft = keep;
    this._scanRails();
  }

  _updateQuick(v) {
    const r = this._r;
    if (!r.surprise) return;
    const busy = this._ui.busy;
    r.surprise.disabled = Boolean(busy) || v.offline;
    r.surprise.setAttribute("aria-busy", busy === "surprise" ? "true" : "false");
    r.surprise.classList.toggle("is-busy", busy === "surprise");
    r.surpriseSub.textContent = busy === "surprise" ? "Working on it" : "A fresh look that goes together";
    r.ask.disabled = Boolean(busy);
    r.askBtn.disabled = Boolean(busy) || v.offline;
    r.photoBtn.disabled = Boolean(busy) || v.offline;
    r.ask.placeholder = this._aiState === "none" ? "Try: ocean, party, cozy, Christmas" : "Describe a mood, like rainy Sunday";
    r.aiNote.hidden = this._aiState !== "none";
    const now = new Date();
    const hol = nearHoliday(now);
    const ideas = themesForNow(now);
    const isig = `${now.getDate()}|${now.getHours()}|${busy}`;
    if (r.ideasRail.dataset.sig !== isig) {
      r.ideasRail.dataset.sig = isig;
      r.ideasRail.innerHTML = ideas
        .map((t) => {
          const near = hol && hol.theme.id === t.id ? hol : null;
          return `<button type="button" class="ll-chip ll-idea${near ? " is-near" : ""}" data-act="idea-theme" data-theme="${t.id}" ${busy ? "disabled" : ""}><i style="--sw:${themeArt(t)}"></i>${esc(t.label)}${near ? ` <small>${daysText(near.days).toLowerCase()}</small>` : ""}</button>`;
        })
        .join("");
    }
    const d = this._draft;
    const dsig = d ? `${d.name}|${d.note}|${busy}|${d.pending ? 1 : 0}` : "";
    if (r.draft.dataset.sig !== dsig) {
      r.draft.dataset.sig = dsig;
      r.draft.hidden = !d;
      if (d) {
        const sw = (d.stops || d.segments.filter(Boolean)).slice(0, 6).map((c) => cssRgb(c)).join(",");
        r.draftSw.style.setProperty("--g", `linear-gradient(to right,${sw})`);
        r.draftTitle.textContent = d.name || "Your new look";
        r.draftTag.textContent = { ai: "AI", photo: "Photo" }[d.source] || "Built in";
        r.draftNote.textContent = d.pending ? "Previewing on the lamp. Keep it to use, save or edit it." : d.note || "On the lamp now. Tweak it below or save it.";
        r.draftSaveRow.hidden = Boolean(d.pending);
        r.draftUndo.hidden = Boolean(d.pending);
      }
      r.again.disabled = Boolean(busy);
    }
  }

  _layerEid() {
    return this._map[this._layerZone().light];
  }

  _layerBrightness(pct) {
    if (this._v?.isHdUpl && (this._v.activeStream || this._hd?.dirty)) {
      this._uplSetField("brightness", clamp(Math.round(pct), 1, 100), true);
      return;
    }
    const eid = this._layerEid();
    if (eid) this._call("light", "turn_on", { entity_id: eid, brightness_pct: Math.round(clamp(pct, 1, 100)) });
  }

  _layerColour(rgb, kelvin) {
    if (this._v?.isHdUpl && (this._v.activeStream || this._hd?.dirty)) {
      if (this._layer === "ripple") {
        const col = rgb ? rgb.slice() : kelvinToRgb(kelvin);
        this._uplSetField("ripple_color", col, true);
        return;
      }
      if (this._layer === "bottom" && kelvin != null) {
        const [lo, hi] = MODELS[this._model].kelvin;
        const frac = hi > lo ? clamp((kelvin - lo) / (hi - lo), 0, 1) : 0;
        this._hdEnsureInit(this._v);
        const level = clamp(Math.max(this._hd.warm_white || 0, this._hd.cold_white || 0, 60), 10, 100);
        this._hd.warm_white = Math.round(level * (1 - frac));
        this._hd.cold_white = Math.round(level * frac);
        this._hd.dirty = true;
        this._hdLocalUntil = Date.now() + 2500;
        this._uplUpdateStudio(this._v);
        this._paintStage(this._v);
        this._updateSave();
        this._hdApplyThrottled();
        return;
      }
    }
    const eid = this._layerEid();
    if (!eid) return;
    const data = { entity_id: eid };
    if (rgb) data.rgb_color = rgb;
    else data.color_temp_kelvin = Math.round(clamp(kelvin, ...MODELS[this._model].kelvin));
    this._call("light", "turn_on", data);
  }

  _segEidCall(extra) {
    const eid = this._segEid();
    const idx = [...this._sel].sort((a, b) => a - b);
    if (!eid || !idx.length) return null;
    return this._call("librevee", "set_segments", { entity_id: eid, segments: idx, ...extra });
  }

  _segColour(rgb, kelvin) {
    const col = rgb || kelvinToRgb(kelvin);
    if (rgb) {
      const ref = this._st(this._model === "h60b0" ? "lSide" : "primary");
      for (const i of this._sel) this._setOpt(`seg:${i}`, rgb, ref, 4000);
    }
    if (this._v?.isHdUpl && (this._v.activeStream || this._hd?.dirty)) {
      this._hdEnsureInit(this._v);
      const baseCols = this._uplRingCols(this._v);
      const nextCols = baseCols.map((c, idx) => (this._sel.has(idx) ? col.slice() : c.rgb.slice()));
      this._uplSyncRingStops(nextCols);
      this._hd.dirty = true;
      this._hdLocalUntil = Date.now() + 2500;
      this._hdApplyThrottled();
      this._update();
      return;
    }
    this._segEidCall(rgb ? { rgb_color: rgb } : { color_temp_kelvin: Math.round(clamp(kelvin, ...MODELS[this._model].kelvin)) });
    this._update();
  }

  _segBrightness(pct) {
    this._segBri = pct;
    if (this._v?.isHdUpl && (this._v.activeStream || this._hd?.dirty)) {
      this._uplSetField("brightness", clamp(Math.round(pct), 1, 100), true);
      return;
    }
    this._segEidCall({ brightness_pct: Math.round(clamp(pct, 1, 100)) });
  }

  // Colour many segments at once: one service call per distinct colour, queued so the lamp gets them in order.
  _paintSegments(pairs) {
    const eid = this._segEid();
    if (!eid || !pairs.length) return;
    const ref = this._st(this._model === "h60b0" ? "lSide" : "primary");
    const groups = new Map();
    for (const [idx, rgb] of pairs) {
      this._setOpt(`seg:${idx}`, rgb, ref, 5000);
      const k = rgb.join(",");
      if (!groups.has(k)) groups.set(k, { rgb, idx: [] });
      groups.get(k).idx.push(idx);
    }
    if (this._v?.isHdUpl && (this._v.activeStream || this._hd?.dirty)) {
      this._hdEnsureInit(this._v);
      const map = new Map(pairs);
      const baseCols = this._uplRingCols(this._v);
      const nextCols = baseCols.map((c, idx) => (map.has(idx) ? map.get(idx).slice() : c.rgb.slice()));
      this._uplSyncRingStops(nextCols);
      this._hd.dirty = true;
      this._hdLocalUntil = Date.now() + 2500;
      this._hdApplyNow();
      this._update();
      return;
    }
    for (const g of groups.values()) {
      this._segQueue = this._segQueue.then(() =>
        this._call("librevee", "set_segments", { entity_id: eid, segments: g.idx.sort((a, b) => a - b), rgb_color: g.rgb })
      );
    }
    this._update();
  }

  // The segments an action applies to, in picture order (top to bottom, or clockwise).
  _targetSegments() {
    const base = this._stripOrder;
    return this._sel.size ? base.filter((i) => this._sel.has(i)) : base;
  }

  _spread(stops) {
    const list = this._targetSegments();
    if (!list.length || !stops.length) return;
    const steps = this._ui.grad === "steps";
    this._paintSegments(
      list.map((idx, k) => [
        idx,
        steps
          ? stops[Math.min(stops.length - 1, Math.floor((k * stops.length) / list.length))]
          : sampleStops(stops, list.length > 1 ? k / (list.length - 1) : 0),
      ])
    );
  }

  _applyGradient(name) {
    const g = GRADIENTS.find((x) => x.name === name);
    if (g) this._spread(g.stops.map(hexToRgb));
  }

  _applyIdea(i) {
    const p = this._ideas?.[i];
    if (p) this._spread(p.stops);
  }

  _rearrange(kind) {
    const list = this._targetSegments();
    if (list.length < 2) {
      this._toast("Select two or more segments to rearrange them.");
      return;
    }
    const segCols = this._uplRingCols(this._v);
    const cols = list.map((i) => segCols[i].rgb);
    const out = kind === "reverse" ? cols.slice().reverse() : [cols[cols.length - 1], ...cols.slice(0, -1)];
    this._paintSegments(list.map((idx, k) => [idx, out[k]]));
  }

  _toggleSeg(i) {
    if (this._sel.has(i)) this._sel.delete(i);
    else this._sel.add(i);
    this._update();
  }

  _quickSelect(q) {
    const n = this._segN;
    const all = Array.from({ length: n }, (_, i) => i);
    const half = all.filter((i) => i < n / 2);
    // Picture order: with segment_order "top" index 0 is at the top.
    const fromBottom = this._config.segment_order === "bottom" && this._model === "h6072";
    const upper = fromBottom ? all.filter((i) => i >= n / 2) : half;
    const next = {
      all,
      none: [],
      invert: all.filter((i) => !this._sel.has(i)),
      odd: all.filter((i) => i % 2 === 0),
      even: all.filter((i) => i % 2 === 1),
      upper,
      lower: all.filter((i) => !upper.includes(i)),
      first: half,
      second: all.filter((i) => !half.includes(i)),
    }[q];
    this._sel = new Set(next || []);
    this._update();
  }

  _catalogue(st) {
    const options = (st?.attributes?.options || []).filter((o) => !isNoneOption(o));
    const raw = st?.attributes?.categories;
    if (this._catMemo && this._catMemo.raw === raw && this._catMemo.options === st?.attributes?.options) return this._catMemo;
    const cats = normalizeCategories(raw, options);
    const catOf = new Map();
    for (const c of cats) for (const s of c.scenes) catOf.set(s, c.name);
    this._catMemo = { id: ++this._catId, raw, options: st?.attributes?.options, cats, catOf, all: options };
    return this._catMemo;
  }

  _normRoutines(a) {
    const num = (v, def, lo, hi) => {
      const n = Number(v);
      return Number.isFinite(n) ? clamp(Math.round(n), lo, hi) : def;
    };
    const rw = a.wake && typeof a.wake === "object" ? a.wake : {};
    const rs = a.sleep && typeof a.sleep === "object" ? a.sleep : {};
    const re = a.eye_protection && typeof a.eye_protection === "object" ? a.eye_protection : {};
    return {
      wake: {
        enabled: Boolean(rw.enabled),
        hour: num(rw.hour, 7, 0, 23),
        minute: num(rw.minute, 0, 0, 59),
        final_brightness: num(rw.final_brightness, 100, 10, 100),
        ramp_minutes: num(rw.ramp_minutes, 30, 10, 60),
        repeat_mask: num(rw.repeat_mask, 127, 0, 127),
      },
      sleep: {
        enabled: Boolean(rs.enabled),
        start_brightness: num(rs.start_brightness, 50, 10, 100),
        duration_minutes: num(rs.duration_minutes, 30, 1, 240),
      },
      eye: {
        enabled: Boolean(re.enabled),
        r: num(re.r, 100, 0, 100),
        g: num(re.g, 100, 0, 100),
        b: num(re.b, 100, 0, 100),
      },
    };
  }

  // The lamp's own settings and custom-firmware facts. Cheap; runs on every update so the rest of the card can rely on it.
  _rtState(v) {
    const a = v.main?.attributes || {};
    const srv = this._normRoutines(a);
    this._rtServer = srv;
    const isPatched = Boolean(a.controller_patched);
    const patchCaps = Number(a.controller_patch_caps) || 0;
    const hasMic = isPatched && (patchCaps === 0 || Boolean(patchCaps & 0x02));
    const srvMic = Boolean(a.microphone_enabled);
    if (this._rtMicOpt && a.microphone_enabled === this._rtMicOpt.val) {
      this._rtMicOpt = null;
    }
    const micOpt = this._rtMicOpt && Date.now() < this._rtMicOpt.until ? this._rtMicOpt.val : undefined;
    const srvBudget = clamp(Math.round(toNum(a.power_budget_pct) ?? 100), 100, 150);
    if (this._rtBudgetOpt && srvBudget === this._rtBudgetOpt.val) {
      this._rtBudgetOpt = null;
    }
    const budgetOpt = this._rtBudgetOpt && Date.now() < this._rtBudgetOpt.until ? this._rtBudgetOpt.val : undefined;
    this._rtFw = {
      patched: isPatched,
      isHdUpl: Boolean(v.isHdUpl),
      numPixels: toNum(a.controller_num_pixels),
      hasMic,
      hasRf: isPatched && !v.isUpl && (patchCaps === 0 || Boolean(patchCaps & 0x10)),
      hasBtn: isPatched && v.isUpl,
      hasBudget: isPatched && v.isUpl && Boolean(a.supports_power_budget),
      hasEye: Boolean(a.supports_eye_protection),
      canSync: Boolean(a.can_sync_hardware),
      push: a.state_source === "esphome_push",
      micEnabled: micOpt !== undefined ? micOpt : srvMic,
      lastRfKey: a.last_rf_key ? String(a.last_rf_key) : "",
      lastButtonEvent: v.lastButtonEvent,
      powerBudgetPct: budgetOpt !== undefined ? budgetOpt : srvBudget,
    };
    if (!this._rtDraft || !this._rtServerSigs) {
      this._rtDraft = { wake: { ...srv.wake }, sleep: { ...srv.sleep }, eye: { ...srv.eye } };
      this._rtServerSigs = {
        wake: JSON.stringify(srv.wake),
        sleep: JSON.stringify(srv.sleep),
        eye: JSON.stringify(srv.eye),
      };
    } else {
      for (const k of ["wake", "sleep", "eye"]) {
        const s = JSON.stringify(srv[k]);
        if (this._rtServerSigs[k] !== s) {
          this._rtServerSigs[k] = s;
          this._rtDraft[k] = { ...srv[k] };
        }
      }
    }
  }

  // Settings rows (flat, one open at a time, each showing its value when closed) and the Music tab's microphone block.
  // Rendered when the shape of the lamp changes; everything else is patched in place so typing never loses focus.
  _renderRoutines(v) {
    const r = this._r;
    const fw = this._rtFw;
    if (!fw) return;
    const shapeSig = [fw.hasEye, fw.canSync, fw.patched, fw.hasMic, fw.hasRf, fw.hasBtn, fw.hasBudget, v.isUpl].map(Number).join("");
    if (this._rtShapeSig !== shapeSig) {
      this._rtShapeSig = shapeSig;
      const dayDefs = [
        ["S", "Sunday"], ["M", "Monday"], ["T", "Tuesday"], ["W", "Wednesday"],
        ["T", "Thursday"], ["F", "Friday"], ["S", "Saturday"],
      ];
      const rampOpts = [15, 30, 45, 60];
      const sleepOpts = [15, 30, 45, 60];
      const eyePresets = [
        { label: "Warm night", r: 100, g: 85, b: 60 },
        { label: "Soft amber", r: 100, g: 75, b: 40 },
        { label: "Natural", r: 100, g: 100, b: 100 },
      ];
      const row = (id, title, key, inner) =>
        `<details class="ll-set" name="ll-settings" data-row="${id}"><summary><span class="ll-set-t">${title}</span><span class="ll-set-v" data-rt-txt="${key}"></span>${icon("chevR", 18)}</summary><div class="ll-set-b">${inner}</div></details>`;
      const toggle = (act, el, label) =>
        `<div class="ll-toggle-row"><b>${label}</b><button type="button" class="ll-toggle" data-act="${act}" data-rt-el="${el}" aria-pressed="false" aria-label="${label}"><i></i></button></div>`;
      const rows = [
        row(
          "wake",
          "Sunrise wake",
          "wake-sub",
          `${toggle("rt-wake-toggle", "wake-toggle", "Turn on")}
          <div class="ll-rt-row">
            <label for="ll-wake-time">Wake time</label>
            <input id="ll-wake-time" type="time" class="ll-rt-time" data-rt="wake-time">
          </div>
          ${rtSlider("ll-wake-bri", "wake-bri", "Target brightness", "wake-bri-val", 10, 100)}
          <div class="ll-rt-pills"><span class="ll-rt-lbl">Ramp</span><div class="ll-pills eq" role="group" aria-label="Sunrise ramp duration" style="--n:${rampOpts.length}">
            ${rampOpts.map((m) => `<button type="button" class="ll-pill" data-act="rt-wake-ramp" data-v="${m}">${m} min</button>`).join("")}
          </div></div>
          <div class="ll-days" role="group" aria-label="Repeat days">
            ${dayDefs.map(([lbl, full], i) => `<button type="button" class="ll-day" data-act="rt-wake-day" data-i="${i}" aria-label="${full}" aria-pressed="false">${lbl}</button>`).join("")}
          </div>
          <button type="button" class="ll-btn primary" data-act="rt-wake-save">Save sunrise wake</button>`
        ),
        row(
          "sleep",
          "Sleep fade",
          "sleep-sub",
          `${toggle("rt-sleep-toggle", "sleep-toggle", "Turn on")}
          ${rtSlider("ll-sleep-bri", "sleep-bri", "Start brightness", "sleep-bri-val", 10, 100)}
          <div class="ll-rt-pills"><span class="ll-rt-lbl">Fade</span><div class="ll-pills eq" role="group" aria-label="Sleep fade duration" style="--n:${sleepOpts.length}">
            ${sleepOpts.map((m) => `<button type="button" class="ll-pill" data-act="rt-sleep-dur" data-v="${m}">${m} min</button>`).join("")}
          </div></div>
          <button type="button" class="ll-btn primary" data-act="rt-sleep-save">Apply sleep fade</button>`
        ),
      ];
      if (fw.hasEye) {
        rows.push(
          row(
            "eye",
            "Eye care",
            "eye-sub",
            `${toggle("rt-eye-toggle", "eye-toggle", "Turn on")}
            <div class="ll-pills" role="group" aria-label="Eye care presets">
              ${eyePresets.map((p) => `<button type="button" class="ll-pill" data-act="rt-eye-preset" data-r-v="${p.r}" data-g-v="${p.g}" data-b-v="${p.b}">${p.label}</button>`).join("")}
            </div>
            <div class="ll-rgb-gains">
              ${rtSlider("ll-eye-r", "eye-r", "Red", "eye-r-val", 0, 100)}
              ${rtSlider("ll-eye-g", "eye-g", "Green", "eye-g-val", 0, 100)}
              ${rtSlider("ll-eye-b", "eye-b", "Blue", "eye-b-val", 0, 100)}
            </div>
            <button type="button" class="ll-btn primary" data-act="rt-eye-save">Apply colour balance</button>`
          )
        );
      }
      if (fw.hasBudget) {
        rows.push(
          row(
            "budget",
            "Power budget",
            "budget-sum",
            `${rtSlider("ll-fw-budget", "power-budget", "3-zone power budget", "budget-val", 100, 150, 'step="1"')}
            <p class="ll-note">Default 100% (stock 24 W). Raise only with an upgraded 24 V supply; each zone stays capped at 100%.</p>`
          )
        );
      }
      if (fw.hasRf || fw.hasBtn) {
        rows.push(
          row(
            "remote",
            "Remote and buttons",
            "remote-sum",
            `${
              fw.hasRf
                ? `<div class="ll-rf-row"><span class="ll-rf-label">Last RF remote button</span><span class="ll-rf-pill" data-rt-el="rf-pill" data-rt-txt="rf-key">None yet</span></div>
                   <p class="ll-note">Automations can trigger on <code>librevee_rf_remote</code>.</p>`
                : ""
            }
            ${
              fw.hasBtn
                ? `<div class="ll-rf-row"><span class="ll-rf-label">Last button press</span><span class="ll-rf-pill" data-rt-el="btn-pill" data-rt-txt="btn-event">None yet</span></div>
                   <p class="ll-note">Automations can trigger on <code>librevee_button</code>.</p>`
                : ""
            }`
          )
        );
      }
      rows.push(
        row(
          "about",
          "About this lamp",
          "about-sum",
          `${fw.patched ? `<span class="ll-fw-pill" data-rt-txt="fw-pill">Custom firmware</span>` : ""}
          <p class="ll-note" data-rt-txt="about-note"></p>
          ${fw.canSync ? `<button type="button" class="ll-btn" data-act="rt-sync">${icon("refresh", 16)}Sync from lamp</button>` : ""}`
        )
      );
      r.rtBody.innerHTML = rows.join("");
      r.musicMic.hidden = !fw.hasMic;
      r.musicMic.innerHTML = fw.hasMic
        ? `<div class="ll-toggle-row">
            <div><b>Hardware microphone</b><small data-rt-txt="mic-sub"></small></div>
            <button type="button" class="ll-toggle" data-act="rt-mic-toggle" data-rt-el="mic-toggle" aria-pressed="false" aria-label="Hardware microphone"><i></i></button>
          </div>
          <div class="ll-mic-meter" data-rt-el="mic-meter" hidden>
            <div class="ll-mic-bar" role="meter" aria-label="Microphone level" aria-valuemin="0" aria-valuemax="255" aria-valuenow="0" data-rt-el="mic-bar">
              <div class="ll-mic-fill" data-rt-el="mic-fill"></div>
              <div class="ll-mic-peak" data-rt-el="mic-peak"></div>
            </div>
            <span class="ll-mic-beat" data-rt-el="mic-beat">Beat</span>
          </div>`
        : "";
    }
    this._patchRoutinesDom();
  }

  _patchRoutinesDom() {
    const body = this.shadowRoot;
    const d = this._rtDraft;
    if (!d || !this._r?.rtBody?.firstChild) return;
    const pad2 = (n) => String(Math.max(0, Number(n) || 0)).padStart(2, "0");
    const active = this.shadowRoot?.activeElement;
    const setTxt = (k, t) => {
      const el = body.querySelector(`[data-rt-txt="${k}"]`);
      if (el && el.textContent !== t) el.textContent = t;
    };
    const setVal = (k, val) => {
      const el = body.querySelector(`[data-rt="${k}"]`);
      if (el && el !== active && el.value !== String(val)) el.value = String(val);
      if (el) rtFill(el);
    };

    // Sunrise wake
    const w = d.wake;
    setTxt("wake-sub", w.enabled ? `${pad2(w.hour)}:${pad2(w.minute)}, to ${w.final_brightness}%` : "Off");
    body.querySelector('[data-rt-el="wake-toggle"]')?.setAttribute("aria-pressed", String(Boolean(w.enabled)));
    setVal("wake-time", `${pad2(w.hour)}:${pad2(w.minute)}`);
    setVal("wake-bri", w.final_brightness);
    setTxt("wake-bri-val", `${w.final_brightness}%`);
    body.querySelectorAll('[data-act="rt-wake-ramp"]').forEach((b) => b.classList.toggle("is-on", Number(b.dataset.v) === w.ramp_minutes));
    body.querySelectorAll('[data-act="rt-wake-day"]').forEach((b) => {
      const on = Boolean((w.repeat_mask >> Number(b.dataset.i)) & 1);
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
    });

    // Sleep fade
    const s = d.sleep;
    setTxt("sleep-sub", s.enabled ? `${s.duration_minutes} min from ${s.start_brightness}%` : "Off");
    body.querySelector('[data-rt-el="sleep-toggle"]')?.setAttribute("aria-pressed", String(Boolean(s.enabled)));
    setVal("sleep-bri", s.start_brightness);
    setTxt("sleep-bri-val", `${s.start_brightness}%`);
    body.querySelectorAll('[data-act="rt-sleep-dur"]').forEach((b) => b.classList.toggle("is-on", Number(b.dataset.v) === s.duration_minutes));

    // Eye care
    const e = d.eye;
    setTxt("eye-sub", e.enabled ? `R${e.r} G${e.g} B${e.b}` : "Off");
    body.querySelector('[data-rt-el="eye-toggle"]')?.setAttribute("aria-pressed", String(Boolean(e.enabled)));
    setVal("eye-r", e.r);
    setVal("eye-g", e.g);
    setVal("eye-b", e.b);
    setTxt("eye-r-val", `${Math.round(50 + e.r / 2)}%`);
    setTxt("eye-g-val", `${Math.round(50 + e.g / 2)}%`);
    setTxt("eye-b-val", `${Math.round(50 + e.b / 2)}%`);
    body.querySelectorAll('[data-act="rt-eye-preset"]').forEach((b) => {
      const on = e.enabled && Number(b.dataset.rV) === e.r && Number(b.dataset.gV) === e.g && Number(b.dataset.bV) === e.b;
      b.classList.toggle("is-on", on);
    });

    const fw = this._rtFw;
    if (!fw) return;
    this._micWatch();
    setTxt("about-note", fw.push ? "Power, brightness and colour push live from the lamp. Scenes and zones show what was last set." : "Scenes and zones show what was last set. Power, brightness and colour may lag behind the lamp.");
    setTxt("about-sum", fw.patched ? "Custom firmware" : "Stock firmware");
    if (fw.patched) {
      setTxt(
        "fw-pill",
        fw.isHdUpl ? "Custom Uplighter, 2% floor, 5-channel ripple" : fw.numPixels ? `Custom ${fw.numPixels}-LED, 1% floor` : "Custom firmware"
      );
      if (fw.hasMic) {
        const micOn = Boolean(fw.micEnabled);
        setTxt("mic-sub", micOn ? "Listening for live sound level and beat" : "Off by default; turn on for live level and beat");
        body.querySelector('[data-rt-el="mic-toggle"]')?.setAttribute("aria-pressed", String(micOn));
        const meter = body.querySelector('[data-rt-el="mic-meter"]');
        if (meter) meter.hidden = !micOn;
      }
      const rfLabel = fw.lastRfKey ? (Object.hasOwn(RF_KEY_LABELS, fw.lastRfKey) ? RF_KEY_LABELS[fw.lastRfKey] : fw.lastRfKey) : "None yet";
      const btnLabel = formatButtonEvent(fw.lastButtonEvent) || "None yet";
      if (fw.hasRf) {
        setTxt("rf-key", rfLabel);
        body.querySelector('[data-rt-el="rf-pill"]')?.classList.toggle("is-set", Boolean(fw.lastRfKey));
      }
      if (fw.hasBtn) {
        setTxt("btn-event", btnLabel);
        body.querySelector('[data-rt-el="btn-pill"]')?.classList.toggle("is-set", Boolean(formatButtonEvent(fw.lastButtonEvent)));
      }
      setTxt("remote-sum", fw.hasRf ? rfLabel : btnLabel);
      if (fw.hasBudget) {
        const pct = clamp(Math.round(fw.powerBudgetPct ?? 100), 100, 150);
        setVal("power-budget", pct);
        setTxt("budget-val", `${pct}%`);
        setTxt("budget-sum", `${pct}%`);
      }
    }
  }

  _onRoutineInput(inp, committed = false) {
    const k = inp.dataset.rt;
    if (inp.type === "range") rtFill(inp);
    if (k === "power-budget") {
      const pct = clamp(Math.round(Number(inp.value) || 100), 100, 150);
      this._rtBudgetOpt = { val: pct, until: Date.now() + 1500 };
      if (this._rtFw) this._rtFw.powerBudgetPct = pct;
      this._patchRoutinesDom();
      if (committed) this._sendPowerBudget(pct);
      return;
    }
    if (!this._rtDraft) return;
    if (k === "wake-time") {
      const [h, m] = String(inp.value || "").split(":").map(Number);
      if (Number.isFinite(h) && Number.isFinite(m)) {
        this._rtDraft.wake.hour = clamp(h, 0, 23);
        this._rtDraft.wake.minute = clamp(m, 0, 59);
      }
    } else if (k === "wake-bri") {
      this._rtDraft.wake.final_brightness = clamp(Number(inp.value), 10, 100);
    } else if (k === "sleep-bri") {
      this._rtDraft.sleep.start_brightness = clamp(Number(inp.value), 10, 100);
    } else if (k === "eye-r" || k === "eye-g" || k === "eye-b") {
      this._rtDraft.eye[k.slice(-1)] = clamp(Number(inp.value), 0, 100);
    }
    this._patchRoutinesDom();
  }

  async _sendPowerBudget(percent) {
    const pct = clamp(Math.round(percent), 100, 150);
    this._rtBudgetOpt = { val: pct, until: Date.now() + 2500 };
    if (this._rtFw) this._rtFw.powerBudgetPct = pct;
    this._patchRoutinesDom();
    const ok = await this._call("librevee", "set_power_budget", {
      entity_id: this._map.primary,
      percent: pct,
    });
    if (ok) {
      this._toast(`Power budget set to ${pct}%`);
    } else {
      this._rtBudgetOpt = null;
      if (!this._v) return;
      this._renderRoutines(this._v);
      // The repaint leaves a focused control alone, and the thumb that was just dragged still has focus.
      const inp = this.shadowRoot.querySelector('[data-rt="power-budget"]');
      if (inp) {
        inp.value = String(this._v.powerBudgetPct);
        rtFill(inp);
      }
    }
  }

  async _sendWake() {
    const w = this._rtDraft?.wake;
    if (!w) return;
    const ok = await this._call("librevee", "set_wake", {
      entity_id: this._map.primary,
      enabled: Boolean(w.enabled),
      hour: w.hour,
      minute: w.minute,
      final_brightness: w.final_brightness,
      ramp_minutes: w.ramp_minutes,
      repeat_mask: w.repeat_mask,
    });
    if (ok) this._toast(w.enabled ? "Sunrise wake saved" : "Sunrise wake turned off");
    else if (this._rtServer) {
      this._rtDraft.wake = { ...this._rtServer.wake };
      this._patchRoutinesDom();
    }
  }

  async _sendSleep() {
    const s = this._rtDraft?.sleep;
    if (!s) return;
    const ok = await this._call("librevee", "set_sleep", {
      entity_id: this._map.primary,
      enabled: Boolean(s.enabled),
      start_brightness: s.start_brightness,
      duration_minutes: s.duration_minutes,
    });
    if (ok) this._toast(s.enabled ? `Sleep fade started (${s.duration_minutes} min)` : "Sleep fade stopped");
    else if (this._rtServer) {
      this._rtDraft.sleep = { ...this._rtServer.sleep };
      this._patchRoutinesDom();
    }
  }

  async _sendEye() {
    const e = this._rtDraft?.eye;
    if (!e) return;
    const ok = await this._call("librevee", "set_eye_protection", {
      entity_id: this._map.primary,
      enabled: Boolean(e.enabled),
      r: e.r,
      g: e.g,
      b: e.b,
    });
    if (ok) this._toast(e.enabled ? "Eye protection applied" : "Eye protection turned off");
    else if (this._rtServer) {
      this._rtDraft.eye = { ...this._rtServer.eye };
      this._patchRoutinesDom();
    }
  }

  async _toggleMic() {
    const fw = this._rtFw;
    if (!fw || !fw.patched) return;
    const next = !fw.micEnabled;
    fw.micEnabled = next;
    this._rtMicOpt = { val: next, until: Date.now() + 2500 };
    this._patchRoutinesDom();
    const ok = await this._call("librevee", "set_microphone", {
      entity_id: this._map.primary,
      enabled: next,
    });
    if (ok) {
      this._toast(next ? "Hardware microphone turned on" : "Hardware microphone turned off");
    } else {
      this._rtMicOpt = null;
      if (this._v) this._renderRoutines(this._v);
    }
  }

  // The live sound level comes over its own subscription, open only while the meter is on screen.
  _micWatch() {
    const want = this._ws.open && this._tab === "music" && this._rtFw?.hasMic && this._rtFw.micEnabled ? this._map?.primary : null;
    if (want === (this._mic?.id ?? null)) return;
    this._mic?.sub.then((unsub) => unsub?.()).catch(() => {});
    this._mic = null;
    this._micPaint({});
    if (!want || typeof this._hass?.connection?.subscribeMessage !== "function") return;
    const mic = { id: want };
    this._mic = mic;
    mic.sub = this._hass.connection
      .subscribeMessage((m) => this._mic === mic && this._micPaint(m), { type: "librevee/microphone/subscribe", entity_id: want })
      .catch(() => {
        // Refused, e.g. Home Assistant is still starting: the next update after a pause tries again.
        window.setTimeout(() => {
          if (this._mic === mic) this._mic = null;
        }, 5000);
        return null;
      });
  }

  _micPaint({ level, peak, beat }) {
    const meter = this.shadowRoot.querySelector('[data-rt-el="mic-meter"]');
    if (!meter) return;
    const lvl = clamp(toNum(level) ?? 0, 0, 255);
    const pk = (clamp(toNum(peak) ?? 0, 0, 255) / 255) * 100;
    meter.querySelector('[data-rt-el="mic-bar"]').setAttribute("aria-valuenow", String(lvl));
    meter.querySelector('[data-rt-el="mic-fill"]').style.width = `${((lvl / 255) * 100).toFixed(1)}%`;
    meter.querySelector('[data-rt-el="mic-peak"]').style.left = `calc(${pk.toFixed(1)}% - ${((2 * pk) / 100).toFixed(2)}px)`;
    meter.querySelector('[data-rt-el="mic-beat"]').classList.toggle("is-on", Boolean(beat));
  }

  _musicIsOn() {
    const sw = this._st("musicSwitch");
    const mode = this._st("musicMode");
    if (!sw && !mode) return false;
    const optOn = this._getOpt("music", sw);
    return sw ? (optOn !== undefined ? optOn : sw.state === "on") : Boolean(mode && !isNoneOption(mode.state) && isUsable(mode));
  }

  _updateMusic(v) {
    const r = this._r;
    const sw = this._st("musicSwitch");
    const mode = this._st("musicMode");
    const sens = this._st("musicSens");
    if (!sw && !mode) return;
    const on = this._musicIsOn();
    const opts = (mode?.attributes?.options || []).filter((o) => !isNoneOption(o));
    const cur = mode && isUsable(mode) && !isNoneOption(mode.state) ? mode.state : "";
    const key = [on, cur, opts.join("\u0001"), Boolean(sens)].join("|");
    if (this._musicSig !== key) {
      this._musicSig = key;
      this._musicSens = null;
      r.musicBody.innerHTML = `
        ${sw ? `<div class="ll-toggle-row"><div><b>Lights follow the sound</b><small>${on ? "Music mode is on" : "Music mode is off"}</small></div><button type="button" class="ll-toggle" data-act="music-toggle" aria-pressed="${on}" aria-label="Music mode"><i></i></button></div>` : ""}
        ${opts.length ? `<div class="ll-styles" role="group" aria-label="Music style">${opts.map((o) => `<button type="button" class="ll-style${o === cur ? " is-on" : ""}" data-act="music-mode" data-name="${esc(o)}" aria-pressed="${o === cur}"><b>${esc(o)}</b>${o === cur && MUSIC_HINTS[o.toLowerCase()] ? `<small>${MUSIC_HINTS[o.toLowerCase()]}</small>` : ""}</button>`).join("")}</div>` : ""}
        ${sens ? `<div data-r="sensSlot"></div>` : ""}`;
      if (sens) {
        this._musicSens = makeSlider({
          label: "Sensitivity",
          min: toNum(sens.attributes.min) ?? 0,
          max: toNum(sens.attributes.max) ?? 100,
          format: (x) => `${Math.round(x)}%`,
          onInput: (x) => this._call("number", "set_value", { entity_id: this._map.musicSens, value: x }),
          onChange: (x) => this._call("number", "set_value", { entity_id: this._map.musicSens, value: x }),
        });
        r.musicBody.querySelector('[data-r="sensSlot"]').appendChild(this._musicSens.el);
      }
    }
    if (this._musicSens) this._musicSens.set(toNum(sens.state));
  }

  // ----- commands -----

  // Home Assistant rejects with {code, message}. The toast says it in plain words and the controls fall back to the lamp's real state.
  _errText(err, fallback = "The lamp did not take that. Try again.") {
    const m = typeof err === "string" ? err : err?.message;
    return String(m || "").trim() || fallback;
  }

  _call(domain, service, data) {
    if (!this._hass) return Promise.resolve();
    return Promise.resolve(this._hass.callService(domain, service, data)).then(
      () => true,
      (err) => {
        refusals++;
        this._opt = {};
        this._rtMicOpt = null;
        this._motorOpt = null;
        this._rtBudgetOpt = null;
        this._toast(this._errText(err));
        this._render(true);
        return false;
      }
    );
  }

  _zoneLightEid(key) {
    return this._map[ZONES.find((z) => z.key === key).light];
  }

  _setBrightness(pct) {
    const t = this._target();
    const eid = t === "all" ? this._map.primary : this._zoneLightEid(t);
    if (!eid) return;
    this._call("light", "turn_on", { entity_id: eid, brightness_pct: Math.round(clamp(pct, 1, 100)) });
  }

  _setColour(rgb, kelvin) {
    const t = this._target();
    const eid = t === "all" ? this._map.primary : this._zoneLightEid(t);
    if (!eid) return;
    const data = { entity_id: eid };
    if (rgb) data.rgb_color = rgb;
    else data.color_temp_kelvin = Math.round(clamp(kelvin, ...MODELS[this._model].kelvin));
    this._call("light", "turn_on", data);
  }

  _setSpeed(v) {
    if (this._map.speed) this._call("number", "set_value", { entity_id: this._map.speed, value: Math.round(v) });
  }

  _power() {
    const v = this._v;
    if (!v || v.offline) return;
    // while previewing the lamp looks on: power then means stop the preview and switch off
    const next = this._pv ? false : !v.on;
    const go = () => {
      this._setOpt("power", next, v.main);
      this._call("light", next ? "turn_on" : "turn_off", { entity_id: this._map.primary });
      this._update();
    };
    if (this._pv) this._pvStop().then(go);
    else go();
  }

  _toggleZone(key) {
    const v = this._v;
    const z = ZONES.find((x) => x.key === key);
    const zv = v.zones[key];
    const next = !zv.on;
    const loser = next ? this._willTurnOff(key, v.zones) : null;
    const swEid = this._map[z.sw];
    const lEid = this._map[z.light];
    const ref = this._st(z.sw) || this._st(z.light);
    this._setOpt(`zone:${key}`, next, ref);
    if (loser) {
      const lz = ZONES.find((x) => x.key === loser);
      this._setOpt(`zone:${loser}`, false, this._st(lz.sw) || this._st(lz.light));
    }
    if (swEid) this._call("switch", next ? "turn_on" : "turn_off", { entity_id: swEid });
    else if (lEid) this._call("light", next ? "turn_on" : "turn_off", { entity_id: lEid });
    this._update();
  }

  // ----- explore -----

  _tileHtml(it) {
    const art = it.img
      ? `<img src="${esc(it.img)}" alt="" loading="lazy" decoding="async" draggable="false">`
      : "";
    const badge = it.active ? `<span class="ll-tile-badge"><i class="ll-live"></i>Running</span>` : "";
    let fab = "";
    if (it.fab === "fav") {
      fab = `<button type="button" class="ll-tile-fab" data-act="fav" data-name="${esc(it.name)}" aria-pressed="${it.fav ? "true" : "false"}" aria-label="${it.fav ? "Remove from favourites" : "Add to favourites"}">${icon("star", 20)}</button>`;
    } else if (it.fab === "more") {
      fab = `<button type="button" class="ll-tile-fab" data-act="look-open" data-kind="${it.kind}" data-name="${esc(it.name)}" aria-label="Manage ${esc(it.name)}">${icon("more", 20)}</button>`;
    }
    const attrs = `data-act="tile" data-src="${it.src}" data-kind="${it.kind || ""}" data-name="${esc(it.name)}" data-id="${esc(it.id || "")}"`;
    const meta = it.meta
      ? `<span class="ll-tile-meta">${it.meta.map(([ic, t]) => `<span>${icon(ic, 13)}${esc(t)}</span>`).join("")}</span>`
      : `<span class="ll-tile-sub">${esc(it.sub || "")}</span>`;
    return `<div class="ll-tile${it.active ? " is-active" : ""}"><button type="button" class="ll-tile-hit" ${attrs} aria-label="${esc(it.name)}${it.active ? ", running" : ""}"><span class="ll-tile-art" style="--ta:${esc(it.bg)}">${art}${badge}</span><span class="ll-tile-body"><span class="ll-tile-name">${esc(it.name)}</span>${meta}</span></button>${fab}</div>`;
  }

  // "Tap a scene to: Play | Preview" shows only where the lamp's Librevee can preview (not for palettes: they open a sheet).
  _paintTapMode() {
    const el = this._r.tapMode;
    el.hidden = !this._pvOk() || this._ui.src === "palettes";
    for (const b of el.querySelectorAll("button")) {
      const on = b.dataset.v === this._ui.tapMode;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
    }
  }

  // Long lists (Scenes chunks, remote palette pages) grow only on purpose: one extra page per scroll to the end,
  // at most two automatic pages when the list is too short to scroll, then a plain "Show more" button.
  // Never while the workspace is closed or a sheet covers it.
  _moreOpen() {
    const r = this._r;
    return this._ws.open && this._tab === "scenes" && !this._ui.sheet && r.wsBody.clientHeight > 0;
  }

  _afterExplore() {
    const m = (this._more ||= { fill: 0, busy: false, last: 0, key: "" });
    const c = this._pal;
    const key = [this._ui.src, this._ui.q, this._ui.chip, c.source, c.sort, c.tag].join("|");
    if (key !== m.key) {
      m.key = key;
      m.fill = 0;
    }
    window.cancelAnimationFrame(m.raf);
    m.raf = window.requestAnimationFrame(() => this._moreCheck(false));
  }

  _moreCheck(user) {
    const m = this._more;
    const mark = this._r.gridFoot.querySelector("[data-more]");
    if (!m || !mark || m.busy || !this._moreOpen()) return;
    const body = this._r.wsBody;
    if (user) {
      const near = body.scrollTop + body.clientHeight >= body.scrollHeight - 320;
      if (near && Date.now() > m.last + 600) this._loadMore();
      return;
    }
    if (body.scrollHeight > body.clientHeight + 24) {
      mark.hidden = true;
      return;
    }
    if (m.fill < 2) {
      m.fill += 1;
      this._loadMore();
    } else mark.hidden = false;
  }

  _loadMore() {
    const m = this._more;
    if (m.busy) return;
    if (this._ui.src === "palettes") {
      if (!this._pal.more || this._pal.status === "loading") return;
      m.busy = true;
      this._pal.page += 1;
      this._fetchPalettes(true);
      return;
    }
    m.last = Date.now();
    this._ui.limit += SCENE_CHUNK;
    this._updateExplore(this._v, true);
  }

  _stateHtml(ic, title, text, action) {
    return `<div class="ll-state"><span class="ll-state-ic">${icon(ic, 26)}</span><h4>${esc(title)}</h4><p>${esc(text)}</p>${action || ""}</div>`;
  }

  _skeleton(n = 8) {
    return `<div class="ll-tiles" aria-busy="true" aria-label="Loading">${'<div class="ll-skel"></div>'.repeat(n)}</div>`;
  }

  _chipsHtml(chips) {
    return chips
      .map(
        (c) =>
          `<button type="button" class="ll-chip${c.key === this._ui.chip ? " is-on" : ""}" data-act="chip" data-chip="${esc(c.key)}" aria-pressed="${c.key === this._ui.chip}">${esc(c.label)}${c.n != null ? ` <small>${c.n}</small>` : ""}</button>`
      )
      .join("");
  }

  _updateExplore(v, force) {
    if (!v) return;
    const r = this._r;
    const ui = this._ui;
    this._paintTapMode();
    for (const b of r.srcBtns) b.setAttribute("aria-selected", b.dataset.src === ui.src ? "true" : "false");
    r.q.placeholder = "Search";
    r.q.setAttribute("aria-label", ui.src === "govee" ? "Search scenes" : ui.src === "looks" ? "Search your looks" : "Search palettes");
    r.qclear.hidden = !ui.q;
    r.palSrc.hidden = ui.src !== "palettes";
    if (ui.src === "palettes" && this._pal.status === "idle") {
      this._fetchPalettes(false);
      return;
    }
    const c = this._pal;
    const st = this._st("scene");
    const sceneCat = st ? this._catalogue(st) : null;
    const look = v.look ? `${v.look.kind}:${v.look.name}` : "";
    const sig = [
      ui.src,
      ui.chip,
      ui.q,
      ui.limit,
      v.scene,
      look,
      this._store.fav.join("\u0001"),
      this._store.recent.join("\u0001"),
      sceneCat?.id,
      this._lookNames("snap").join("\u0001"),
      this._lookNames("diy").join("\u0001"),
      ui.src === "palettes" ? [c.status, c.items.length, c.source, c.sort, c.tag, c.more].join("|") : "",
      ui.refreshUntil > Date.now() ? 1 : 0,
      ui.theme,
      ui.busy,
      v.isHd ? 1 : 0,
      v.isHdUpl ? 1 : 0,
      v.offline ? 1 : 0,
      this._pvActive() ? this._pv.key : "",
    ].join("|");
    if (!force && ui.sig === sig) return;
    ui.sig = sig;
    if (r.unlocked) r.unlocked.hidden = true;
    r.themes.hidden = true;
    r.searchRow.hidden = false;
    if (ui.src === "govee") this._exploreGovee(v, st, sceneCat);
    else if (ui.src === "looks") this._exploreLooks(v);
    else this._explorePalettes();
    this._afterExplore();
  }

  _exploreGovee(v, st, cat) {
    const r = this._r;
    const ui = this._ui;
    if (!st || !cat) {
      r.chips.innerHTML = "";
      r.grid.innerHTML = this._stateHtml("sparkle", "Scenes are not available yet", "Check that the Librevee integration is set up for this lamp.");
      r.gridFoot.innerHTML = "";
      return;
    }
    if (ui.theme) {
      r.searchRow.hidden = true;
      this._exploreTheme(v, st, cat);
      return;
    }
    this._renderUnlockedRail(v);
    this._renderThemeRail();
    const icons = st.attributes?.icons && typeof st.attributes.icons === "object" ? st.attributes.icons : {};
    const fav = this._store.fav.filter((n) => cat.catOf.has(n));
    const recent = this._store.recent.filter((n) => cat.catOf.has(n));
    const chips = [{ key: "all", label: "All", n: cat.all.length }];
    if (fav.length) chips.push({ key: "fav", label: "Favourites", n: fav.length });
    if (recent.length) chips.push({ key: "recent", label: "Recent", n: recent.length });
    if (cat.cats.length > 1) for (const c of cat.cats) chips.push({ key: `c:${c.name}`, label: c.name, n: c.scenes.length });
    if (!chips.some((c) => c.key === ui.chip)) ui.chip = "all";
    // The two showcase rails belong to the unfiltered list; a category, favourites or a search brings the tiles up.
    if (ui.chip !== "all" || ui.q.trim()) {
      if (r.unlocked) r.unlocked.hidden = true;
      r.themes.hidden = true;
    }
    r.chips.innerHTML = this._chipsHtml(chips);

    const q = ui.q.trim().toLowerCase();
    const matches = (name) => !q || name.toLowerCase().includes(q) || (cat.catOf.get(name) || "").toLowerCase().includes(q);
    const favSet = new Set(this._store.fav);
    let groups;
    if (ui.chip === "fav") groups = [{ name: "", scenes: fav }];
    else if (ui.chip === "recent") groups = [{ name: "", scenes: recent }];
    else if (ui.chip.startsWith("c:")) groups = cat.cats.filter((c) => `c:${c.name}` === ui.chip).map((c) => ({ name: "", scenes: c.scenes }));
    else groups = q || cat.cats.length < 2 ? [{ name: "", scenes: cat.all }] : cat.cats.map((c) => ({ name: c.name, scenes: c.scenes }));
    groups = groups.map((g) => ({ ...g, scenes: g.scenes.filter(matches) })).filter((g) => g.scenes.length);
    const total = groups.reduce((s, g) => s + g.scenes.length, 0);
    let budget = ui.limit;
    let shown = 0;
    let html = "";
    for (const g of groups) {
      if (budget <= 0) break;
      const take = g.scenes.slice(0, budget);
      budget -= take.length;
      shown += take.length;
      const tiles = take
        .map((name) =>
          this._tileHtml({
            src: "govee",
            name,
            sub: !g.name && !ui.chip.startsWith("c:") && cat.cats.length > 1 ? cat.catOf.get(name) || "" : "",
            img: icons[name] || "",
            bg: tileArt(name),
            active: name === v.scene,
            fav: favSet.has(name),
            fab: "fav",
          })
        )
        .join("");
      html += `<div class="ll-group">${g.name ? `<div class="ll-group-h">${esc(g.name)}<small>${g.scenes.length}</small></div>` : ""}<div class="ll-tiles">${tiles}</div></div>`;
    }
    if (!total) {
      const msg = q
        ? this._stateHtml("search", "No scenes match", `Nothing for “${ui.q.trim()}”. Try a shorter word or another category.`)
        : ui.chip === "fav"
          ? this._stateHtml("star", "No favourites yet", "Tap the star on any scene to keep it here.")
          : this._stateHtml("history", "Nothing played yet", "Scenes you play show up here.");
      html = msg;
    }
    r.grid.innerHTML = html;
    const refreshing = ui.refreshUntil > Date.now();
    r.gridFoot.innerHTML = `
      ${total > shown ? MORE_MARK : ""}
      ${this._map.refresh ? `<button type="button" class="ll-btn ghost wide" data-act="refresh" ${refreshing ? "disabled" : ""}>${icon("refresh", 16)}${refreshing ? "Asking Govee for scenes" : "Refresh scene list"}</button>` : ""}`;
  }

  // 1-tap showcase strip for patched H6072 (132-LED) and patched H60B0 (Uplighter); hidden on stock lamps.
  _renderUnlockedRail(v) {
    const el = this._r.unlocked;
    if (!el) return;
    const presets = v.isHd ? UNLOCKED_PRESETS.h6072 : v.isHdUpl ? UNLOCKED_PRESETS.h60b0 : null;
    const hide = !presets || Boolean(this._ui.q.trim());
    el.hidden = hide;
    if (hide) return;
    const pvKey = this._pvActive() ? this._pv.key : "";
    const sig = `${this._model}|${v.isHd ? 1 : 0}|${v.isHdUpl ? 1 : 0}|${v.offline ? 1 : 0}|${pvKey}`;
    if (el.dataset.sig === sig) return;
    el.dataset.sig = sig;
    const cards = presets
      .map((p) => {
        const active = pvKey === `unlock:${p.id}`;
        const grad = `linear-gradient(125deg, ${p.colors.join(", ")})`;
        return `<button type="button" class="ll-unlock${active ? " is-active" : ""}" data-act="unlock-preset" data-id="${esc(p.id)}" aria-pressed="${active}" ${v.offline ? "disabled" : ""}>
          <span class="ll-unlock-bar" style="--ug:${grad}"><span class="ll-unlock-ic">${icon(p.icon, 15)}</span></span>
          <span class="ll-unlock-name">${esc(p.name)}</span>
          <span class="ll-unlock-sub">${esc(p.sub)}</span>
        </button>`;
      })
      .join("");
    el.innerHTML = `<div class="ll-group-h">Try unlocked features<small>${PREVIEW_SECONDS} s live preview</small></div><div class="ll-rail ll-unlock-rail" role="group" aria-label="Try unlocked features">${cards}</div>`;
  }

  async _playUnlockedPreset(id) {
    const v = this._v;
    if (!v || v.offline) return;
    const list = v.isHd ? UNLOCKED_PRESETS.h6072 : v.isHdUpl ? UNLOCKED_PRESETS.h60b0 : null;
    const preset = list?.find((p) => p.id === id);
    if (!preset) return;
    if (preset.needsMic && !v.micEnabled) {
      this._rtMicOpt = { val: true, until: Date.now() + 2500 };
      if (this._rtFw) this._rtFw.micEnabled = true;
      this._patchRoutinesDom();
      const micOk = await this._call("librevee", "set_microphone", {
        entity_id: this._map.primary,
        enabled: true,
      });
      if (micOk) {
        this._toast("Turned hardware mic on for preview");
      } else {
        this._rtMicOpt = null;
        if (this._v) this._update();
        this._toast("Hardware mic is off; turn it on in Routines & lamp settings");
      }
      if (!this._v || this._v.offline) return;
    }
    const spec = JSON.parse(JSON.stringify(preset.spec));
    if (this._hdBeforePreview === undefined) {
      this._hdBeforePreview = this._hd ? JSON.parse(JSON.stringify(this._hd)) : null;
    }
    this._hdHydrate(spec, true);
    if (this._pvOk()) {
      const res = await this._pvStart({ type: "stream", name: preset.name, spec }, preset.name, { key: `unlock:${preset.id}`, keepHd: true });
      if (res === true || res === false) return;
    }
    this._hdBeforePreview = undefined;
    const ok = await this._hdApplyNow(preset.name);
    if (ok) this._toast(`Playing “${preset.name}”`);
  }

  // A tile per theme: moods, then seasons, then holidays, with a holiday that is close moved to the front.
  _renderThemeRail() {
    const r = this._r;
    const ui = this._ui;
    const now = new Date();
    const hol = nearHoliday(now);
    const sig = `${now.toDateString()}|${hol?.theme.id || ""}`;
    r.themes.hidden = Boolean(ui.q.trim());
    if (r.themes.dataset.sig === sig) return;
    r.themes.dataset.sig = sig;
    const rank = { mood: 1, season: 2, holiday: 3 };
    const kindName = { mood: "Mood", season: "Season", holiday: "Holiday" };
    const list = [...THEMES].sort((a, b) => (hol?.theme.id === a.id ? 0 : rank[a.kind]) - (hol?.theme.id === b.id ? 0 : rank[b.kind]));
    r.themes.innerHTML = `<div class="ll-group-h">Themes<small>moods, seasons and holidays</small></div><div class="ll-rail ll-theme-rail">${list
      .map((t) => {
        const near = hol && hol.theme.id === t.id;
        return `<button type="button" class="ll-theme${near ? " is-near" : ""}" data-act="theme" data-theme="${t.id}" style="--ta:${themeArt(t)}"><span class="ll-theme-art"></span><span class="ll-theme-name">${esc(t.label)}</span><small>${near ? daysText(hol.days) : kindName[t.kind]}</small></button>`;
      })
      .join("")}</div>`;
  }

  // One theme: a "make me one" action, ready-made palettes, and the Govee scenes that fit.
  _exploreTheme(v, st, cat) {
    const r = this._r;
    const ui = this._ui;
    const t = THEMES.find((x) => x.id === ui.theme);
    if (!t) {
      ui.theme = "";
      this._exploreGovee(v, st, cat);
      return;
    }
    r.chips.innerHTML = "";
    const icons = st.attributes?.icons && typeof st.attributes.icons === "object" ? st.attributes.icons : {};
    const names = themeScenes(t, cat);
    const hol = nearHoliday(new Date());
    const near = hol && hol.theme.id === t.id ? hol : null;
    const kindName = { mood: "Mood", season: "Season", holiday: "Holiday" }[t.kind];
    const busy = ui.busy === "theme" || ui.busy === "palette";
    const favSet = new Set(this._store.fav);
    const shown = names.slice(0, ui.limit);
    const tiles = shown
      .map((name) => this._tileHtml({ src: "govee", name, sub: "", img: icons[name] || "", bg: tileArt(name), active: name === v.scene, fav: favSet.has(name), fab: "fav" }))
      .join("");
    r.grid.innerHTML = `
      <div class="ll-theme-page">
        <button type="button" class="ll-btn sm ghost ll-back" data-act="theme-back">${icon("chevL", 16)}All themes</button>
        <div class="ll-theme-hero" style="--ta:${themeArt(t)}"><h3>${esc(t.label)}</h3><p>${kindName}${near ? `, ${daysText(near.days).toLowerCase()}` : ""}</p></div>
        <button type="button" class="ll-surprise${busy ? " is-busy" : ""}" data-act="theme-make" ${busy || v.offline ? "disabled" : ""} aria-busy="${busy}">
          <span class="ll-surprise-ic">${icon("sparkle", 24)}</span>
          <span class="ll-surprise-tx"><b>Make me one</b><small>${busy ? "Working on it" : "A new look in this mood, opened in Create"}</small></span>
        </button>
        <div class="ll-group-h">Palettes<small>${t.palettes.length}</small></div>
        <div class="ll-ideas">${t.palettes.map((p, i) => `<button type="button" class="ll-pal" data-act="theme-pal" data-i="${i}" ${busy || v.offline ? "disabled" : ""}><i style="--g:linear-gradient(to right,${p.stops.join(",")})"></i>${esc(p.name)}</button>`).join("")}</div>
        <div class="ll-group-h">Govee scenes<small>${names.length}</small></div>
        ${names.length ? `<div class="ll-tiles">${tiles}</div>` : this._stateHtml("search", "No Govee scenes for this theme", "The palettes and Make me one above still work.")}
      </div>`;
    r.gridFoot.innerHTML = names.length > shown.length ? MORE_MARK : "";
  }

  _exploreLooks(v) {
    const r = this._r;
    const ui = this._ui;
    const snap = this._lookNames("snap");
    const diy = this._lookNames("diy");
    const chips = [{ key: "all", label: "All", n: snap.length + diy.length }];
    if (snap.length) chips.push({ key: "snap", label: "Mine", n: snap.length });
    if (diy.length) chips.push({ key: "diy", label: "Govee DIY", n: diy.length });
    if (!chips.some((c) => c.key === ui.chip)) ui.chip = "all";
    r.chips.innerHTML = this._chipsHtml(chips);
    const q = ui.q.trim().toLowerCase();
    const previews = (kind) => this._st(kind === "diy" ? "diy" : "looks")?.attributes?.previews || {};
    const items = [];
    for (const kind of ["snap", "diy"]) {
      if (ui.chip !== "all" && ui.chip !== kind) continue;
      const pv = previews(kind);
      for (const name of kind === "snap" ? snap : diy) {
        if (q && !name.toLowerCase().includes(q)) continue;
        items.push({
          src: "looks",
          kind,
          name,
          sub: kind === "snap" ? "Saved look" : "Govee DIY",
          bg: tileArt(name, pv[name]),
          active: v.look?.kind === kind && v.look.name === name,
          fab: "more",
        });
      }
    }
    const tiles = items.slice(0, ui.limit).map((it) => this._tileHtml(it)).join("");
    const create = q
      ? ""
      : `<div class="ll-tile ll-tile-new"><button type="button" class="ll-tile-hit" data-act="go-studio" aria-label="Create a new look"><span class="ll-tile-art">${icon("plus", 28)}</span><span class="ll-tile-body"><span class="ll-tile-name">New look</span><span class="ll-tile-sub">Make one in Create</span></span></button></div>`;
    if (!items.length && q) {
      r.grid.innerHTML = this._stateHtml("search", "No looks match", `Nothing for “${ui.q.trim()}”.`);
    } else if (!items.length) {
      r.grid.innerHTML = this._stateHtml(
        "bookmark",
        "No saved looks yet",
        "Colour your lamp in Create, then save it here to bring it back with one tap.",
        `<button type="button" class="ll-btn primary" data-act="go-studio">${icon("brush", 18)}Open Create</button>`
      );
    } else {
      r.grid.innerHTML = `<div class="ll-tiles">${create}${tiles}</div>`;
    }
    r.gridFoot.innerHTML = items.length > ui.limit ? MORE_MARK : "";
  }

  _explorePalettes() {
    const r = this._r;
    const c = this._pal;
    const cfg = PAL_SOURCES[c.source];
    const chip = (act, v, label, on) => `<button type="button" class="ll-chip${on ? " is-on" : ""}" data-act="${act}" data-v="${esc(v)}" aria-pressed="${on}">${esc(label)}</button>`;
    r.palSrc.innerHTML = Object.entries(PAL_SOURCES)
      .map(([k, s]) => `<button type="button" role="tab" data-act="psrc" data-psrc="${k}" aria-selected="${c.source === k}">${esc(s.label)}</button>`)
      .join("");
    const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
    r.chips.innerHTML = [
      ...cfg.sorts.map(([k, l]) => chip("psort", k, l, c.sort === k)),
      ...(cfg.sorts.length && cfg.tags.length ? ['<span class="ll-chip-sep" aria-hidden="true"></span>'] : []),
      ...(cfg.tags.length ? [chip("ptag", "", "All", !c.tag), ...cfg.tags.map((t) => chip("ptag", t, cap(t), c.tag === t))] : []),
    ].join("");
    r.gridFoot.innerHTML = "";
    if (c.status === "loading") {
      r.grid.innerHTML = this._skeleton(8);
    } else if (c.status === "unsupported") {
      r.grid.innerHTML = this._stateHtml("palette", "Palettes need a newer Librevee", "Update the Librevee integration to browse free colour palettes and gradients.");
    } else if (c.status === "error") {
      const alt = c.source === "lifx" ? "" : `<button type="button" class="ll-btn" data-act="psrc" data-psrc="lifx">${icon("palette", 16)}Show moods</button>`;
      r.grid.innerHTML = this._stateHtml("offline", "Could not load palettes", "Check the connection and try again. Moods work without internet.", `<div class="ll-state-acts"><button type="button" class="ll-btn" data-act="pal-retry">${icon("refresh", 16)}Try again</button>${alt}</div>`);
    } else if (!c.items.length) {
      r.grid.innerHTML = this._stateHtml("search", "No palettes found", this._ui.q.trim() ? `Nothing for “${this._ui.q.trim()}”.` : c.tag ? "Nothing with that tag yet." : "Nothing here yet.");
    } else {
      r.grid.innerHTML = `<div class="ll-ptiles">${c.items
        .map((p) => {
          const sub = p.likes != null ? `<span>${icon("heart", 13)}${this._short(p.likes)}</span>` : p.tags[0] ? `<span>${esc(cap(p.tags[0]))}</span>` : "";
          return `<button type="button" class="ll-pt" data-act="pal" data-id="${esc(p.id)}" aria-label="${esc(p.title)}"><span class="ll-pt-art" style="--pg:${esc(palCss(p))}"></span><span class="ll-pt-name">${esc(p.title)}</span><span class="ll-pt-sub">${sub}</span></button>`;
        })
        .join("")}</div>`;
      r.gridFoot.innerHTML = `${c.more ? MORE_MARK : ""}<p class="ll-credit">${esc(cfg.credit)}</p>`;
    }
  }

  _short(n) {
    n = Number(n) || 0;
    return n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : String(n);
  }

  _queuePalettes() {
    const c = this._pal;
    window.clearTimeout(c.timer);
    c.timer = window.setTimeout(() => this._fetchPalettes(false), 350);
    this._r.qclear.hidden = !this._ui.q;
  }

  async _fetchPalettes(append) {
    const c = this._pal;
    if (!this._hass || !this._map) return;
    if (typeof this._hass.callWS !== "function") {
      c.status = "unsupported";
      this._updateExplore(this._v, true);
      return;
    }
    const req = ++c.req;
    if (!append) {
      c.status = "loading";
      c.page = 1;
    }
    this._updateExplore(this._v, true);
    try {
      const res = await this._hass.callWS({ type: "librevee/palettes/search", source: c.source, sort: c.sort, query: this._ui.q.trim(), tag: c.tag, page: c.page - 1 });
      if (req !== c.req) return;
      const items = (Array.isArray(res?.items) ? res.items : []).map(palNorm).filter(Boolean);
      c.items = append ? c.items.concat(items) : items;
      c.more = Boolean(res?.has_more);
      c.status = "ready";
    } catch (err) {
      if (req !== c.req) return;
      c.status = err?.code === "unknown_command" ? "unsupported" : "error";
    }
    if (this._more) {
      this._more.busy = false;
      this._more.last = Date.now();
    }
    this._updateExplore(this._v, true);
  }

  // ----- sheet and toast -----

  _openSheet(sheet) {
    this._ui.opener = this.shadowRoot.activeElement;
    this._ui.sheet = sheet;
    this._renderSheet();
  }

  _closeSheet() {
    const s = this._ui.sheet;
    if (s?.type === "palette") {
      this._palStop();
      if (!s.saved && this._draft) this._toast(`“${s.item.title}” is on the lamp`, { act: "draft-undo", label: "Undo" });
    }
    this._ui.sheet = null;
    this._r.sheet.querySelector("dialog")?.close();
    this._r.sheet.hidden = true;
    this._r.sheet.innerHTML = "";
    this._pvPaint();
    this._afterExplore();
    const o = this._ui.opener;
    this._ui.opener = null;
    if (o && o.isConnected) o.focus();
  }

  _renderSheet() {
    const s = this._ui.sheet;
    const r = this._r;
    if (!s) return;
    let title = "";
    let sub = "";
    let bg = "";
    let body = "";
    if (s.type === "look") {
      const names = this._lookNames(s.kind);
      if (!names.includes(s.name)) {
        this._closeSheet();
        return;
      }
      const pv = this._st(s.kind === "diy" ? "diy" : "looks")?.attributes?.previews || {};
      title = s.name;
      sub = s.kind === "snap" ? "Saved look" : "Govee DIY effect";
      bg = tileArt(s.name, pv[s.name]);
      if (s.mode === "rename") {
        body = `<label class="ll-field">New name<input type="text" data-r="sheetName" value="${esc(s.name)}" maxlength="40" autocomplete="off"></label>
          <div class="ll-row2"><button type="button" class="ll-btn" data-act="sheet-back">Cancel</button><button type="button" class="ll-btn primary" data-act="look-rename-do">Rename</button></div>`;
      } else if (s.mode === "confirm") {
        body = `<p class="ll-note">Delete “${esc(s.name)}” from your lamp's looks? This cannot be undone.</p>
          <div class="ll-row2"><button type="button" class="ll-btn" data-act="sheet-back">Keep it</button><button type="button" class="ll-btn danger solid" data-act="look-delete-do">${icon("trash", 16)}Delete</button></div>`;
      } else {
        const svc = this._hass.services?.librevee || {};
        const isStream = Boolean(this._v?.isHd || this._v?.isHdUpl);
        const canSaveHd = isStream && typeof this._hass?.callWS === "function";
        const act = (a, ic, label, extra = "", dis = false) =>
          `<button type="button" class="ll-act ${extra}" data-act="${a}" ${dis ? "disabled" : ""}>${icon(ic, 20)}<span>${label}</span></button>`;
        body = `<div class="ll-acts">
          ${act("look-play", "play", "Play on the lamp", "primary")}
          ${this._pvOk() ? act("look-preview", "play", `Preview for ${PREVIEW_SECONDS} seconds`) : ""}
          ${s.kind === "snap" || (isStream && s.kind === "diy") ? act("look-edit", "brush", "Edit in Studio", "", isStream && s.kind === "diy" ? !canSaveHd : !svc.save_look) : ""}
          ${s.kind === "snap" || (isStream && s.kind === "diy") ? act("look-replace", "download", "Replace with what the lamp shows now", "", isStream && s.kind === "diy" ? !canSaveHd : !svc.save_look) : ""}
          ${act("look-rename", "pencil", "Rename", "", !svc.rename_look)}
          ${act("look-delete", "trash", "Delete", "danger", !svc.delete_look)}
        </div>`;
      }
    } else {
      const it = s.item;
      const isStream = Boolean(this._v?.isHd || this._v?.isHdUpl);
      title = it.title;
      sub = PAL_SOURCES[it.source]?.label || PAL_SOURCES[this._pal.source].label;
      const opt = (act, v, label, on) => `<button type="button" class="ll-opt" data-act="${act}" data-v="${v}" aria-pressed="${on}">${label}</button>`;
      const motionHtml = isStream
        ? `<div class="ll-rail ll-pal-motions" role="group" aria-label="Motion">${HD_MOTIONS.map(([k, l]) => `<button type="button" class="ll-chip${s.motion === k ? " is-on" : ""}" data-act="pal-motion" data-v="${k}" aria-pressed="${s.motion === k}">${l}</button>`).join("")}</div>
          <div class="ll-hd-mic-note" data-r="palMicNote" role="status" ${s.motion === "sound" && !this._v?.micEnabled ? "" : "hidden"}>
            <span>Hardware mic is off</span>
            <button type="button" class="ll-btn sm" data-act="hd-mic-on">Turn mic on</button>
          </div>`
        : `<div class="ll-opts n5" role="group" aria-label="Motion">${PAL_MOTIONS.map(([k, l]) => opt("pal-motion", k, l, s.motion === k)).join("")}</div>`;
      body = `<div class="ll-pv" data-r="pv" data-motion="none" aria-hidden="true">${"<i></i>".repeat(this._segN)}</div>
        ${
          it.kind === "swatches" && it.colors.length > 1
            ? `<div class="ll-flab">Spread</div><div class="ll-opts n2" role="group" aria-label="Spread">${opt("pal-spread", "bands", "Bands", s.spread === "bands")}${opt("pal-spread", "smooth", "Smooth", s.spread === "smooth")}</div>`
            : ""
        }
        <div class="ll-flab">Motion</div>
        ${motionHtml}
        <div data-r="palSpeed" hidden></div>
        <p class="ll-note" data-r="palMsg" hidden></p>
        ${this._pvOk() ? `<button type="button" class="ll-btn primary wide" data-act="pal-preview">${icon("play", 16)}Preview on the lamp</button>` : ""}
        <label class="ll-field">Save as<input type="text" data-r="sheetName" value="${esc(it.title.slice(0, 40))}" maxlength="40" autocomplete="off"></label>
        <div class="ll-row2"><button type="button" class="ll-btn" data-act="pal-done">Done</button><button type="button" class="ll-btn${this._pvOk() ? "" : " primary"}" data-act="pal-save">${icon("bookmark", 16)}Save as a look</button></div>
        <p class="ll-credit">${esc(it.attribution || PAL_SOURCES[it.source]?.credit || "")}</p>`;
    }
    const art = s.type === "palette" ? "" : `<div class="ll-tile-art" style="--ta:${esc(bg)}"></div>`;
    const swap = Boolean(r.sheet.querySelector("dialog[open]"));
    r.sheet.hidden = false;
    r.sheet.innerHTML = `<dialog class="ll-dlg${swap ? " is-swap" : ""}" data-act="sheet-bg" aria-label="${esc(title)}"><div class="ll-sheet">
      <div class="ll-sheet-head"><div><h3>${esc(title)}</h3><span class="ll-tile-sub">${esc(sub)}</span></div><button type="button" class="ll-sheet-x" data-act="sheet-close" aria-label="Close">${icon("close", 20)}</button></div>
      <div class="ll-pv-slot" data-r="sheetPv"></div>
      ${art}
      ${body}</div><div class="ll-toast-wrap" data-r="sheetToast"></div></dialog>`;
    const dlg = r.sheet.querySelector("dialog");
    dlg.addEventListener("cancel", (e) => {
      e.preventDefault();
      this._closeSheet();
    });
    dlg.showModal();
    this._pvPaint();
    if (s.type === "palette") this._palStart();
    const input = s.type === "palette" ? null : r.sheet.querySelector("[data-r='sheetName']");
    (input || r.sheet.querySelector(".ll-act.primary") || r.sheet.querySelector(".ll-btn.primary") || r.sheet.querySelector(".ll-sheet-x"))?.focus();
    if (input) input.select();
    r.sheet.querySelector("[data-r='sheetName']")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        r.sheet.querySelector("[data-act='look-rename-do'], [data-act='pal-save']")?.click();
      }
    });
  }

  // The toast shows on whichever surface is on top: a sheet, the open workspace, or the card.
  _toast(msg, action) {
    const r = this._r;
    window.clearTimeout(this._ui.toastTimer);
    const sheetHost = r.sheet?.querySelector("[data-r='sheetToast']");
    const hosts = [r.toast, r.wsToast, sheetHost].filter(Boolean);
    const host = sheetHost || (this._ws.open ? r.wsToast : r.toast);
    for (const h of hosts) h.innerHTML = "";
    host.innerHTML = `<div class="ll-toast" role="status"><span>${esc(msg)}</span>${action ? `<button type="button" data-act="${action.act}">${esc(action.label)}</button>` : ""}</div>`;
    this._ui.toastTimer = window.setTimeout(() => {
      host.innerHTML = "";
    }, 4200);
  }

  // ----- explore commands -----

  _selectScene(name) {
    const st = this._st("scene");
    if (!st) return;
    this._setOpt("scene", name, st);
    this._call("select", "select_option", { entity_id: this._map.scene, option: name });
    this._store.recent = [name, ...this._store.recent.filter((n) => n !== name)].slice(0, 8);
    this._saveStore();
    this._update();
  }

  _playLook(kind, name) {
    const role = kind === "diy" ? "diy" : "looks";
    const st = this._st(role);
    if (!st) return;
    this._setOpt(`look:${kind}`, name, st);
    this._call("select", "select_option", { entity_id: this._map[role], option: name });
    this._update();
  }

  async _lookCommand(service, data, done) {
    const ok = await this._call("librevee", service, { entity_id: this._map.primary, ...data });
    if (ok === false) return false;
    if (done) this._toast(done);
    this._ui.sig = "";
    this._update();
    return true;
  }

  // ----- palette preview: the lamp shows the palette live while the sheet is open -----

  _palDraft(s) {
    const it = s.item;
    return this._draftFromStops(palStops(it), { name: it.title, arrange: it.kind === "swatches" && s.spread === "bands" ? "steps" : undefined });
  }

  _palStart() {
    const s = this._ui.sheet;
    const slot = this._r.sheet.querySelector("[data-r='palSpeed']");
    s.speedUi = makeSlider({
      label: "Speed",
      min: 5,
      max: 100,
      format: (v) => `${Math.round(v)}%`,
      onChange: (v) => {
        s.speed = v;
        this._palQueue();
      },
    });
    s.speedUi.set(s.speed);
    slot.appendChild(s.speedUi.el);
    slot.hidden = s.motion === "none" || s.motion === "still";
    this._palPaintPv();
    window.clearInterval(this._palIv);
    if (!this._reduced) this._palIv = window.setInterval(() => this._palTick(), 900);
    if (!this._pvOk()) this._palTry();
  }

  _palStop() {
    window.clearInterval(this._palIv);
    window.clearTimeout(this._palT);
    this._palIv = 0;
  }

  _palQueue() {
    window.clearTimeout(this._palT);
    this._palT = window.setTimeout(() => this._palTry(), 260);
  }

  // The strip in the sheet shows what the segments get; motion is acted out by a slow tick.
  _palPaintPv() {
    const s = this._ui.sheet;
    const pv = this._r.sheet.querySelector("[data-r='pv']");
    if (!pv || s?.type !== "palette") return;
    this._palCols = this._palDraft(s).segments;
    pv.dataset.motion = s.motion;
    [...pv.children].forEach((el, i) => {
      el.style.setProperty("--c", cssRgb(this._palCols[i] || [0, 0, 0]));
      el.style.opacity = "";
    });
    this._palPh = 0;
  }

  _palTick() {
    const s = this._ui.sheet;
    const pv = this._r.sheet.querySelector("[data-r='pv']");
    if (!pv || s?.type !== "palette" || s.motion === "none" || s.motion === "still" || s.motion === "breathe" || !this._palCols) return;
    const cols = this._palCols;
    const n = cols.length;
    const ph = ++this._palPh;
    [...pv.children].forEach((el, i) => {
      let c = cols[i];
      if (s.motion === "flow" || s.motion === "aurora" || s.motion === "prism" || s.motion === "step") c = cols[(i + ph) % n];
      else if ((s.motion === "twinkle" || s.motion === "embers" || s.motion === "rain") && Math.random() < 0.35) c = cols[Math.floor(Math.random() * n)];
      el.style.setProperty("--c", cssRgb(c));
      if (s.motion === "chase" || s.motion === "comet") el.style.opacity = i === ph % n ? "1" : "0.35";
    });
  }

  _palHdItem(s) {
    const it = s.item;
    const base = {
      type: "palette",
      name: it.title.slice(0, 40),
      layout: it.kind === "swatches" && s.spread === "bands" ? "bands" : "smooth",
      motion: normHdMotion(s.motion),
      speed: clamp(Math.round(s.speed), 1, 100),
    };
    if (it.kind === "gradient" && it.stops.length >= 2) {
      base.stops = it.stops.slice(0, 32).map((st) => ({ pos: Number(clamp(st.p, 0, 1).toFixed(4)), hex: rgbToHex(st.rgb) }));
    } else {
      base.colors = it.colors.slice(0, 32).map(rgbToHex);
    }
    return base;
  }

  _palHdStreamSpec(s) {
    const it = s.item;
    const resample = (arr) =>
      arr.length > HD_MAX_STOPS
        ? Array.from({ length: HD_MAX_STOPS }, (_, i) => arr[Math.round((i * (arr.length - 1)) / (HD_MAX_STOPS - 1))])
        : arr;
    const smooth = !(it.kind === "swatches" && s.spread === "bands");
    const stops =
      it.kind === "gradient" && it.stops.length >= 2
        ? resample(it.stops).map((st) => ({ pos: Number(clamp(st.p, 0, 1).toFixed(4)), color: st.rgb.slice() }))
        : spreadHdStops(resample(it.colors), smooth);
    return {
      stops,
      smooth,
      motion: normHdMotion(s.motion),
      speed: clamp(Math.round(s.speed), 1, 100),
      warm_white: 0,
      cold_white: 0,
      brightness: clamp(Math.round(this._v?.bri || 100), 1, 100),
    };
  }

  _palSpec(s) {
    const it = s.item;
    const cols = it.kind === "gradient" ? Array.from({ length: 5 }, (_, i) => sampleAt(it.stops, i / 4)) : it.colors.slice(0, 6);
    const roles = ["base", "mid", "accent", "highlight", "accent", "mid"];
    const palette = cols.map((c, i) => ({ hex: rgbToHex(c), role: roles[i] || "mid" }));
    let accent = 0;
    cols.forEach((c, i) => {
      if (rgbToHsv(c)[1] > rgbToHsv(cols[accent])[1]) accent = i;
    });
    const parts = {
      body: {
        on: true,
        look: { type: it.kind === "swatches" && s.spread === "bands" ? "bands" : "gradient", colors: cols.map((_, i) => i), spread: "along" },
        motion: s.motion === "none" ? { type: "none" } : { type: s.motion, speed: Math.round(s.speed), dir: "cw", depth: 60 },
      },
    };
    if (MODELS[this._model].zones) {
      parts.projector = { on: true, look: { type: "solid", colors: [accent] }, motion: { type: "ripple", speed: Math.round(s.speed) } };
      parts.base = { on: false };
    }
    return { v: 1, name: it.title.slice(0, 40), tags: ["palette"], palette, brightness_pct: clamp(Math.round(this._v?.bri || 80), 5, 100), parts, stages: null };
  }

  async _palTry() {
    const s = this._ui.sheet;
    if (!s || s.type !== "palette") return;
    if (this._pvOk()) {
      // restart a running palette preview when its spread, motion or speed changes
      if (this._pv?.key === "pal") this._palPreview();
      return;
    }
    const note = this._r.sheet.querySelector("[data-r='palMsg']");
    const say = (t) => {
      if (note) {
        note.textContent = t;
        note.hidden = !t;
      }
    };
    if (!this._v || this._v.offline) {
      say("The lamp is offline, so this is only a preview.");
      return;
    }
    if (this._ui.busy) {
      this._palQueue();
      return;
    }
    say("");
    if ((this._v?.isHd || this._v?.isHdUpl) && typeof this._hass?.callWS === "function") {
      const { type: _t, ...payload } = this._palHdItem(s);
      try {
        const res = await this._hass.callWS({ type: "librevee/palettes/apply", entity_id: this._map.primary, ...payload });
        if (res?.stream_spec && typeof res.stream_spec === "object") this._hdHydrate(res.stream_spec, false);
        else this._hdHydrate(this._palHdStreamSpec(s), true);
      } catch (_err) {
        say(this._v?.isHdUpl ? "Could not start the palette stream. Try again." : "Could not start the 132-LED palette. Try again.");
      }
      return;
    }
    await this._makeDraft("palette", async () => this._palDraft(s), { go: false, apply: true });
    if (this._ui.sheet !== s || s.motion === "none") return;
    await this._segQueue;
    try {
      const res = await this._hass.callWS({ type: "librevee/ai/apply", entity_id: this._map.primary, spec: this._palSpec(s) });
      if (res?.report?.[this._map.primary]?.engine === "static") say("This lamp can only hold the colours still for now.");
    } catch (err) {
      say(err?.code === "unknown_command" ? "Motion needs a newer Librevee. The lamp shows the colours still." : "Could not start the motion. The lamp shows the colours still.");
    }
  }

  async _palSave() {
    const s = this._ui.sheet;
    if (!s || s.type !== "palette") return;
    const name = (this._r.sheet.querySelector("[data-r='sheetName']")?.value || s.item.title).trim().slice(0, 40);
    if (!name) return;
    if (this._pvOk()) await this._pvStop();
    if ((this._v?.isHd || this._v?.isHdUpl) && typeof this._hass?.callWS === "function") {
      const spec = this._palHdStreamSpec(s);
      try {
        await this._hass.callWS({ type: "librevee/stream/save", entity_id: this._map.primary, name, spec });
        this._hdHydrate(spec, true);
        s.saved = true;
        this._closeSheet();
        this._toast(`Saved “${name}” to My looks`, { act: "go-looks", label: "View" });
        this._ui.sig = "";
        this._update();
      } catch (_err) {
        this._toast("Could not save that look. Try again.");
      }
      return;
    }
    let still = false;
    if (s.motion !== "none") {
      try {
        await this._hass.callWS({ type: "librevee/ai/save", entity_id: this._map.primary, name, spec: { ...this._palSpec(s), name } });
        s.saved = true;
        this._closeSheet();
        this._toast(`Saved “${name}” to My looks`, { act: "go-looks", label: "View" });
        this._ui.sig = "";
        this._update();
        return;
      } catch (err) {
        if (err?.code !== "unknown_command") {
          this._toast("Could not save that look. Try again.");
          return;
        }
        still = true;
      }
    }
    if (this._pvOk()) {
      // a still look is saved from what the lamp shows, so put it on the lamp for real first
      await this._makeDraft("palette", async () => this._palDraft(s), { go: false, apply: true });
      await this._segQueue;
    }
    this._ui.name = name;
    s.saved = true;
    await this._saveLook(false);
    this._closeSheet();
    if (still) this._toast(`Saved “${name}” still. Motion needs a newer Librevee.`, { act: "go-looks", label: "View" });
  }

  // ----- preview: the lamp plays something for a short while, the integration puts it back -----

  _pvOk() {
    return this._pvSupported !== false && typeof this._hass?.callWS === "function";
  }

  _pvActive() {
    return Boolean(this._pv && this._pv.until > Date.now());
  }

  _pvWs(cmd, extra) {
    return this._hass.callWS({ type: `librevee/preview/${cmd}`, entity_id: this._map.primary, ...extra });
  }

  _pvUntil(u) {
    if (typeof u === "number") return u > 1e12 ? u : u * 1000;
    const t = Date.parse(u);
    return Number.isFinite(t) ? t : null;
  }

  _pvItemFromDraft(d) {
    if ((this._v?.isHd || this._v?.isHdUpl) && d.stream_spec && typeof d.stream_spec === "object") {
      return { type: "stream", name: d.name || "AI look", spec: d.stream_spec };
    }
    if (d.spec && typeof d.spec === "object" && d.spec.palette) return { type: "spec", spec: d.spec };
    const cols = (d.stops?.length ? d.stops : d.segments.filter(Boolean)).slice(0, 8).map(rgbToHex);
    return { type: "palette", name: d.name || "", colors: cols, layout: "smooth" };
  }

  // Resolves true (previewing), false (failed, said so) or "unsupported" (the integration has no preview).
  async _pvStart(item, name, o = {}) {
    if (!this._pvOk() || !this._v || this._v.offline) return false;
    const tok = (this._pvTok = (this._pvTok || 0) + 1);
    const now = Date.now();
    if (this._draft?.pending && !o.draft) {
      this._draft = null;
      this._r.draft.dataset.sig = "reset";
    }
    if (!o.draft && !o.keepHd && this._hdBeforePreview !== undefined) {
      this._hd = this._hdBeforePreview;
      this._hdBeforePreview = undefined;
      this._hdLocalUntil = 0;
    }
    this._pv = { name, item, key: o.key || "", until: now + PREVIEW_SECONDS * 1000, total: PREVIEW_SECONDS * 1000, start: now, id: null, local: true };
    this._pvSeen = false;
    this._pvPaint();
    this._update();
    try {
      const res = await this._pvWs("start", { item: wsItem(item), seconds: PREVIEW_SECONDS });
      if (tok !== this._pvTok || !this._pv) return true;
      const until = this._pvUntil(res?.until);
      this._pv.id = res?.preview_id || null;
      if (until && until > Date.now()) {
        this._pv.until = until;
        this._pv.total = Math.max(until - this._pv.start, 1000);
      }
      this._pvPaint();
      return true;
    } catch (err) {
      if (tok !== this._pvTok) return true;
      this._pvDrop();
      const old = err?.code === "unknown_command" || err?.code === "not_loaded";
      if (old) {
        this._pvSupported = false;
        this._ui.sig = "";
        this._refreshBusy();
      } else {
        this._toast("Could not start the preview. Try again.");
      }
      this._update();
      return old ? "unsupported" : false;
    }
  }

  _pvDrop() {
    this._pvTok = (this._pvTok || 0) + 1;
    this._pv = null;
    if (this._draft?.pending) {
      this._draft = null;
      this._r.draft.dataset.sig = "reset";
    }
    if (this._hdBeforePreview !== undefined) {
      this._hd = this._hdBeforePreview;
      this._hdBeforePreview = undefined;
      this._hdLocalUntil = 0;
    }
    window.clearInterval(this._pvIv);
    this._pvIv = 0;
    this._pvPaint();
  }

  async _pvKeep() {
    const pv = this._pv;
    if (!pv) return;
    try {
      await this._pvWs("keep");
    } catch (_e) {
      this._toast("Could not keep it. Try again.");
      return;
    }
    if (this._pv !== pv) return;
    this._pvMute = Date.now() + 2500;
    if (this._draft?.pending) this._draft.pending = false;
    this._hdBeforePreview = undefined;
    const it = pv.item;
    if (it?.type === "scene" && this._st("scene")) {
      this._setOpt("scene", it.name, this._st("scene"));
      this._store.recent = [it.name, ...this._store.recent.filter((n) => n !== it.name)].slice(0, 8);
      this._saveStore();
    } else if (it?.type === "look") {
      const st = this._st(it.kind === "diy" ? "diy" : "looks");
      if (st) this._setOpt(`look:${it.kind}`, it.name, st);
    }
    this._pvDrop();
    this._toast(`Kept “${pv.name}”`);
    this._update();
  }

  async _pvStop() {
    if (!this._pv) return;
    this._pvMute = Date.now() + 2500;
    this._pvDrop();
    this._update();
    try {
      await this._pvWs("stop");
    } catch (_e) {
      // the integration puts the lamp back on its own when the time is up
    }
  }

  // Adopt or drop a preview that the light's attribute reports (started from another card or device).
  _pvSync() {
    const a = this._st("primary")?.attributes?.preview;
    const now = Date.now();
    const until = a && typeof a === "object" ? this._pvUntil(a.until) : null;
    const live = Boolean(until && until > now);
    const pv = this._pv;
    if (live && now > (this._pvMute || 0)) {
      if (!pv) {
        this._pvSeen = true;
        const item = a.item && typeof a.item === "object" ? a.item : null;
        this._pv = { name: String(a.name || "Preview").slice(0, 60), item, key: "", until, total: Math.max(until - now, 1000), start: now, id: a.preview_id || null, local: false };
        this._pvPaint();
      } else if (pv.id || !pv.local) {
        this._pvSeen = true;
        if (Math.abs(until - pv.until) > 1500) {
          pv.until = until;
          pv.total = Math.max(until - pv.start, 1000);
        }
      }
    } else if (pv && this._pvSeen && !live && now - pv.start > 4000) {
      this._pvDrop();
    }
  }

  _pvTick() {
    const pv = this._pv;
    if (!pv) {
      window.clearInterval(this._pvIv);
      this._pvIv = 0;
      return;
    }
    if (Date.now() > pv.until + 800) {
      this._pvDrop();
      this._update();
      return;
    }
    this._pvPaintTime();
  }

  _pvBarHtml() {
    return `<div class="ll-pvbar" role="status"><span class="ll-ringw"><svg class="ll-ring" viewBox="0 0 36 36" aria-hidden="true"><circle class="ll-ring-bg" cx="18" cy="18" r="15"/><circle class="ll-ring-fg" cx="18" cy="18" r="15" pathLength="100"/></svg><b class="ll-ring-n" aria-hidden="true"></b></span><span class="ll-pvtx"><small>Previewing</small><b class="ll-pvname"></b></span><button type="button" class="ll-btn ghost" data-act="pv-stop">Stop</button><button type="button" class="ll-btn primary" data-act="pv-keep">Keep</button></div>`;
  }

  // The bar floats at the foot of the surface on top: the card, the open workspace, or (a sheet covers both) the sheet.
  _pvPaint() {
    const r = this._r;
    const pv = this._pv;
    const slot = r.sheet.querySelector("[data-r='sheetPv']");
    const global = Boolean(pv) && !slot;
    const inWs = this._ws.open;
    const host = inWs ? r.wsPv : r.dockPv;
    const other = inWs ? r.dockPv : r.wsPv;
    this.shadowRoot.querySelector("ha-card")?.toggleAttribute("data-pv", global && !inWs);
    r.wsWin.toggleAttribute("data-pv", global && inWs);
    other.hidden = true;
    other.innerHTML = "";
    host.hidden = !global;
    if (!global) host.innerHTML = "";
    else if (!host.firstChild) host.innerHTML = this._pvBarHtml();
    if (slot) {
      if (!pv) slot.innerHTML = "";
      else if (!slot.firstChild) slot.innerHTML = this._pvBarHtml();
    }
    if (!pv) return;
    for (const n of this.shadowRoot.querySelectorAll(".ll-pvname")) n.textContent = pv.name;
    this._pvPaintTime();
    if (!this._pvIv && this.isConnected) this._pvIv = window.setInterval(() => this._pvTick(), 250);
  }

  _pvPaintTime() {
    const pv = this._pv;
    if (!pv) return;
    const left = Math.max(pv.until - Date.now(), 0);
    const sec = String(Math.ceil(left / 1000));
    const off = String(100 * (1 - Math.min(left / pv.total, 1)));
    for (const bar of this.shadowRoot.querySelectorAll(".ll-pvbar")) {
      const n = bar.querySelector(".ll-ring-n");
      if (n.textContent !== sec) n.textContent = sec;
      bar.querySelector(".ll-ring-fg").style.strokeDashoffset = off;
    }
  }

  async _palPreview() {
    const s = this._ui.sheet;
    if (!s || s.type !== "palette") return;
    const isStream = Boolean(this._v?.isHd || this._v?.isHdUpl);
    const item = isStream ? this._palHdItem(s) : { type: "spec", spec: this._palSpec(s) };
    const res = await this._pvStart(item, s.item.title, { key: "pal" });
    if (res === "unsupported" && this._ui.sheet === s) {
      this._toast("Preview needs a newer Librevee. Showing it live instead.");
      this._renderSheet();
    }
  }

  // ----- live lamp: the drawing plays the real frames of what is running -----

  _animTarget(v) {
    if (this._hdDragging) return null;
    const pv = this._pvActive() ? this._pv : null;
    let item = null;
    if (pv) item = pv.item;
    else if (v.on && v.scene) item = { type: "scene", name: v.scene };
    else if (v.on && v.look) item = { type: "look", name: v.look.name, kind: v.look.kind };
    else if (v.on && (v.isHd || v.isHdUpl) && v.activeStream) {
      const m = normHdMotion(v.activeStream.motion);
      if (m !== "still") item = { type: "stream", spec: v.activeStream };
    }
    if (!item?.type) return null;
    if (item.type === "scene") return { key: `scene:${item.name}`, item: { type: "scene", name: item.name } };
    if (item.type === "look") return { key: `look:${item.kind || ""}:${item.name}`, item: { type: "look", name: item.name, ...(item.kind ? { kind: item.kind } : {}) } };
    if (item.type === "stream" && item.spec) return { key: `stream:${JSON.stringify(item.spec)}`, item: { type: "stream", spec: item.spec } };
    if (item.type === "spec" && item.spec) return { key: `spec:${JSON.stringify(item.spec)}`, item: { type: "spec", spec: item.spec } };
    if (item.type === "palette") return { key: `palette:${JSON.stringify(item)}`, item };
    return null;
  }

  _animSync() {
    if (!this.isConnected) return;
    const a = (this._anim ||= { key: "", data: null, last: -1, raf: 0, t0: 0, cache: new Map() });
    const v = this._v;
    const tgt = this._framesOk === false || !v || v.offline || typeof this._hass?.callWS !== "function" ? null : this._animTarget(v);
    const key = tgt ? tgt.key : "";
    if (key === a.key) return;
    this._animStop();
    a.key = key;
    if (!tgt) {
      if (v) this._paintStage(v);
      return;
    }
    this._framesGet(tgt).then((data) => {
      if (a.key !== key) return;
      a.data = data;
      if (data) this._animStart();
      if (this._v) this._paintStage(this._v);
    });
  }

  _framesGet(tgt) {
    const cache = this._anim.cache;
    let p = cache.get(tgt.key);
    if (!p) {
      p = this._hass
        .callWS({ type: "librevee/effects/frames", entity_id: this._map.primary, item: wsItem(tgt.item) })
        .then((res) => this._framesNorm(res))
        .catch((err) => {
          if (err?.code === "unknown_command" || err?.code === "not_loaded") this._framesOk = false;
          cache.delete(tgt.key);
          return null;
        });
      if (cache.size >= 24) cache.delete(cache.keys().next().value);
      cache.set(tgt.key, p);
    }
    return p;
  }

  _framesNorm(res) {
    const rgb = (f) => (Array.isArray(f) ? f.map((c) => (typeof c === "string" ? hexToRgb(c) : readRgbList(c)) || [0, 0, 0]) : null);
    const list = (x) => (Array.isArray(x) ? x.slice(0, 600).map(rgb).filter((f) => f && f.length) : []);
    const frames = list(res?.frames);
    if (!frames.length) return null;
    const ripple = list(res?.ripple);
    const fps = clamp(Number(res.fps) || 10, 1, 60);
    const loop = Number(res.loop_ms) > 0 ? Number(res.loop_ms) : (frames.length / fps) * 1000;
    const wb = res?.white_blend && typeof res.white_blend === "object"
      ? { warm: clamp(Number(res.white_blend.warm) || 0, 0, 100), cold: clamp(Number(res.white_blend.cold) || 0, 0, 100) }
      : null;
    return { frames, ripple: ripple.length ? ripple : null, loop, approximate: Boolean(res.approximate), whiteBlend: wb };
  }

  _animStart() {
    const a = this._anim;
    if (!a?.data) return;
    a.last = -1;
    this._animFrame(0);
    if (a.data.frames.length < 2 || this._reduced) return;
    this._observeStage();
    this._animLoop();
  }

  _animLoop() {
    const a = this._anim;
    if (a.raf || !a.data || this._vis === false || this._reduced || a.data.frames.length < 2) return;
    let lastT = 0;
    const step = (t) => {
      a.raf = requestAnimationFrame(step);
      if (t - lastT < 33) return;
      lastT = t;
      const d = a.data;
      if (!d) return;
      const k = Math.floor(((Math.max(t - a.t0, 0) % d.loop) / d.loop) * d.frames.length);
      if (k !== a.last) this._animFrame(k);
    };
    a.t0 = performance.now();
    a.raf = requestAnimationFrame(step);
  }

  _animHalt() {
    const a = this._anim;
    if (a?.raf) cancelAnimationFrame(a.raf);
    if (a) a.raf = 0;
  }

  _animStop() {
    const a = this._anim;
    if (!a) return;
    this._animHalt();
    a.data = null;
    a.last = -1;
  }

  _animApply() {
    const a = this._anim;
    if (a?.data && a.key) this._animFrame(Math.max(a.last, 0));
  }

  // Paint one frame on the drawing: segment colours, the ripple colours and the room glow.
  _animFrame(k) {
    const a = this._anim;
    const d = a?.data;
    const v = this._v;
    if (!d || !v) return;
    a.last = k;
    const art = this._r.art;
    const set = (key, val) => art.style.setProperty(key, val);
    let f = d.frames[k % d.frames.length];
    let rf = d.ripple ? d.ripple[k % d.ripple.length] : null;
    let wb = d.whiteBlend || (v.activeStream ? { warm: v.activeStream.warm_white, cold: v.activeStream.cold_white } : null);
    // The controller's power caps apply to what is sent, so the drawing shows the capped colours (custom firmware only).
    if (this._model === "h6072" && v.isHd && f.length > 8) {
      const lim = limitH6072(f, wb);
      f = lim.px;
      wb = lim.wb;
    } else if (this._model === "h60b0" && v.isHdUpl) {
      const lim = limitH60B0(f, rf, wb, v.powerBudgetPct);
      f = lim.ring;
      rf = lim.ripple;
      wb = lim.bottom;
    }
    const n = this._segN;
    for (let i = 0; i < n; i++) set(`--c${i}`, cssRgb(f[Math.min(f.length - 1, Math.floor((i * f.length) / n))]));
    const st = glowStrength(v.bri);
    const avg = [0, 1, 2].map((ch) => Math.round(f.reduce((s, c) => s + c[ch], 0) / f.length));
    let glowA = "transparent";
    let glowB;
    if (this._model === "h6072") {
      set("--bar-op", String(st));
      set("--aura", String(0.6 * st));
      if (v.isHd && f.length > 8) {
        const denom = Math.max(1, f.length - 1);
        this._paintLyraHdEntries(f.map((col, idx) => ({ off: idx / denom, color: col })));
        const wash = wb ? this._paintLyraWhiteWash(wb.warm, wb.cold, st, true) : this._paintLyraWhiteWash(0, 0, st, false);
        const top = wash ? mixRgb(avg, wash.rgb, clamp(wash.strength * 0.45, 0, 0.55)) : avg;
        glowA = cssRgb(top, clamp(0.28 * st + (wash ? 0.06 * wash.strength * st : 0), 0, 0.38));
        glowB = cssRgb(top, clamp(0.32 * st + (wash ? 0.06 * wash.strength * st : 0), 0, 0.4));
      } else {
        this._restoreLyraStockGrad();
        this._paintLyraWhiteWash(0, 0, st, false);
        glowA = cssRgb(avg, 0.3 * st);
        glowB = cssRgb(avg, 0.34 * st);
      }
    } else {
      set("--side-op", String(st));
      if (rf) {
        const [b, c] = rf.length > 2 ? [rf[1], rf[2]] : rippleTriad(rf[0]);
        set("--rip-a", cssRgb(rf[0]));
        set("--rip-b", cssRgb(b));
        set("--rip-c", cssRgb(c));
        set("--rip-op", String(st));
        glowA = cssRgb(rf[0], 0.3 * st);
      }
      // A lit downlight or active 3-zone stream white blend owns the floor end of the room; otherwise the side colours spill down there.
      const botWash = wb ? hdWhiteBlendWash(wb.warm, wb.cold, MODELS[this._model].kelvin) : null;
      const zb = v.zones.bottom;
      if (botWash) {
        const botBri = Math.round(botWash.strength * v.bri);
        set("--bot", cssRgb(botWash.rgb));
        set("--bot-op", String(downStrength(botBri)));
        glowB = cssRgb(botWash.rgb, 0.34 * downStrength(botBri));
      } else {
        glowB = (v.on || this._pvActive()) && zb.on ? cssRgb(cctTint(zb.kelvin), 0.34 * downStrength(zb.bri)) : cssRgb(avg, 0.26 * st);
      }
    }
    this._r.stage.style.setProperty("--ll-glow-a", glowA);
    this._r.stage.style.setProperty("--ll-glow-b", glowB);
  }

  _editLook(kind, name) {
    this._hd = null;
    this._hdLocalUntil = 0;
    this._hdBeforePreview = undefined;
    this._playLook(kind, name);
    this._editing = { kind, name };
    this._ui.name = "";
    this._sel = new Set();
    this._closeSheet();
    this._selectTab("studio", "colours");
    this._update();
  }

  // The Uplighter's camera. Light/Scenes show the whole lamp; Studio crops to the head and projection;
  // the segment editor (this._ring) moves the camera up to a 3/4 view of the head. Moving into or out of
  // the editor tweens the tilt and the viewBox together (eased, 520 ms; instant with reduced motion).
  _paintArtView() {
    const art = this._r?.art;
    if (this._model !== "h60b0" || !art) return;
    const crop = this._tab !== "light" && this._phoneMq?.matches;
    const to = this._ring ? { t: UPL.ring, vb: [35, 56, 250, 182] } : { t: UPL.elev, vb: crop ? [30, 4, 260, 190] : [0, 0, 320, 520] };
    const key = `${to.t}|${to.vb}`;
    const cam = this._cam;
    if (cam?.art === art && cam.key === key) return;
    cancelAnimationFrame(cam?.raf || 0);
    const from = cam?.art === art ? cam.now : null;
    const c = { key, art, now: from || to, raf: 0 };
    this._cam = c;
    const apply = (t, vb) => {
      c.now = { t, vb };
      art.setAttribute("viewBox", vb.map((n) => n.toFixed(2)).join(" "));
      if (art._gT !== t) {
        art._gT = t;
        const g = uplGeom(t);
        art._gEls ||= [...art.querySelectorAll("[data-g]")];
        for (const el of art._gEls) for (const [n, val] of Object.entries(g[el.dataset.g] || {})) el.setAttribute(n, val);
      }
    };
    if (!from || from.t === to.t || this._reduced) {
      apply(to.t, to.vb);
      return;
    }
    const t0 = performance.now();
    const step = (now) => {
      const p = clamp((now - t0) / 520, 0, 1);
      const e = p < 0.5 ? 4 * p * p * p : 1 - (-2 * p + 2) ** 3 / 2;
      apply(from.t + (to.t - from.t) * e, from.vb.map((n, j) => n + (to.vb[j] - n) * e));
      if (p < 1) c.raf = requestAnimationFrame(step);
    };
    c.raf = requestAnimationFrame(step);
  }

  // Open or close the Uplighter's segment editor. Edits apply as segments are tapped, so closing only
  // moves the camera back. The editor owns one history entry, so the device back gesture closes it.
  _setRing(on, fromHistory = false) {
    const want = Boolean(on) && this._model === "h60b0";
    if (want === Boolean(this._ring)) return;
    this._ring = want;
    if (want) {
      this._listenPop();
      if (!history.state?.llRing) history.pushState({ ...(history.state || {}), llRing: true }, "");
    } else {
      if (!fromHistory && history.state?.llRing) history.back();
      if (this._ringHintOn) {
        try {
          localStorage.setItem("librevee-seg-hint", "1");
        } catch {
          // storage blocked: the hint shows again next time
        }
      }
    }
    this._paintRing();
  }

  // The device back gesture closes the segment editor first, then the workspace.
  _listenPop() {
    if (this._onPop) return;
    this._onPop = () => {
      const st = history.state || {};
      if (this._ring && !st.llRing) this._setRing(false, true);
      if (this._ws.open && st.llWs !== this._ws.tok) this._closeWs(true);
    };
    window.addEventListener("popstate", this._onPop);
  }

  // A picked zone answers with its own light (a short bloom) and a name pill near it; no outlines.
  _bloom(zone) {
    const art = this._r.art;
    if (!art || !MODELS[this._model].zones) return;
    window.clearTimeout(this._bloomT);
    art.dataset.pill = zone;
    delete art.dataset.bloom;
    if (!this._reduced) {
      void art.getBoundingClientRect();
      art.dataset.bloom = zone;
    }
    this._bloomT = window.setTimeout(() => {
      delete art.dataset.pill;
      delete art.dataset.bloom;
    }, 1600);
  }

  _paintRing() {
    const r = this._r;
    if (!r?.ringBar) return;
    const on = Boolean(this._ring);
    let hint = false;
    if (on) {
      try {
        hint = localStorage.getItem("librevee-seg-hint") !== "1";
      } catch {
        hint = true;
      }
    }
    this._ringHintOn = hint;
    r.stage.dataset.ring = on ? "1" : "0";
    r.stage.dataset.hint = hint ? "1" : "0";
    r.wsWin.dataset.ring = on ? "1" : "0";
    r.ringBar.hidden = !on;
    r.ringHint.hidden = !hint;
    r.art.classList.toggle("is-ring", on);
    // The ring segments are keyboard stops only while the ring zoom is open; on the card the zone chips do the job.
    for (const h of r.art.querySelectorAll(".ll-hit")) h.tabIndex = on ? 0 : -1;
    this._paintArtView();
  }

  // The one way to move between the card and the workspaces. "light" closes the open workspace.
  _selectTab(key, sub) {
    if (key === "light") {
      this._closeWs();
      return;
    }
    if (key === "music" && !this._hasMusic()) return;
    const ws = this._ws;
    const r = this._r;
    const was = this._tab;
    const opening = !ws.open;
    this._tab = key;
    if (sub) ws.sub = sub;
    if (opening) {
      ws.open = true;
      ws.opener = this.shadowRoot.activeElement?.closest?.("button") || r.dks.find((b) => b.dataset.tab === key) || null;
      ws.hist = 1;
      this._listenPop();
      // A per-open token: an entry left by an earlier page load or open (same URL, stale llWs) must not keep the new workspace open.
      ws.tok = `${Date.now()}-${Math.random()}`;
      history.pushState({ ...(history.state || {}), llWs: ws.tok }, "");
      r.wsStage.appendChild(r.stage);
      r.ws.showModal();
      this._pvPaint();
    } else if (was === "studio" && key !== "studio") this._setRing(false);
    this._paintWs();
    this._paintArtView();
    if (this._v) {
      this._paintStage(this._v);
      this._paintChips(this._v);
      this._updateWs(this._v, true);
      if (key === "studio") this._syncFetchStatus();
      this._paintLyraHdIndicator(this._v);
    }
    if (opening || was !== key) r.wsBody.scrollTop = 0;
    this._scanRails();
    if (key === "scenes") this._afterExplore();
  }

  // Closing because the card goes away. Our history entry is taken back only while it is still the
  // current one: after Home Assistant has navigated, going back would undo that navigation.
  _dropWs() {
    if (this._ws.open) this._closeWs(history.state?.llWs !== this._ws.tok);
  }

  // Closing from the UI closes the dialog first, then drops our history entries in one step so the
  // popstate that follows finds nothing left to do. `fromHistory`: the browser already moved.
  _closeWs(fromHistory = false) {
    const ws = this._ws;
    if (!ws.open) return;
    const r = this._r;
    if (this._ui.sheet) this._closeSheet();
    const n = ws.hist + (this._ring && history.state?.llRing ? 1 : 0);
    ws.open = false;
    ws.hist = 0;
    this._tab = "light";
    this._setRing(false, true);
    if (r.ws.open) r.ws.close();
    r.stageSlot.appendChild(r.stage);
    if (!fromHistory && n) history.go(-n);
    this._pvPaint();
    this._paintWs();
    this._paintArtView();
    if (this._v) {
      this._paintStage(this._v);
      this._paintChips(this._v);
    }
    this._fitColRow();
    this._scanRails();
    const op = ws.opener;
    ws.opener = null;
    if (op?.isConnected) op.focus?.();
  }

  _clearEffect(kind) {
    if (kind === "stream") {
      this._hd = null;
      this._hdLocalUntil = 0;
      this._hdBeforePreview = undefined;
      this._hdStopStream().then(() => this._update());
      return;
    }
    const role = kind === "scene" ? "scene" : kind === "diy" ? "diy" : "looks";
    const st = this._st(role);
    if (!st) return;
    const none = (st.attributes?.options || []).find(isNoneOption) || "None";
    this._setOpt(kind === "scene" ? "scene" : `look:${kind}`, none, st);
    this._call("select", "select_option", { entity_id: this._map[role], option: none });
    this._update();
  }

  _onClick(e) {
    const t = e.target.closest("[data-act]");
    if (!t) {
      if (e.target === this._r.ws) {
        this._closeWs();
        return;
      }
      // In the segment editor, a tap on empty stage space (not a segment) closes it.
      if (this._ring && e.composedPath?.().includes(this._r.stage)) this._setRing(false);
      return;
    }
    if (!this._v) return;
    const act = t.dataset.act;
    const sheet = this._ui.sheet;
    switch (act) {
      case "surprise":
        this._surprise();
        break;
      case "ask":
        this._ask();
        break;
      case "photo":
        this._r.photo.click();
        break;
      case "idea-theme":
        this._pickTheme(t.dataset.theme);
        break;
      case "pv-keep":
        this._pvKeep();
        break;
      case "pv-stop":
        this._pvStop();
        break;
      case "pal-preview":
        this._palPreview();
        break;
      case "look-preview":
        this._closeSheet();
        this._pvStart({ type: "look", name: sheet.name, kind: sheet.kind }, sheet.name);
        break;
      case "again":
        this._draft?.again?.();
        break;
      case "draft-undo": {
        const prev = this._draft?.prev;
        this._draft = null;
        this._r.draft.dataset.sig = "reset";
        if (prev) this._applyDraft(prev);
        else this._update();
        break;
      }
      case "draft-save":
        this._saveLook(false);
        break;
      case "theme":
        this._ui.theme = t.dataset.theme;
        this._ui.limit = SCENE_CHUNK;
        this._ui.q = "";
        this._r.q.value = "";
        this._updateExplore(this._v, true);
        this._r.grid.scrollIntoView?.({ block: "nearest", behavior: this._reduced ? "auto" : "smooth" });
        break;
      case "theme-back":
        this._ui.theme = "";
        this._ui.limit = SCENE_CHUNK;
        this._updateExplore(this._v, true);
        break;
      case "theme-make":
        this._makeForTheme(THEMES.find((x) => x.id === this._ui.theme), true);
        break;
      case "theme-pal": {
        const th = THEMES.find((x) => x.id === this._ui.theme);
        const i = Number(t.dataset.i);
        if (th) this._makeDraft("palette", async () => this._themeDraft(th, i), { go: true });
        break;
      }
      case "power":
        this._power();
        break;
      case "rt-sync":
        if (this._rtServer) {
          this._rtDraft = {
            wake: { ...this._rtServer.wake },
            sleep: { ...this._rtServer.sleep },
            eye: { ...this._rtServer.eye },
          };
          this._patchRoutinesDom();
        }
        this._call("librevee", "sync_hardware", { entity_id: this._map.primary }).then((ok) => {
          if (ok) this._toast("Reading settings from lamp…");
        });
        break;
      case "rt-wake-toggle":
        if (this._rtDraft) {
          this._rtDraft.wake.enabled = !this._rtDraft.wake.enabled;
          this._patchRoutinesDom();
          this._sendWake();
        }
        break;
      case "rt-wake-ramp":
        if (this._rtDraft) {
          this._rtDraft.wake.ramp_minutes = Number(t.dataset.v) || 30;
          this._patchRoutinesDom();
        }
        break;
      case "rt-wake-day":
        if (this._rtDraft) {
          this._rtDraft.wake.repeat_mask ^= 1 << Number(t.dataset.i);
          this._patchRoutinesDom();
        }
        break;
      case "rt-wake-save":
        this._sendWake();
        break;
      case "rt-sleep-toggle":
        if (this._rtDraft) {
          this._rtDraft.sleep.enabled = !this._rtDraft.sleep.enabled;
          this._patchRoutinesDom();
          this._sendSleep();
        }
        break;
      case "rt-sleep-dur":
        if (this._rtDraft) {
          this._rtDraft.sleep.duration_minutes = Number(t.dataset.v) || 30;
          this._patchRoutinesDom();
        }
        break;
      case "rt-sleep-save":
        this._sendSleep();
        break;
      case "rt-eye-toggle":
        if (this._rtDraft) {
          this._rtDraft.eye.enabled = !this._rtDraft.eye.enabled;
          this._patchRoutinesDom();
          this._sendEye();
        }
        break;
      case "rt-eye-preset":
        if (this._rtDraft) {
          this._rtDraft.eye.enabled = true;
          this._rtDraft.eye.r = Number(t.dataset.rV);
          this._rtDraft.eye.g = Number(t.dataset.gV);
          this._rtDraft.eye.b = Number(t.dataset.bV);
          this._patchRoutinesDom();
          this._sendEye();
        }
        break;
      case "rt-eye-save":
        this._sendEye();
        break;
      case "rt-mic-toggle":
        this._toggleMic();
        break;
      case "ws-open":
        this._selectTab(t.dataset.tab);
        break;
      case "ws-close":
        this._closeWs();
        break;
      case "sub":
        this._setSub(t.dataset.sub);
        break;
      case "adjust":
        this._setAdjust(this._r.adjust.dataset.open !== "1");
        break;
      case "adjust-close":
        this._setAdjust(false);
        this._r.colRow.querySelector(".ll-cs-adj")?.focus();
        break;
      case "target":
        this._zone = t.dataset.zone;
        this._update();
        break;
      case "more":
        this._loadMore();
        break;
      case "tapmode":
        this._ui.tapMode = t.dataset.v === "preview" ? "preview" : "play";
        this._paintTapMode();
        break;
      case "col":
        if (t.dataset.k) this._setColour(null, Number(t.dataset.k));
        else this._setColour(hexToRgb(t.dataset.hex), null);
        break;
      case "zone": {
        // A zone on the drawing: in Create it picks the layer to colour; on the card it opens Adjust for that zone.
        const key = t.dataset.zone;
        if (this._tab === "studio") {
          this._layer = key;
          this._update();
        } else if (this._tab === "light") this._setAdjust(true, key);
        this._bloom(key);
        break;
      }
      case "zone-toggle": {
        const zk = t.dataset.zone;
        const loser = this._v ? this._willTurnOff(zk, this._v.zones) : null;
        this._toggleZone(zk);
        this._bloom(zk);
        if (loser) this._toast(`${ZONE_SHORT[zk]} on, ${ZONE_SHORT[loser]} off`);
        break;
      }
      case "layer":
        this._layer = t.dataset.layer;
        this._bloom(this._layer);
        this._setRing(this._layer === "side");
        this._update();
        break;
      case "ring-exit":
        this._setRing(false);
        break;
      case "seg": {
        if (this._v.isHd && this._model === "h6072") {
          this._hdHandlePoleClick(e);
          break;
        }
        const i = Number(t.dataset.i);
        if (this._model === "h60b0") this._layer = "side";
        if (this._tab === "studio" && this._ws.sub === "colours") this._toggleSeg(i);
        else {
          this._sel = new Set([i]);
          this._selectTab("studio", "colours");
          this._update();
        }
        this._setRing(true);
        break;
      }
      case "hd-smooth":
        this._hdSetField("smooth", t.dataset.v === "1", true);
        if (this._v) this._hdUpdateStudio(this._v);
        break;
      case "hd-reverse":
        this._hdReverseStops();
        break;
      case "hd-space":
        this._hdEvenlySpaceStops();
        break;
      case "hd-remove":
        this._hdRemoveSelected(false);
        break;
      case "hd-motion":
        this._hdSetField("motion", normHdMotion(t.dataset.v), true);
        break;
      case "upl-motion":
        this._uplSetField("motion", normHdMotion(t.dataset.v), true);
        break;
      case "unlock-preset":
        this._playUnlockedPreset(t.dataset.id);
        break;
      case "hd-mic-on":
        this._hdTurnMicOn();
        break;
      case "hd-preset":
        this._hdApplyPreset(t.dataset.name);
        break;
      case "sync-lamp":
        this._syncToggleLamp(t.dataset.eid);
        break;
      case "sync-mode":
        this._syncSetMode(t.dataset.v);
        break;
      case "sync-mic":
        this._syncSetMicSource(t.dataset.eid);
        break;
      case "sync-stop":
        this._hdStopStream().then(() => this._update());
        break;
      case "cell":
        this._toggleSeg(Number(t.dataset.i));
        break;
      case "selq":
        this._quickSelect(t.dataset.q);
        break;
      case "grad":
        this._applyGradient(t.dataset.name);
        break;
      case "idea":
        this._applyIdea(Number(t.dataset.i));
        break;
      case "grad-mode":
        this._ui.grad = t.dataset.mode;
        this._update();
        break;
      case "reverse":
      case "shift":
        this._rearrange(act);
        break;
      case "src":
        if (this._ui.src !== t.dataset.src) {
          this._ui.src = t.dataset.src;
          this._ui.theme = "";
          this._ui.chip = "all";
          this._ui.limit = SCENE_CHUNK;
          this._ui.q = "";
          this._r.q.value = "";
          if (this._ui.src === "palettes") this._pal.status = "idle";
          this._updateExplore(this._v, true);
        }
        break;
      case "chip":
        this._ui.chip = t.dataset.chip;
        this._ui.limit = SCENE_CHUNK;
        this._updateExplore(this._v, true);
        break;
      case "psrc": {
        const c = this._pal;
        c.source = t.dataset.psrc;
        c.sort = PAL_SOURCES[c.source].sorts[0]?.[0] || "az";
        c.tag = "";
        this._ui.q = "";
        this._r.q.value = "";
        this._fetchPalettes(false);
        break;
      }
      case "psort":
        this._pal.sort = t.dataset.v;
        this._fetchPalettes(false);
        break;
      case "ptag":
        this._pal.tag = t.dataset.v;
        this._fetchPalettes(false);
        break;
      case "pal-retry":
        this._fetchPalettes(false);
        break;
      case "pal": {
        const item = this._pal.items.find((x) => x.id === t.dataset.id);
        const isStream = Boolean(this._v?.isHd || this._v?.isHdUpl);
        if (item) this._openSheet({ type: "palette", item, motion: isStream ? "still" : "none", speed: isStream ? 50 : 40, spread: item.kind === "swatches" && item.colors.length <= 4 ? "bands" : "smooth", saved: false });
        break;
      }
      case "pal-motion":
      case "pal-spread": {
        const s = this._ui.sheet;
        if (s?.type !== "palette") break;
        const key = act === "pal-motion" ? "motion" : "spread";
        s[key] = t.dataset.v;
        for (const b of this._r.sheet.querySelectorAll(`[data-act='${act}']`)) {
          const on = b.dataset.v === s[key];
          b.setAttribute("aria-pressed", String(on));
          b.classList.toggle("is-on", on);
        }
        this._r.sheet.querySelector("[data-r='palSpeed']").hidden = s.motion === "none" || s.motion === "still";
        const palMic = this._r.sheet.querySelector("[data-r='palMicNote']");
        if (palMic) palMic.hidden = !(s.motion === "sound" && !this._v?.micEnabled);
        this._palPaintPv();
        this._palQueue();
        break;
      }
      case "pal-save":
        this._palSave();
        break;
      case "pal-done":
        this._closeSheet();
        break;
      case "qclear":
        this._ui.q = "";
        this._r.q.value = "";
        this._ui.limit = SCENE_CHUNK;
        if (this._ui.src === "palettes") this._fetchPalettes(false);
        else this._updateExplore(this._v, true);
        this._r.q.focus();
        break;
      case "tile": {
        const src = t.dataset.src;
        const name = t.dataset.name;
        if (this._ui.tapMode === "preview" && this._pvOk()) {
          const item = src === "govee" ? { type: "scene", name } : { type: "look", name, kind: t.dataset.kind };
          this._pvStart(item, name).then((res) => {
            if (res === "unsupported") this._toast("Preview needs a newer Librevee");
          });
        } else if (src === "govee") this._selectScene(name);
        else if (src === "looks") this._playLook(t.dataset.kind, name);
        break;
      }
      case "fav": {
        const name = t.dataset.name;
        const has = this._store.fav.includes(name);
        this._store.fav = has ? this._store.fav.filter((n) => n !== name) : [...this._store.fav, name];
        this._saveStore();
        this._updateExplore(this._v, true);
        break;
      }
      case "look-open":
        this._openSheet({ type: "look", kind: t.dataset.kind, name: t.dataset.name, mode: "menu" });
        break;
      case "look-play":
        this._playLook(sheet.kind, sheet.name);
        this._closeSheet();
        break;
      case "look-edit":
        this._editLook(sheet.kind, sheet.name);
        break;
      case "look-replace": {
        const { kind, name } = sheet;
        this._closeSheet();
        if (kind === "diy" && (this._v?.isHd || this._v?.isHdUpl) && typeof this._hass?.callWS === "function") {
          this._hdEnsureInit(this._v);
          const spec = this._hdSpec();
          this._hass
            .callWS({ type: "librevee/stream/save", entity_id: this._map.primary, name, spec })
            .then(() => {
              this._toast(`Replaced “${name}” with the current look`);
              this._ui.sig = "";
              this._update();
            })
            .catch(() => this._toast("Could not replace that look. Try again."));
          break;
        }
        this._lookCommand("save_look", { name, kind: "snapshot", from_current: true }, `Replaced “${name}” with the current look`);
        break;
      }
      case "look-rename":
        sheet.mode = "rename";
        this._renderSheet();
        break;
      case "look-delete":
        sheet.mode = "confirm";
        this._renderSheet();
        break;
      case "sheet-back":
        sheet.mode = "menu";
        this._renderSheet();
        break;
      case "look-rename-do": {
        const next = (this._r.sheet.querySelector("[data-r='sheetName']")?.value || "").trim();
        if (!next || next === sheet.name || isNoneOption(next) || next.length > 40) {
          if (next === sheet.name) this._closeSheet();
          break;
        }
        const { kind, name } = sheet;
        this._closeSheet();
        this._lookCommand("rename_look", { name, new_name: next, kind: kind === "diy" ? "diy" : "snapshot" }, `Renamed to “${next}”`).then((ok) => {
          if (!ok || this._editing?.name !== name) return;
          this._editing.name = next;
          this._updateSave();
        });
        break;
      }
      case "look-delete-do": {
        const { kind, name } = sheet;
        this._closeSheet();
        this._lookCommand("delete_look", { name, kind: kind === "diy" ? "diy" : "snapshot" }, `Deleted “${name}”`).then((ok) => {
          if (!ok || this._editing?.name !== name) return;
          this._editing = null;
          this._updateSave();
        });
        break;
      }
      case "sheet-close":
        this._closeSheet();
        break;
      case "sheet-bg":
        if (e.target === t) this._closeSheet();
        break;
      case "go-studio":
        this._selectTab("studio");
        break;
      case "go-looks":
        this._ui.src = "looks";
        this._ui.chip = "all";
        this._selectTab("scenes");
        this._updateExplore(this._v, true);
        break;
      case "stop-edit":
        this._editing = null;
        this._update();
        break;
      case "save-look":
        this._saveLook(false);
        break;
      case "save-changes":
        this._saveLook(true);
        break;
      case "clear-effect":
        this._clearEffect(t.dataset.kind);
        break;
      case "refresh":
        if (this._map.refresh) {
          this._call("button", "press", { entity_id: this._map.refresh });
          this._ui.refreshUntil = Date.now() + 6000;
          this._updateExplore(this._v, true);
          window.setTimeout(() => this._updateExplore(this._v, true), 6100);
        }
        break;
      case "music-toggle": {
        const sw = this._st("musicSwitch");
        const next = !(this._getOpt("music", sw) ?? sw?.state === "on");
        this._setOpt("music", next, sw);
        this._call("switch", next ? "turn_on" : "turn_off", { entity_id: this._map.musicSwitch });
        this._musicSig = "";
        this._updateMusic(this._v);
        break;
      }
      case "gradient-toggle": {
        const gsw = this._st("gradient");
        const next = !(this._getOpt("gradient", gsw) ?? gsw?.state === "on");
        this._setOpt("gradient", next, gsw);
        this._call("switch", next ? "turn_on" : "turn_off", { entity_id: this._map.gradient });
        if (this._r.gradRow) this._r.gradRow.dataset.sig = "";
        this._updateStudio(this._v);
        break;
      }
      case "music-mode":
        this._call("select", "select_option", { entity_id: this._map.musicMode, option: t.dataset.name });
        break;
      default:
        break;
    }
  }
}

// ---------- visual editor ----------

class LibreveeLightCardEditor extends HTMLElement {
  constructor() {
    super();
    this._config = {};
    this._hass = null;
    this._built = false;
    this._optSig = "";
  }

  setConfig(config) {
    this._config = { ...(config || {}) };
    this._sync();
  }

  set hass(hass) {
    this._hass = hass;
    this._sync();
  }

  _emit(next) {
    this._config = next;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: next }, bubbles: true, composed: true }));
  }

  _build() {
    if (this._built) return;
    this._built = true;
    const input =
      "box-sizing:border-box;width:100%;min-height:44px;padding:8px 10px;border-radius:8px;border:1px solid var(--divider-color,rgba(148,163,184,0.3));background:var(--card-background-color,transparent);color:var(--primary-text-color);font:inherit;font-size:14px;";
    const field = (label, body, help) => `
      <label style="display:flex;flex-direction:column;gap:5px;font-size:13px;">
        <span style="font-weight:500;">${label}</span>${body}
        ${help ? `<span style="font-size:12px;line-height:1.4;color:var(--secondary-text-color);">${help}</span>` : ""}
      </label>`;
    this.innerHTML = `<div style="display:flex;flex-direction:column;gap:14px;padding:8px 0;">
      ${field("Lamp (its light entity)", `<select data-k="entity" style="${input}"></select>`, "Zones, scenes, looks and music are found from the same device.")}
      ${field("Name (optional)", `<input data-k="name" type="text" placeholder="Taken from the lamp" style="${input}">`)}
      ${field(
        "Lamp model",
        `<select data-k="model" style="${input}">
          <option value="auto">Detect automatically</option>
          <option value="h6072">H6072 Lyra (light bar)</option>
          <option value="h60b0">H60B0 Uplighter (ripple, side ring, bottom)</option>
          <option value="h6095">H6095 Star Light Projector (untested: power, brightness, colour)</option>
        </select>`
      )}
      ${field(
        "Segment 1 is at the",
        `<select data-k="segment_order" style="${input}">
          <option value="top">Top of the light bar</option>
          <option value="bottom">Bottom of the light bar</option>
        </select>`,
        "Only used for the Lyra. Change it if the picture's segments are upside down."
      )}
    </div>`;
    this.addEventListener("change", (e) => {
      const el = e.target.closest("[data-k]");
      if (!el) return;
      const next = { ...this._config };
      const k = el.dataset.k;
      const val = el.value.trim();
      if (val === "" || (k === "model" && val === "auto") || (k === "segment_order" && val === "top")) delete next[k];
      else next[k] = val;
      if (!next.type) next.type = `custom:${CARD_TAG}`;
      this._emit(next);
    });
  }

  _sync() {
    this._build();
    const states = this._hass?.states || {};
    const lights = Object.keys(states)
      .filter((e) => e.startsWith("light."))
      .sort((a, b) => {
        const la = states[`select.${objectId(a)}_scene`] ? 0 : 1;
        const lb = states[`select.${objectId(b)}_scene`] ? 0 : 1;
        return la - lb || a.localeCompare(b);
      });
    const sig = lights.join(",") + "|" + (this._config.entity || "");
    const sel = this.querySelector('[data-k="entity"]');
    if (sig !== this._optSig) {
      this._optSig = sig;
      const items = lights.includes(this._config.entity) || !this._config.entity ? lights : [this._config.entity, ...lights];
      sel.innerHTML =
        `<option value="">Pick the first lamp found</option>` +
        items
          .map((e) => {
            const lamp = states[`select.${objectId(e)}_scene`] ? "" : " (not a Librevee lamp)";
            return `<option value="${esc(e)}">${esc(states[e]?.attributes?.friendly_name || e)}${lamp}</option>`;
          })
          .join("");
    }
    const set = (k, v) => {
      const el = this.querySelector(`[data-k="${k}"]`);
      // The editor sits inside Home Assistant's shadow roots, where the document only sees the outermost host.
      if (el && el !== this.getRootNode().activeElement && el.value !== v) el.value = v;
    };
    set("entity", this._config.entity || "");
    set("name", this._config.name || "");
    set("model", this._config.model || "auto");
    set("segment_order", this._config.segment_order || "top");
  }
}

if (!customElements.get(CARD_TAG)) customElements.define(CARD_TAG, LibreveeLightCard);
if (!customElements.get(`${CARD_TAG}-editor`)) customElements.define(`${CARD_TAG}-editor`, LibreveeLightCardEditor);

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === CARD_TAG)) {
  window.customCards.push({
    type: CARD_TAG,
    name: "Librevee Light Card",
    preview: true,
    description: "Local control of Govee floor lamps (H6072 Lyra, H60B0 Uplighter): zones, segments, scenes, looks and music",
    documentationURL: "https://github.com/nphil/librevee",
  });
}

console.info(
  `%c LIBREVEE-LIGHT-CARD %c v${CARD_VERSION} `,
  "color:#fff;background:#5b5bd6;font-weight:700;padding:2px 6px;border-radius:4px 0 0 4px;",
  "color:#f8fafc;background:#192434;font-weight:600;padding:2px 6px;border-radius:0 4px 4px 0;"
);
