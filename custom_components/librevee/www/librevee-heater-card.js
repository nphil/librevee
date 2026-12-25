/**
 * Librevee Heater Card: zero-dependency custom element for Home Assistant.
 *
 * One card for the Govee H7131 space heater, on either backend:
 *   - Librevee patched-stock local MQTT integration
 *   - ESPHome librevee_h7131 native firmware
 *
 * Hero panel (drawing, room temperature, fault banner), title row with a status line, run mode
 * (Auto / On / Off, when a `thermostat:` link is configured), one "Keep room at" stepper, heat level,
 * "On today", toggle tiles (swing, night light, child lock, timer) and one settings sheet.
 */

const CARD_VERSION = "1.2.3";

// [domain, suffix]: the entity is `<domain>.<heater>_<suffix>`. Suffix "$" means the entity that
// carries the heater's own name (`climate.space_heater`, `switch.govee_h7131`). Names come from
// the Librevee integration (custom_components/librevee) and the ESPHome YAML (esphome/librevee-h7131.yaml).
const ROLE_CANDIDATES = {
  climate: [["climate", "$"]],
  power: [["switch", "$"]],
  oscillation: [["switch", "oscillation"]],
  childLock: [["switch", "child_lock"]],
  displaySleep: [["switch", "display_sleep"]],
  autoStop: [["switch", "auto_stop"]],
  nightLight: [["light", "night_light"]],
  nightLightCustom: [["sensor", "night_light_custom"]],
  temperature: [["sensor", "temperature"]],
  roomTemperature: [["sensor", "room_temperature"]],
  mode: [["sensor", "mode"]],
  firmware: [
    ["sensor", "mcu_firmware_version"],
    ["sensor", "firmware_version"],
  ],
  shutdownTimer: [["number", "shutdown_timer"]],
  cutoffRemaining: [["sensor", "24h_cutoff_remaining"]],
  connected: [
    ["binary_sensor", "mcu_connected"],
    ["binary_sensor", "connected"],
  ],
  overheat: [["binary_sensor", "overheat"]],
  tipOver: [["binary_sensor", "tip_over"]],
  tempSensorFault: [["binary_sensor", "sensor_fault"]],
  autoShutdown24h: [["binary_sensor", "24h_auto_shutdown"]],
  safetyGuard: [["binary_sensor", "safety_guard_flag"]],
  controlInhibited: [["binary_sensor", "control_inhibited"]],
  displayActive: [["binary_sensor", "display"]],
};

const NIGHT_LIGHT_PRESETS = [
  { name: "Warm ember", hex: "#f97316", rgb: [249, 115, 22] },
  { name: "Soft white", hex: "#ffedd5", rgb: [255, 237, 213] },
  { name: "Sunset", hex: "#fb7185", rgb: [251, 113, 133] },
  { name: "Forest", hex: "#34d399", rgb: [52, 211, 153] },
  { name: "Ocean", hex: "#38bdf8", rgb: [56, 189, 248] },
  { name: "Lavender", hex: "#a78bfa", rgb: [167, 139, 250] },
];

const CUSTOM_NIGHT_LIGHT_MOTIONS = [
  { key: "blend", label: "Blend" },
  { key: "breathe", label: "Breathe" },
  { key: "pulse", label: "Pulse" },
  { key: "flicker", label: "Flicker" },
  { key: "step", label: "Step" },
];

const CUSTOM_NIGHT_LIGHT_PALETTES = [
  { name: "Ember", colors: ["#ea580c", "#f97316", "#fbbf24"] },
  { name: "Sunset", colors: ["#f97316", "#fb7185", "#a78bfa"] },
  { name: "Aurora", colors: ["#34d399", "#38bdf8", "#818cf8"] },
  { name: "Ocean", colors: ["#0284c7", "#06b6d4", "#38bdf8"] },
  { name: "Forest", colors: ["#16a34a", "#34d399", "#84cc16"] },
  { name: "Neon", colors: ["#ec4899", "#a855f7", "#06b6d4"] },
];

const CUSTOM_NIGHT_LIGHT_ADD_POOL = [
  "#f97316",
  "#fb7185",
  "#a78bfa",
  "#38bdf8",
  "#34d399",
  "#fbbf24",
  "#ec4899",
  "#22d3ee",
];

const CUSTOM_NIGHT_LIGHT_DEFAULT = {
  motion: "blend",
  speed: 50,
  colors: ["#f97316", "#fb7185", "#a78bfa"],
};

const MODE_OPTIONS = [
  { key: "auto", label: "Auto" },
  { key: "low", label: "Low" },
  { key: "medium", label: "Med" },
  { key: "high", label: "High" },
  { key: "fan", label: "Fan" },
];

const OVERRIDE_FIELDS = [
  { key: "nightLight", configKey: "night_light", label: "Night light", domains: ["light"] },
  { key: "oscillation", configKey: "oscillation", label: "Oscillation switch", domains: ["switch"] },
  { key: "childLock", configKey: "child_lock", label: "Child lock", domains: ["switch", "lock"] },
  { key: "temperature", configKey: "temperature", label: "Temperature sensor", domains: ["sensor"] },
  { key: "power", configKey: "power", label: "Power switch", domains: ["switch"] },
  { key: "displaySleep", configKey: "display_sleep", label: "Display sleep", domains: ["switch"] },
  { key: "autoStop", configKey: "auto_stop", label: "Auto-stop", domains: ["switch"] },
  { key: "shutdownTimer", configKey: "shutdown_timer", label: "Shutdown timer", domains: ["number"] },
  { key: "connected", configKey: "connected", label: "Connected sensor", domains: ["binary_sensor"] },
  { key: "firmware", configKey: "firmware", label: "Firmware sensor", domains: ["sensor"] },
];

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function clamp(n, min, max) {
  return Math.min(max, Math.max(min, n));
}

function rgbToHex(rgb) {
  if (!Array.isArray(rgb) || rgb.length < 3) return "#f97316";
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
  if (clean.length !== 6) return [249, 115, 22];
  const n = Number.parseInt(clean, 16);
  if (!Number.isFinite(n)) return [249, 115, 22];
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function normalizeHexColor(raw) {
  const clean = String(raw || "").trim().replace(/^#/, "");
  return /^[0-9a-f]{6}$/i.test(clean) ? `#${clean.toLowerCase()}` : null;
}

function parseCustomNightLight(raw, fallback = CUSTOM_NIGHT_LIGHT_DEFAULT) {
  const base = fallback || CUSTOM_NIGHT_LIGHT_DEFAULT;
  if (typeof raw !== "string" || !raw.trim()) {
    return { motion: base.motion, speed: base.speed, colors: [...base.colors] };
  }
  const [rawMotion, rawSpeed, rawColors] = raw.split("|");
  const m = String(rawMotion || "").trim().toLowerCase();
  const motion = CUSTOM_NIGHT_LIGHT_MOTIONS.some((x) => x.key === m) ? m : base.motion;
  const spd = toNum(rawSpeed);
  const speed = spd !== null ? clamp(Math.round(spd), 1, 100) : base.speed;
  const colors = String(rawColors || "")
    .split(",")
    .map(normalizeHexColor)
    .filter(Boolean)
    .slice(0, 8);
  return {
    motion,
    speed,
    colors: colors.length ? colors : [...base.colors],
  };
}

function encodeCustomNightLight(spec) {
  const motion = CUSTOM_NIGHT_LIGHT_MOTIONS.some((x) => x.key === spec?.motion) ? spec.motion : "blend";
  const speed = clamp(Math.round(Number(spec?.speed) || 50), 1, 100);
  const colors = (Array.isArray(spec?.colors) ? spec.colors : [])
    .map(normalizeHexColor)
    .filter(Boolean)
    .slice(0, 8);
  return `${motion}|${speed}|${(colors.length ? colors : CUSTOM_NIGHT_LIGHT_DEFAULT.colors).join(",")}`;
}

function customPreviewGradient(colors, stepped = false) {
  const list = colors.length ? colors : CUSTOM_NIGHT_LIGHT_DEFAULT.colors;
  if (list.length === 1) return list[0];
  if (stepped) {
    const n = list.length;
    const half = 50 / n;
    const stops = [];
    for (let rep = 0; rep < 2; rep++) {
      const off = rep * 50;
      for (let i = 0; i < n; i++) {
        const a = (off + i * half).toFixed(2);
        const b = (off + (i + 1) * half).toFixed(2);
        stops.push(`${list[i]} ${a}% ${b}%`);
      }
    }
    return `linear-gradient(90deg, ${stops.join(", ")})`;
  }
  const n = list.length;
  const stops = [];
  for (let rep = 0; rep < 2; rep++) {
    const off = rep * 50;
    for (let i = 0; i < n; i++) {
      const pos = (off + (i * 50) / n).toFixed(2);
      stops.push(`${list[i]} ${pos}%`);
    }
  }
  stops.push(`${list[0]} 100%`);
  return `linear-gradient(90deg, ${stops.join(", ")})`;
}

function customDurationSec(motion, speed) {
  const t = (clamp(speed, 1, 100) - 1) / 99;
  const ranges = {
    blend: [9.5, 1.4],
    breathe: [5.5, 1.0],
    pulse: [3.0, 0.55],
    flicker: [2.4, 0.48],
    step: [6.0, 0.9],
  };
  const [slow, fast] = ranges[motion] || ranges.blend;
  return (slow + (fast - slow) * t).toFixed(2);
}

function isUsableState(st) {
  if (!st) return false;
  const s = String(st.state ?? "").toLowerCase();
  return s !== "" && s !== "unknown" && s !== "unavailable";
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

// Config keys (snake_case in YAML, camelCase tolerated) that pin a role to an entity.
const OVERRIDE_ALIASES = {
  climate: ["climate"],
  power: ["power"],
  oscillation: ["oscillation"],
  childLock: ["child_lock", "childLock"],
  displaySleep: ["display_sleep", "displaySleep"],
  autoStop: ["auto_stop", "autoStop"],
  nightLight: ["night_light", "nightLight"],
  nightLightCustom: ["night_light_custom", "nightLightCustom"],
  temperature: ["temperature"],
  roomTemperature: ["room_temperature", "roomTemperature"],
  mode: ["mode"],
  firmware: ["firmware", "firmware_version", "mcu_firmware_version"],
  shutdownTimer: ["shutdown_timer", "shutdownTimer"],
  cutoffRemaining: ["cutoff_remaining", "cutoffRemaining"],
  connected: ["connected", "mcu_connected"],
  overheat: ["overheat"],
  tipOver: ["tip_over", "tipOver"],
  tempSensorFault: ["temperature_sensor_fault", "sensor_fault", "tempSensorFault"],
  autoShutdown24h: ["24h_auto_shutdown", "autoShutdown24h"],
  safetyGuard: ["safety_guard", "safetyGuard"],
  controlInhibited: ["control_inhibited", "controlInhibited"],
  displayActive: ["display", "displayActive"],
};

// How heater-like a climate entity is: Librevee platform, then a device that also owns the
// heater's sibling entities (ESPHome), then a name that says heater.
function heaterScore(hass, eid, hintDevices) {
  const reg = hass.entities?.[eid];
  if (reg?.platform === "librevee") return 4;
  if (reg?.device_id && hintDevices.has(reg.device_id)) return 3;
  const text = `${eid} ${hass.states?.[eid]?.attributes?.friendly_name || ""}`;
  return /(librevee|h7131|govee|heater)/i.test(text) ? 2 : 0;
}

// The heater's main entity: the configured one, else the best-scoring climate. Never an arbitrary
// thermostat: with several heaters pick one with `entity:`.
function pickPrimary(hass, config) {
  if (config?.entity) return config.entity;
  const states = hass?.states || {};
  const reg = hass?.entities || {};
  const hintDevices = new Set();
  for (const [eid, r] of Object.entries(reg)) {
    if (r?.device_id && /^(switch|number|binary_sensor)\..*_(child_lock|shutdown_timer|mcu_connected)$/.test(eid)) {
      hintDevices.add(r.device_id);
    }
  }
  let best = "";
  let bestScore = 0;
  for (const eid of Object.keys(states).sort()) {
    if (!eid.startsWith("climate.")) continue;
    const score = heaterScore(hass, eid, hintDevices);
    if (score > bestScore) {
      best = eid;
      bestScore = score;
    }
  }
  return best;
}

// Map every role to an entity id. Siblings are looked up on the primary's device when the registry
// knows it, otherwise by exact `<primary name>_<suffix>` ids, so two heaters never mix.
function resolveHeaterEntities(hass, config, primary) {
  const reg = hass?.entities || {};
  const states = hass?.states || {};
  const overrides = config?.entities || {};
  const prefix = primary ? objectId(primary) : "";
  const deviceId = config?.device_id || (primary ? reg[primary]?.device_id : "") || "";
  const pool = deviceId ? Object.keys(reg).filter((eid) => reg[eid]?.device_id === deviceId && states[eid]) : [];
  const map = { primary: primary || "", deviceId };

  const find = (domain, suffix) => {
    if (!prefix) return "";
    if (suffix === "$") {
      const own = `${domain}.${prefix}`;
      return states[own] ? own : "";
    }
    const exact = `${domain}.${prefix}_${suffix}`;
    if (states[exact]) return exact;
    const hits = pool
      .filter((eid) => {
        if (!eid.startsWith(`${domain}.`)) return false;
        const obj = objectId(eid);
        return obj === suffix || obj.endsWith(`_${suffix}`);
      })
      .sort((a, b) => objectId(a).length - objectId(b).length);
    return hits[0] || "";
  };

  for (const [role, pairs] of Object.entries(ROLE_CANDIDATES)) {
    const key = (OVERRIDE_ALIASES[role] || [role]).find((k) => overrides[k]);
    if (key) {
      map[role] = overrides[key];
      continue;
    }
    for (const [domain, suffix] of pairs) {
      const found = find(domain, suffix);
      if (found) {
        map[role] = found;
        break;
      }
    }
  }
  return map;
}

function slugifyName(name) {
  return String(name || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

function resolveCustomNightLightService(hass, map) {
  const esphomeSvcs = hass?.services?.esphome;
  const servicesLoaded = Boolean(hass?.services && Object.keys(hass.services).length > 0);
  const esphomeLoaded = Boolean(esphomeSvcs && Object.keys(esphomeSvcs).length > 0);
  const nlEid = map?.nightLight || "";
  const nlCustomEid = map?.nightLightCustom || "";
  const primaryEid = map?.primary || "";

  const slugs = [];
  const pushSlug = (s) => {
    if (s && !slugs.includes(s)) slugs.push(s);
  };
  if (nlEid) {
    const nlObj = objectId(nlEid);
    if (nlObj.endsWith("_night_light")) pushSlug(nlObj.slice(0, -"_night_light".length));
  }
  if (nlCustomEid) {
    const cObj = objectId(nlCustomEid);
    if (cObj.endsWith("_night_light_custom")) pushSlug(cObj.slice(0, -"_night_light_custom".length));
  }
  if (primaryEid) pushSlug(objectId(primaryEid));
  const devId = map?.deviceId || hass?.entities?.[nlEid || primaryEid]?.device_id || "";
  const dev = devId ? hass?.devices?.[devId] : null;
  if (dev?.name) pushSlug(slugifyName(dev.name));
  if (dev?.name_by_user) pushSlug(slugifyName(dev.name_by_user));

  let service = "";
  if (esphomeSvcs) {
    for (const slug of slugs) {
      const cand = `${slug}_set_night_light_custom`;
      if (esphomeSvcs[cand]) {
        service = cand;
        break;
      }
    }
    if (!service) {
      const nlState = nlEid ? hass?.states?.[nlEid] : null;
      const nlEffects = Array.isArray(nlState?.attributes?.effect_list) ? nlState.attributes.effect_list.map(String) : [];
      const hasCustomEffect = nlEffects.some((x) => x.toLowerCase() === "custom");
      const isEsphome =
        hass?.entities?.[nlEid]?.platform === "esphome" ||
        hass?.entities?.[primaryEid]?.platform === "esphome" ||
        Boolean(nlCustomEid) ||
        hasCustomEffect;
      if (isEsphome) {
        const matches = Object.keys(esphomeSvcs).filter((k) => k.endsWith("_set_night_light_custom"));
        if (matches.length === 1) service = matches[0];
      }
    }
  }

  return {
    service,
    hasService: Boolean(service),
    servicesLoaded,
    esphomeLoaded,
    key: `${service}|${servicesLoaded ? 1 : 0}|${esphomeLoaded ? 1 : 0}`,
  };
}

function matchOption(list, patterns) {
  if (!Array.isArray(list)) return null;
  for (const pat of patterns) {
    const exact = list.find((o) => String(o).toLowerCase() === pat);
    if (exact !== undefined) return exact;
  }
  for (const pat of patterns) {
    const partial = list.find((o) => String(o).toLowerCase().includes(pat));
    if (partial !== undefined) return partial;
  }
  return null;
}

function formatDurationMinutes(rawVal, unit) {
  const n = Number(rawVal);
  if (!Number.isFinite(n)) return String(rawVal ?? "");
  const u = String(unit || "").toLowerCase();
  let totalMin = n;
  if (u === "s" || u === "sec" || u === "seconds") totalMin = Math.round(n / 60);
  else if (u === "h" || u === "hr" || u === "hours") totalMin = Math.round(n * 60);
  else totalMin = Math.round(n);

  if (totalMin <= 0) return "Off";
  const hrs = Math.floor(totalMin / 60);
  const mins = totalMin % 60;
  if (hrs > 0 && mins > 0) return `${hrs}h ${mins}m`;
  if (hrs > 0) return `${hrs}h`;
  return `${mins} min`;
}

// ---------------------------------------------------------------------------------------------------------
// Styles. One token layer on :host mirrors Lucent's `--lu-*` names (ha.css): every colour is read from the
// host theme, surfaces are translucent washes of the text colour (so they work on glass, light, dark and
// flat high-contrast themes), and the ember accent is the card's own token.
// ---------------------------------------------------------------------------------------------------------
const STYLES = `
:host {
  display: block;
  container-type: inline-size;

  /* ember: the card's character */
  --lv-accent: var(--librevee-heater-accent, #f97316);
  --lv-on-accent: var(--librevee-heater-on-accent, #1a0b02);
  --lv-ember: var(--lv-accent);
  --lv-accent-text: color-mix(in srgb, var(--lv-accent) 60%, var(--primary-text-color));

  /* Lucent tokens, resolved from the host theme */
  --lu-ink: var(--primary-text-color);
  --lu-ink-2: color-mix(in srgb, var(--secondary-text-color, var(--primary-text-color)) 55%, var(--primary-text-color));
  --lu-warning: var(--warning-color, #ffa600);
  --lu-danger: var(--error-color, #db4437);
  --lu-warning-text: color-mix(in srgb, var(--lu-warning) 40%, var(--primary-text-color));
  --lu-danger-text: color-mix(in srgb, var(--lu-danger) 35%, var(--primary-text-color));
  --lu-card: var(--ha-card-background, var(--card-background-color, #1c1c1c));
  --lu-sheet: var(--ha-dialog-surface-background, var(--mdc-theme-surface, var(--card-background-color, #1c1c1c)));
  --lu-tile: color-mix(in srgb, var(--primary-text-color) 5%, transparent);
  --lu-tile-hover: color-mix(in srgb, var(--primary-text-color) 9%, transparent);
  --lu-tile-press: color-mix(in srgb, var(--primary-text-color) 13%, transparent);
  --lu-raised: color-mix(in srgb, var(--primary-text-color) 14%, transparent);
  --lu-line: color-mix(in srgb, var(--primary-text-color) 13%, transparent);
  --lu-edge-control: color-mix(in srgb, var(--primary-text-color) 62%, transparent);
  --lu-well: color-mix(in srgb, var(--primary-background-color) 34%, transparent);
  --lu-scrim: color-mix(in srgb, var(--primary-background-color) 66%, transparent);
  --lu-accent-wash: color-mix(in srgb, var(--lv-accent) 16%, transparent);
  --lu-accent-edge: color-mix(in srgb, color-mix(in srgb, var(--lv-accent) 70%, var(--primary-text-color)) 85%, transparent);
  --lu-radius-card: var(--ha-card-border-radius, 12px);
  --lu-radius-tile: max(calc(var(--lu-radius-card) - 4px), 8px);
  --lu-radius-row: max(calc(var(--lu-radius-card) - 6px), 8px);
  --lu-radius-control: max(calc(var(--lu-radius-card) - 10px), 6px);
  --lu-radius-sheet: max(var(--lu-radius-card), 24px);
  --lu-font: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, Roboto, system-ui, sans-serif));
  --lu-ease: cubic-bezier(0.33, 1, 0.68, 1);
  --lu-ease-press: cubic-bezier(0.2, 0, 0, 1);
  --lu-ease-exit: cubic-bezier(0.4, 0, 1, 1);
  --lu-motion-press: 90ms;
  --lu-motion-label: 120ms;
  --lu-motion-card: 180ms;
  --lu-motion-layer: 220ms;
  --lu-motion-exit: 180ms;
  --lu-scale-pressed: 0.97;
  --lu-pad: 16px;
  --lu-gap: 12px;
}

*,
*::before,
*::after {
  box-sizing: border-box;
}

ha-card {
  display: block;
  overflow: hidden;
  max-width: 100%;
  border-radius: var(--lu-radius-card);
  font-family: var(--lu-font);
  background: var(--lu-card);
  color: var(--lu-ink);
}

button {
  appearance: none;
  font: inherit;
  color: inherit;
  background: none;
  border: 0;
  margin: 0;
  padding: 0;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  touch-action: manipulation;
}
button:disabled {
  cursor: default;
}
button:focus-visible,
input:focus-visible,
select:focus-visible {
  outline: 2px solid var(--lu-ink);
  outline-offset: 2px;
}
.lv-segbar button:focus-visible {
  outline: 2px solid var(--lu-ink);
  outline-offset: -3px;
  border-radius: var(--lu-radius-control);
}
svg {
  flex: none;
}

/* ---------------------------------------------------------------- layout */
.lv-shell {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--lu-gap);
  padding: var(--lu-pad);
  min-width: 0;
}
.lv-main {
  display: grid;
  gap: var(--lu-gap);
  min-width: 0;
  align-content: start;
}
@container (max-width: 359px) {
  :host { --lu-pad: 12px; --lu-gap: 10px; }
}
@container (min-width: 620px) {
  :host { --lu-pad: 20px; --lu-gap: 12px; }
  .lv-shell {
    grid-template-columns: minmax(240px, 0.82fr) minmax(0, 1.18fr);
    column-gap: 20px;
    align-items: stretch;
  }
}

.lv-controls {
  display: grid;
  gap: 10px;
  min-width: 0;
}
.lv-controls[hidden] { display: none; }
.lv-read {
  text-align: left;
  border-radius: var(--lu-radius-control);
  justify-self: start;
}

/* ---------------------------------------------------------------- hero */
.lv-hero {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 36%) minmax(0, 1fr);
  grid-template-rows: auto auto;
  align-items: center;
  column-gap: 6px;
  min-height: 196px;
  padding: 6px 14px 6px 10px;
  border-radius: var(--lu-radius-tile);
  background:
    radial-gradient(ellipse 70% 60% at 50% 100%, color-mix(in srgb, var(--lv-accent) calc(var(--lv-heat, 0) * 26%), transparent), transparent 78%),
    var(--lu-tile);
  border: 1px solid var(--lu-line);
  overflow: hidden;
  isolation: isolate;
  transition: border-color var(--lu-motion-card) var(--lu-ease);
}
.lv-hero[data-fault="true"] {
  border-color: color-mix(in srgb, var(--lu-danger) 60%, transparent);
}
.lv-art {
  position: relative;
  align-self: stretch;
  min-height: 176px;
  grid-row: 1;
  z-index: 1;
}
.lv-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  overflow: visible;
}
.lv-read {
  grid-row: 1;
  min-width: 0;
  z-index: 1;
  padding-left: 6px;
}
.lv-room {
  display: flex;
  align-items: flex-start;
  font-size: 64px;
  line-height: 1;
  font-weight: 300;
  letter-spacing: -0.03em;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.lv-room sup {
  font-size: 0.42em;
  font-weight: 300;
  margin: 0.12em 0 0 0.06em;
  line-height: 1;
}
.lv-room-cap {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.3;
  color: color-mix(in srgb, var(--lu-ink-2) 40%, var(--lu-ink));
}
.lv-glow {
  position: absolute;
  inset: auto 0 0 0;
  height: 72%;
  z-index: 0;
  pointer-events: none;
  background: radial-gradient(ellipse 80% 100% at 50% 100%, color-mix(in srgb, var(--lv-accent) 58%, transparent), transparent 72%);
  opacity: calc(var(--lv-heat, 0) * 0.9);
  transform-origin: 50% 100%;
  transition: opacity 420ms var(--lu-ease);
}
.lv-hero[data-activity="fan"] .lv-glow {
  background: radial-gradient(ellipse 80% 100% at 50% 100%, color-mix(in srgb, var(--lu-ink-2) 40%, transparent), transparent 72%);
  opacity: 0.5;
}
.lv-banner {
  grid-column: 1 / -1;
  grid-row: 2;
  z-index: 1;
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: var(--lu-radius-control);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.3;
  color: var(--lu-ink);
  background: color-mix(in srgb, var(--lu-danger) 24%, transparent);
  border: 1px solid color-mix(in srgb, var(--lu-danger) 70%, transparent);
}
.lv-banner[data-tone="notice"] {
  background: color-mix(in srgb, var(--lu-warning) 20%, transparent);
  border-color: color-mix(in srgb, var(--lu-warning) 70%, transparent);
}
.lv-banner[data-tone="offline"] {
  background: var(--lu-tile-hover);
  border-color: var(--lu-edge-control);
}
.lv-banner svg {
  margin-top: 1px;
  color: var(--lu-danger-text);
}
.lv-banner[data-tone="notice"] svg {
  color: var(--lu-warning-text);
}
.lv-banner[data-tone="offline"] svg {
  color: var(--lu-ink-2);
}
.lv-banner-text {
  min-width: 0;
  overflow-wrap: anywhere;
}
.lv-banner-sub {
  display: block;
  margin-top: 1px;
  font-weight: 400;
  color: color-mix(in srgb, var(--lu-ink-2) 40%, var(--lu-ink));
}
@container (min-width: 620px) {
  .lv-hero {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) auto auto;
    justify-items: center;
    padding: 16px 16px 14px;
    min-height: 0;
  }
  .lv-art {
    width: 100%;
    min-height: 240px;
    align-self: stretch;
  }
  .lv-read {
    grid-row: 2;
    text-align: center;
    justify-self: center;
    padding: 4px 0 0;
  }
  .lv-room {
    justify-content: center;
    font-size: 72px;
  }
  .lv-banner {
    grid-row: 3;
    width: 100%;
  }
}
@container (max-width: 619px) {
  .lv-hero[data-banner="true"] { min-height: 0; }
  .lv-hero[data-banner="true"] .lv-art { min-height: 128px; }
}
@container (max-width: 339px) {
  .lv-room { font-size: 52px; }
  .lv-hero { min-height: 176px; }
  .lv-art { min-height: 156px; }
}

/* ---------------------------------------------------------------- title row */
.lv-head {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}
.lv-title-wrap {
  flex: 1;
  min-width: 0;
}
.lv-title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.015em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lv-status {
  margin: 3px 0 0;
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 13px;
  line-height: 1.35;
  color: var(--lu-ink-2);
}
.lv-status-text {
  min-width: 0;
  overflow-wrap: anywhere;
}
.lv-dot {
  width: 8px;
  height: 8px;
  margin-top: 5px;
  border-radius: 50%;
  flex: none;
  background: var(--lu-ink-2);
}
.lv-dot[data-tone="ember"] { background: var(--lv-accent); }
.lv-dot[data-tone="amber"] { background: var(--lu-warning); }
.lv-dot[data-tone="fault"] { background: var(--lu-danger); }
.lv-dot[data-tone="neutral"] { background: var(--lu-ink); }
.lv-dot[data-pulse="1"] { animation: lv-dot-pulse 700ms var(--lu-ease) 1; }
.lv-gear {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  flex: none;
  border-radius: 12px;
  background: var(--lu-tile);
  border: 1px solid var(--lu-edge-control);
  transition: background var(--lu-motion-card) var(--lu-ease), transform var(--lu-motion-press) var(--lu-ease-press);
}
.lv-gear:hover { background: var(--lu-tile-hover); }
.lv-gear:active { transform: scale(var(--lu-scale-pressed)); }

/* ---------------------------------------------------------------- segmented controls */
.lv-segbar {
  position: relative;
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  padding: 4px;
  border-radius: var(--lu-radius-row);
  background: var(--lu-tile);
  border: 1px solid var(--lu-line);
  min-width: 0;
}
.lv-thumb {
  position: absolute;
  top: 4px;
  bottom: 4px;
  left: 4px;
  width: calc((100% - 8px) / var(--n, 3));
  border-radius: var(--lu-radius-control);
  background: var(--lu-raised);
  border: 1px solid var(--lu-edge-control);
  transform: translateX(calc(var(--i, 0) * 100%));
  transition: transform 240ms var(--lu-ease), background var(--lu-motion-card) var(--lu-ease), border-color var(--lu-motion-card) var(--lu-ease), opacity var(--lu-motion-card) var(--lu-ease);
  pointer-events: none;
}
.lv-thumb[data-tone="ember"] {
  background: var(--lu-accent-wash);
  border-color: var(--lu-accent-edge);
}
.lv-thumb[data-hidden="true"] {
  opacity: 0;
}
.lv-seg-btn {
  position: relative;
  z-index: 1;
  display: grid;
  place-items: center;
  min-width: 0;
  min-height: 44px;
  padding: 0 4px;
  font-size: 14px;
  font-weight: 500;
  color: var(--lu-ink-2);
  border-radius: var(--lu-radius-control);
  transition: color var(--lu-motion-label) var(--lu-ease);
  white-space: nowrap;
}
.lv-seg-btn[aria-checked="true"] {
  color: var(--lu-ink);
  font-weight: 600;
}
.lv-seg-btn:active:not(:disabled) { transform: scale(var(--lu-scale-pressed)); transition: transform var(--lu-motion-press) var(--lu-ease-press), color var(--lu-motion-label) var(--lu-ease); }
.lv-segbar[data-size="sm"] .lv-seg-btn {
  min-height: 40px;
  font-size: 13.5px;
}
.lv-segbar[data-dim="true"] {
  opacity: 0.55;
}
.lv-seg-btn:disabled:not([aria-checked="true"]) {
  color: color-mix(in srgb, var(--lu-ink-2) 80%, transparent);
}
.lv-label {
  margin: 0 0 6px 2px;
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.3;
  color: var(--lu-ink-2);
}
.lv-level-wrap[hidden],
.lv-today[hidden],
.lv-tiles[hidden],
.lv-run[hidden],
.lv-power[hidden],
.lv-temp[hidden],
.lv-banner[hidden] {
  display: none;
}

/* ---------------------------------------------------------------- rows */
.lv-row {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 64px;
  padding: 10px 14px;
  border-radius: var(--lu-radius-row);
  background: var(--lu-tile);
  border: 1px solid var(--lu-line);
  min-width: 0;
  transition: background var(--lu-motion-card) var(--lu-ease), border-color var(--lu-motion-card) var(--lu-ease);
}
.lv-row-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.lv-row-name {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.3;
}
.lv-row-sub {
  font-size: 12.5px;
  line-height: 1.35;
  color: var(--lu-ink-2);
}
.lv-icon {
  display: grid;
  place-items: center;
  width: 36px;
  height: 32px;
  flex: none;
  border-radius: 9px;
  background: var(--lu-tile-hover);
  color: var(--lu-ink-2);
  transition: background var(--lu-motion-card) var(--lu-ease), color var(--lu-motion-card) var(--lu-ease);
}
.lv-power[data-on="true"],
.lv-tile[data-on="true"] {
  background: var(--lu-accent-wash);
  border-color: var(--lu-accent-edge);
}
.lv-power[data-on="true"] .lv-icon,
.lv-tile[data-on="true"] .lv-icon {
  background: var(--lv-accent);
  color: var(--lv-on-accent);
}

.lv-switch {
  position: relative;
  width: 48px;
  height: 28px;
  flex: none;
  border-radius: 999px;
  background: var(--lu-tile);
  border: 1px solid var(--lu-edge-control);
  transition: background var(--lu-motion-card) var(--lu-ease), border-color var(--lu-motion-card) var(--lu-ease);
}
.lv-switch::after {
  content: "";
  position: absolute;
  top: 3px;
  left: 3px;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--lu-ink-2);
  transition: transform var(--lu-motion-card) var(--lu-ease), background var(--lu-motion-card) var(--lu-ease);
}
.lv-switch[aria-checked="true"] {
  background: var(--lv-accent);
  border-color: var(--lu-accent-edge);
}
.lv-switch[aria-checked="true"]::after {
  background: var(--lv-on-accent);
  transform: translateX(20px);
}
.lv-switch:disabled {
  opacity: 0.5;
}
/* A switch needs a 44px hit area without growing its look. */
.lv-switch::before {
  content: "";
  position: absolute;
  inset: -8px -4px;
}

/* ---------------------------------------------------------------- temperature stepper */
.lv-temp[data-dim="true"] .lv-stepper-val {
  color: var(--lu-ink-2);
}
.lv-stepper {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
}
.lv-step-btn {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border-radius: 50%;
  background: var(--lu-tile-hover);
  border: 1px solid var(--lu-edge-control);
  transition: background var(--lu-motion-card) var(--lu-ease), transform var(--lu-motion-press) var(--lu-ease-press), opacity var(--lu-motion-card) var(--lu-ease);
  position: relative;
}
.lv-step-btn::before {
  content: "";
  position: absolute;
  inset: -4px;
}
.lv-step-btn:hover:not(:disabled) { background: var(--lu-tile-press); }
.lv-step-btn:active:not(:disabled) { transform: scale(var(--lu-scale-pressed)); }
.lv-step-btn:disabled { opacity: 0.4; }
.lv-stepper-val {
  min-width: 56px;
  text-align: center;
  font-size: 26px;
  line-height: 1;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
  white-space: nowrap;
}
@container (max-width: 339px) {
  .lv-stepper-val { min-width: 44px; font-size: 22px; }
  .lv-stepper { gap: 4px; }
  .lv-row { padding: 10px 10px; gap: 8px; }
}

/* ---------------------------------------------------------------- on today */
.lv-today {
  display: grid;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--lu-radius-row);
  background: var(--lu-tile);
  border: 1px solid var(--lu-line);
}
.lv-today-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}
.lv-today-val {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--lu-ink-2);
  white-space: nowrap;
}
.lv-bar {
  height: 6px;
  border-radius: 3px;
  background: var(--lu-raised);
  overflow: hidden;
}
.lv-bar-fill {
  height: 100%;
  width: 100%;
  border-radius: 3px;
  background: var(--lv-accent);
  transform-origin: 0 50%;
  transform: scaleX(var(--p, 0));
  transition: transform 420ms var(--lu-ease);
}
.lv-today[data-full="true"] .lv-bar-fill {
  background: var(--lu-warning);
}
.lv-today-warn {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.35;
  color: var(--lu-warning-text);
}

/* ---------------------------------------------------------------- tiles */
.lv-tiles {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.lv-tiles[data-n="1"] .lv-tile:last-child,
.lv-tiles[data-n="3"] .lv-tile:last-child {
  grid-column: 1 / -1;
}
@container (max-width: 339px) {
  .lv-tiles { grid-template-columns: minmax(0, 1fr); }
}
.lv-tile {
  position: relative;
  display: flex;
  align-items: stretch;
  min-width: 0;
  min-height: 52px;
  border-radius: var(--lu-radius-tile);
  background: var(--lu-tile);
  border: 1px solid var(--lu-line);
  transition: background var(--lu-motion-card) var(--lu-ease), border-color var(--lu-motion-card) var(--lu-ease), transform var(--lu-motion-press) var(--lu-ease-press);
}
.lv-tile:has(.lv-tile-main:active:not(:disabled)) { transform: scale(var(--lu-scale-pressed)); }
.lv-tile:has(.lv-tile-main:hover:not(:disabled)):not([data-on="true"]) { background: var(--lu-tile-hover); }
.lv-tile-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 6px 8px 8px;
  text-align: left;
  border-radius: var(--lu-radius-tile);
}
.lv-tile-text {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.lv-tile-name {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.25;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lv-tile-state {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  line-height: 1.3;
  color: var(--lu-ink-2);
  font-variant-numeric: tabular-nums;
  min-width: 0;
}
.lv-tile-state > span:last-child {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lv-tile[data-on="true"] .lv-tile-state {
  color: var(--lu-ink);
}
.lv-tile .lv-icon {
  width: 30px;
  height: 30px;
  color: color-mix(in srgb, var(--lu-ink-2) 45%, var(--lu-ink));
}
.lv-temp-sub {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.lv-swatch-dot {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-text-color) 45%, transparent);
}
.lv-tile-chev {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  color: var(--lu-ink-2);
  border-radius: var(--lu-radius-tile);
}
.lv-tile-chev:hover:not(:disabled) { color: var(--lu-ink); background: var(--lu-tile-hover); }
.lv-tile-tail {
  display: grid;
  place-items: center;
  width: 36px;
  flex: none;
  color: var(--lu-ink-2);
  pointer-events: none;
}
.lv-tile:has(:disabled) { opacity: 0.55; }
.lv-tile:has(.lv-tile-chev:disabled) .lv-tile-main:not(:disabled) { opacity: 1; }

.lv-empty {
  margin: 0;
  padding: 24px 8px;
  text-align: center;
  font-size: 14px;
  line-height: 1.45;
  color: var(--lu-ink-2);
}
.lv-empty[hidden],
.lv-tile[hidden],
.lv-swatch-dot[hidden],
.lv-bar[hidden],
.lv-today-warn[hidden] { display: none; }
.lv-live { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }

/* ---------------------------------------------------------------- sheets */
dialog.lv-sheet {
  box-sizing: border-box;
  padding: 0;
  border: 1px solid var(--lu-line);
  color: var(--lu-ink);
  font-family: var(--lu-font);
  background: var(--lu-sheet);
  -webkit-backdrop-filter: var(--ha-dialog-surface-backdrop-filter, none);
  backdrop-filter: var(--ha-dialog-surface-backdrop-filter, none);
  box-shadow: var(--dialog-box-shadow, 0 16px 48px rgba(0, 0, 0, 0.32));
  width: 100%;
  max-width: 100%;
  max-height: min(88dvh, 760px);
  margin: auto 0 0;
  border-radius: var(--lu-radius-sheet) var(--lu-radius-sheet) 0 0;
  overflow: hidden;
}
dialog.lv-sheet[open] {
  display: flex;
  flex-direction: column;
  animation: lv-sheet-in 260ms var(--lu-ease) both;
}
dialog.lv-sheet[data-closing="true"] {
  animation: lv-sheet-out var(--lu-motion-exit) var(--lu-ease-exit) both;
}
dialog.lv-sheet::backdrop {
  background: var(--lu-scrim, rgba(0, 0, 0, 0.5));
  -webkit-backdrop-filter: var(--ha-dialog-scrim-backdrop-filter, none);
  backdrop-filter: var(--ha-dialog-scrim-backdrop-filter, none);
  animation: lv-fade-in var(--lu-motion-layer) var(--lu-ease) both;
}
dialog.lv-sheet[data-closing="true"]::backdrop {
  animation: lv-fade-out var(--lu-motion-exit) var(--lu-ease-exit) both;
}
@media (min-width: 640px) {
  dialog.lv-sheet {
    margin: auto;
    width: min(480px, calc(100vw - 32px));
    border-radius: var(--lu-radius-sheet);
  }
}
.lv-sheet-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 16px 10px 20px;
  flex: none;
}
.lv-sheet-title {
  flex: 1;
  min-width: 0;
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  letter-spacing: -0.015em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lv-sheet-close {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border-radius: 50%;
  background: var(--lu-tile);
  border: 1px solid var(--lu-edge-control);
}
.lv-sheet-close:hover { background: var(--lu-tile-hover); }
.lv-sheet-body {
  display: grid;
  gap: 12px;
  align-content: start;
  padding: 4px 16px calc(20px + env(safe-area-inset-bottom, 0px));
  overflow-y: auto;
  overscroll-behavior: contain;
  min-height: 0;
}
.lv-group {
  display: grid;
  gap: 6px;
}
.lv-group-label {
  margin: 4px 4px 0;
  font-size: 12.5px;
  font-weight: 600;
  letter-spacing: 0.01em;
  color: var(--lu-ink-2);
}
.lv-group-card {
  display: grid;
  border-radius: var(--lu-radius-row);
  background: var(--lu-tile);
  border: 1px solid var(--lu-line);
  overflow: hidden;
}
.lv-group-card > * + * {
  border-top: 1px solid var(--lu-line);
}
.lv-srow {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 52px;
  padding: 8px 14px;
  min-width: 0;
}
.lv-srow-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.lv-srow-name {
  font-size: 14px;
  font-weight: 500;
  line-height: 1.3;
}
.lv-srow-sub {
  font-size: 12.5px;
  line-height: 1.35;
  color: var(--lu-ink-2);
}
.lv-srow-val {
  font-size: 14px;
  font-variant-numeric: tabular-nums;
  text-align: right;
  color: var(--lu-ink);
  overflow-wrap: anywhere;
  max-width: 55%;
}
.lv-srow-val[data-tone="fault"] { color: var(--lu-danger-text); font-weight: 600; }
.lv-srow-val[data-tone="amber"] { color: var(--lu-warning-text); font-weight: 600; }
.lv-srow-val[data-tone="muted"] { color: var(--lu-ink-2); }
.lv-select {
  appearance: none;
  min-height: 44px;
  width: 100%;
  padding: 8px 34px 8px 12px;
  font: inherit;
  font-size: 14px;
  color: var(--lu-ink);
  border-radius: var(--lu-radius-control);
  background: var(--lu-tile) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' viewBox='0 0 12 8'%3E%3Cpath d='M1 1.5l5 5 5-5' fill='none' stroke='%23999' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") no-repeat right 12px center;
  border: 1px solid var(--lu-edge-control);
}
.lv-select option { color: var(--primary-text-color); background: var(--lu-sheet); }
.lv-select:disabled { opacity: 0.55; }
.lv-field {
  display: grid;
  gap: 8px;
  padding: 10px 14px 12px;
}
.lv-note {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.4;
  color: var(--lu-ink-2);
}
.lv-note[data-tone="fault"] { color: var(--lu-danger-text); }

/* night light + timer controls inside sheets */
.lv-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.lv-chip {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 40px;
  padding: 0 14px;
  font-size: 13.5px;
  font-weight: 500;
  border-radius: 999px;
  background: var(--lu-tile);
  border: 1px solid var(--lu-edge-control);
  transition: background var(--lu-motion-card) var(--lu-ease), border-color var(--lu-motion-card) var(--lu-ease), transform var(--lu-motion-press) var(--lu-ease-press);
}
.lv-chip:hover:not(:disabled) { background: var(--lu-tile-hover); }
.lv-chip:active:not(:disabled) { transform: scale(var(--lu-scale-pressed)); }
.lv-chip[aria-pressed="true"] {
  background: var(--lu-accent-wash);
  border-color: var(--lu-accent-edge);
  font-weight: 600;
}
.lv-chip:disabled { opacity: 0.5; }
.lv-fx-dot {
  width: 12px;
  height: 12px;
  flex: none;
  border-radius: 50%;
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-text-color) 45%, transparent);
}
.lv-swatches {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}
.lv-swatch-btn {
  position: relative;
  width: 36px;
  height: 36px;
  flex: none;
  border-radius: 50%;
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-text-color) 45%, transparent);
  transition: transform var(--lu-motion-press) var(--lu-ease-press), box-shadow var(--lu-motion-card) var(--lu-ease);
}
.lv-swatch-btn::before {
  content: "";
  position: absolute;
  inset: -4px;
}
.lv-swatch-btn[aria-pressed="true"] {
  box-shadow: 0 0 0 2px var(--lu-sheet), 0 0 0 4px var(--lu-ink);
}
.lv-swatch-btn:active:not(:disabled) { transform: scale(var(--lu-scale-pressed)); }
.lv-swatch-btn:disabled { opacity: 0.5; }
.lv-picker {
  position: relative;
  width: 36px;
  height: 36px;
  flex: none;
  border-radius: 50%;
  overflow: hidden;
  display: grid;
  place-items: center;
  background: conic-gradient(#ef4444, #eab308, #22c55e, #06b6d4, #6366f1, #ec4899, #ef4444);
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-text-color) 45%, transparent);
}
.lv-picker input {
  position: absolute;
  inset: -8px;
  width: 52px;
  height: 52px;
  opacity: 0;
  cursor: pointer;
}
.lv-picker:has(input:focus-visible) {
  outline: 2px solid var(--lu-ink);
  outline-offset: 2px;
}
.lv-slider-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  font-size: 14px;
  font-weight: 500;
}
.lv-slider-head strong {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}
.lv-slider {
  appearance: none;
  width: 100%;
  height: 44px;
  margin: 0;
  background: transparent;
  cursor: pointer;
  --fill: 0%;
  --accent: var(--lv-accent);
}
.lv-slider::-webkit-slider-runnable-track {
  height: 8px;
  border-radius: 4px;
  background: linear-gradient(to right, var(--accent) var(--fill), var(--lu-raised) var(--fill));
  border: 1px solid var(--lu-line);
}
.lv-slider::-moz-range-track {
  height: 8px;
  border-radius: 4px;
  background: linear-gradient(to right, var(--accent) var(--fill), var(--lu-raised) var(--fill));
  border: 1px solid var(--lu-line);
}
.lv-slider::-webkit-slider-thumb {
  appearance: none;
  width: 24px;
  height: 24px;
  margin-top: -9px;
  border-radius: 50%;
  background: var(--lu-ink);
  border: 2px solid var(--lu-sheet);
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.4);
}
.lv-slider::-moz-range-thumb {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--lu-ink);
  border: 2px solid var(--lu-sheet);
}
.lv-slider:disabled { opacity: 0.5; cursor: default; }
.lv-timer-read {
  font-size: 28px;
  line-height: 1.1;
  font-weight: 300;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}
.lv-timer-read small {
  display: block;
  margin-top: 4px;
  font-size: 13px;
  font-weight: 400;
  letter-spacing: 0;
  color: var(--lu-ink-2);
}
.lv-timer-step {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
}
.lv-timer-step .lv-stepper-val {
  min-width: 96px;
  font-size: 22px;
}

/* custom night-light effect builder (inside the Night light sheet only) */
.lv-custom-toggle {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-height: 52px;
  padding: 10px 14px;
  text-align: left;
  min-width: 0;
  transition: background var(--lu-motion-card) var(--lu-ease);
}
.lv-custom-toggle:hover:not(:disabled) { background: var(--lu-tile-hover); }
.lv-custom-toggle:focus-visible { outline-offset: -2px; border-radius: var(--lu-radius-row); }
.lv-custom-toggle:disabled { opacity: 0.5; }
.lv-custom-pill {
  width: 28px;
  height: 18px;
  flex: none;
  border-radius: 999px;
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-text-color) 45%, transparent);
}
.lv-custom-chev {
  display: grid;
  place-items: center;
  flex: none;
  color: var(--lu-ink-2);
  transition: transform var(--lu-motion-card) var(--lu-ease);
}
.lv-custom-toggle[aria-expanded="true"] .lv-custom-chev {
  transform: rotate(90deg);
}
.lv-custom-body {
  display: grid;
  gap: 14px;
  padding: 12px 14px 14px;
  min-width: 0;
}
.lv-custom-body[hidden] { display: none; }
.lv-custom-sec {
  display: grid;
  gap: 8px;
  min-width: 0;
}
.lv-custom-sec-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}
.lv-custom-sub-lbl {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--lu-ink-2);
}
.lv-custom-count {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--lu-ink-2);
}
.lv-custom-preview {
  position: relative;
  height: 28px;
  width: 100%;
  border-radius: 999px;
  border: 1px solid var(--lu-line);
  background: var(--lu-well);
  overflow: hidden;
}
.lv-custom-preview-fill {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background-repeat: no-repeat;
  background-size: 100% 100%;
  background-position: 0% 50%;
}
.lv-custom-preview[data-multi="true"][data-motion="blend"] .lv-custom-preview-fill {
  background-size: 200% 100%;
  animation: lv-custom-pan var(--lv-custom-dur, 5s) linear infinite;
}
.lv-custom-preview[data-motion="breathe"] .lv-custom-preview-fill {
  animation: lv-custom-breathe var(--lv-custom-dur, 3.2s) ease-in-out infinite;
}
.lv-custom-preview[data-multi="true"][data-motion="breathe"] .lv-custom-preview-fill {
  background-size: 200% 100%;
  animation:
    lv-custom-pan calc(var(--lv-custom-dur, 3.2s) * 2.4) linear infinite,
    lv-custom-breathe var(--lv-custom-dur, 3.2s) ease-in-out infinite;
}
.lv-custom-preview[data-motion="pulse"] .lv-custom-preview-fill {
  animation: lv-custom-pulse var(--lv-custom-dur, 1.8s) ease-in-out infinite;
}
.lv-custom-preview[data-multi="true"][data-motion="pulse"] .lv-custom-preview-fill {
  background-size: 200% 100%;
  animation:
    lv-custom-pan calc(var(--lv-custom-dur, 1.8s) * 3) linear infinite,
    lv-custom-pulse var(--lv-custom-dur, 1.8s) ease-in-out infinite;
}
.lv-custom-preview[data-motion="flicker"] .lv-custom-preview-fill {
  animation: lv-custom-flicker var(--lv-custom-dur, 1.4s) ease-in-out infinite;
}
.lv-custom-preview[data-multi="true"][data-motion="flicker"] .lv-custom-preview-fill {
  background-size: 200% 100%;
  animation:
    lv-custom-pan calc(var(--lv-custom-dur, 1.4s) * 4) linear infinite,
    lv-custom-flicker var(--lv-custom-dur, 1.4s) ease-in-out infinite;
}
.lv-custom-preview[data-multi="true"][data-motion="step"] .lv-custom-preview-fill {
  background-size: 200% 100%;
  animation: lv-custom-pan var(--lv-custom-dur, 3.2s) steps(var(--lv-custom-steps, 3), end) infinite;
}
@keyframes lv-custom-pan {
  from { background-position: 0% 50%; }
  to { background-position: 100% 50%; }
}
@keyframes lv-custom-breathe {
  0%, 100% { opacity: 0.36; }
  50% { opacity: 1; }
}
@keyframes lv-custom-pulse {
  0%, 100% { opacity: 0.22; }
  45% { opacity: 1; }
  70% { opacity: 0.3; }
}
@keyframes lv-custom-flicker {
  0%, 100% { opacity: 0.94; }
  15% { opacity: 0.62; }
  30% { opacity: 1; }
  48% { opacity: 0.74; }
  64% { opacity: 0.96; }
  80% { opacity: 0.58; }
  92% { opacity: 1; }
}
.lv-pal-dot {
  width: 18px;
  height: 12px;
  flex: none;
  border-radius: 999px;
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-text-color) 45%, transparent);
}
.lv-stops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.lv-stops-list {
  display: contents;
}
.lv-stop-act {
  position: relative;
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  flex: none;
  border-radius: 50%;
  background: var(--lu-tile-hover);
  border: 1px solid var(--lu-edge-control);
  color: var(--lu-ink);
  transition: background var(--lu-motion-card) var(--lu-ease), transform var(--lu-motion-press) var(--lu-ease-press), opacity var(--lu-motion-card) var(--lu-ease);
}
.lv-stop-act::before {
  content: "";
  position: absolute;
  inset: -4px;
}
.lv-stop-act:hover:not(:disabled) { background: var(--lu-tile-press); }
.lv-stop-act:active:not(:disabled) { transform: scale(var(--lu-scale-pressed)); }
.lv-stop-act:disabled { opacity: 0.4; }
.lv-speed-scale {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: var(--lu-ink-2);
  margin-top: -6px;
}

/* ---------------------------------------------------------------- SVG live animations (heater drawing) */
/* SVG Live Animations */
.lv-core-group,
.lv-ring-bar,
.lv-ring-wash,
.lv-fan-shimmer,
.lv-osc-arc {
  transition: opacity 280ms ease, fill 260ms ease, stroke 260ms ease;
}

/* Night-light LED ring, mirrored from the light entity */
.lv-ring-grp {
  color: var(--lv-ring-color, #64748b);
  transition: opacity 280ms ease;
}

.lv-seg {
  fill: #f1f5f9;
  opacity: 0.055;
  transition: opacity 160ms ease;
}
.lv-seg[data-on="true"] {
  opacity: 1;
}

.lv-mk {
  fill: #94a3b8;
  opacity: 0.2;
  transition: opacity 160ms ease, fill 160ms ease;
}
.lv-mk[data-on="true"] {
  fill: #fdba74;
  opacity: 1;
}

.lv-hero[data-nl-effect="pulse"] .lv-ring-grp {
  animation: lv-ring-pulse 2.8s ease-in-out infinite;
}
.lv-hero[data-nl-effect="hue"] .lv-ring-grp {
  animation: lv-ring-hue 16s linear infinite;
}
.lv-hero[data-nl-effect="flicker"] .lv-ring-grp {
  animation: lv-ring-flicker 1.9s ease-in-out infinite;
}
.lv-hero[data-nl-effect="ocean"] .lv-ring-grp {
  animation: lv-ring-ocean 9s ease-in-out infinite alternate;
}
.lv-hero[data-nl-effect="sunset"] .lv-ring-grp {
  animation: lv-ring-sunset 9s ease-in-out infinite alternate;
}
.lv-hero[data-nl-effect="shimmer"] .lv-ring-grp {
  animation: lv-ring-shimmer 4s ease-in-out infinite;
}

@keyframes lv-ring-pulse {
  0%, 100% { opacity: 0.35; }
  50% { opacity: 1; }
}
@keyframes lv-ring-hue {
  0% { color: hsl(0 100% 58%); }
  17% { color: hsl(60 100% 52%); }
  33% { color: hsl(120 100% 46%); }
  50% { color: hsl(180 100% 48%); }
  67% { color: hsl(240 100% 64%); }
  83% { color: hsl(300 100% 58%); }
  100% { color: hsl(360 100% 58%); }
}
@keyframes lv-ring-flicker {
  0%, 100% { opacity: 0.92; }
  12% { opacity: 0.7; }
  25% { opacity: 1; }
  41% { opacity: 0.78; }
  58% { opacity: 0.96; }
  73% { opacity: 0.68; }
  88% { opacity: 1; }
}
@keyframes lv-ring-ocean {
  0% { color: #0ea5e9; }
  50% { color: #14b8a6; }
  100% { color: #2563eb; }
}
@keyframes lv-ring-sunset {
  0% { color: #f97316; }
  50% { color: #ec4899; }
  100% { color: #fb923c; }
}
@keyframes lv-ring-shimmer {
  0%, 100% { opacity: 0.82; }
  50% { opacity: 1; }
}

.lv-heat-ribbons {
  opacity: 0;
  transition: opacity 320ms ease;
}

.lv-hero[data-activity="heating"] .lv-heat-ribbons {
  opacity: 1;
}

.lv-heat-ribbon {
  animation: lv-rise 3.2s ease-in-out infinite;
  transform-origin: center;
}
.lv-heat-ribbon-2 {
  animation-delay: -1.05s;
  animation-duration: 3.6s;
}
.lv-heat-ribbon-3 {
  animation-delay: -2.1s;
  animation-duration: 2.9s;
}

.lv-fan-wisps {
  opacity: 0;
  transition: opacity 320ms ease;
}

.lv-hero[data-activity="fan"] .lv-fan-wisps {
  opacity: 1;
}

.lv-fan-wisp {
  animation: lv-breeze 2.4s ease-in-out infinite;
}
.lv-fan-wisp-2 {
  animation-delay: -0.8s;
}
.lv-fan-wisp-3 {
  animation-delay: -1.6s;
}

.lv-osc-group {
  opacity: 0;
  transition: opacity 260ms ease;
}

.lv-hero[data-swing="on"] .lv-osc-group {
  opacity: 1;
}

.lv-osc-dot {
  animation: lv-swing-sweep 4.2s ease-in-out infinite;
  transform-origin: 120px 394.5px;
}

@keyframes lv-rise {
  0% {
    transform: translateY(10px);
    opacity: 0;
  }
  25% {
    opacity: 0.72;
  }
  75% {
    opacity: 0.48;
  }
  100% {
    transform: translateY(-20px);
    opacity: 0;
  }
}

@keyframes lv-breeze {
  0% {
    transform: translateX(-8px);
    opacity: 0;
  }
  30% {
    opacity: 0.72;
  }
  75% {
    opacity: 0.45;
  }
  100% {
    transform: translateX(12px);
    opacity: 0;
  }
}

@keyframes lv-swing-sweep {
  0%, 100% {
    transform: translateX(-32px);
    opacity: 0.55;
  }
  50% {
    transform: translateX(32px);
    opacity: 0.95;
  }
}

/* ---------------------------------------------------------------- motion */
.lv-hero[data-activity="heating"] .lv-glow {
  animation: lv-ember-breathe 4.2s ease-in-out infinite;
}
.lv-hero[data-activity="fan"] .lv-glow {
  animation: lv-fan-breathe 3.4s ease-in-out infinite;
}
.lv-tick {
  animation: lv-tick 160ms var(--lu-ease) 1;
}
@keyframes lv-ember-breathe {
  0%, 100% { transform: translateY(2%) scaleY(0.94); }
  50% { transform: translateY(-2%) scaleY(1.06); }
}
@keyframes lv-fan-breathe {
  0%, 100% { transform: translateX(-4%); }
  50% { transform: translateX(4%); }
}
@keyframes lv-dot-pulse {
  0% { transform: scale(1); }
  40% { transform: scale(1.7); }
  100% { transform: scale(1); }
}
@keyframes lv-tick {
  from { opacity: 0.35; transform: translateY(5px); }
  to { opacity: 1; transform: translateY(0); }
}
@keyframes lv-sheet-in {
  from { opacity: 0; transform: translateY(24px); }
  to { opacity: 1; transform: translateY(0); }
}
@keyframes lv-sheet-out {
  from { opacity: 1; transform: translateY(0); }
  to { opacity: 0; transform: translateY(16px); }
}
@keyframes lv-fade-in { from { opacity: 0; } to { opacity: 1; } }
@keyframes lv-fade-out { from { opacity: 1; } to { opacity: 0; } }

/* Off-screen cards stop animating. */
:host([data-offscreen]) *,
:host([data-offscreen]) *::before {
  animation-play-state: paused !important;
}

@media (prefers-reduced-motion: reduce) {
  *,
  *::before,
  *::after,
  dialog.lv-sheet,
  dialog.lv-sheet::backdrop {
    animation: none !important;
    transition: opacity 120ms linear, background-color 120ms linear !important;
  }
  .lv-thumb {
    transition: none !important;
  }
}
`;

function hsToRgb(h, s) {
  const sat = clamp(s, 0, 100) / 100;
  const hue = ((h % 360) + 360) % 360;
  const f = (n) => {
    const k = (n + hue / 60) % 6;
    return Math.round(255 * (1 - sat * Math.max(0, Math.min(k, 4 - k, 1))));
  };
  return [f(5), f(3), f(1)];
}

// Which ring animation an effect name gets. Unknown names shimmer gently; none is steady.
function effectKind(effect) {
  const e = String(effect || "").trim().toLowerCase();
  if (!e || e === "none" || e === "off") return "steady";
  if (e.includes("pulse") || e.includes("breath")) return "pulse";
  if (e.includes("rainbow") || e.includes("random")) return "hue";
  if (/(ember|candle|fire|flame|flicker)/.test(e)) return "flicker";
  if (e.includes("ocean")) return "ocean";
  if (e.includes("sunset")) return "sunset";
  return "shimmer";
}

function sentenceCase(text) {
  const s = String(text);
  return s.charAt(0).toUpperCase() + s.slice(1).toLowerCase();
}

const SEG_MAP = {
  0: "abcdef",
  1: "bc",
  2: "abdeg",
  3: "abcdg",
  4: "bcfg",
  5: "acdfg",
  6: "acdefg",
  7: "abc",
  8: "abcdefg",
  9: "abcdfg",
  "-": "g",
};

// One-tap night-light scenes. `effect` is only sent when the light reports that effect.
const NIGHT_LIGHT_SCENES = [
  { name: "Warm glow", rgb: [255, 147, 41], pct: 60 },
  { name: "Reading", rgb: [255, 214, 170], pct: 100 },
  { name: "Night", rgb: [255, 80, 20], pct: 8 },
  { name: "Ember", rgb: [255, 72, 10], pct: 70, effect: "Ember Glow" },
  { name: "Ocean", rgb: [0, 120, 255], pct: 60, effect: "Ocean" },
  { name: "Rainbow", pct: 70, effect: "Rainbow" },
];

// Seven-segment display cells for the control panel (three digits, lit from JS).
function sevenSegMarkup() {
  const w = 10;
  const h = 20;
  const t = 2.2;
  const y0 = 51;
  const half = h / 2;
  return [101, 114, 127]
    .map((x0, i) => {
      const seg = (n, x, y, sw, sh) =>
        `<rect class="lv-seg" data-d="${i}" data-s="${n}" x="${x}" y="${y}" width="${sw}" height="${sh}" rx="0.9"/>`;
      const vh = half - 1.6;
      return [
        seg("a", x0 + 1.4, y0, w - 2.8, t),
        seg("g", x0 + 1.4, y0 + half - t / 2, w - 2.8, t),
        seg("d", x0 + 1.4, y0 + h - t, w - 2.8, t),
        seg("f", x0, y0 + 1.2, t, vh),
        seg("b", x0 + w - t, y0 + 1.2, t, vh),
        seg("e", x0, y0 + half + 0.4, t, vh),
        seg("c", x0 + w - t, y0 + half + 0.4, t, vh),
      ].join("");
    })
    .join("");
}

const SVG_MARKUP = `
<svg class="lv-svg" viewBox="0 0 240 400" role="img" aria-label="Govee H7131 tower heater illustration">
  <defs>
    <radialGradient id="lv-floor-shadow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#000000" stop-opacity="0.38"/>
      <stop offset="62%" stop-color="#000000" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="#000000" stop-opacity="0"/>
    </radialGradient>

    <!-- Pearl-white housing (default finish) -->
    <linearGradient id="lv-shell-white" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="48%" stop-color="#f1f4f8"/>
      <stop offset="84%" stop-color="#e0e7ef"/>
      <stop offset="100%" stop-color="#cdd7e3"/>
    </linearGradient>

    <!-- Charcoal housing like the real heater (finish: "black") -->
    <linearGradient id="lv-shell-black" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#3d424b"/>
      <stop offset="42%" stop-color="#2b2f36"/>
      <stop offset="82%" stop-color="#1d2025"/>
      <stop offset="100%" stop-color="#14171b"/>
    </linearGradient>

    <linearGradient id="lv-base-white" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#e4e9f0"/>
      <stop offset="100%" stop-color="#bcc5d1"/>
    </linearGradient>
    <linearGradient id="lv-base-black" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#3a3f47"/>
      <stop offset="100%" stop-color="#1b1e23"/>
    </linearGradient>

    <linearGradient id="lv-panel-glass" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#1c2533"/>
      <stop offset="100%" stop-color="#080c13"/>
    </linearGradient>

    <linearGradient id="lv-trim" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#e8cfa4"/>
      <stop offset="50%" stop-color="#a98a5c"/>
      <stop offset="100%" stop-color="#d9bd8f"/>
    </linearGradient>

    <linearGradient id="lv-grille-cavity" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#07090e"/>
      <stop offset="100%" stop-color="#121a27"/>
    </linearGradient>

    <!-- Live PTC element glow behind the slats -->
    <radialGradient id="lv-ptc-core" cx="50%" cy="50%" r="52%">
      <stop offset="0%" stop-color="#fef3c7" stop-opacity="0.98"/>
      <stop offset="30%" stop-color="#fb923c" stop-opacity="0.95"/>
      <stop offset="66%" stop-color="#ea580c" stop-opacity="0.72"/>
      <stop offset="100%" stop-color="#7c2d12" stop-opacity="0.05"/>
    </radialGradient>

    <!-- Cool shimmer for fan-only mode -->
    <radialGradient id="lv-fan-core" cx="50%" cy="50%" r="52%">
      <stop offset="0%" stop-color="#e0f2fe" stop-opacity="0.8"/>
      <stop offset="38%" stop-color="#38bdf8" stop-opacity="0.55"/>
      <stop offset="74%" stop-color="#0284c7" stop-opacity="0.24"/>
      <stop offset="100%" stop-color="#0369a1" stop-opacity="0"/>
    </radialGradient>

    <linearGradient id="lv-ribbon-grad" x1="0" y1="1" x2="0" y2="0">
      <stop offset="0%" stop-color="#fb923c" stop-opacity="0"/>
      <stop offset="45%" stop-color="#fb923c" stop-opacity="0.68"/>
      <stop offset="100%" stop-color="#fed7aa" stop-opacity="0"/>
    </linearGradient>

    <linearGradient id="lv-wisp-grad" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#38bdf8" stop-opacity="0"/>
      <stop offset="50%" stop-color="#7dd3fc" stop-opacity="0.72"/>
      <stop offset="100%" stop-color="#bae6fd" stop-opacity="0"/>
    </linearGradient>

    <linearGradient id="lv-foot-grad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="currentColor" stop-opacity="0"/>
      <stop offset="100%" stop-color="currentColor" stop-opacity="0.55"/>
    </linearGradient>

    <filter id="lv-ring-glow" filterUnits="userSpaceOnUse" x="40" y="320" width="160" height="60">
      <feGaussianBlur stdDeviation="3.4" result="blur"/>
      <feMerge>
        <feMergeNode in="blur"/>
        <feMergeNode in="SourceGraphic"/>
      </feMerge>
    </filter>

    <filter id="lv-spill-blur" filterUnits="userSpaceOnUse" x="0" y="320" width="240" height="80">
      <feGaussianBlur stdDeviation="7"/>
    </filter>

    <filter id="lv-core-blur" filterUnits="userSpaceOnUse" x="60" y="90" width="120" height="240">
      <feGaussianBlur stdDeviation="6"/>
    </filter>

    <clipPath id="lv-shell-clip">
      <path d="M70,358 V46 Q70,22 94,22 H146 Q170,22 170,46 V358 Z"/>
    </clipPath>

    <clipPath id="lv-grille-clip">
      <rect x="82" y="112" width="76" height="180" rx="38"/>
    </clipPath>

    <clipPath id="lv-panel-clip">
      <rect x="90" y="36" width="60" height="58" rx="14"/>
    </clipPath>
  </defs>

  <!-- Floor shadow -->
  <ellipse cx="120" cy="388" rx="98" ry="8" fill="url(#lv-floor-shadow)"/>

  <!-- Swing cue under the base (visible when oscillation is on) -->
  <g class="lv-osc-group">
    <path class="lv-osc-arc" d="M52,392 Q120,399 188,392" fill="none" stroke="var(--lv-ember)" stroke-width="2" stroke-linecap="round" stroke-dasharray="4 5" opacity="0.55"/>
    <circle class="lv-osc-dot" cx="120" cy="394.5" r="3" fill="var(--lv-ember)"/>
  </g>

  <!-- Wide, low base plate -->
  <rect class="lv-base-plate" x="47" y="352" width="146" height="30" rx="13" fill="url(#lv-base-white)" stroke="rgba(15,23,42,0.16)" stroke-width="1"/>
  <rect x="53" y="353.4" width="134" height="2" rx="1" fill="#ffffff" opacity="0.22"/>

  <!-- Night-light spill and halo on the base plate (under the tower) -->
  <g class="lv-ring-grp lv-ring-under">
    <ellipse class="lv-ring-halo" cx="120" cy="362" rx="96" ry="22" fill="currentColor" opacity="0" filter="url(#lv-spill-blur)"/>
    <ellipse class="lv-ring-wash" cx="120" cy="366" rx="68" ry="10" fill="currentColor" opacity="0" filter="url(#lv-spill-blur)"/>
  </g>

  <!-- Tower body: tall, slim, straight sides, softly rounded top -->
  <path class="lv-shell-body" d="M70,358 V46 Q70,22 94,22 H146 Q170,22 170,46 V358 Z" fill="url(#lv-shell-white)"/>

  <g clip-path="url(#lv-shell-clip)">
    <rect class="lv-bevel-left" x="70" y="22" width="11" height="336" fill="#ffffff" opacity="0.34"/>
    <rect class="lv-bevel-right" x="157" y="22" width="13" height="336" fill="#64748b" opacity="0.16"/>
    <rect x="70" y="22" width="100" height="3" fill="#ffffff" opacity="0.28"/>

    <!-- Foot of the tower lit by the night-light ring -->
    <g class="lv-ring-grp lv-ring-over-foot">
      <rect class="lv-ring-foot" x="70" y="296" width="100" height="62" fill="url(#lv-foot-grad)" opacity="0"/>
    </g>
  </g>

  <path class="lv-shell-rim" d="M70,358 V46 Q70,22 94,22 H146 Q170,22 170,46 V358" fill="none" stroke="rgba(255,255,255,0.68)" stroke-width="1.4"/>

  <!-- Night-light LED ring where the tower meets the base -->
  <g class="lv-ring-grp lv-ring-over">
    <path class="lv-ring-bar" d="M70,343 Q120,359 170,343" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="butt" opacity="0.26" filter="url(#lv-ring-glow)"/>
    <path class="lv-ring-core" d="M70,343 Q120,359 170,343" fill="none" stroke="#ffffff" stroke-width="1.5" opacity="0"/>
  </g>

  <!-- Glossy control panel -->
  <rect x="90" y="36" width="60" height="58" rx="14" fill="url(#lv-panel-glass)" stroke="rgba(255,255,255,0.14)" stroke-width="1"/>
  <g clip-path="url(#lv-panel-clip)">
    <path d="M90,36 H128 L100,94 H90 Z" fill="#ffffff" opacity="0.05"/>
  </g>

  <!-- Mode marks: I, II, III along the top, AUTO and FAN at the bottom -->
  <g class="lv-mk" data-mk="low"><rect x="104" y="39.5" width="1.3" height="5" rx="0.6"/></g>
  <g class="lv-mk" data-mk="medium"><rect x="111" y="39.5" width="1.3" height="5" rx="0.6"/><rect x="114" y="39.5" width="1.3" height="5" rx="0.6"/></g>
  <g class="lv-mk" data-mk="high"><rect x="121" y="39.5" width="1.3" height="5" rx="0.6"/><rect x="124" y="39.5" width="1.3" height="5" rx="0.6"/><rect x="127" y="39.5" width="1.3" height="5" rx="0.6"/></g>
  <rect class="lv-mk" data-mk="auto" x="101" y="82.8" width="9" height="2.6" rx="1.3"/>
  <rect class="lv-mk" data-mk="fan" x="130" y="82.8" width="9" height="2.6" rx="1.3"/>

  <!-- Status dots: link, swing, child lock -->
  <circle class="lv-led-link" cx="133" cy="42" r="1.7" fill="#34d399"/>
  <circle class="lv-led-swing" cx="139" cy="42" r="1.7" fill="#475569"/>
  <circle class="lv-led-lock" cx="145" cy="42" r="1.7" fill="#475569"/>

  <!-- Touch keys (power, plus, mode / light, minus, timer) -->
  <g fill="none" stroke="#94a3b8" stroke-width="0.9" opacity="0.6">
    <circle cx="96" cy="56" r="2.6"/>
    <circle cx="96" cy="68" r="2.6"/>
    <circle cx="96" cy="80" r="2.6"/>
    <circle cx="144" cy="56" r="2.6"/>
    <circle cx="144" cy="68" r="2.6"/>
    <circle cx="144" cy="80" r="2.6"/>
    <circle cx="120" cy="87" r="2.6"/>
  </g>

  <!-- Live seven-segment readout -->
  <g class="lv-segs">${sevenSegMarkup()}</g>

  <!-- Tall pill grille with champagne trim -->
  <rect x="82" y="112" width="76" height="180" rx="38" fill="url(#lv-grille-cavity)"/>
  <g clip-path="url(#lv-grille-clip)">
    <g class="lv-core-group" opacity="0">
      <rect x="96" y="136" width="48" height="132" rx="20" fill="#f97316" opacity="0.4" filter="url(#lv-core-blur)"/>
      <ellipse cx="120" cy="202" rx="40" ry="88" fill="url(#lv-ptc-core)"/>
    </g>
    <g class="lv-fan-shimmer" opacity="0">
      <ellipse cx="120" cy="202" rx="38" ry="84" fill="url(#lv-fan-core)"/>
    </g>
    <g fill="#0a0f18" opacity="0.9">
      <rect x="88.4" y="112" width="1.8" height="180"/>
      <rect x="94" y="112" width="1.8" height="180"/>
      <rect x="99.6" y="112" width="1.8" height="180"/>
      <rect x="105.2" y="112" width="1.8" height="180"/>
      <rect x="110.8" y="112" width="1.8" height="180"/>
      <rect x="116.4" y="112" width="1.8" height="180"/>
      <rect x="122" y="112" width="1.8" height="180"/>
      <rect x="127.6" y="112" width="1.8" height="180"/>
      <rect x="133.2" y="112" width="1.8" height="180"/>
      <rect x="138.8" y="112" width="1.8" height="180"/>
      <rect x="144.4" y="112" width="1.8" height="180"/>
      <rect x="150" y="112" width="1.8" height="180"/>
    </g>
    <rect x="82" y="168" width="76" height="2" fill="#070b12" opacity="0.55"/>
    <rect x="82" y="224" width="76" height="2" fill="#070b12" opacity="0.55"/>
  </g>
  <rect x="80.2" y="110.2" width="79.6" height="183.6" rx="39.8" fill="none" stroke="url(#lv-trim)" stroke-width="2.2"/>

  <!-- Rising heat ribbons -->
  <g class="lv-heat-ribbons" fill="none" stroke="url(#lv-ribbon-grad)" stroke-width="2.4" stroke-linecap="round">
    <path class="lv-heat-ribbon lv-heat-ribbon-1" d="M50,300 Q42,250 51,200 Q60,150 50,108"/>
    <path class="lv-heat-ribbon lv-heat-ribbon-2" d="M190,298 Q198,248 189,198 Q180,148 190,106"/>
    <path class="lv-heat-ribbon lv-heat-ribbon-3" d="M120,16 Q114,9 121,2"/>
  </g>

  <!-- Cool airflow wisps (fan-only) -->
  <g class="lv-fan-wisps" fill="none" stroke="url(#lv-wisp-grad)" stroke-width="2.2" stroke-linecap="round">
    <path class="lv-fan-wisp lv-fan-wisp-1" d="M176,150 Q196,144 216,150"/>
    <path class="lv-fan-wisp lv-fan-wisp-2" d="M180,204 Q202,198 224,204"/>
    <path class="lv-fan-wisp lv-fan-wisp-3" d="M176,258 Q196,252 216,258"/>
  </g>
</svg>
`;

// ---------------------------------------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------------------------------------
const ICONS = {
  gear: "M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z",
  power: "M16.56,5.44L15.11,6.89C16.84,7.94 18,9.83 18,12A6,6 0 0,1 12,18A6,6 0 0,1 6,12C6,9.83 7.16,7.94 8.88,6.88L7.44,5.44C5.36,6.88 4,9.28 4,12A8,8 0 0,0 12,20A8,8 0 0,0 20,12C20,9.28 18.64,6.88 16.56,5.44M13,3H11V13H13",
  flame: "M12,2C13,5 17,7 17,12A5,5 0 0,1 7,12C7,10 8,9 9,8C9,10 10,11 11,11C11,7 10,5 12,2Z",
  minus: "M19,13H5V11H19V13Z",
  plus: "M19,13H13V19H11V13H5V11H11V5H13V11H19V13Z",
  chevron: "M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z",
  close: "M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z",
  alert: "M13,14H11V10H13M13,18H11V16H13M1,21H23L12,2L1,21Z",
  lock: "M12,17A2,2 0 0,0 14,15C14,13.89 13.1,13 12,13A2,2 0 0,0 10,15A2,2 0 0,0 12,17M18,8A2,2 0 0,1 20,10V20A2,2 0 0,1 18,22H6A2,2 0 0,1 4,20V10C4,8.89 4.9,8 6,8H7V6A5,5 0 0,1 12,1A5,5 0 0,1 17,6V8H18M12,3A3,3 0 0,0 9,6V8H15V6A3,3 0 0,0 12,3Z",
  timer: "M12,20A7,7 0 0,1 5,13A7,7 0 0,1 12,6A7,7 0 0,1 19,13A7,7 0 0,1 12,20M19.03,7.39L20.45,5.97C20,5.46 19.55,5 19.04,4.56L17.62,6C16.07,4.74 14.12,4 12,4A9,9 0 0,0 3,13A9,9 0 0,0 12,22C17,22 21,17.97 21,13C21,10.88 20.26,8.93 19.03,7.39M11,14H13V8H11M15,1H9V3H15V1Z",
  moon: "M2 12A10 10 0 0 0 15 21.54A10 10 0 0 1 15 2.46A10 10 0 0 0 2 12Z",
  swing: "M6.99 11L3 15l3.99 4v-3H14v-2H6.99v-3zM21 9l-3.99-4v3H10v2h7.01v3L21 9z",
};

function icon(name, size = 20) {
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" aria-hidden="true" focusable="false"><path fill="currentColor" d="${ICONS[name]}"/></svg>`;
}

// Tiny element builder: h("button", {class: "x", onclick: fn}, child, ...)
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "html") el.innerHTML = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) el.append(c);
  return el;
}

function setText(el, text) {
  if (el.textContent !== text) {
    el.textContent = text;
    return true;
  }
  return false;
}

function setAttr(el, name, value) {
  const v = String(value);
  if (el.getAttribute(name) !== v) el.setAttribute(name, v);
}

function fmtHours(n) {
  const r = Math.round(n * 10) / 10;
  return Number.isInteger(r) ? String(r) : r.toFixed(1);
}

function minutesOf(raw, unit) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return 0;
  const u = String(unit || "").toLowerCase();
  if (u === "s" || u === "sec" || u === "seconds") return Math.round(n / 60);
  if (u === "h" || u === "hr" || u === "hours") return Math.round(n * 60);
  return Math.round(n);
}

function hoursOf(state) {
  const n = toNum(state?.state);
  if (n === null) return null;
  const u = String(state.attributes?.unit_of_measurement || "").toLowerCase();
  if (u === "min" || u === "m") return n / 60;
  if (u === "s") return n / 3600;
  return n;
}

function shortDuration(totalMin) {
  const t = Math.max(0, Math.round(totalMin));
  const hrs = Math.floor(t / 60);
  const mins = t % 60;
  if (hrs > 0 && mins > 0) return `${hrs} h ${mins} min`;
  if (hrs > 0) return `${hrs} h`;
  return `${mins} min`;
}

// Time of day in the user's own format and zone (Home Assistant profile), not the browser's guess.
function formatClock(hass, ms) {
  const loc = hass?.locale || {};
  const opts = { hour: "numeric", minute: "2-digit" };
  if (loc.time_format === "12") opts.hour12 = true;
  else if (loc.time_format === "24") opts.hour12 = false;
  if (loc.time_zone === "server" && hass?.config?.time_zone) opts.timeZone = hass.config.time_zone;
  try {
    return new Intl.DateTimeFormat(loc.language || undefined, opts).format(new Date(ms));
  } catch (_err) {
    return new Date(ms).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }
}

const THERMOSTAT_KEYS = ["mode", "target", "on_today", "daily_limit_hours", "max_run_hours", "hold_off_hours", "band"];

function normalizeThermostat(raw) {
  if (raw === undefined || raw === null) return null;
  if (typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error("thermostat must be a map with mode and target");
  }
  for (const k of Object.keys(raw)) {
    if (!THERMOSTAT_KEYS.includes(k)) {
      throw new Error(`Unknown thermostat option "${k}". Allowed: ${THERMOSTAT_KEYS.join(", ")}`);
    }
  }
  const id = (key, domains, hint) => {
    const v = raw[key];
    if (v === undefined || v === null || v === "") return "";
    const ok = domains.some((d) => new RegExp(`^${d}\\.[a-z0-9_]+$`).test(String(v)));
    if (!ok) throw new Error(`thermostat.${key} must be ${hint}`);
    return String(v);
  };
  const mode = id("mode", ["input_select"], "an input_select entity id, for example input_select.heater_mode");
  const target = id("target", ["input_number"], "an input_number entity id, for example input_number.heater_target");
  const onToday = id("on_today", ["sensor", "input_number"], "a sensor or input_number entity id (hours on today)");
  if (!mode) throw new Error("thermostat.mode is required (an input_select with Auto, On and Off)");
  if (!target) throw new Error("thermostat.target is required (an input_number for the temperature to keep)");
  const num = (key, { positive }) => {
    const v = raw[key];
    if (v === undefined || v === null || v === "") return null;
    const n = Number(v);
    if (!Number.isFinite(n) || (positive ? n <= 0 : n < 0)) {
      throw new Error(`thermostat.${key} must be ${positive ? "a number above 0" : "a number, 0 or more"}`);
    }
    return n;
  };
  return {
    mode,
    target,
    onToday,
    dailyLimit: num("daily_limit_hours", { positive: true }),
    maxRun: num("max_run_hours", { positive: true }),
    holdOff: num("hold_off_hours", { positive: true }),
    band: num("band", { positive: false }),
  };
}

// The room sensor is a heater setting kept by the Librevee integration (not card config). One small
// controller serves both the settings sheet and the visual editor.
class RoomSensorCtl {
  constructor(onChange) {
    this.onChange = onChange;
    this.reset("");
  }

  reset(climate) {
    this.climate = climate;
    this.info = null;
    this.note = "";
    this.error = false;
    this.busy = false;
  }

  sync(hass, climate) {
    this.hass = hass;
    if (climate === this.climate) return;
    this.reset(climate);
    if (climate) this.load(climate);
  }

  async load(climate) {
    try {
      const info = await this.hass.callWS({ type: "librevee/room_sensor/get", entity_id: climate });
      if (this.climate === climate) this.info = info;
    } catch (err) {
      if (this.climate === climate) {
        this.error = true;
        this.note =
          err?.code === "unknown_command"
            ? "Needs the Librevee integration (0.3.0 or newer) in Home Assistant."
            : `Could not be read: ${err?.message || err}`;
      }
    }
    this.onChange();
  }

  async save(value) {
    const climate = this.climate;
    if (!climate || this.busy) return;
    this.busy = true;
    this.error = false;
    this.note = "";
    this.onChange();
    try {
      const info = await this.hass.callWS({
        type: "librevee/room_sensor/set",
        entity_id: climate,
        sensor_entity_id: value || null,
      });
      if (this.climate === climate) {
        this.info = info;
        this.note = "Saved. ";
      }
    } catch (err) {
      if (this.climate === climate) {
        this.error = true;
        this.note = `Not saved: ${err?.message || err}`;
      }
    }
    this.busy = false;
    this.onChange();
  }

  candidates(hass, deviceId) {
    const states = hass?.states || {};
    const reg = hass?.entities || {};
    const label = (eid) => states[eid]?.attributes?.friendly_name || eid;
    const list = Object.keys(states)
      .filter(
        (eid) =>
          eid.startsWith("sensor.") &&
          states[eid]?.attributes?.device_class === "temperature" &&
          !(deviceId && reg[eid]?.device_id === deviceId)
      )
      .sort((a, b) => label(a).localeCompare(label(b)));
    const current = this.info?.sensor_entity_id || "";
    const options = ["", ...list];
    if (current && !options.includes(current)) options.push(current);
    return { options, current, label };
  }

  // Fill a <select> and return the explanatory note. `long` = the editor's full wording.
  paint(sel, hass, deviceId, long) {
    const { options, current, label } = this.candidates(hass, deviceId);
    const areaOf = (eid) => {
      const ent = hass.entities?.[eid];
      const aid = ent?.area_id || hass.devices?.[ent?.device_id]?.area_id;
      return (aid && hass.areas?.[aid]?.name) || "";
    };
    const taken = {};
    options.filter(Boolean).forEach((eid) => { const n = label(eid); taken[n] = (taken[n] || 0) + 1; });
    const seen = {};
    const optionName = (eid) => {
      const n = label(eid);
      if (taken[n] < 2) return n;
      seen[n] = (seen[n] || 0) + 1;
      return areaOf(eid) ? `${n} (${areaOf(eid)})` : `${n} (${seen[n]})`;
    };
    const sig = options.join("|");
    if (sel.dataset.sig !== sig) {
      sel.dataset.sig = sig;
      sel.replaceChildren(
        ...options.map((eid) =>
          h("option", { value: eid, text: eid ? optionName(eid) : "Heater's own sensor" })
        )
      );
    }
    sel.value = current;
    sel.disabled = !this.info || !this.info.supported || this.busy;
    const setting = " This is a heater setting: it applies right away, on every dashboard.";
    if (!this.climate) return "Pick the heater first.";
    if (this.error) return this.note;
    if (!this.info) return "Checking the heater…";
    if (!this.info.supported) {
      if (this.info.reason === "no_action") {
        return long
          ? "The heater is offline, or its ESPHome YAML is older than Librevee 0.3.0 and lacks the set_room_temperature action."
          : "Unavailable: the heater is offline or its ESPHome YAML is out of date.";
      }
      return long
        ? "Only heaters running the Librevee ESPHome firmware can use a room sensor; the stock Govee firmware always uses its own."
        : "Needs the Librevee ESPHome firmware. The stock firmware always uses its own sensor.";
    }
    if (this.busy) return "Saving…";
    if (current) {
      return `${this.note}Auto heats until ${label(current)} reaches the target. If it stops reporting, the heater uses its own sensor.${setting}`;
    }
    return `${this.note}Auto uses the heater's own sensor, which reads several degrees warmer than the room while heating.${setting}`;
  }
}

const RUN_MODES = ["Auto", "On", "Off"];
const LEVEL_WORD = { auto: "Auto", low: "Low", medium: "Medium", high: "High" };
const SAFETY_ROWS = [
  { role: "overheat", name: "Overheat protection", bad: "Triggered" },
  { role: "tipOver", name: "Tip-over sensor", bad: "Tipped over" },
  { role: "tempSensorFault", name: "Temperature sensor", bad: "Fault" },
  { role: "safetyGuard", name: "Safety guard", bad: "Active" },
  { role: "controlInhibited", name: "Heating lock", bad: "Locked" },
];

class LibreveeHeaterCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = { finish: "white" };
    this._th = null;
    this._hass = null;
    this._built = false;
    this._map = {};
    this._mapKey = null;
    this._countedAt = 0;
    this._stepStops = [];
    this._entitiesRef = null;
    this._refEids = "";
    this._refs = null;
    this._dark = null;
    this._unit = null;
    this._lastModel = null;
    this._pending = {};
    this._pendingTimer = null;
    this._tempCommitTimer = null;
    this._briCommitTimer = null;
    this._customCommitTimer = null;
    this._pendingCustomPayload = null;
    this._live = {};
    this._lastHeatMode = "";
    this._nlHexMemo = "#f97316";
    this._nlCustomMemo = { ...CUSTOM_NIGHT_LIGHT_DEFAULT, colors: [...CUSTOM_NIGHT_LIGHT_DEFAULT.colors] };
    this._customSvcKey = "";
    this._customExpanded = false;
    this._customSelectedIdx = 0;
    this._sheet = null;
    this._sheetOpener = null;
    this._dragging = false;
    this._painted = false;
    this._io = null;
    this._room = new RoomSensorCtl(() => this._sheet?.update?.(this._lastModel));
  }

  static getStubConfig(hass) {
    const primary = pickPrimary(hass || {}, {});
    return { ...(primary ? { entity: primary } : {}), finish: "white" };
  }

  static getConfigElement() {
    return document.createElement("librevee-heater-card-editor");
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  getCardSize() {
    return 7;
  }

  setConfig(config) {
    if (!config || typeof config !== "object" || Array.isArray(config)) {
      throw new Error("Invalid configuration");
    }
    if (config.entity !== undefined && !/^(climate|switch)\.[a-z0-9_]+$/.test(String(config.entity))) {
      throw new Error("entity must be a climate or switch entity id, for example climate.space_heater");
    }
    const finish = String(config.finish ?? "white").toLowerCase();
    if (finish !== "white" && finish !== "black") {
      throw new Error("finish must be white or black");
    }
    if (
      config.entities !== undefined &&
      (typeof config.entities !== "object" || config.entities === null || Array.isArray(config.entities))
    ) {
      throw new Error("entities must be a map of role to entity id");
    }
    const th = normalizeThermostat(config.thermostat);
    this._config = { ...config, finish };
    this._th = th;
    this._mapKey = null;
    this._refs = null;
    this._clearPending();
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  connectedCallback() {
    if (typeof IntersectionObserver === "function" && !this._io) {
      this._io = new IntersectionObserver((entries) => {
        const e = entries[entries.length - 1];
        this.toggleAttribute("data-offscreen", !e.isIntersecting);
      });
      this._io.observe(this);
    }
    // Back on the page: paint what happened meanwhile and give optimistic values their timer back.
    if (this._hass) {
      this._schedulePendingSweep();
      this._render(true);
    }
  }

  disconnectedCallback() {
    // Do not lose the user's last tap: send what is waiting, then stop every timer.
    for (const stop of this._stepStops) stop();
    if (this._tempCommitTimer) this._commitTemp();
    if (this._briCommitTimer) this._commitBrightness();
    if (this._customCommitTimer) this._commitCustomNightLight();
    window.clearTimeout(this._pendingTimer);
    this._pendingTimer = null;
    this._io?.disconnect();
    this._io = null;
    if (this._els?.dialog?.open) this._els.dialog.close();
  }

  _state(role) {
    const eid = this._map?.[role];
    return eid ? this._hass?.states?.[eid] : undefined;
  }

  _fireMoreInfo(entityId) {
    if (!entityId) return;
    this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }));
  }

  // Optimistic values: shown right after a tap, dropped when the entity confirms or the time runs out.
  _getPending(key) {
    const p = this._pending[key];
    if (!p) return null;
    if (Date.now() > p.until) {
      delete this._pending[key];
      return null;
    }
    return p.value;
  }

  _setPending(key, value, ms = 4000) {
    this._pending[key] = { value, until: Date.now() + ms };
    this._schedulePendingSweep();
  }

  _clearPending(key) {
    if (key) delete this._pending[key];
    else this._pending = {};
    this._schedulePendingSweep();
  }

  // What was last asked for, until the entity moves to it. A match without a move can be the state from
  // before two quick taps (off, then on), so it does not count.
  _asked(key, live) {
    if (live !== this._live[key] && this._getPending(key) === live) this._clearPending(key);
    this._live[key] = live;
    return this._getPending(key) ?? live;
  }

  _schedulePendingSweep() {
    window.clearTimeout(this._pendingTimer);
    this._pendingTimer = null;
    const untils = Object.values(this._pending).map((p) => p.until);
    if (!untils.length) return;
    const wait = Math.max(30, Math.min(...untils) - Date.now() + 30);
    this._pendingTimer = window.setTimeout(() => {
      const now = Date.now();
      for (const [k, p] of Object.entries(this._pending)) {
        if (p.until <= now) delete this._pending[k];
      }
      this._render(true);
      this._schedulePendingSweep();
    }, wait);
  }

  _call(domain, service, data) {
    if (!this._hass) return Promise.resolve();
    return Promise.resolve(this._hass.callService(domain, service, data)).catch((err) => {
      this._clearPending();
      this.dispatchEvent(
        new CustomEvent("hass-notification", {
          detail: { message: `The heater did not accept that: ${err?.message || err}` },
          bubbles: true,
          composed: true,
        })
      );
      this._render(true);
    });
  }

  // -------------------------------------------------------------------------------------------- DOM
  _buildDom() {
    if (this._built) return;
    this._built = true;

    const segBtns = (list, attr) =>
      list
        .map(
          (o) =>
            `<button type="button" class="lv-seg-btn" role="radio" aria-checked="false" tabindex="-1" data-${attr}="${o.key}">${o.label}</button>`
        )
        .join("");
    const runOpts = RUN_MODES.map((k) => ({ key: k.toLowerCase(), label: k }));

    this.shadowRoot.innerHTML = `
      <style>${STYLES}</style>
      <ha-card>
        <div class="lv-shell">
          <section class="lv-hero" data-activity="off" data-swing="off" data-fault="false">
            <div class="lv-glow"></div>
            <div class="lv-art">${SVG_MARKUP}</div>
            <button type="button" class="lv-read">
              <span class="lv-room"><span class="lv-room-num">--</span><sup>°</sup></span>
              <span class="lv-room-cap">Room now</span>
            </button>
            <div class="lv-banner" role="alert" hidden>
              ${icon("alert", 18)}
              <span class="lv-banner-text"><span class="lv-banner-main"></span><span class="lv-banner-sub"></span></span>
            </div>
          </section>

          <div class="lv-main">
            <header class="lv-head">
              <div class="lv-title-wrap">
                <h2 class="lv-title"></h2>
                <p class="lv-status"><span class="lv-dot" data-tone="muted"></span><span class="lv-status-text"></span></p>
              </div>
              <button type="button" class="lv-gear" aria-label="Heater settings" aria-haspopup="dialog">${icon("gear", 20)}</button>
            </header>

            <div class="lv-controls">
              <div class="lv-segbar lv-run" role="radiogroup" aria-label="Run mode" style="--n:3" hidden>
                <span class="lv-thumb" data-hidden="true"></span>
                ${segBtns(runOpts, "run")}
              </div>

              <div class="lv-row lv-power" data-on="false" hidden>
                <span class="lv-icon">${icon("power", 18)}</span>
                <span class="lv-row-text"><span class="lv-row-name">Heater</span><span class="lv-row-sub lv-power-sub">Off</span></span>
                <button type="button" class="lv-switch lv-power-sw" role="switch" aria-checked="false" aria-label="Heater power"></button>
              </div>

              <div class="lv-row lv-temp">
                <span class="lv-row-text"><span class="lv-row-name lv-temp-name">Keep room at</span><span class="lv-row-sub lv-temp-sub"></span></span>
                <div class="lv-stepper">
                  <button type="button" class="lv-step-btn lv-step-down" aria-label="Lower temperature">${icon("minus", 20)}</button>
                  <span class="lv-stepper-val" aria-live="polite" aria-atomic="true">--°</span>
                  <button type="button" class="lv-step-btn lv-step-up" aria-label="Raise temperature">${icon("plus", 20)}</button>
                </div>
              </div>

              <div class="lv-level-wrap">
                <p class="lv-label" id="lv-level-lbl">Heat level</p>
                <div class="lv-segbar lv-level" data-size="sm" role="radiogroup" aria-labelledby="lv-level-lbl" style="--n:5">
                  <span class="lv-thumb" data-hidden="true"></span>
                  ${segBtns(MODE_OPTIONS, "mode")}
                </div>
              </div>

              <div class="lv-today" hidden>
                <div class="lv-today-head"><span class="lv-row-name">On today</span><span class="lv-today-val"></span></div>
                <div class="lv-bar" role="progressbar" aria-label="Hours on today" aria-valuemin="0" aria-valuemax="100"><div class="lv-bar-fill"></div></div>
                <p class="lv-today-warn" hidden></p>
              </div>

              <div class="lv-tiles" data-n="0">
                <div class="lv-tile" data-tile="swing" hidden>
                  <button type="button" class="lv-tile-main" aria-pressed="false">
                    <span class="lv-icon">${icon("swing", 18)}</span>
                    <span class="lv-tile-text"><span class="lv-tile-name">Swing</span><span class="lv-tile-state"><span class="lv-tile-state-text">Off</span></span></span>
                  </button>
                </div>
                <div class="lv-tile" data-tile="nl" hidden>
                  <button type="button" class="lv-tile-main" aria-pressed="false">
                    <span class="lv-icon">${icon("moon", 18)}</span>
                    <span class="lv-tile-text"><span class="lv-tile-name">Night light</span><span class="lv-tile-state"><i class="lv-swatch-dot" hidden></i><span class="lv-tile-state-text">Off</span></span></span>
                  </button>
                  <button type="button" class="lv-tile-chev" aria-label="Night light colour and brightness" aria-haspopup="dialog">${icon("chevron", 18)}</button>
                </div>
                <div class="lv-tile" data-tile="lock" hidden>
                  <button type="button" class="lv-tile-main" aria-pressed="false">
                    <span class="lv-icon">${icon("lock", 18)}</span>
                    <span class="lv-tile-text"><span class="lv-tile-name">Child lock</span><span class="lv-tile-state"><span class="lv-tile-state-text">Off</span></span></span>
                  </button>
                </div>
                <div class="lv-tile" data-tile="timer" hidden>
                  <button type="button" class="lv-tile-main" aria-haspopup="dialog">
                    <span class="lv-icon">${icon("timer", 18)}</span>
                    <span class="lv-tile-text"><span class="lv-tile-name">Timer</span><span class="lv-tile-state"><span class="lv-tile-state-text">Off</span></span></span>
                  </button>
                  <span class="lv-tile-tail">${icon("chevron", 18)}</span>
                </div>
              </div>
            </div>
            <p class="lv-empty" hidden>No heater found. Open the card editor and pick the heater's climate or power switch.</p>
          </div>
        </div>
      </ha-card>
      <dialog class="lv-sheet" aria-labelledby="lv-sheet-title">
        <div class="lv-sheet-head">
          <h2 class="lv-sheet-title" id="lv-sheet-title"></h2>
          <button type="button" class="lv-sheet-close" aria-label="Close">${icon("close", 20)}</button>
        </div>
        <div class="lv-sheet-body"></div>
      </dialog>
    `;

    const r = this.shadowRoot;
    const q = (s) => r.querySelector(s);
    const hero = q(".lv-hero");
    this._els = {
      hero,
      glow: q(".lv-glow"),
      shellBody: q(".lv-shell-body"),
      shellRim: q(".lv-shell-rim"),
      bevelLeft: q(".lv-bevel-left"),
      bevelRight: q(".lv-bevel-right"),
      ringWash: q(".lv-ring-wash"),
      ringHalo: q(".lv-ring-halo"),
      ringFoot: q(".lv-ring-foot"),
      ringBar: q(".lv-ring-bar"),
      ringCore: q(".lv-ring-core"),
      basePlate: q(".lv-base-plate"),
      segs: [...r.querySelectorAll("svg .lv-seg")],
      segGroup: q(".lv-segs"),
      marks: [...r.querySelectorAll(".lv-mk")],
      ledLink: q(".lv-led-link"),
      ledSwing: q(".lv-led-swing"),
      ledLock: q(".lv-led-lock"),
      coreGroup: q(".lv-core-group"),
      fanShimmer: q(".lv-fan-shimmer"),
      read: q(".lv-read"),
      roomNum: q(".lv-room-num"),
      roomCap: q(".lv-room-cap"),
      banner: q(".lv-banner"),
      bannerMain: q(".lv-banner-main"),
      bannerSub: q(".lv-banner-sub"),
      title: q(".lv-title"),
      dot: q(".lv-dot"),
      status: q(".lv-status-text"),
      gear: q(".lv-gear"),
      controls: q(".lv-controls"),
      empty: q(".lv-empty"),
      run: q(".lv-run"),
      runBtns: [...r.querySelectorAll("[data-run]")],
      runThumb: q(".lv-run .lv-thumb"),
      power: q(".lv-power"),
      powerSub: q(".lv-power-sub"),
      powerSw: q(".lv-power-sw"),
      temp: q(".lv-temp"),
      tempName: q(".lv-temp-name"),
      tempSub: q(".lv-temp-sub"),
      stepDown: q(".lv-step-down"),
      stepUp: q(".lv-step-up"),
      stepVal: q(".lv-stepper-val"),
      levelWrap: q(".lv-level-wrap"),
      level: q(".lv-level"),
      levelBtns: [...r.querySelectorAll("[data-mode]")],
      levelThumb: q(".lv-level .lv-thumb"),
      today: q(".lv-today"),
      todayVal: q(".lv-today-val"),
      bar: q(".lv-bar"),
      barFill: q(".lv-bar-fill"),
      todayWarn: q(".lv-today-warn"),
      tiles: q(".lv-tiles"),
      tSwing: q('[data-tile="swing"]'),
      tNl: q('[data-tile="nl"]'),
      tLock: q('[data-tile="lock"]'),
      tTimer: q('[data-tile="timer"]'),
      dialog: q("dialog.lv-sheet"),
      sheetTitle: q(".lv-sheet-title"),
      sheetBody: q(".lv-sheet-body"),
      sheetClose: q(".lv-sheet-close"),
    };
    const e = this._els;
    const main = (tile) => tile.querySelector(".lv-tile-main");

    e.read.addEventListener("click", () =>
      this._fireMoreInfo(
        (this._lastModel?.roomSource === "room" && this._map.roomTemperature) ||
          this._map.temperature ||
          this._map.climate ||
          this._map.power
      )
    );
    e.gear.addEventListener("click", () => this._openSheet("gear", e.gear));
    e.powerSw.addEventListener("click", () => this._togglePower());
    this._bindStep(e.stepDown, -1);
    this._bindStep(e.stepUp, 1);
    // Bound once: with reduced motion (or off screen) the animations never end, so a listener per change piled up.
    for (const el of [e.roomNum, e.stepVal]) el.addEventListener("animationend", () => el.classList.remove("lv-tick"));
    e.dot.addEventListener("animationend", () => (e.dot.dataset.pulse = "0"));
    e.runBtns.forEach((btn) => btn.addEventListener("click", () => this._setRunMode(RUN_MODES.find((x) => x.toLowerCase() === btn.dataset.run))));
    e.levelBtns.forEach((btn) => btn.addEventListener("click", () => this._selectMode(btn.dataset.mode)));
    [e.run, e.level].forEach((bar) => bar.addEventListener("keydown", (ev) => this._segKeys(ev)));
    main(e.tSwing).addEventListener("click", () => this._toggleSwing());
    main(e.tNl).addEventListener("click", () => this._toggleNightLight());
    e.tNl.querySelector(".lv-tile-chev").addEventListener("click", (ev) => this._openSheet("night", ev.currentTarget));
    main(e.tLock).addEventListener("click", () => this._toggleChildLock());
    main(e.tTimer).addEventListener("click", (ev) => this._openSheet("timer", ev.currentTarget));

    // Sheet: Escape and the scrim close it with the exit animation; focus goes back to the opener.
    e.sheetClose.addEventListener("click", () => this._closeSheet());
    e.dialog.addEventListener("cancel", (ev) => {
      ev.preventDefault();
      this._closeSheet();
    });
    let scrimDown = false;
    e.dialog.addEventListener("pointerdown", (ev) => {
      scrimDown = ev.target === e.dialog;
    });
    e.dialog.addEventListener("click", (ev) => {
      if (ev.target === e.dialog && scrimDown) this._closeSheet();
      scrimDown = false;
    });
    e.dialog.addEventListener("close", () => {
      this._sheet = null;
      this._dragging = false;
      e.sheetBody.replaceChildren();
      const op = this._sheetOpener;
      this._sheetOpener = null;
      if (op?.isConnected) op.focus({ preventScroll: true });
    });
  }

  // Arrow keys move focus along a segmented control; Enter/Space press the focused segment.
  _segKeys(ev) {
    const keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
    const dir = keys[ev.key];
    if (!dir && ev.key !== "Home" && ev.key !== "End") return;
    const btns = [...ev.currentTarget.querySelectorAll(".lv-seg-btn")].filter((b) => !b.disabled);
    if (!btns.length) return;
    const i = btns.indexOf(this.shadowRoot.activeElement);
    let next;
    if (ev.key === "Home") next = btns[0];
    else if (ev.key === "End") next = btns[btns.length - 1];
    else next = btns[(i + dir + btns.length) % btns.length];
    ev.preventDefault();
    next.focus();
  }

  // Hold to repeat: a press steps once, then after 400 ms keeps stepping every 120 ms. Keyboard
  // activation arrives as a click with detail 0.
  _bindStep(btn, dir) {
    let delay = null;
    let rep = null;
    let undo = null;
    const stop = () => {
      window.clearTimeout(delay);
      window.clearInterval(rep);
      delay = rep = null;
      if (this._stepHeld) {
        this._stepHeld = false;
        if (this._getPending("temp") !== null) {
          window.clearTimeout(this._tempCommitTimer);
          this._tempCommitTimer = window.setTimeout(() => this._commitTemp(), 350);
        }
      }
    };
    this._stepStops.push(stop);
    btn.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 || btn.disabled) return;
      stop();
      const value = this._getPending("temp");
      const unsent = this._tempCommitTimer != null;
      // The press turns out to be a scroll of the page: back to what was there before it.
      undo = () => {
        if (!this._stepHeld) return;
        if (value === null) this._clearPending("temp");
        else this._setPending("temp", value, 5000);
        window.clearTimeout(this._tempCommitTimer);
        this._tempCommitTimer = null;
        if (!unsent) this._stepHeld = false; // nothing of an earlier tap left to send
        stop();
        this._render(true);
      };
      this._stepHeld = true;
      this._stepTarget(dir);
      delay = window.setTimeout(() => {
        rep = window.setInterval(() => {
          if (btn.disabled) stop();
          else this._stepTarget(dir);
        }, 120);
      }, 400);
    });
    btn.addEventListener("pointercancel", () => undo?.());
    ["pointerup", "pointerleave", "blur"].forEach((t) => btn.addEventListener(t, stop));
    btn.addEventListener("contextmenu", (ev) => ev.preventDefault());
    btn.addEventListener("click", (ev) => {
      if (ev.detail === 0) this._stepTarget(dir);
    });
  }

  // -------------------------------------------------------------------------------------------- model
  _collectModel() {
    const st = (role) => this._state(role);
    const states = this._hass?.states || {};
    const climate = st("climate");
    const powerSw = st("power");
    const oscSw = st("oscillation");
    const lockSw = st("childLock");
    const nl = st("nightLight");
    const tempSensor = st("temperature");
    const roomSensor = st("roomTemperature");
    const modeSensor = st("mode");
    const connBin = st("connected");
    const displaySleep = st("displaySleep");
    const autoStop = st("autoStop");
    const shutdownTimer = st("shutdownTimer");
    const cutoffRemaining = st("cutoffRemaining");
    const firmware = st("firmware");
    const attrs = climate?.attributes || {};
    const th = this._th;

    const unit = this._hass?.config?.unit_system?.temperature || "°F";
    const isCelsius = unit.includes("C");

    const hasClimate = Boolean(climate);
    const hasPowerSw = Boolean(powerSw);
    const empty = !hasClimate && !hasPowerSw;

    // Online: the MCU link sensor when it reports, otherwise whether the main entity answers.
    const climateUsable = isUsableState(climate);
    const powerUsable = isUsableState(powerSw);
    const online = isUsableState(connBin) ? connBin.state === "on" : climateUsable || powerUsable;

    const hvacMode = climateUsable ? String(climate.state).toLowerCase() : "off";
    const hvacAction = String(attrs.hvac_action || "").toLowerCase();
    const fanMode = String(attrs.fan_mode || "").toLowerCase();
    const presetMode = String(attrs.preset_mode || "").toLowerCase();
    const sensorMode = isUsableState(modeSensor) ? String(modeSensor.state).toLowerCase() : "";

    const powerOn = climateUsable ? hvacMode !== "off" : powerUsable ? powerSw.state === "on" : false;
    if (powerOn && climateUsable && hvacMode !== "fan_only") this._lastHeatMode = hvacMode;
    // Off, but the fan is still running the heater down: never call that "off".
    const cooldown = online && !powerOn && (hvacAction === "fan" || hvacAction === "cooling");

    // Canonical level: "auto" | "low" | "medium" | "high" | "fan" | "" (heating, gear unknown) | "off"
    const tokens = new Set(`${presetMode} ${fanMode} ${sensorMode}`.split(/[^a-z0-9]+/).filter(Boolean));
    const sensorTokens = new Set(sensorMode.split(/[^a-z0-9]+/).filter(Boolean));
    let activeMode = "off";
    if (powerOn) {
      if (hvacMode === "fan_only" || sensorTokens.has("fan")) activeMode = "fan";
      else if (hvacMode === "auto" || hvacMode === "heat_cool" || tokens.has("auto")) activeMode = "auto";
      else if (tokens.has("high") || tokens.has("3")) activeMode = "high";
      else if (tokens.has("medium") || tokens.has("med") || tokens.has("mid") || tokens.has("2")) activeMode = "medium";
      else if (tokens.has("low") || tokens.has("1")) activeMode = "low";
      else activeMode = "";
    }
    // The level the heater will use next time (the firmware keeps it while off).
    let lastLevel = "";
    if (tokens.has("auto")) lastLevel = "auto";
    else if (tokens.has("high") || tokens.has("3")) lastLevel = "high";
    else if (tokens.has("medium") || tokens.has("med") || tokens.has("mid") || tokens.has("2")) lastLevel = "medium";
    else if (tokens.has("low") || tokens.has("1")) lastLevel = "low";
    const levelKey = powerOn ? activeMode : lastLevel;

    // Thermostat link (optional): an automation's run mode and its target.
    let link = null;
    if (th) {
      const sel = states[th.mode];
      const tgt = states[th.target];
      const ok = isUsableState(sel) && isUsableState(tgt);
      const options = Array.isArray(sel?.attributes?.options) ? sel.attributes.options.map(String) : [];
      const optFor = (mode) => options.find((o) => o.toLowerCase() === mode.toLowerCase()) || "";
      let runMode = isUsableState(sel)
        ? RUN_MODES.find((k) => k.toLowerCase() === String(sel.state).toLowerCase()) || ""
        : "";
      runMode = this._asked("run", runMode);
      const today = th.onToday ? states[th.onToday] : null;
      link = {
        ok,
        sel,
        tgt,
        runMode,
        optFor,
        optionsOk: Object.fromEntries(RUN_MODES.map((k) => [k, Boolean(optFor(k))])),
        selChangedMs: sel?.last_changed ? Date.parse(sel.last_changed) : NaN,
        todayHours: today && isUsableState(today) ? hoursOf(today) : null,
        cfg: th,
      };
    }

    // Temperatures
    const roomFromRoomSensor = isUsableState(roomSensor) ? toNum(roomSensor.state) : null;
    const roomFromSensor = isUsableState(tempSensor) ? toNum(tempSensor.state) : null;
    const roomTemp = roomFromRoomSensor ?? roomFromSensor ?? toNum(attrs.current_temperature);
    const roomSource = roomFromRoomSensor !== null ? "room" : "heater";

    // The "Keep room at" stepper: the thermostat's target when linked, else the heater's own.
    const tAttrs = link?.tgt?.attributes || {};
    const stepDef = link ? 1 : isCelsius ? 0.5 : 1;
    const minTemp = link ? toNum(tAttrs.min) ?? (isCelsius ? 5 : 41) : toNum(attrs.min_temp) ?? (isCelsius ? 5 : 41);
    const maxTemp = link ? toNum(tAttrs.max) ?? (isCelsius ? 30 : 86) : toNum(attrs.max_temp) ?? (isCelsius ? 30 : 86);
    const tempStep = link ? toNum(tAttrs.step) ?? stepDef : toNum(attrs.target_temp_step) ?? stepDef;
    const liveTarget = link ? (isUsableState(link.tgt) ? toNum(link.tgt.state) : null) : toNum(attrs.temperature);
    let targetTemp = liveTarget;
    const pendTemp = this._getPending("temp");
    if (pendTemp !== null) {
      if (liveTarget !== null && Math.abs(liveTarget - pendTemp) < 1e-6) this._clearPending("temp");
      else targetTemp = pendTemp;
    }

    // Activity: "heating" | "holding" | "fan" | "off" | "offline"
    let activity;
    if (!online) activity = "offline";
    else if (cooldown) activity = "fan";
    else if (!powerOn) activity = "off";
    else if (activeMode === "fan" || hvacAction === "fan") activity = "fan";
    else if (hvacAction === "idle") activity = "holding";
    else if (hvacAction === "heating") activity = "heating";
    else if (activeMode === "auto" && roomTemp !== null && targetTemp !== null && roomTemp >= targetTemp) {
      activity = "holding";
    } else activity = "heating";

    let coreIntensity = 0;
    if (activity === "heating") {
      coreIntensity = { low: 0.48, medium: 0.74, high: 1.0 }[activeMode] ?? 0.78;
    } else if (activity === "holding") {
      coreIntensity = 0.22;
    }

    // Oscillation
    const swingModes = Array.isArray(attrs.swing_modes) ? attrs.swing_modes : [];
    const climateSwingMode = String(attrs.swing_mode || "").toLowerCase();
    const hasSwing = Boolean(oscSw || swingModes.length > 0);
    const swingOn = oscSw
      ? oscSw.state === "on"
      : Boolean(climateSwingMode && climateSwingMode !== "off" && climateSwingMode !== "none");

    const hasChildLock = Boolean(lockSw);
    const childLockOn = lockSw ? lockSw.state === "on" || lockSw.state === "locked" : false;

    // Night light (optimistic colour and brightness until the light confirms)
    const hasNightLight = Boolean(nl);
    const nlUsable = isUsableState(nl);
    const rgbAttr = nl?.attributes?.rgb_color;
    const hsAttr = nl?.attributes?.hs_color;
    let liveRgb = null;
    if (Array.isArray(rgbAttr) && rgbAttr.length >= 3 && rgbAttr.slice(0, 3).every((v) => toNum(v) !== null)) {
      liveRgb = rgbAttr;
    } else if (Array.isArray(hsAttr) && hsAttr.length >= 2 && toNum(hsAttr[0]) !== null && toNum(hsAttr[1]) !== null) {
      liveRgb = hsToRgb(Number(hsAttr[0]), Number(hsAttr[1]));
    }
    if (liveRgb) this._nlHexMemo = rgbToHex(liveRgb);
    const nlOnLive = nlUsable && nl.state === "on";
    const pendHex = this._getPending("nlHex");
    if (pendHex !== null && nlUsable && pendHex.toLowerCase() === this._nlHexMemo.toLowerCase()) {
      this._clearPending("nlHex");
    }
    const nlHex = this._getPending("nlHex") ?? (nlOnLive && !liveRgb ? "#ffd9a6" : this._nlHexMemo);
    const briAttr = toNum(nl?.attributes?.brightness);
    const liveBri = nlOnLive ? (briAttr !== null ? clamp(Math.round((briAttr * 100) / 255), 1, 100) : 80) : 0;
    const pendBri = this._getPending("bri");
    if (pendBri !== null && Math.abs(pendBri - liveBri) <= 2) this._clearPending("bri");
    const pendBriNow = this._getPending("bri");
    const nlBriPct = pendBriNow !== null ? pendBriNow : liveBri;
    const nlOn = nlUsable && (pendBriNow !== null ? pendBriNow > 0 : nlOnLive);
    const nlEffectList = Array.isArray(nl?.attributes?.effect_list)
      ? nl.attributes.effect_list.map(String).filter(Boolean)
      : [];
    const effAttr = nl?.attributes?.effect == null ? "" : String(nl.attributes.effect);
    const pendEff = this._getPending("nlEffect");
    if (pendEff !== null && (effAttr || "none").toLowerCase() === pendEff.toLowerCase()) {
      this._clearPending("nlEffect");
    }
    const nlEffect = this._getPending("nlEffect") ?? effAttr;
    const nlCustomSensor = st("nightLightCustom");
    const customSvc = resolveCustomNightLightService(this._hass, this._map);
    const nlCustomSvc = customSvc.service;
    const hasCustomSvc = customSvc.hasService;
    const hasCustomEffect = Boolean(this._matchEffect(nlEffectList, "custom"));
    const hasNlCustom = Boolean(hasNightLight && (hasCustomSvc || (!customSvc.servicesLoaded && hasCustomEffect)));
    const liveCustomRaw = isUsableState(nlCustomSensor) ? String(nlCustomSensor.state).trim() : "";
    if (liveCustomRaw) this._nlCustomMemo = parseCustomNightLight(liveCustomRaw, this._nlCustomMemo);
    const pendCustom = this._getPending("nlCustom");
    if (pendCustom !== null && liveCustomRaw && pendCustom.toLowerCase() === liveCustomRaw.toLowerCase()) {
      this._clearPending("nlCustom");
    }
    const nlCustomRaw = this._getPending("nlCustom") ?? (liveCustomRaw || encodeCustomNightLight(this._nlCustomMemo));
    const nlCustom = parseCustomNightLight(nlCustomRaw, this._nlCustomMemo);

    // Shutdown timer: remaining minutes, whatever unit the entity uses.
    let timer = null;
    if (shutdownTimer) {
      const u = shutdownTimer.attributes?.unit_of_measurement;
      const rawStep = minutesOf(toNum(shutdownTimer.attributes?.step) ?? 1, u) || 1;
      const live = isUsableState(shutdownTimer) ? minutesOf(shutdownTimer.state, u) : 0;
      const pend = this._getPending("timer");
      if (pend !== null && pend === live) this._clearPending("timer");
      timer = {
        usable: isUsableState(shutdownTimer),
        unit: u,
        minutes: this._getPending("timer") ?? live,
        min: minutesOf(toNum(shutdownTimer.attributes?.min) ?? 0, u),
        max: minutesOf(toNum(shutdownTimer.attributes?.max) ?? 1440, u),
        step: Math.max(rawStep, 15),
      };
    }

    // Control panel readout on the drawing
    const displayBin = st("displayActive");
    let panelAwake = true;
    if (isUsableState(displayBin)) panelAwake = displayBin.state === "on";
    else if (isUsableState(displaySleep)) panelAwake = displaySleep.state !== "on";
    const displayLit = online && powerOn && panelAwake;
    const displayValue = !displayLit
      ? null
      : activeMode !== "fan" && targetTemp !== null && !link
        ? targetTemp
        : roomTemp;

    // Safety. Faults block heating; the 24-hour auto-shutdown is a notice (a restart is allowed).
    const flag = (role) => st(role)?.state === "on";
    const faults = [];
    if (flag("overheat")) faults.push("Overheat protection");
    if (flag("tipOver")) faults.push("Tip-over detected");
    if (flag("tempSensorFault")) faults.push("Temperature sensor fault");
    if (flag("safetyGuard")) faults.push("Safety guard active");
    if (flag("controlInhibited") && faults.length === 0) faults.push("Heating locked by safety check");
    const notices = [];
    if (flag("autoShutdown24h")) notices.push("24-hour auto-shutdown");
    const inhibited = faults.length > 0;

    const name = this._config.name || attrs.friendly_name || powerSw?.attributes?.friendly_name || "Space heater";

    const m = {
      empty,
      online,
      powerOn,
      powerWanted: this._asked("power", powerOn),
      cooldown,
      hvacMode,
      activeMode,
      levelKey,
      activity,
      coreIntensity,
      unit,
      isCelsius,
      roomTemp,
      roomSource,
      targetTemp,
      minTemp,
      maxTemp,
      tempStep,
      hasClimate,
      hasPowerSw,
      hasSwing,
      swingOn,
      hasChildLock,
      childLockOn,
      hasNightLight,
      nlUsable,
      nlOn,
      nlHex,
      nlBriPct,
      nlEffect,
      nlEffectList,
      nlCustomSvc,
      hasCustomSvc,
      hasNlCustom,
      nlCustom,
      displayLit,
      displayValue,
      faults,
      notices,
      inhibited,
      name,
      link,
      timer,
      displaySleep,
      autoStop,
      shutdownTimer,
      cutoffRemaining,
      firmware,
      connBin,
      climate,
      powerSw,
      oscSw,
      lockSw,
      nl,
    };
    m.status = this._statusLine(m);
    return m;
  }

  // The one status line under the title. Never says "off" while a cool-down runs, never hides a fault.
  _statusLine(m) {
    const link = m.link;
    const fmt = (v) => `${this._formatTemp(v, m.tempStep)}°`;
    if (m.empty) return { text: "No heater found", tone: "muted" };
    if (!m.online) return { text: "Offline", tone: "muted" };
    if (m.inhibited) return { text: m.faults[0], tone: "fault" };
    if (m.cooldown) return { text: "Cooling down", tone: "neutral" };
    const level = LEVEL_WORD[m.activeMode];
    const running =
      m.activity === "fan"
        ? { text: "Fan only", tone: "neutral" }
        : m.activity === "heating"
          ? { text: level ? `Heating on ${level}` : "Heating", tone: "ember" }
          : null;
    if (!link) {
      if (running) return running;
      if (m.powerOn) return { text: m.targetTemp !== null ? `Holding ${fmt(m.targetTemp)}` : "Holding", tone: "ember" };
      return m.notices[0]
        ? { text: `Off, ${m.notices[0].toLowerCase()}`, tone: "amber" }
        : { text: "Off", tone: "muted" };
    }
    if (!link.ok) return { text: "Thermostat unavailable", tone: "amber" };
    const now = Date.now();
    const clock = (ms) => formatClock(this._hass, ms);
    switch (link.runMode) {
      case "On": {
        if (!m.powerOn) return { text: "On, heater not running", tone: "amber" };
        const since = m.climate?.last_changed ? Date.parse(m.climate.last_changed) : NaN;
        const stop = link.cfg.maxRun && Number.isFinite(since) ? since + link.cfg.maxRun * 3600000 : NaN;
        const base = running || { text: "On, warm enough", tone: "ember" };
        const lead = running ? base.text : "On, warm enough";
        return Number.isFinite(stop) && stop > now
          ? { text: `${lead}, stops by ${clock(stop)}`, tone: base.tone }
          : { text: lead, tone: base.tone };
      }
      case "Off": {
        if (m.powerOn) return { text: "Stopping, heater still running", tone: "amber" };
        const back =
          link.cfg.holdOff && Number.isFinite(link.selChangedMs) ? link.selChangedMs + link.cfg.holdOff * 3600000 : NaN;
        return Number.isFinite(back) && back > now
          ? { text: `Off, back to Auto at ${clock(back)}`, tone: "muted" }
          : { text: "Off", tone: "muted" };
      }
      case "Auto": {
        if (running) return running;
        if (m.powerOn) return { text: "Auto, warm enough", tone: "ember" };
        const cold = m.roomTemp !== null && m.targetTemp !== null && m.roomTemp < m.targetTemp;
        const limit = link.cfg.dailyLimit;
        if (cold && limit && link.todayHours !== null && link.todayHours >= limit) {
          return { text: "Daily limit reached, off until midnight", tone: "amber" };
        }
        return { text: cold ? "Auto, waiting" : "Auto, warm enough", tone: "muted" };
      }
      default:
        return { text: "Run mode unknown", tone: "amber" };
    }
  }

  _formatTemp(val, step = 1) {
    const n = toNum(val);
    if (n === null) return "--";
    return step < 1 ? n.toFixed(1) : String(Math.round(n));
  }

  // -------------------------------------------------------------------------------------------- actions
  _togglePower() {
    const m = this._lastModel;
    if (!this._hass || !m || m.empty || !m.online) return;
    // Toggles from what was last asked for: the heater may not have confirmed the previous tap yet.
    const { climate, powerSw, powerWanted: powerOn } = m;
    if (!powerOn && m.inhibited) return;
    this._setPending("power", !powerOn, 5000);
    this._render(true);
    if (climate) {
      const modes = (climate.attributes?.hvac_modes || []).map((x) => String(x).toLowerCase());
      if (powerOn) {
        if (modes.includes("off")) {
          this._call("climate", "set_hvac_mode", { entity_id: climate.entity_id, hvac_mode: "off" });
        } else {
          this._call("climate", "turn_off", { entity_id: climate.entity_id });
        }
      } else {
        const targetMode =
          (this._lastHeatMode && modes.includes(this._lastHeatMode) ? this._lastHeatMode : null) ||
          (modes.includes("heat") ? "heat" : null) ||
          (modes.includes("auto") ? "auto" : null) ||
          (modes.includes("heat_cool") ? "heat_cool" : null) ||
          modes.find((x) => x !== "off");
        if (targetMode) {
          this._call("climate", "set_hvac_mode", { entity_id: climate.entity_id, hvac_mode: targetMode });
        } else {
          this._call("climate", "turn_on", { entity_id: climate.entity_id });
        }
      }
    } else if (powerSw) {
      this._call("switch", powerOn ? "turn_off" : "turn_on", { entity_id: powerSw.entity_id });
    }
  }

  // Run mode lives in the thermostat's input_select. On and Off also move the heater so the card
  // never shows a mode the heater is not following; Off is never sent to a heater that is already off.
  _setRunMode(mode) {
    const m = this._lastModel;
    const link = m?.link;
    if (!this._hass || !link?.ok) return;
    if (link.runMode !== mode) {
      const option = link.optFor(mode);
      if (!option || (mode === "On" && (m.inhibited || !m.online))) return;
      this._setPending("run", mode, 5000);
      this._render(true);
      this._call("input_select", "select_option", { entity_id: link.sel.entity_id, option });
    }
    // Also when the mode already said so: the heater may have been started at its own panel, or be back from a power cut.
    if (mode === "Off" && m.powerWanted) {
      this._togglePower();
    } else if (mode === "On" && (!m.powerWanted || m.activeMode === "auto")) {
      // On is a fixed level, starting gently: the heater's own Auto belongs to the card's Auto.
      if (this._sendMode("low")) this._setPending("power", true, 5000);
      else if (!m.powerWanted) this._togglePower();
      this._render(true);
    }
  }

  _stepTarget(dir) {
    const m = this._lastModel;
    if (!this._hass || !m || !m.online || m.inhibited) return;
    if (m.link ? !m.link.ok : !m.climate) return;
    if (!m.link && m.activeMode === "fan") return;
    const { minTemp, maxTemp, tempStep } = m;
    const base = m.targetTemp ?? m.roomTemp ?? (minTemp + maxTemp) / 2;
    const snapped = minTemp + Math.round((base - minTemp) / tempStep) * tempStep;
    const decimals = tempStep < 1 ? 1 : 0;
    const next = Number(clamp(snapped + dir * tempStep, minTemp, maxTemp).toFixed(decimals));
    this._setPending("temp", next, 5000);
    this._render(true);
    window.clearTimeout(this._tempCommitTimer);
    this._tempCommitTimer = window.setTimeout(() => {
      if (!this._stepHeld) this._commitTemp();
    }, 350);
  }

  _commitTemp() {
    window.clearTimeout(this._tempCommitTimer);
    this._tempCommitTimer = null;
    const m = this._lastModel;
    const value = this._getPending("temp");
    if (value === null || !m) return;
    if (m.link?.ok) {
      this._setPending("temp", value, 5000);
      this._call("input_number", "set_value", { entity_id: m.link.tgt.entity_id, value });
    } else if (m.climate) {
      this._setPending("temp", value, 5000);
      this._call("climate", "set_temperature", { entity_id: m.climate.entity_id, temperature: value });
    }
  }

  _selectMode(modeKey) {
    const m = this._lastModel;
    if (!this._hass || !m || !m.online || !m.climate) return;
    if (m.inhibited && modeKey !== "fan") return;
    if (m.powerOn && m.activeMode === modeKey) return;
    // A thermostat decides when the heater runs; a level is only chosen while it is running
    // (setting one powers the heater on, which would override Auto, Off or a cool-down).
    if (m.link && !m.powerWanted) return;
    this._sendMode(modeKey);
  }

  // Returns whether the heater knows this mode. Low, medium and high also power it on.
  _sendMode(modeKey) {
    const climate = this._lastModel.climate;
    if (!climate) return false;
    const eid = climate.entity_id;
    const hvacModes = (climate.attributes?.hvac_modes || []).map((x) => String(x).toLowerCase());
    const fanModes = climate.attributes?.fan_modes || [];
    const presetModes = climate.attributes?.preset_modes || [];
    const send = (service, key) => (value) => {
      this._call("climate", service, { entity_id: eid, [key]: value });
      return true;
    };
    const setHvac = send("set_hvac_mode", "hvac_mode");
    const setPreset = send("set_preset_mode", "preset_mode");
    const setFan = send("set_fan_mode", "fan_mode");

    if (modeKey === "fan") {
      if (hvacModes.includes("fan_only")) return setHvac("fan_only");
      const pFan = matchOption(presetModes, ["fan_only", "fan"]);
      if (pFan) return setPreset(pFan);
      const fFan = matchOption(fanModes, ["fan_only", "fan"]);
      return Boolean(fFan) && setFan(fFan);
    }

    if (modeKey === "auto") {
      if (hvacModes.includes("auto")) return setHvac("auto");
      if (hvacModes.includes("heat_cool")) return setHvac("heat_cool");
      const pAuto = matchOption(presetModes, ["auto"]);
      if (pAuto) return setPreset(pAuto);
      const fAuto = matchOption(fanModes, ["auto"]);
      return Boolean(fAuto) && setFan(fAuto);
    }

    const gearPatterns = {
      low: ["low", "gear_1", "level_1"],
      medium: ["medium", "med", "mid", "gear_2", "level_2"],
      high: ["high", "gear_3", "level_3"],
    }[modeKey];
    if (!gearPatterns) return false;
    const fGear = matchOption(fanModes, gearPatterns);
    if (fGear) return setFan(fGear);
    const pGear = matchOption(presetModes, gearPatterns);
    return Boolean(pGear) && setPreset(pGear);
  }

  _toggleSwing() {
    const m = this._lastModel;
    if (!this._hass || !m || !m.online) return;
    const { oscSw, climate, swingOn } = m;
    if (oscSw) {
      this._call("switch", swingOn ? "turn_off" : "turn_on", { entity_id: oscSw.entity_id });
      return;
    }
    const swingModes = climate?.attributes?.swing_modes || [];
    if (climate && swingModes.length) {
      const offOpt = matchOption(swingModes, ["off", "none"]) || swingModes[0];
      const onOpt =
        matchOption(swingModes, ["horizontal", "on", "both", "swing"]) ||
        swingModes.find((x) => x !== offOpt) ||
        swingModes[0];
      this._call("climate", "set_swing_mode", { entity_id: climate.entity_id, swing_mode: swingOn ? offOpt : onOpt });
    }
  }

  _toggleNightLight() {
    const m = this._lastModel;
    if (!this._hass || !m?.nl || !m.online) return;
    this._call("light", m.nlOn ? "turn_off" : "turn_on", { entity_id: m.nl.entity_id });
  }

  _setNightLightColor(rgb) {
    const m = this._lastModel;
    if (!this._hass || !m?.nl) return;
    const data = { entity_id: m.nl.entity_id, rgb_color: rgb };
    // A running effect would repaint over a chosen colour, so stop it in the same call.
    const none = this._matchEffect(m.nlEffectList, "none");
    if (none && effectKind(m.nlEffect) !== "steady") {
      data.effect = none;
      this._setPending("nlEffect", none, 4000);
    }
    this._setPending("nlHex", rgbToHex(rgb), 4000);
    this._render(true);
    this._call("light", "turn_on", data);
  }

  _matchEffect(list, name) {
    return (list || []).find((x) => x.toLowerCase() === String(name).toLowerCase()) || "";
  }

  _setNightLightEffect(effect) {
    const m = this._lastModel;
    if (!this._hass || !m?.nl) return;
    this._setPending("nlEffect", effect, 4000);
    this._render(true);
    this._call("light", "turn_on", { entity_id: m.nl.entity_id, effect });
  }

  // One call per scene: colour and brightness, plus the effect (or "None" so a running effect
  // does not repaint over a static colour).
  _applyNightLightScene(scene) {
    const m = this._lastModel;
    if (!this._hass || !m?.nl) return;
    const wanted = scene.effect ? this._matchEffect(m.nlEffectList, scene.effect) : "";
    if (!scene.rgb && !wanted) return;
    const data = { entity_id: m.nl.entity_id, brightness_pct: scene.pct };
    if (scene.rgb) data.rgb_color = scene.rgb;
    const effect = wanted || this._matchEffect(m.nlEffectList, "none");
    if (effect) data.effect = effect;
    if (scene.rgb) this._setPending("nlHex", rgbToHex(scene.rgb), 4000);
    this._setPending("bri", scene.pct, 4000);
    if (effect) this._setPending("nlEffect", effect, 4000);
    this._render(true);
    this._call("light", "turn_on", data);
  }

  _setNightLightBrightness(pct, immediate = false) {
    if (!this._hass || !this._lastModel?.nl) return;
    this._setPending("bri", clamp(Math.round(pct), 0, 100), 4000);
    this._render(true);
    window.clearTimeout(this._briCommitTimer);
    if (immediate) this._commitBrightness();
    else this._briCommitTimer = window.setTimeout(() => this._commitBrightness(), 200);
  }

  _commitBrightness() {
    window.clearTimeout(this._briCommitTimer);
    this._briCommitTimer = null;
    const nl = this._lastModel?.nl;
    const val = this._getPending("bri");
    if (val === null || !nl) return;
    this._setPending("bri", val, 4000);
    if (val <= 0) {
      this._call("light", "turn_off", { entity_id: nl.entity_id });
    } else {
      this._call("light", "turn_on", {
        entity_id: nl.entity_id,
        brightness: Math.max(1, Math.round((val * 255) / 100)),
      });
    }
  }

  _applyCustomNightLight(spec, { immediate = false } = {}) {
    const m = this._lastModel;
    if (!this._hass || !m?.nl || !m.hasNlCustom) return;
    const encoded = encodeCustomNightLight(spec);
    const clean = parseCustomNightLight(encoded, this._nlCustomMemo);
    this._nlCustomMemo = clean;
    this._setPending("nlCustom", encoded, 4000);
    const customEff = this._matchEffect(m.nlEffectList, "custom") || "Custom";
    this._setPending("nlEffect", customEff, 4000);
    this._render(true);
    window.clearTimeout(this._customCommitTimer);
    this._customCommitTimer = null;
    this._pendingCustomPayload = {
      motion: clean.motion,
      speed: clean.speed,
      colors: clean.colors.join(","),
    };
    if (immediate) this._commitCustomNightLight();
    else this._customCommitTimer = window.setTimeout(() => this._commitCustomNightLight(), 150);
  }

  _commitCustomNightLight() {
    window.clearTimeout(this._customCommitTimer);
    this._customCommitTimer = null;
    const payload = this._pendingCustomPayload;
    this._pendingCustomPayload = null;
    const m = this._lastModel;
    if (!this._hass || !m || !payload) return;
    if (m.hasCustomSvc && m.nlCustomSvc) {
      this._call("esphome", m.nlCustomSvc, payload);
      const customEff = this._matchEffect(m.nlEffectList, "custom") || "Custom";
      const liveOn = isUsableState(m.nl) && m.nl.state === "on";
      const liveEff = String(m.nl?.attributes?.effect || "").toLowerCase();
      if (m.nl && (!liveOn || liveEff !== customEff.toLowerCase())) {
        this._call("light", "turn_on", { entity_id: m.nl.entity_id, effect: customEff });
      }
    }
  }

  _toggleChildLock() {
    const m = this._lastModel;
    if (!this._hass || !m?.lockSw || !m.online) return;
    const { lockSw, childLockOn } = m;
    if (lockSw.entity_id.startsWith("lock.")) {
      this._call("lock", childLockOn ? "unlock" : "lock", { entity_id: lockSw.entity_id });
    } else {
      this._call("switch", childLockOn ? "turn_off" : "turn_on", { entity_id: lockSw.entity_id });
    }
  }

  _applyTimer(minutes) {
    const m = this._lastModel;
    const t = m?.timer;
    if (!this._hass || !t?.usable) return;
    const next = clamp(Math.round(minutes / t.step) * t.step, t.min, t.max);
    const u = String(t.unit || "").toLowerCase();
    const raw = u === "s" || u === "sec" || u === "seconds" ? next * 60 : u === "h" || u === "hr" || u === "hours" ? next / 60 : next;
    this._setPending("timer", next, 5000);
    this._render(true);
    this._call("number", "set_value", { entity_id: m.shutdownTimer.entity_id, value: raw });
  }

  _applyRingVisuals(m) {
    const e = this._els;
    const on = m.nlOn;
    // Clearly visible even at 10%: brightness maps to 0.4..1 of full glow.
    const factor = on ? clamp(0.4 + (m.nlBriPct / 100) * 0.6, 0.4, 1) : 0;
    e.hero.style.setProperty("--lv-ring-color", on ? m.nlHex : "#64748b");
    e.ringBar.setAttribute("opacity", on ? factor.toFixed(2) : "0.3");
    e.ringCore.setAttribute("opacity", on ? (factor * 0.6).toFixed(2) : "0");
    e.ringWash.setAttribute("opacity", on ? (factor * 0.8).toFixed(2) : "0");
    e.ringHalo.setAttribute("opacity", on ? (factor * 0.5).toFixed(2) : "0");
    e.ringFoot.setAttribute("opacity", on ? (factor * 0.9).toFixed(2) : "0");
    // One ambient loop at a time: the ring's own effect animation only runs when the heater is not
    // already animating (heat ribbons or airflow).
    const busy = m.activity === "heating" || m.activity === "fan";
    e.hero.dataset.nlEffect = on && !busy ? effectKind(m.nlEffect) : "steady";
  }

  // -------------------------------------------------------------------------------------------- sheets
  _openSheet(kind, opener) {
    const e = this._els;
    const m = this._lastModel;
    if (!m || !e) return;
    if (e.dialog.open && this._sheet?.kind === kind) return;
    this._sheetOpener = opener || this._sheetOpener;
    if (kind === "gear") this._room.reset(""); // read again: it may have been changed elsewhere, or not readable before
    this._mountSheet(kind, m);
    if (!e.dialog.open) {
      e.dialog.removeAttribute("data-closing");
      e.dialog.showModal();
    }
  }

  _mountSheet(kind, m) {
    const e = this._els;
    const build = { night: () => this._nightSheet(m), timer: () => this._timerSheet(m), gear: () => this._gearSheet(m) }[kind];
    const sheet = build();
    sheet.kind = kind;
    this._sheet = sheet;
    e.dialog.dataset.kind = kind;
    e.sheetTitle.textContent = sheet.title;
    e.sheetBody.replaceChildren(...sheet.nodes);
    sheet.update(m);
  }

  _closeSheet() {
    const d = this._els.dialog;
    if (!d.open || d.dataset.closing === "true") return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduce) {
      d.close();
      return;
    }
    d.dataset.closing = "true";
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      d.removeAttribute("data-closing");
      if (d.open) d.close();
    };
    d.addEventListener("animationend", (ev) => ev.target === d && finish(), { once: true });
    window.setTimeout(finish, 260);
  }

  // Which optional parts a sheet has. When this changes the sheet is rebuilt; otherwise it is updated in place.
  _sheetSig(kind, m) {
    if (kind === "night") {
      return [m.hasNightLight, m.nlEffectList.join(","), m.hasNlCustom ? 1 : 0].join("|");
    }
    if (kind === "timer") {
      return [Boolean(m.timer), m.timer?.min, m.timer?.max, m.timer?.step].join("|");
    }
    const has = (r) => Boolean(this._map[r]);
    return [
      m.displaySleep ? 1 : 0,
      m.autoStop ? 1 : 0,
      m.hasClimate ? 1 : 0,
      m.link ? 1 : 0,
      m.link ? JSON.stringify(m.link.cfg) : "",
      SAFETY_ROWS.map((s) => (has(s.role) ? 1 : 0)).join(""),
      has("autoShutdown24h") ? 1 : 0,
      m.cutoffRemaining ? 1 : 0,
      m.firmware ? 1 : 0,
      has("displayActive") ? 1 : 0,
    ].join("|");
  }

  _switchRow(name, sub, onClick) {
    const sw = h("button", { type: "button", class: "lv-switch", role: "switch", "aria-checked": "false", "aria-label": name, onclick: onClick });
    const subEl = h("span", { class: "lv-srow-sub", text: sub || "" });
    if (!sub) subEl.hidden = true;
    const row = h("div", { class: "lv-srow" }, h("span", { class: "lv-srow-text" }, h("span", { class: "lv-srow-name", text: name }), subEl), sw);
    return { row, sw, sub: subEl };
  }

  _valueRow(name, sub) {
    const val = h("span", { class: "lv-srow-val" });
    const subEl = h("span", { class: "lv-srow-sub", text: sub || "" });
    if (!sub) subEl.hidden = true;
    const row = h("div", { class: "lv-srow" }, h("span", { class: "lv-srow-text" }, h("span", { class: "lv-srow-name", text: name }), subEl), val);
    return {
      row,
      set: (text, tone) => {
        setText(val, text);
        if (tone) val.dataset.tone = tone;
        else delete val.dataset.tone;
      },
    };
  }

  _group(label, ...cards) {
    return h("section", { class: "lv-group" }, label ? h("p", { class: "lv-group-label", text: label }) : null, ...cards);
  }

  _swOn(st, key) {
    const live = st.state === "on";
    const pend = this._getPending(key);
    if (pend !== null && pend === live) this._clearPending(key);
    return this._getPending(key) ?? live;
  }

  _nightSheet(m) {
    const row = this._switchRow("Night light", "", () => this._toggleNightLight());
    const slider = h("input", { class: "lv-slider", type: "range", min: 1, max: 100, step: 1, "aria-label": "Night light brightness" });
    const bval = h("strong", { text: "0%" });
    const fill = () => slider.style.setProperty("--fill", `${((Number(slider.value) - 1) / 99) * 100}%`);
    const dragStart = () => (this._dragging = true);
    const dragEnd = () => (this._dragging = false);
    slider.addEventListener("pointerdown", dragStart);
    ["pointerup", "pointercancel", "blur", "change"].forEach((t) => slider.addEventListener(t, dragEnd));
    slider.addEventListener("input", () => {
      fill();
      bval.textContent = `${slider.value}%`;
      this._setNightLightBrightness(Number(slider.value));
    });
    const hexOf = (rgb) => rgbToHex(rgb).toLowerCase();

    const sceneBtns = NIGHT_LIGHT_SCENES.filter(
      (s) => s.rgb || this._matchEffect(m.nlEffectList, s.effect)
    ).map((scene) => ({
      scene,
      el: h("button", { type: "button", class: "lv-chip", "aria-pressed": "false", onclick: () => this._applyNightLightScene(scene), text: scene.name }),
    }));
    let expandCustom = null;
    const effBtns = m.nlEffectList.map((eff) => ({
      eff,
      el: h("button", {
        type: "button",
        class: "lv-chip",
        "aria-pressed": "false",
        onclick: () => {
          this._setNightLightEffect(eff);
          if (eff.toLowerCase() === "custom" && expandCustom) expandCustom(true);
        },
        text: sentenceCase(eff),
      }),
    }));
    const swBtns = NIGHT_LIGHT_PRESETS.map((p) => ({
      p,
      el: h("button", {
        type: "button",
        class: "lv-swatch-btn",
        "aria-pressed": "false",
        "aria-label": p.name,
        title: p.name,
        style: `background:${p.hex}`,
        onclick: () => this._setNightLightColor(p.rgb),
      }),
    }));
    const picker = h("input", { type: "color", "aria-label": "Custom colour" });
    picker.addEventListener("change", () => this._setNightLightColor(hexToRgb(picker.value)));

    const nodes = [
      this._group("", h("div", { class: "lv-group-card" }, row.row, h("div", { class: "lv-field" }, h("div", { class: "lv-slider-head" }, h("span", { text: "Brightness" }), bval), slider))),
    ];
    if (sceneBtns.length) nodes.push(this._group("Scenes", h("div", { class: "lv-chips" }, sceneBtns.map((s) => s.el))));
    if (effBtns.length) nodes.push(this._group("Effect", h("div", { class: "lv-chips" }, effBtns.map((s) => s.el))));
    nodes.push(this._group("Colour", h("div", { class: "lv-swatches" }, swBtns.map((s) => s.el), h("span", { class: "lv-picker", title: "Custom colour" }, picker))));
    const all = [row.sw, slider, picker, ...sceneBtns.map((s) => s.el), ...effBtns.map((s) => s.el), ...swBtns.map((s) => s.el)];

    let updateCustom = null;
    if (m.hasNlCustom) {
      this._customExpanded = (m.nlEffect || "").toLowerCase() === "custom";
      this._customSelectedIdx = clamp(this._customSelectedIdx, 0, Math.max(0, m.nlCustom.colors.length - 1));
      const curSpec = () => this._lastModel?.nlCustom || CUSTOM_NIGHT_LIGHT_DEFAULT;

      const togglePill = h("span", { class: "lv-custom-pill", "aria-hidden": "true" });
      const toggleSub = h("span", { class: "lv-srow-sub", text: "" });
      const toggleChev = h("span", { class: "lv-custom-chev", "aria-hidden": "true", html: icon("chevron", 18) });
      const toggleBtn = h(
        "button",
        {
          type: "button",
          class: "lv-custom-toggle",
          "aria-expanded": String(this._customExpanded),
          "aria-controls": "lv-custom-panel",
        },
        togglePill,
        h("span", { class: "lv-srow-text" }, h("span", { class: "lv-srow-name", text: "Custom effect" }), toggleSub),
        toggleChev
      );
      const body = h("div", { class: "lv-custom-body", id: "lv-custom-panel" });
      body.hidden = !this._customExpanded;
      expandCustom = (open) => {
        this._customExpanded = Boolean(open);
        body.hidden = !this._customExpanded;
        setAttr(toggleBtn, "aria-expanded", this._customExpanded);
        if (this._customExpanded && typeof toggleBtn.scrollIntoView === "function") {
          toggleBtn.scrollIntoView({ block: "nearest" });
        }
      };
      toggleBtn.addEventListener("click", () => expandCustom(!this._customExpanded));

      const previewFill = h("div", { class: "lv-custom-preview-fill" });
      const preview = h("div", { class: "lv-custom-preview", role: "img", "aria-label": "Custom effect preview" }, previewFill);

      const palBtns = CUSTOM_NIGHT_LIGHT_PALETTES.map((pal) => ({
        pal,
        key: pal.colors.join(","),
        el: h(
          "button",
          {
            type: "button",
            class: "lv-chip lv-custom-pal",
            "aria-pressed": "false",
            "data-custom-palette": pal.name.toLowerCase(),
            onclick: () => {
              const cur = curSpec();
              this._customSelectedIdx = 0;
              this._applyCustomNightLight({ motion: cur.motion, speed: cur.speed, colors: [...pal.colors] }, { immediate: true });
            },
          },
          h("span", {
            class: "lv-pal-dot",
            "aria-hidden": "true",
            style: `background:linear-gradient(90deg, ${pal.colors.join(", ")})`,
          }),
          h("span", { text: pal.name })
        ),
      }));

      const stopsCount = h("span", { class: "lv-custom-count", text: "3 / 8" });
      const stopsList = h("div", { class: "lv-stops-list" });
      const stopPicker = h("input", { type: "color", "aria-label": "Edit selected colour" });
      const applyStopColor = (hex, immediate) => {
        const norm = normalizeHexColor(hex);
        if (!norm) return;
        const cur = curSpec();
        const idx = clamp(this._customSelectedIdx, 0, cur.colors.length - 1);
        const colors = [...cur.colors];
        colors[idx] = norm;
        this._applyCustomNightLight({ motion: cur.motion, speed: cur.speed, colors }, { immediate });
      };
      stopPicker.addEventListener("input", () => applyStopColor(stopPicker.value, false));
      stopPicker.addEventListener("change", () => applyStopColor(stopPicker.value, true));

      const addStopBtn = h("button", {
        type: "button",
        class: "lv-stop-act lv-stop-add",
        "aria-label": "Add colour stop",
        title: "Add colour",
        html: icon("plus", 18),
        onclick: () => {
          const cur = curSpec();
          if (cur.colors.length >= 8) return;
          const used = new Set(cur.colors.map((c) => c.toLowerCase()));
          const nextColor =
            CUSTOM_NIGHT_LIGHT_ADD_POOL.find((c) => !used.has(c)) ||
            CUSTOM_NIGHT_LIGHT_ADD_POOL[cur.colors.length % CUSTOM_NIGHT_LIGHT_ADD_POOL.length];
          const colors = [...cur.colors, nextColor];
          this._customSelectedIdx = colors.length - 1;
          this._applyCustomNightLight({ motion: cur.motion, speed: cur.speed, colors }, { immediate: true });
        },
      });
      const remStopBtn = h("button", {
        type: "button",
        class: "lv-stop-act lv-stop-rem",
        "aria-label": "Remove selected colour",
        title: "Remove colour",
        html: icon("minus", 18),
        onclick: () => {
          const cur = curSpec();
          if (cur.colors.length <= 1) return;
          const idx = clamp(this._customSelectedIdx, 0, cur.colors.length - 1);
          const colors = cur.colors.filter((_, i) => i !== idx);
          this._customSelectedIdx = clamp(idx, 0, colors.length - 1);
          this._applyCustomNightLight({ motion: cur.motion, speed: cur.speed, colors }, { immediate: true });
        },
      });

      const motionBtns = CUSTOM_NIGHT_LIGHT_MOTIONS.map((mo) => ({
        mo,
        el: h("button", {
          type: "button",
          class: "lv-chip lv-custom-motion",
          "aria-pressed": "false",
          "data-custom-motion": mo.key,
          text: mo.label,
          onclick: () => {
            const cur = curSpec();
            this._applyCustomNightLight({ motion: mo.key, speed: cur.speed, colors: [...cur.colors] }, { immediate: true });
          },
        }),
      }));

      const speedSlider = h("input", {
        class: "lv-slider lv-custom-speed",
        type: "range",
        min: 1,
        max: 100,
        step: 1,
        "aria-label": "Custom effect speed",
      });
      const speedVal = h("strong", { text: "50%" });
      const speedFill = () => speedSlider.style.setProperty("--fill", `${((Number(speedSlider.value) - 1) / 99) * 100}%`);
      speedSlider.addEventListener("pointerdown", dragStart);
      ["pointerup", "pointercancel", "blur", "change"].forEach((t) => speedSlider.addEventListener(t, dragEnd));
      speedSlider.addEventListener("input", () => {
        speedFill();
        const spd = clamp(Math.round(Number(speedSlider.value)), 1, 100);
        speedVal.textContent = `${spd}%`;
        const cur = curSpec();
        this._applyCustomNightLight({ motion: cur.motion, speed: spd, colors: [...cur.colors] }, { immediate: false });
      });
      speedSlider.addEventListener("change", () => {
        speedFill();
        const spd = clamp(Math.round(Number(speedSlider.value)), 1, 100);
        speedVal.textContent = `${spd}%`;
        const cur = curSpec();
        this._applyCustomNightLight({ motion: cur.motion, speed: spd, colors: [...cur.colors] }, { immediate: true });
      });

      body.append(
        preview,
        h("div", { class: "lv-custom-sec" }, h("span", { class: "lv-custom-sub-lbl", text: "Palettes" }), h("div", { class: "lv-chips" }, palBtns.map((p) => p.el))),
        h(
          "div",
          { class: "lv-custom-sec" },
          h("div", { class: "lv-custom-sec-head" }, h("span", { class: "lv-custom-sub-lbl", text: "Colours" }), stopsCount),
          h(
            "div",
            { class: "lv-stops" },
            stopsList,
            h("span", { class: "lv-picker lv-stop-picker", title: "Edit selected colour" }, stopPicker),
            addStopBtn,
            remStopBtn
          )
        ),
        h("div", { class: "lv-custom-sec" }, h("span", { class: "lv-custom-sub-lbl", text: "Motion" }), h("div", { class: "lv-chips" }, motionBtns.map((x) => x.el))),
        h(
          "div",
          { class: "lv-custom-sec" },
          h("div", { class: "lv-slider-head" }, h("span", { text: "Speed" }), speedVal),
          speedSlider,
          h("div", { class: "lv-speed-scale", "aria-hidden": "true" }, h("span", { text: "Slow" }), h("span", { text: "Fast" }))
        )
      );

      nodes.push(this._group("", h("div", { class: "lv-group-card lv-custom-card" }, toggleBtn, body)));
      const customCtrls = [
        toggleBtn,
        stopPicker,
        speedSlider,
        ...palBtns.map((p) => p.el),
        ...motionBtns.map((x) => x.el),
      ];
      all.push(...customCtrls);

      let stopBtns = [];
      updateCustom = (mm, usable) => {
        const spec = mm.nlCustom;
        const colors = spec.colors;
        const idx = clamp(this._customSelectedIdx, 0, colors.length - 1);
        this._customSelectedIdx = idx;

        const motionLabel = CUSTOM_NIGHT_LIGHT_MOTIONS.find((x) => x.key === spec.motion)?.label || "Blend";
        const countLabel = `${colors.length} ${colors.length === 1 ? "colour" : "colours"}`;
        setText(toggleSub, `${motionLabel} · ${countLabel}`);
        togglePill.style.background = colors.length > 1 ? `linear-gradient(90deg, ${colors.join(", ")})` : colors[0];

        preview.dataset.motion = spec.motion;
        preview.dataset.multi = String(colors.length > 1);
        preview.style.setProperty("--lv-custom-dur", `${customDurationSec(spec.motion, spec.speed)}s`);
        preview.style.setProperty("--lv-custom-steps", String(Math.max(2, colors.length)));
        previewFill.style.backgroundImage = colors.length > 1 ? customPreviewGradient(colors, spec.motion === "step") : "none";
        previewFill.style.backgroundColor = colors.length === 1 ? colors[0] : "transparent";
        setAttr(preview, "aria-label", `Custom effect preview: ${motionLabel}, ${countLabel}`);

        const colorsKey = colors.join(",");
        palBtns.forEach(({ key, el }) => setAttr(el, "aria-pressed", key === colorsKey));
        motionBtns.forEach(({ mo, el }) => setAttr(el, "aria-pressed", mo.key === spec.motion));

        setText(stopsCount, `${colors.length} / 8`);
        if (stopBtns.length !== colors.length) {
          stopBtns = colors.map((_, i) =>
            h("button", {
              type: "button",
              class: "lv-swatch-btn lv-stop-btn",
              "aria-pressed": "false",
              "data-stop-index": String(i),
              onclick: () => {
                if (this._customSelectedIdx === i) {
                  stopPicker.click();
                } else {
                  this._customSelectedIdx = i;
                  const cur = this._lastModel || mm;
                  updateCustom(cur, cur.online && cur.nlUsable);
                }
              },
            })
          );
          stopsList.replaceChildren(...stopBtns);
        }
        stopBtns.forEach((btn, i) => {
          const hex = colors[i];
          btn.style.background = hex;
          btn.disabled = !usable;
          setAttr(btn, "aria-pressed", i === idx);
          setAttr(btn, "aria-label", `Colour stop ${i + 1} (${hex})`);
          btn.title = i === idx ? `Selected (${hex}) — tap to edit` : `Select colour ${i + 1} (${hex})`;
        });
        if (this.shadowRoot.activeElement !== stopPicker) stopPicker.value = colors[idx];
        addStopBtn.disabled = !usable || colors.length >= 8;
        remStopBtn.disabled = !usable || colors.length <= 1;

        if (!this._dragging) {
          speedSlider.value = String(spec.speed);
          speedFill();
          speedVal.textContent = `${spec.speed}%`;
        }
      };
    }

    return {
      title: "Night light",
      nodes,
      sig: this._sheetSig("night", m),
      update: (mm) => {
        const usable = mm.online && mm.nlUsable;
        all.forEach((el) => (el.disabled = !usable));
        setAttr(row.sw, "aria-checked", mm.nlOn);
        const steady = effectKind(mm.nlEffect) === "steady";
        const sub = mm.nlOn ? (steady ? `${mm.nlBriPct}% brightness` : sentenceCase(mm.nlEffect)) : usable ? "Off" : "Unavailable";
        row.sub.hidden = false;
        setText(row.sub, sub);
        if (!this._dragging) {
          slider.value = String(clamp(mm.nlBriPct || 1, 1, 100));
          fill();
          bval.textContent = mm.nlOn ? `${slider.value}%` : "Off";
        }
        const cur = (mm.nlEffect || "none").toLowerCase();
        sceneBtns.forEach(({ scene, el }) => {
          const on = mm.nlOn && (scene.effect ? cur === scene.effect.toLowerCase() : steady && scene.rgb && hexOf(scene.rgb) === mm.nlHex.toLowerCase() && Math.abs(mm.nlBriPct - scene.pct) <= 2);
          setAttr(el, "aria-pressed", Boolean(on));
        });
        effBtns.forEach(({ eff, el }) => setAttr(el, "aria-pressed", mm.nlOn && cur === eff.toLowerCase()));
        swBtns.forEach(({ p, el }) => setAttr(el, "aria-pressed", Boolean(mm.nlOn && steady && p.hex.toLowerCase() === mm.nlHex.toLowerCase())));
        if (this.shadowRoot.activeElement !== picker) picker.value = mm.nlHex.length === 7 ? mm.nlHex : "#f97316";
        if (updateCustom) updateCustom(mm, usable);
      },
    };
  }

  _timerSheet(m) {
    const t = m.timer;
    const read = h("div", { class: "lv-timer-read" });
    const sub = h("small");
    read.append(document.createTextNode(""), sub);
    const readText = read.firstChild;
    const durations = [
      [0, "Off"],
      [30, "30 min"],
      [60, "1 h"],
      [120, "2 h"],
      [240, "4 h"],
      [480, "8 h"],
    ].filter(([v]) => !t || v <= t.max);
    const chips = durations.map(([v, label]) => ({ v, el: h("button", { type: "button", class: "lv-chip", "aria-pressed": "false", onclick: () => this._applyTimer(v), text: label }) }));
    const dec = h("button", { type: "button", class: "lv-step-btn", "aria-label": `Take ${t?.step || 15} minutes off`, html: icon("minus", 20) });
    const inc = h("button", { type: "button", class: "lv-step-btn", "aria-label": `Add ${t?.step || 15} minutes`, html: icon("plus", 20) });
    const val = h("span", { class: "lv-stepper-val", "aria-live": "polite", "aria-atomic": "true", text: "Off" });
    dec.addEventListener("click", () => this._applyTimer((this._lastModel?.timer?.minutes || 0) - (t?.step || 15)));
    inc.addEventListener("click", () => this._applyTimer((this._lastModel?.timer?.minutes || 0) + (t?.step || 15)));
    const nodes = [
      this._group("", h("div", { class: "lv-group-card" }, h("div", { class: "lv-field" }, read))),
      this._group("Turn off after", h("div", { class: "lv-chips" }, chips.map((c) => c.el))),
      this._group("Fine tune", h("div", { class: "lv-timer-step" }, dec, val, inc)),
      h("p", { class: "lv-note", text: "The heater counts this down itself and turns off when it reaches zero." }),
    ];
    const ctrls = [dec, inc, ...chips.map((c) => c.el)];
    return {
      title: "Timer",
      nodes,
      sig: this._sheetSig("timer", m),
      update: (mm) => {
        const tt = mm.timer;
        const cur = tt?.minutes || 0;
        const usable = Boolean(tt?.usable) && mm.online;
        ctrls.forEach((el) => (el.disabled = !usable));
        if (tt) {
          dec.disabled = !usable || cur <= tt.min;
          inc.disabled = !usable || cur >= tt.max;
        }
        readText.textContent = cur > 0 ? `Turns off in ${shortDuration(cur)}` : "No timer set";
        setText(sub, cur > 0 ? "Counting down on the heater" : "The heater stays on until you turn it off");
        setText(val, cur > 0 ? shortDuration(cur) : "Off");
        chips.forEach(({ v, el }) => setAttr(el, "aria-pressed", v === cur));
      },
    };
  }

  _gearSheet(m) {
    const has = (r) => Boolean(this._map[r]);
    const nodes = [];
    const upd = [];

    // Heater settings
    const settings = [];
    if (m.displaySleep) {
      const r = this._switchRow("Night mode", "Lights on the heater off, except the red power light. Any button on it ends this.", () => {
        const cur = this._lastModel?.displaySleep;
        if (!cur) return;
        const next = !this._swOn(cur, "sw:display");
        this._setPending("sw:display", next, 4000);
        this._call("switch", next ? "turn_on" : "turn_off", { entity_id: cur.entity_id });
        upd.forEach((f) => f(this._lastModel));
      });
      settings.push(r.row);
      upd.push((mm) => {
        if (!mm.displaySleep) return;
        r.sw.disabled = !isUsableState(mm.displaySleep);
        setAttr(r.sw, "aria-checked", this._swOn(mm.displaySleep, "sw:display"));
      });
    }
    if (m.autoStop) {
      const r = this._switchRow("Auto-stop at target", "The heater stops itself when the room reaches its target", () => {
        const cur = this._lastModel?.autoStop;
        if (!cur) return;
        const next = !this._swOn(cur, "sw:autostop");
        this._setPending("sw:autostop", next, 4000);
        this._call("switch", next ? "turn_on" : "turn_off", { entity_id: cur.entity_id });
        upd.forEach((f) => f(this._lastModel));
      });
      settings.push(r.row);
      upd.push((mm) => {
        if (!mm.autoStop) return;
        r.sw.disabled = !isUsableState(mm.autoStop);
        setAttr(r.sw, "aria-checked", this._swOn(mm.autoStop, "sw:autostop"));
      });
    }
    if (m.hasClimate) {
      const sel = h("select", { class: "lv-select", "aria-label": "Room temperature sensor" });
      sel.addEventListener("change", () => this._room.save(sel.value));
      const note = h("p", { class: "lv-note" });
      settings.push(h("div", { class: "lv-field" }, h("span", { class: "lv-srow-name", text: "Room sensor" }), sel, note));
      upd.push(() => {
        const text = this._room.paint(sel, this._hass, this._map.deviceId, false);
        setText(note, text);
        note.dataset.tone = this._room.error ? "fault" : "";
      });
    }
    if (settings.length) nodes.push(this._group("Heater", h("div", { class: "lv-group-card" }, settings)));

    // Limits of the thermostat link
    if (m.link) {
      const cfg = m.link.cfg;
      const items = [];
      if (cfg.dailyLimit) items.push(["Daily limit", `${fmtHours(cfg.dailyLimit)} h`]);
      if (cfg.maxRun) items.push(["Longest run", `${fmtHours(cfg.maxRun)} h`]);
      if (cfg.holdOff) items.push(["Off returns to Auto after", `${fmtHours(cfg.holdOff)} h`]);
      if (cfg.band !== null) items.push(["Stops above target by", `${fmtHours(cfg.band)}°`]);
      if (items.length) {
        const rr = items.map(([n, v]) => {
          const r = this._valueRow(n);
          r.set(v);
          return r.row;
        });
        nodes.push(this._group("Thermostat limits", h("div", { class: "lv-group-card" }, rr), h("p", { class: "lv-note", text: "Set in the card's settings. Your automation enforces them." })));
      }
    }

    // Safety
    const safety = [];
    for (const s of SAFETY_ROWS) {
      if (!has(s.role)) continue;
      const r = this._valueRow(s.name);
      safety.push(r.row);
      upd.push(() => {
        const st = this._state(s.role);
        if (!st || !isUsableState(st)) r.set("Unknown", "muted");
        else if (st.state === "on") r.set(s.bad, "fault");
        else r.set("Normal");
      });
    }
    if (has("autoShutdown24h")) {
      const r = this._valueRow("24-hour auto-shutdown");
      safety.push(r.row);
      upd.push(() => {
        const st = this._state("autoShutdown24h");
        if (!st || !isUsableState(st)) r.set("Unknown", "muted");
        else if (st.state === "on") r.set("Heater stopped", "amber");
        else r.set("Not triggered");
      });
    }
    if (m.cutoffRemaining) {
      const r = this._valueRow("Time to 24-hour cutoff");
      safety.push(r.row);
      upd.push((mm) => {
        const c = mm.cutoffRemaining;
        if (!c || !isUsableState(c)) r.set("Unknown", "muted");
        else r.set(shortDuration(minutesOf(c.state, c.attributes?.unit_of_measurement)));
      });
    }
    if (safety.length) nodes.push(this._group("Safety checks", h("div", { class: "lv-group-card" }, safety)));

    // Connection
    const conn = [];
    const link = this._valueRow("Heater link");
    conn.push(link.row);
    upd.push((mm) => link.set(mm.online ? "Connected" : "Offline", mm.online ? "" : "fault"));
    if (has("displayActive")) {
      const r = this._valueRow("Display panel");
      conn.push(r.row);
      upd.push(() => {
        const st = this._state("displayActive");
        r.set(!st || !isUsableState(st) ? "Unknown" : st.state === "on" ? "Awake" : "Asleep", !st || !isUsableState(st) ? "muted" : "");
      });
    }
    if (m.firmware) {
      const r = this._valueRow("Firmware");
      conn.push(r.row);
      upd.push((mm) => r.set(mm.firmware && isUsableState(mm.firmware) ? String(mm.firmware.state) : "Unknown", mm.firmware && isUsableState(mm.firmware) ? "" : "muted"));
    }
    nodes.push(this._group("Connection", h("div", { class: "lv-group-card" }, conn)));

    return {
      title: "Settings",
      nodes,
      sig: this._sheetSig("gear", m),
      update: (mm) => {
        if (!mm) return;
        this._room.sync(this._hass, mm.climate?.entity_id || "");
        upd.forEach((f) => f(mm));
      },
    };
  }

  // -------------------------------------------------------------------------------------------- render
  _paintSeg(bar, thumb, btns, selected, tone, opts) {
    const idx = btns.findIndex((b) => b === selected);
    thumb.dataset.hidden = String(idx < 0);
    if (idx >= 0) thumb.style.setProperty("--i", String(idx));
    thumb.dataset.tone = tone;
    bar.dataset.dim = String(Boolean(opts?.dim));
    let tabbable = selected && !selected.disabled ? selected : btns.find((b) => !b.disabled);
    btns.forEach((b) => {
      setAttr(b, "aria-checked", b === selected);
      setAttr(b, "tabindex", b === tabbable ? "0" : "-1");
    });
  }

  _render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    this._buildDom();

    // Find the heater's entities again only when entities came or went (not on every state change). Home
    // Assistant sets hass many times a second and counting every entity in the house is not free, so with
    // the registry unchanged and the heater present the count is taken at most once a second.
    const states = hass.states || {};
    const now = Date.now();
    if (this._mapKey === null || this._entitiesRef !== hass.entities || !states[this._map.primary] || now - this._countedAt >= 1000) {
      this._countedAt = now;
      const key = String(Object.keys(states).length);
      if (this._mapKey !== key || this._entitiesRef !== hass.entities) {
        this._mapKey = key;
        this._entitiesRef = hass.entities;
        const primary = pickPrimary(hass, this._config);
        this._map = resolveHeaterEntities(hass, this._config, primary);
      }
    }

    // Nothing the card shows changed? Leave the DOM alone (keeps focus, drags and animations intact).
    const ids = Object.values(this._map).filter((v) => typeof v === "string");
    if (this._th) {
      ids.push(this._th.mode, this._th.target);
      if (this._th.onToday) ids.push(this._th.onToday);
    }
    const eids = ids.filter((v) => states[v] !== undefined);
    const refs = eids.map((eid) => states[eid]);
    const dark = Boolean(hass.themes?.darkMode);
    const unit = hass.config?.unit_system?.temperature || "";
    const eidKey = eids.join("|");
    const customSvcKey = resolveCustomNightLightService(hass, this._map).key;
    if (
      !force &&
      this._refs &&
      this._refEids === eidKey &&
      this._dark === dark &&
      this._unit === unit &&
      this._customSvcKey === customSvcKey &&
      this._refs.length === refs.length &&
      refs.every((r, i) => r === this._refs[i])
    ) {
      return;
    }
    this._refs = refs;
    this._refEids = eidKey;
    this._dark = dark;
    this._unit = unit;
    this._customSvcKey = customSvcKey;

    const m = this._collectModel();
    this._lastModel = m;
    this._paint(m, dark);
    this._painted = true;

    // Keep an open sheet live, but never rebuild it under a finger or an open colour picker.
    const e = this._els;
    if (this._sheet && e.dialog.open) {
      if (this._sheetSig(this._sheet.kind, m) !== this._sheet.sig) {
        if (!this._dragging) this._mountSheet(this._sheet.kind, m);
      } else {
        this._sheet.update(m);
      }
    }
  }

  _paint(m, dark) {
    const e = this._els;
    const link = m.link;
    this.setAttribute("data-theme", dark ? "dark" : "light");

    // Finish styling (default: pearl-white Govee H7131)
    const isBlack = this._config.finish === "black";
    e.shellBody.setAttribute("fill", isBlack ? "url(#lv-shell-black)" : "url(#lv-shell-white)");
    e.shellRim.setAttribute("stroke", isBlack ? "rgba(255,255,255,0.16)" : dark ? "rgba(255,255,255,0.68)" : "rgba(15,23,42,0.16)");
    e.bevelLeft.setAttribute("opacity", isBlack ? "0.10" : "0.34");
    e.bevelRight.setAttribute("opacity", isBlack ? "0.28" : "0.16");
    e.basePlate.setAttribute("fill", isBlack ? "url(#lv-base-black)" : "url(#lv-base-white)");
    e.basePlate.setAttribute("stroke", isBlack ? "rgba(255,255,255,0.16)" : "rgba(15,23,42,0.16)");

    e.controls.hidden = m.empty;
    e.empty.hidden = !m.empty;
    e.gear.hidden = m.empty;
    e.read.hidden = m.empty;

    // Hero
    e.hero.dataset.activity = m.activity;
    e.hero.dataset.swing = m.powerOn && m.swingOn ? "on" : "off";
    e.hero.dataset.fault = String(m.faults.length > 0 && m.online);
    e.hero.style.setProperty("--lv-heat", m.activity === "heating" ? String(m.coreIntensity) : m.activity === "holding" ? "0.2" : "0");
    e.coreGroup.setAttribute("opacity", m.coreIntensity.toFixed(2));
    e.fanShimmer.setAttribute("opacity", m.activity === "fan" ? "0.92" : "0");
    this._applyRingVisuals(m);

    // Control panel on the drawing: live seven-segment readout, level marks and status dots
    const shown = m.displayValue === null ? "" : String(clamp(Math.round(m.displayValue), -99, 999));
    const cells = shown.padStart(3, " ");
    e.segGroup.setAttribute("transform", shown.length <= 2 ? "translate(-5.5 0)" : "translate(0 0)");
    e.segs.forEach((s) => {
      const lit = SEG_MAP[cells[Number(s.dataset.d)]];
      s.dataset.on = String(Boolean(lit && lit.includes(s.dataset.s)));
    });
    e.marks.forEach((mk) => {
      mk.dataset.on = String(m.displayLit && mk.dataset.mk === m.activeMode);
    });
    e.ledLink.setAttribute("fill", !m.online ? "#f87171" : m.displayLit ? "#34d399" : "#334155");
    e.ledSwing.setAttribute("fill", m.displayLit && m.swingOn ? "#f8fafc" : "#334155");
    e.ledLock.setAttribute("fill", m.displayLit && m.childLockOn ? "#f59e0b" : "#334155");

    // Room numeral and caption
    const roomShown = m.online && m.roomTemp !== null;
    const roomText = roomShown ? m.roomTemp.toFixed(m.isCelsius ? 1 : 0) : "--";
    if (setText(e.roomNum, roomText) && this._painted && roomShown) this._tick(e.roomNum);
    const roomWord = m.roomSource === "room" ? "Room now" : "At the heater";
    const target = m.targetTemp;
    const heatingTo =
      m.activity === "heating" && target !== null && m.online
        ? `, heating to ${this._formatTemp(target, m.tempStep)}°`
        : "";
    setText(e.roomCap, m.online ? `${roomWord}${heatingTo}` : "Heater offline");
    setAttr(
      e.read,
      "aria-label",
      roomShown ? `${roomWord} ${roomText} ${m.unit}. Show history` : "Room temperature unavailable"
    );

    // Banner: faults first, then notices, then offline
    let ban = null;
    if (m.online && m.faults.length) {
      ban = {
        tone: "fault",
        main: m.faults[0],
        sub: m.faults.length > 1 ? `Plus ${m.faults.length - 1} more, see settings` : "Heating is blocked until it clears",
      };
    } else if (m.online && m.notices.length) {
      ban = { tone: "notice", main: m.notices[0], sub: "Turn it on again to keep heating" };
    } else if (!m.online && !m.empty) {
      ban = { tone: "offline", main: "Heater offline", sub: "Can't reach it. Controls are paused" };
    }
    e.banner.hidden = !ban;
    e.hero.dataset.banner = String(Boolean(ban));
    if (ban) {
      e.banner.dataset.tone = ban.tone;
      setText(e.bannerMain, ban.main);
      setText(e.bannerSub, ban.sub);
      e.bannerSub.hidden = !ban.sub;
    }

    // Title and status
    setText(e.title, m.name);
    const st = m.status;
    if (e.dot.dataset.tone !== st.tone) {
      e.dot.dataset.tone = st.tone;
      if (this._painted) {
        e.dot.dataset.pulse = "0";
        void e.dot.offsetWidth;
        e.dot.dataset.pulse = "1";
      }
    }
    setText(e.status, st.text);

    // Run mode (linked) or the plain power row
    const linked = Boolean(link);
    e.run.hidden = !linked;
    e.power.hidden = linked || m.empty;
    if (linked) {
      const runOn = link.ok ? link.runMode : "";
      e.runBtns.forEach((b) => {
        const k = b.dataset.run;
        const label = RUN_MODES.find((x) => x.toLowerCase() === k);
        b.disabled = !link.ok || !link.optionsOk[label] || (label === "On" && (m.inhibited || !m.online));
      });
      const sel = e.runBtns.find((b) => b.dataset.run === runOn.toLowerCase());
      this._paintSeg(e.run, e.runThumb, e.runBtns, sel, runOn === "Off" ? "neutral" : "ember", { dim: !link.ok });
      e.run.style.setProperty("--n", "3");
    } else {
      // The switch shows what was last asked for, so the next tap undoes what the user sees.
      const on = m.powerWanted;
      e.power.dataset.on = String(on);
      setAttr(e.powerSw, "aria-checked", on);
      e.powerSw.disabled = !m.online || m.empty || (!on && m.inhibited);
      setText(
        e.powerSub,
        m.cooldown && !on
          ? "Cooling down"
          : !on
            ? "Off"
            : m.activity === "fan"
              ? "Fan only"
              : m.activity === "holding"
                ? "Holding"
                : "Heating"
      );
      e.powerSw.title = on ? "Turn off" : m.inhibited ? "Blocked by a safety fault" : "Turn on";
    }

    // Keep-room-at stepper
    const canStep = linked ? link.ok && m.online && !m.inhibited : m.online && m.hasClimate && m.activeMode !== "fan" && !m.inhibited;
    e.temp.hidden = linked ? false : !m.hasClimate;
    setText(e.tempName, linked ? "Keep room at" : "Target");
    let sub;
    const fmt = (v) => `${this._formatTemp(v, m.tempStep)}°`;
    if (linked) {
      if (!link.ok) sub = "Thermostat unavailable";
      else if (link.runMode === "Auto" && m.targetTemp !== null) {
        const band = link.cfg.band;
        sub = band ? `Holds ${fmt(m.targetTemp)} to ${fmt(m.targetTemp + band)}` : `Holds ${fmt(m.targetTemp)}`;
      } else sub = "Used in Auto";
    } else {
      sub = m.activeMode === "fan" ? "Fan only, no heat" : m.activity === "holding" ? "Holding" : "The heater heats up to this";
    }
    setText(e.tempSub, sub);
    const stepText = m.online && m.targetTemp !== null && (linked ? link.ok : m.activeMode !== "fan") ? fmt(m.targetTemp) : m.activeMode === "fan" && !linked ? "Fan" : "--°";
    if (setText(e.stepVal, stepText) && this._painted && stepText.includes("°")) this._tick(e.stepVal);
    e.temp.dataset.dim = String(linked ? link.runMode !== "Auto" : !m.powerOn || m.activeMode === "fan" || !m.online);
    e.stepDown.disabled = !canStep || (m.targetTemp !== null && m.targetTemp <= m.minTemp);
    e.stepUp.disabled = !canStep || (m.targetTemp !== null && m.targetTemp >= m.maxTemp);

    // Heat level
    e.levelWrap.hidden = !m.hasClimate;
    const levelInert = linked && !m.powerOn;
    e.levelBtns.forEach((b) => {
      const k = b.dataset.mode;
      b.disabled = !m.online || !m.hasClimate || (m.inhibited && k !== "fan") || levelInert;
    });
    const levelSel = e.levelBtns.find((b) => b.dataset.mode === m.levelKey);
    this._paintSeg(e.level, e.levelThumb, e.levelBtns, levelSel, m.powerOn && m.activeMode !== "fan" ? "ember" : "neutral", {
      dim: levelInert || !m.online,
    });
    e.level.style.setProperty("--n", "5");

    // On today
    const limit = link?.cfg.dailyLimit ?? null;
    const hrs = link?.todayHours ?? null;
    e.today.hidden = !(link && hrs !== null);
    if (link && hrs !== null) {
      const full = limit !== null && hrs >= limit;
      setText(e.todayVal, limit ? `${fmtHours(hrs)} of ${fmtHours(limit)} h` : `${fmtHours(hrs)} h`);
      e.bar.hidden = !limit;
      if (limit) {
        const p = clamp(hrs / limit, 0, 1);
        e.barFill.style.setProperty("--p", p.toFixed(3));
        setAttr(e.bar, "aria-valuenow", Math.round(p * 100));
      }
      e.today.dataset.full = String(full);
      e.todayWarn.hidden = !full;
      setText(e.todayWarn, "Daily limit reached. Auto stays off until midnight.");
    }

    // Tiles
    const tile = (el, visible, on, stateText, disabled) => {
      el.hidden = !visible;
      el.dataset.on = String(Boolean(on));
      const mainBtn = el.querySelector(".lv-tile-main");
      mainBtn.disabled = Boolean(disabled);
      if (mainBtn.hasAttribute("aria-pressed")) setAttr(mainBtn, "aria-pressed", Boolean(on));
      setText(el.querySelector(".lv-tile-state-text"), stateText);
    };
    tile(e.tSwing, m.hasSwing, m.swingOn, m.swingOn ? "On" : "Off", !m.online);
    const nlState = !m.nlUsable ? "Unavailable" : m.nlOn ? (effectKind(m.nlEffect) !== "steady" ? sentenceCase(m.nlEffect) : `On · ${m.nlBriPct}%`) : "Off";
    tile(e.tNl, m.hasNightLight, m.nlOn, nlState, !m.online || !m.nlUsable);
    const dotEl = e.tNl.querySelector(".lv-swatch-dot");
    dotEl.hidden = !m.nlOn;
    dotEl.style.background = m.nlHex;
    e.tNl.querySelector(".lv-tile-chev").disabled = !m.online || !m.nlUsable;
    tile(e.tLock, m.hasChildLock, m.childLockOn, m.childLockOn ? "On" : "Off", !m.online);
    const tm = m.timer;
    tile(e.tTimer, Boolean(tm), tm && tm.minutes > 0, tm && tm.minutes > 0 ? `${shortDuration(tm.minutes)} left` : "Off", !m.online || !tm?.usable);
    const nTiles = [e.tSwing, e.tNl, e.tLock, e.tTimer].filter((t) => !t.hidden).length;
    e.tiles.hidden = nTiles === 0;
    e.tiles.dataset.n = String(nTiles);
  }

  _tick(el) {
    el.classList.remove("lv-tick");
    void el.offsetWidth;
    el.classList.add("lv-tick");
  }
}

class LibreveeHeaterCardEditor extends HTMLElement {
  constructor() {
    super();
    this._config = { finish: "white" };
    this._hass = null;
    this._built = false;
    // Thermostat fields are kept here while half-filled; the card only gets `thermostat:` once
    // both the run mode and the target are chosen (the card rejects a half-set link).
    this._draft = {};
    this._room = new RoomSensorCtl(() => this._render());
  }

  setConfig(config) {
    this._config = { finish: "white", ...(config || {}) };
    const t = this._config.thermostat;
    if (t && typeof t === "object") this._draft = { ...t };
    else if (!this._draft.mode && !this._draft.target) this._draft = {};
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _emit(next) {
    this._config = next;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: next }, bubbles: true, composed: true }));
  }

  _emitThermostat() {
    const next = { ...this._config };
    const d = this._draft;
    const t = {};
    for (const k of THERMOSTAT_KEYS) {
      const v = d[k];
      if (v !== undefined && v !== null && v !== "") t[k] = v;
    }
    if (t.mode && t.target) next.thermostat = t;
    else delete next.thermostat;
    this._emit(next);
    this._render();
  }

  _build() {
    if (this._built) return;
    this._built = true;

    const inputStyle =
      "box-sizing:border-box;width:100%;min-height:44px;padding:8px 10px;border-radius:8px;border:1px solid var(--divider-color,rgba(148,163,184,0.3));background:var(--card-background-color,transparent);color:var(--primary-text-color);font:inherit;font-size:13.5px;";
    const field = (label, control) =>
      `<label style="display:flex;flex-direction:column;gap:5px;font-size:13px;"><span style="font-weight:500;">${label}</span>${control}</label>`;
    const numField = (key, label, hint) =>
      field(label, `<input data-th-num="${key}" type="number" min="0" step="any" inputmode="decimal" placeholder="${hint}" style="${inputStyle}" />`);

    this.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:14px;padding:8px 0;">
        ${field("Heater entity (climate or power switch)", `<select data-k="entity" style="${inputStyle}"></select>`)}
        ${field("Name (optional)", `<input data-k="name" type="text" placeholder="Auto from entity" style="${inputStyle}" />`)}
        ${field(
          "Heater finish",
          `<select data-k="finish" style="${inputStyle}"><option value="white">White (Govee H7131 pearl)</option><option value="black">Black (charcoal)</option></select>`
        )}
        <label style="display:flex;flex-direction:column;gap:5px;font-size:13px;">
          <span style="font-weight:500;">Room temperature sensor</span>
          <select data-room style="${inputStyle}"></select>
          <span data-room-note style="font-size:12px;line-height:1.4;color:var(--secondary-text-color);"></span>
        </label>

        <details data-thermostat style="border:1px solid var(--divider-color,rgba(148,163,184,0.25));border-radius:10px;padding:10px 12px;">
          <summary style="cursor:pointer;font-size:13px;font-weight:500;">Thermostat link (optional)</summary>
          <div style="display:flex;flex-direction:column;gap:12px;margin-top:12px;">
            <span style="font-size:12px;line-height:1.4;color:var(--secondary-text-color);">
              Add the helpers your heater thermostat automation uses. The card then shows Auto, On and Off, and one
              "Keep room at" target. Pick both the run mode and the target to turn it on.
            </span>
            ${field("Run mode (input_select with Auto, On, Off)", `<select data-th="mode" style="${inputStyle}"></select>`)}
            ${field("Target temperature (input_number)", `<select data-th="target" style="${inputStyle}"></select>`)}
            ${field("Hours on today (optional sensor)", `<select data-th="on_today" style="${inputStyle}"></select>`)}
            ${numField("daily_limit_hours", "Daily limit, hours (optional)", "12")}
            ${numField("max_run_hours", "Longest run in On, hours (optional)", "3")}
            ${numField("hold_off_hours", "Off returns to Auto after, hours (optional)", "8")}
            ${numField("band", "Stops above target by, degrees (optional)", "1")}
          </div>
        </details>

        <details style="border:1px solid var(--divider-color,rgba(148,163,184,0.25));border-radius:10px;padding:10px 12px;">
          <summary style="cursor:pointer;font-size:13px;font-weight:500;color:var(--secondary-text-color);">
            Advanced entity overrides (optional)
          </summary>
          <div class="lv-ed-overrides" style="display:flex;flex-direction:column;gap:10px;margin-top:12px;">
            ${OVERRIDE_FIELDS.map(
              (f) => `
                <label style="display:flex;flex-direction:column;gap:4px;font-size:12.5px;">
                  <span>${escapeHtml(f.label)}</span>
                  <input data-override="${f.configKey}" list="lv-list-${f.configKey}" type="text" placeholder="Auto-discovered" style="${inputStyle}" />
                  <datalist id="lv-list-${f.configKey}"></datalist>
                </label>
              `
            ).join("")}
          </div>
        </details>
      </div>
    `;

    this.querySelectorAll("[data-k]").forEach((el) => {
      el.addEventListener("change", () => {
        const next = { ...this._config };
        const k = el.dataset.k;
        const v = el.value.trim();
        if (v) next[k] = v;
        else delete next[k];
        this._emit(next);
      });
    });

    this.querySelectorAll("[data-override]").forEach((el) => {
      el.addEventListener("change", () => {
        const next = { ...this._config };
        const entities = { ...(next.entities || {}) };
        const ok = el.dataset.override;
        const v = el.value.trim();
        if (v) entities[ok] = v;
        else delete entities[ok];
        if (Object.keys(entities).length > 0) next.entities = entities;
        else delete next.entities;
        this._emit(next);
      });
    });

    this.querySelector("[data-room]").addEventListener("change", (ev) => this._room.save(ev.target.value));

    this.querySelectorAll("[data-th]").forEach((el) => {
      el.addEventListener("change", () => {
        this._draft = { ...this._draft, [el.dataset.th]: el.value };
        this._emitThermostat();
      });
    });
    this.querySelectorAll("[data-th-num]").forEach((el) => {
      el.addEventListener("change", () => {
        const v = el.value.trim();
        this._draft = { ...this._draft, [el.dataset.thNum]: v === "" ? "" : Number(v) };
        this._emitThermostat();
      });
    });
  }

  _render() {
    this._build();

    const states = this._hass?.states || {};
    const allIds = Object.keys(states).sort();
    const label = (eid) => states[eid]?.attributes?.friendly_name || eid;

    const entitySel = this.querySelector('[data-k="entity"]');
    const primaryCandidates = allIds.filter(
      (eid) => eid.startsWith("climate.") || (eid.startsWith("switch.") && /heater|h7131|govee|librevee/i.test(eid))
    );
    const currentEntity = this._config?.entity || "";
    const options = ["", ...primaryCandidates];
    if (currentEntity && !options.includes(currentEntity)) options.push(currentEntity);

    const fillSelect = (sel, opts, emptyLabel, value) => {
      const sig = opts.join("|");
      if (sel.dataset.sig !== sig) {
        sel.dataset.sig = sig;
        sel.innerHTML = opts
          .map((eid) =>
            eid
              ? `<option value="${escapeHtml(eid)}">${escapeHtml(label(eid) === eid ? eid : `${label(eid)} (${eid})`)}</option>`
              : `<option value="">${escapeHtml(emptyLabel)}</option>`
          )
          .join("");
      }
      sel.value = value;
    };
    fillSelect(entitySel, options, "Auto-detect heater", currentEntity);

    const nameInp = this.querySelector('[data-k="name"]');
    // The editor sits inside Home Assistant's shadow roots, where the document only sees the outermost host.
    const focused = this.getRootNode().activeElement;
    if (focused !== nameInp) nameInp.value = this._config?.name || "";
    this.querySelector('[data-k="finish"]').value = this._config?.finish || "white";

    // Room sensor (a heater setting, saved right away)
    const hass = this._hass;
    if (hass) {
      const map = resolveHeaterEntities(hass, this._config, pickPrimary(hass, this._config));
      this._room.sync(hass, map.climate || "");
      const sel = this.querySelector("[data-room]");
      const note = this.querySelector("[data-room-note]");
      note.textContent = this._room.paint(sel, hass, map.deviceId, true);
    }

    // Thermostat link
    const d = this._draft;
    const ofDomain = (domains, extra) => {
      const list = allIds.filter((eid) => domains.some((p) => eid.startsWith(`${p}.`)));
      const out = ["", ...list];
      if (extra && !out.includes(extra)) out.push(extra);
      return out;
    };
    fillSelect(this.querySelector('[data-th="mode"]'), ofDomain(["input_select"], d.mode), "None", d.mode || "");
    fillSelect(this.querySelector('[data-th="target"]'), ofDomain(["input_number"], d.target), "None", d.target || "");
    fillSelect(this.querySelector('[data-th="on_today"]'), ofDomain(["sensor", "input_number"], d.on_today), "None", d.on_today || "");
    this.querySelectorAll("[data-th-num]").forEach((el) => {
      if (focused === el) return;
      const v = d[el.dataset.thNum];
      el.value = v === undefined || v === null ? "" : String(v);
    });
    const th = this.querySelector("[data-thermostat]");
    if (!th.dataset.touched && (this._config.thermostat || d.mode || d.target)) th.open = true;

    for (const f of OVERRIDE_FIELDS) {
      const inp = this.querySelector(`[data-override="${f.configKey}"]`);
      if (inp && focused !== inp) inp.value = this._config?.entities?.[f.configKey] || "";
      const dl = this.querySelector(`#lv-list-${f.configKey}`);
      if (dl && !dl.dataset.filled && allIds.length > 0) {
        dl.dataset.filled = "1";
        const matches = allIds.filter((eid) => f.domains.some((dom) => eid.startsWith(`${dom}.`)));
        dl.innerHTML = matches.map((eid) => `<option value="${escapeHtml(eid)}"></option>`).join("");
      }
    }
  }
}

if (!customElements.get("librevee-heater-card")) {
  customElements.define("librevee-heater-card", LibreveeHeaterCard);
}
if (!customElements.get("librevee-heater-card-editor")) {
  customElements.define("librevee-heater-card-editor", LibreveeHeaterCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "librevee-heater-card")) {
  window.customCards.push({
    type: "librevee-heater-card",
    name: "Librevee Heater Card",
    preview: true,
    description: "Local Govee space heater control card for Librevee and ESPHome",
    documentationURL: "https://github.com/nphil/librevee",
  });
}

console.info(
  `%c LIBREVEE-HEATER-CARD %c v${CARD_VERSION} `,
  "color:#fff;background:#ea580c;font-weight:700;padding:2px 6px;border-radius:4px 0 0 4px;",
  "color:#f8fafc;background:#192434;font-weight:600;padding:2px 6px;border-radius:0 4px 4px 0;"
);
