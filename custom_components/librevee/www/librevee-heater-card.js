/**
 * Librevee Heater Card — zero-dependency ES module for Home Assistant.
 *
 * Lucent-style local control card for the Govee H7131 space heater supporting
 * both backends seamlessly:
 *   - Librevee patched-stock local MQTT integration
 *   - ESPHome librevee_h7131 native firmware
 *
 * Features a hardware-authentic architectural SVG of the Govee H7131 tower
 * heater (pearl-white or charcoal-black finish) with live floating RGB ambient
 * light ring, PTC ceramic core glow, animated heat ribbons / airflow wisps,
 * oscillation cue, responsive @container layout (zero horizontal scroll down to
 * 320px), tactile controls, full-height mobile settings sheet, and visual editor.
 */

const CARD_VERSION = "0.3.0";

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

const STYLES = `
:host {
  display: block;
  container-type: inline-size;
  --lv-ember: #f97316;
  --lv-ember-bright: #fb923c;
  --lv-ember-soft: rgba(249, 115, 22, 0.16);
  --lv-ember-ink: #2a1203;
  --lv-neutral: color-mix(in srgb, var(--primary-text-color) 82%, transparent);
  --lv-neutral-ink: var(--primary-background-color, #111827);
  --lv-muted: color-mix(in srgb, var(--primary-text-color) 38%, transparent);
  --lv-ok: var(--success-color, #34d399);
  --lv-amber: var(--warning-color, #f59e0b);
  --lv-amber-soft: color-mix(in srgb, var(--lv-amber) 15%, transparent);
  --lv-fault: var(--error-color, #f87171);
  --lv-fault-soft: color-mix(in srgb, var(--lv-fault) 16%, transparent);
  --lv-surface: color-mix(in srgb, var(--primary-text-color) 4.5%, transparent);
  --lv-surface-hover: color-mix(in srgb, var(--primary-text-color) 8.5%, transparent);
  --lv-border: color-mix(in srgb, var(--primary-text-color) 10%, transparent);
  --lv-border-strong: color-mix(in srgb, var(--primary-text-color) 18%, transparent);
  --lv-radius: var(--ha-card-border-radius, 14px);
  --lv-ease: cubic-bezier(0.16, 1, 0.3, 1);
}

:host([data-theme="light"]) {
  --lv-ember: #c2410c;
  --lv-ember-bright: #ea580c;
  --lv-ember-soft: rgba(194, 65, 12, 0.12);
  --lv-ember-ink: #ffffff;
  --lv-surface: color-mix(in srgb, var(--primary-text-color) 3.8%, transparent);
  --lv-surface-hover: color-mix(in srgb, var(--primary-text-color) 7.5%, transparent);
  --lv-border: color-mix(in srgb, var(--primary-text-color) 11%, transparent);
}

*,
*::before,
*::after {
  box-sizing: border-box;
}

[hidden] {
  display: none !important;
}

ha-card {
  overflow: hidden;
  border-radius: var(--lv-radius);
  font-family: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, Roboto, system-ui, sans-serif));
  background: var(--ha-card-background, var(--card-background-color, #1c1c1e));
  color: var(--primary-text-color);
  max-width: 100%;
}

.lv-shell {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  padding: 16px;
  min-width: 0;
  max-width: 100%;
  overflow-x: hidden;
}

@container (max-width: 359px) {
  .lv-shell {
    padding: 12px;
    gap: 12px;
  }
}

@container (min-width: 460px) {
  .lv-shell {
    grid-template-columns: minmax(176px, 0.78fr) minmax(0, 1.22fr);
    align-items: stretch;
    gap: 18px;
    padding: 18px;
  }
}

@container (min-width: 600px) {
  .lv-shell {
    grid-template-columns: minmax(216px, 0.84fr) minmax(0, 1.16fr);
    gap: 22px;
    padding: 20px;
  }
}

/* Hardware Hero Stage */
.lv-stage {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  border-radius: 12px;
  padding: 10px 8px 6px;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  background:
    radial-gradient(
      ellipse 78% 54% at 50% 56%,
      color-mix(in srgb, var(--lv-stage-tint, var(--lv-ember)) var(--lv-stage-alpha, 0%), transparent),
      transparent 74%
    ),
    radial-gradient(
      ellipse 76% 22% at 50% 90%,
      color-mix(in srgb, var(--lv-ring-tint, var(--lv-ember)) var(--lv-ring-stage-alpha, 0%), transparent),
      transparent 74%
    ),
    var(--lv-surface);
  border: 1px solid var(--lv-border);
  transition: background 260ms ease, border-color 220ms ease;
}

.lv-stage[data-fault="true"] {
  border-color: color-mix(in srgb, var(--lv-fault) 46%, transparent);
}

.lv-svg {
  display: block;
  width: auto;
  height: 300px;
  max-width: 100%;
}

@container (min-width: 600px) {
  .lv-svg {
    width: 100%;
    height: auto;
    max-width: 200px;
  }
}

.lv-fault-badge {
  position: absolute;
  top: 10px;
  left: 10px;
  right: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 6px 10px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--lv-fault) 88%, #0f172a);
  color: #ffffff;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.2;
  z-index: 2;
}

.lv-fault-badge[data-tone="notice"] {
  background: color-mix(in srgb, var(--lv-amber) 22%, var(--ha-card-background, var(--card-background-color, #1c1c1e)));
  border: 1px solid color-mix(in srgb, var(--lv-amber) 50%, transparent);
  color: var(--primary-text-color);
}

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

.lv-stage[data-nl-effect="pulse"] .lv-ring-grp {
  animation: lv-ring-pulse 2.8s ease-in-out infinite;
}
.lv-stage[data-nl-effect="hue"] .lv-ring-grp {
  animation: lv-ring-hue 16s linear infinite;
}
.lv-stage[data-nl-effect="flicker"] .lv-ring-grp {
  animation: lv-ring-flicker 1.9s ease-in-out infinite;
}
.lv-stage[data-nl-effect="ocean"] .lv-ring-grp {
  animation: lv-ring-ocean 9s ease-in-out infinite alternate;
}
.lv-stage[data-nl-effect="sunset"] .lv-ring-grp {
  animation: lv-ring-sunset 9s ease-in-out infinite alternate;
}
.lv-stage[data-nl-effect="shimmer"] .lv-ring-grp {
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

.lv-stage[data-activity="heating"] .lv-heat-ribbons {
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

.lv-stage[data-activity="fan"] .lv-fan-wisps {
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

.lv-stage[data-swing="on"] .lv-osc-group {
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

@media (prefers-reduced-motion: reduce) {
  .lv-stage,
  .lv-stage * {
    animation: none !important;
  }
  ha-card *,
  dialog.lv-dialog * {
    transition-duration: 0.01ms !important;
  }
  .lv-power-btn:active,
  .lv-step-btn:active,
  .lv-swatch-btn:active {
    transform: none !important;
  }
}

/* Right / Controls Panel */
.lv-panel {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 13px;
  min-width: 0;
  max-width: 100%;
}

.lv-controls {
  display: flex;
  flex-direction: column;
  gap: 13px;
  min-width: 0;
}

.lv-empty {
  margin: 0;
  padding: 12px 13px;
  border-radius: 12px;
  border: 1px dashed var(--lv-border-strong);
  color: var(--secondary-text-color);
  font-size: 13.5px;
  line-height: 1.45;
}

/* Header */
.lv-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  min-width: 0;
}

.lv-title-wrap {
  min-width: 0;
  flex: 1;
}

.lv-title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.01em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lv-subtitle {
  margin: 4px 0 0;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--secondary-text-color);
  min-width: 0;
}

.lv-subtext {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lv-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
  background: var(--lv-muted);
  transition: background 200ms ease, box-shadow 200ms ease;
}

.lv-dot[data-tone="ember"] {
  background: var(--lv-ember);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--lv-ember) 24%, transparent);
}
.lv-dot[data-tone="neutral"] {
  background: var(--secondary-text-color);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--secondary-text-color) 22%, transparent);
}
.lv-dot[data-tone="amber"] {
  background: var(--lv-amber);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--lv-amber) 24%, transparent);
}
.lv-dot[data-tone="ok"] {
  background: var(--lv-ok);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--lv-ok) 22%, transparent);
}
.lv-dot[data-tone="fault"] {
  background: var(--lv-fault);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--lv-fault) 26%, transparent);
}
.lv-dot[data-tone="muted"] {
  background: var(--lv-muted);
  box-shadow: none;
}

.lv-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.lv-room-readout {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  border: none;
  background: transparent;
  color: inherit;
  font: inherit;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  justify-content: center;
  line-height: 1.1;
  cursor: pointer;
  min-height: 44px;
  padding: 2px 6px;
  border-radius: 8px;
  transition: background 140ms ease;
}

.lv-room-temp {
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--primary-text-color);
}

.lv-room-caption {
  font-size: 11px;
  color: var(--secondary-text-color);
  margin-top: 2px;
}

.lv-gear {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  border: 1px solid var(--lv-border);
  background: var(--lv-surface);
  color: var(--secondary-text-color);
  width: 40px;
  height: 40px;
  border-radius: 11px;
  display: grid;
  place-items: center;
  cursor: pointer;
  flex: none;
  transition: background 140ms ease, color 140ms ease;
}

@media (pointer: coarse) {
  .lv-gear {
    width: 44px;
    height: 44px;
  }
}

/* Primary Power + Target Temperature Bar */
.lv-primary-bar {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 10px;
  align-items: stretch;
  min-width: 0;
}

.lv-power-btn {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  border: 1px solid var(--lv-border);
  background: var(--lv-surface);
  color: var(--primary-text-color);
  min-width: 52px;
  min-height: 52px;
  padding: 0 14px;
  border-radius: 13px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  font: inherit;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background 180ms var(--lv-ease), border-color 180ms ease, color 180ms ease, transform 110ms ease;
}

.lv-power-btn[data-state="heating"] {
  background: var(--lv-ember);
  border-color: var(--lv-ember);
  color: var(--lv-ember-ink);
}

.lv-power-btn[data-state="fan"] {
  background: var(--lv-neutral);
  border-color: var(--lv-neutral);
  color: var(--lv-neutral-ink);
}

.lv-power-btn:active:not(:disabled) {
  transform: scale(0.96);
}

.lv-power-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.lv-stepper {
  display: grid;
  grid-template-columns: 44px minmax(0, 1fr) 44px;
  align-items: center;
  border-radius: 13px;
  background: var(--lv-surface);
  border: 1px solid var(--lv-border);
  padding: 4px;
  min-height: 52px;
  min-width: 0;
  transition: border-color 180ms ease, opacity 180ms ease;
}

.lv-stepper[data-dim="true"] {
  opacity: 0.62;
}

.lv-step-btn {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  border: none;
  background: transparent;
  color: var(--primary-text-color);
  width: 44px;
  height: 44px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  font-size: 22px;
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
  transition: background 140ms ease, transform 100ms ease;
}

.lv-step-btn:active:not(:disabled) {
  transform: scale(0.92);
}

.lv-step-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.lv-target-center {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-width: 0;
  line-height: 1.1;
  padding: 0 4px;
}

.lv-target-val {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--primary-text-color);
}

.lv-target-lbl {
  font-size: 11px;
  color: var(--secondary-text-color);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}

/* Segmented Mode Selector */
.lv-modes {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 4px;
  padding: 4px;
  border-radius: 12px;
  background: var(--lv-surface);
  border: 1px solid var(--lv-border);
  min-width: 0;
}

.lv-mode-btn {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  border: none;
  background: transparent;
  color: var(--secondary-text-color);
  min-height: 44px;
  padding: 6px 2px;
  border-radius: 8px;
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
  transition: background 160ms var(--lv-ease), color 160ms ease;
}

.lv-mode-btn[data-active="ember"] {
  background: var(--lv-ember);
  color: var(--lv-ember-ink);
}

.lv-mode-btn[data-active="neutral"] {
  background: var(--lv-neutral);
  color: var(--lv-neutral-ink);
}

.lv-mode-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

@container (max-width: 340px) {
  .lv-mode-btn {
    font-size: 11.5px;
    padding: 6px 1px;
  }
}

/* Quick Action Chips */
.lv-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  min-width: 0;
}

.lv-chip-group {
  display: inline-flex;
  align-items: stretch;
  border-radius: 999px;
  background: var(--lv-surface);
  border: 1px solid var(--lv-border);
  overflow: hidden;
  max-width: 100%;
  transition: border-color 160ms ease, background 160ms ease;
}

.lv-chip-group[data-active="true"] {
  border-color: color-mix(in srgb, var(--lv-ember) 44%, transparent);
  background: var(--lv-ember-soft);
}

.lv-chip {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  font: inherit;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 44px;
  padding: 6px 11px;
  border-radius: 999px;
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.2;
  background: var(--lv-surface);
  border: 1px solid var(--lv-border);
  color: var(--primary-text-color);
  cursor: pointer;
  white-space: nowrap;
  max-width: 100%;
  transition: background 150ms ease, border-color 150ms ease, color 150ms ease;
}

.lv-chip-group .lv-chip {
  border: none;
  background: transparent;
  border-radius: 0;
  padding-right: 9px;
}

.lv-chip-sub {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  border: none;
  border-left: 1px solid var(--lv-border);
  background: transparent;
  color: var(--secondary-text-color);
  min-height: 44px;
  min-width: 44px;
  padding: 0 10px 0 8px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}

.lv-chip[data-active="ember"] {
  background: var(--lv-ember-soft);
  border-color: color-mix(in srgb, var(--lv-ember) 44%, transparent);
  color: var(--lv-ember);
}

.lv-chip[data-active="amber"] {
  background: var(--lv-amber-soft);
  border-color: color-mix(in srgb, var(--lv-amber) 44%, transparent);
  color: var(--lv-amber);
}

.lv-chip[data-active="fault"] {
  background: var(--lv-fault-soft);
  border-color: color-mix(in srgb, var(--lv-fault) 46%, transparent);
  color: var(--lv-fault);
}

.lv-chip:disabled,
.lv-chip-sub:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.lv-swatch-dot {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  flex-shrink: 0;
  border: 1.5px solid rgba(255, 255, 255, 0.45);
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.18);
  transition: background 200ms ease;
}

.lv-alert-pip {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--lv-fault);
  flex-shrink: 0;
}

/* Hover and focus */
@media (hover: hover) and (pointer: fine) {
  .lv-gear:hover,
  .lv-step-btn:hover:not(:disabled),
  .lv-chip:hover:not(:disabled),
  .lv-chip-sub:hover:not(:disabled),
  .lv-room-readout:hover {
    background: var(--lv-surface-hover);
    color: var(--primary-text-color);
  }
  .lv-mode-btn:hover:not(:disabled):not([data-active="ember"]):not([data-active="neutral"]) {
    background: var(--lv-surface-hover);
    color: var(--primary-text-color);
  }
  .lv-power-btn:hover:not(:disabled):not([data-state="heating"]):not([data-state="fan"]) {
    background: var(--lv-surface-hover);
  }
}

.lv-gear:focus-visible,
.lv-power-btn:focus-visible,
.lv-step-btn:focus-visible,
.lv-mode-btn:focus-visible,
.lv-chip:focus-visible,
.lv-chip-sub:focus-visible,
.lv-room-readout:focus-visible,
.lv-dlg-close:focus-visible,
.lv-switch:focus-visible,
.lv-slider:focus-visible,
.lv-swatch-btn:focus-visible,
.lv-mini-btn:focus-visible,
.lv-color-picker-wrap:focus-within {
  outline: 2px solid var(--lv-ember);
  outline-offset: 2px;
}

.lv-chip-group .lv-chip:focus-visible,
.lv-chip-sub:focus-visible {
  outline-offset: -3px;
}

/* Controls, Night Light & Safety Sheet (<dialog>) */
dialog.lv-dialog {
  border: none;
  border-radius: 16px;
  background: var(--ha-card-background, var(--card-background-color, #1e242d));
  color: var(--primary-text-color);
  padding: 0;
  max-width: 460px;
  width: calc(100vw - 32px);
  max-height: 86dvh;
  box-shadow: var(--dialog-box-shadow, 0 24px 64px rgba(0, 0, 0, 0.45));
  overflow: hidden;
}

dialog.lv-dialog::backdrop {
  background: rgba(0, 0, 0, 0.56);
  backdrop-filter: blur(4px);
}

.lv-dlg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--divider-color, var(--lv-border));
  position: sticky;
  top: 0;
  background: inherit;
  z-index: 2;
}

.lv-dlg-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}

.lv-dlg-close {
  appearance: none;
  border: 1px solid var(--lv-border);
  background: var(--lv-surface);
  color: var(--primary-text-color);
  width: 40px;
  height: 40px;
  border-radius: 10px;
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
  display: grid;
  place-items: center;
}

.lv-dlg-body {
  padding: 16px 18px 22px;
  display: flex;
  flex-direction: column;
  gap: 18px;
  overflow-y: auto;
  overflow-x: hidden;
  max-height: calc(86dvh - 66px);
}

@media (max-width: 680px) {
  dialog.lv-dialog {
    width: 100%;
    max-width: 100%;
    height: 100dvh;
    max-height: 100dvh;
    margin: 0;
    border-radius: 0;
    border: none;
  }
  .lv-dlg-head {
    padding-top: calc(14px + env(safe-area-inset-top, 0px));
  }
  .lv-dlg-body {
    max-height: calc(100dvh - 66px - env(safe-area-inset-top, 0px));
    padding-bottom: calc(22px + env(safe-area-inset-bottom, 0px));
  }
}

.lv-dlg-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.lv-dlg-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--secondary-text-color);
}

.lv-dlg-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 13px;
  border-radius: 12px;
  background: var(--lv-surface);
  border: 1px solid var(--lv-border);
  min-width: 0;
}

.lv-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 44px;
  font-size: 13.5px;
  min-width: 0;
}

.lv-row-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lv-row-val {
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  font-weight: 500;
  color: var(--secondary-text-color);
  flex-shrink: 0;
}

.lv-row-val[data-tone="ok"] { color: var(--lv-ok); }
.lv-row-val[data-tone="fault"] { color: var(--lv-fault); font-weight: 600; }
.lv-row-val[data-tone="amber"] { color: var(--lv-amber); font-weight: 600; }

/* Hardware toggle switch inside dialog */
.lv-switch {
  appearance: none;
  border: none;
  padding: 0;
  margin: 0;
  position: relative;
  width: 48px;
  height: 28px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--primary-text-color) 18%, transparent);
  cursor: pointer;
  flex-shrink: 0;
  transition: background 180ms var(--lv-ease);
}

.lv-switch::before {
  content: "";
  position: absolute;
  inset: -8px -4px;
}

.lv-switch::after {
  content: "";
  position: absolute;
  top: 3px;
  left: 3px;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.32);
  transition: transform 180ms var(--lv-ease);
}

.lv-switch[aria-checked="true"] {
  background: var(--lv-ember);
}

.lv-switch[aria-checked="true"]::after {
  transform: translateX(20px);
}

.lv-switch:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

/* Range slider */
.lv-slider-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.lv-slider-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  color: var(--secondary-text-color);
}

.lv-slider-head strong {
  color: var(--primary-text-color);
  font-variant-numeric: tabular-nums;
}

.lv-slider {
  -webkit-appearance: none;
  appearance: none;
  width: 100%;
  height: 44px;
  margin: 0;
  background: transparent;
  cursor: pointer;
  touch-action: pan-y;
}

.lv-slider::-webkit-slider-runnable-track {
  height: 8px;
  border-radius: 999px;
  background: linear-gradient(
    to right,
    var(--lv-slider-accent, var(--lv-ember)) 0%,
    var(--lv-slider-accent, var(--lv-ember)) var(--lv-fill, 0%),
    color-mix(in srgb, var(--primary-text-color) 14%, transparent) var(--lv-fill, 0%),
    color-mix(in srgb, var(--primary-text-color) 14%, transparent) 100%
  );
}

.lv-slider::-moz-range-track {
  height: 8px;
  border-radius: 999px;
  background: linear-gradient(
    to right,
    var(--lv-slider-accent, var(--lv-ember)) 0%,
    var(--lv-slider-accent, var(--lv-ember)) var(--lv-fill, 0%),
    color-mix(in srgb, var(--primary-text-color) 14%, transparent) var(--lv-fill, 0%),
    color-mix(in srgb, var(--primary-text-color) 14%, transparent) 100%
  );
}

.lv-slider::-webkit-slider-thumb {
  -webkit-appearance: none;
  appearance: none;
  width: 22px;
  height: 22px;
  margin-top: -7px;
  border-radius: 50%;
  background: #ffffff;
  border: 2px solid var(--lv-slider-accent, var(--lv-ember));
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.28);
}

.lv-slider::-moz-range-thumb {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #ffffff;
  border: 2px solid var(--lv-slider-accent, var(--lv-ember));
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.28);
}

.lv-slider:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

/* Curated RGB Preset Swatches + Custom Color Picker */
.lv-swatches {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 9px;
  padding-top: 2px;
}

.lv-swatch-btn {
  appearance: none;
  border: 2px solid transparent;
  width: 40px;
  height: 40px;
  border-radius: 50%;
  cursor: pointer;
  padding: 0;
  position: relative;
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.16);
  transition: transform 120ms ease, border-color 140ms ease;
}

.lv-swatch-btn[data-selected="true"] {
  border-color: var(--primary-text-color);
  transform: scale(1.08);
}

.lv-swatch-btn:active {
  transform: scale(0.94);
}

.lv-color-picker-wrap {
  position: relative;
  width: 40px;
  height: 40px;
  border-radius: 50%;
  overflow: hidden;
  border: 1.5px solid var(--lv-border-strong);
  background: conic-gradient(#f97316, #facc15, #34d399, #38bdf8, #a78bfa, #fb7185, #f97316);
  display: grid;
  place-items: center;
  cursor: pointer;
}

.lv-color-input {
  opacity: 0;
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  cursor: pointer;
  border: none;
  padding: 0;
}

.lv-color-picker-dot {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--ha-card-background, #1e242d);
  border: 1.5px solid rgba(255, 255, 255, 0.75);
  pointer-events: none;
}

/* Shutdown timer quick stepper row */
.lv-timer-controls {
  display: flex;
  align-items: center;
  gap: 8px;
}

.lv-mini-btn {
  appearance: none;
  border: 1px solid var(--lv-border-strong);
  background: var(--lv-surface);
  color: var(--primary-text-color);
  min-width: 44px;
  min-height: 44px;
  padding: 0 10px;
  border-radius: 9px;
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

@media (pointer: coarse) {
  .lv-swatch-btn,
  .lv-color-picker-wrap,
  .lv-dlg-close {
    width: 44px;
    height: 44px;
  }
}

/* Night-light presets and effects */
.lv-fx-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.lv-sub-label {
  font-size: 12px;
  color: var(--secondary-text-color);
}

.lv-fx-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.lv-fx-chip {
  appearance: none;
  -webkit-tap-highlight-color: transparent;
  border: 1px solid var(--lv-border);
  background: var(--lv-surface);
  color: var(--primary-text-color);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  min-height: 44px;
  padding: 0 14px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  transition: background 140ms ease, border-color 140ms ease;
}

.lv-fx-chip[aria-pressed="true"] {
  background: var(--lv-ember-soft);
  border-color: color-mix(in srgb, var(--lv-ember) 55%, transparent);
}

.lv-fx-chip:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.lv-fx-chip:focus-visible {
  outline: 2px solid var(--lv-ember);
  outline-offset: 2px;
}

.lv-fx-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex: none;
  border: 1px solid rgba(255, 255, 255, 0.35);
}

@media (hover: hover) and (pointer: fine) {
  .lv-fx-chip:hover:not(:disabled) {
    background: var(--lv-surface-hover);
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

class LibreveeHeaterCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = { finish: "white" };
    this._hass = null;
    this._built = false;
    this._map = {};
    this._mapKey = null;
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
    this._powerLockUntil = 0;
    this._lastHeatMode = "";
    this._nlHexMemo = "#f97316";
    this._dlgDown = false;
    this._dlgBackdropDown = false;
  }

  static getStubConfig(hass) {
    const primary = pickPrimary(hass || {}, {});
    return { ...(primary ? { entity: primary } : {}), finish: "white" };
  }

  static getConfigElement() {
    return document.createElement("librevee-heater-card-editor");
  }

  getGridOptions() {
    return {
      columns: 12,
      min_columns: 6,
      rows: "auto",
    };
  }

  getCardSize() {
    return 5;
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
    this._config = { ...config, finish };
    this._mapKey = null;
    this._refs = null;
    this._clearPending();
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  disconnectedCallback() {
    // Do not lose the user's last tap: send what is waiting, then stop every timer.
    if (this._tempCommitTimer) this._commitTemp();
    if (this._briCommitTimer) this._commitBrightness();
    window.clearTimeout(this._pendingTimer);
    this._pendingTimer = null;
    if (this._els?.dialog?.open) this._els.dialog.close();
  }

  _state(role) {
    const eid = this._map?.[role];
    return eid ? this._hass?.states?.[eid] : undefined;
  }

  _fireMoreInfo(entityId) {
    if (!entityId) return;
    this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        detail: { entityId },
        bubbles: true,
        composed: true,
      })
    );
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

  _buildDom() {
    if (this._built) return;
    this._built = true;

    this.shadowRoot.innerHTML = `
      <style>${STYLES}</style>
      <ha-card>
        <div class="lv-shell">
          <div class="lv-stage" data-activity="off" data-swing="off" data-fault="false">
            <div class="lv-fault-badge" role="alert" data-tone="fault" hidden>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                <path d="M13,14H11V10H13M13,18H11V16H13M1,21H23L12,2L1,21Z"/>
              </svg>
              <span class="lv-fault-text">Safety alert</span>
            </div>
            ${SVG_MARKUP}
          </div>

          <div class="lv-panel">
            <div class="lv-header">
              <div class="lv-title-wrap">
                <h2 class="lv-title">Space heater</h2>
                <p class="lv-subtitle" role="status">
                  <span class="lv-dot" data-tone="muted"></span>
                  <span class="lv-subtext">Standby</span>
                </p>
              </div>
              <div class="lv-header-right">
                <button class="lv-room-readout" type="button" aria-label="Room temperature">
                  <span class="lv-room-temp">--°</span>
                  <span class="lv-room-caption">Room</span>
                </button>
                <button class="lv-gear" type="button" title="Heater settings" aria-label="Heater settings">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                    <path d="M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z"/>
                  </svg>
                </button>
              </div>
            </div>

            <div class="lv-controls">
            <div class="lv-primary-bar">
              <button class="lv-power-btn" type="button" data-state="off" aria-label="Power">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                  <path d="M16.56,5.44L15.11,6.89C16.84,7.94 18,9.83 18,12A6,6 0 0,1 12,18A6,6 0 0,1 6,12C6,9.83 7.16,7.94 8.88,6.88L7.44,5.44C5.36,6.88 4,9.28 4,12A8,8 0 0,0 12,20A8,8 0 0,0 20,12C20,9.28 18.64,6.88 16.56,5.44M13,3H11V13H13"/>
                </svg>
              </button>

              <div class="lv-stepper" data-dim="false" role="group" aria-label="Target temperature">
                <button class="lv-step-btn lv-step-down" type="button" aria-label="Decrease target temperature">&minus;</button>
                <div class="lv-target-center">
                  <span class="lv-target-val">70°</span>
                  <span class="lv-target-lbl">Target</span>
                </div>
                <button class="lv-step-btn lv-step-up" type="button" aria-label="Increase target temperature">+</button>
              </div>
            </div>

            <div class="lv-modes" role="group" aria-label="Heater mode">
              ${MODE_OPTIONS.map(
                (m) =>
                  `<button class="lv-mode-btn" type="button" data-mode="${m.key}">${m.label}</button>`
              ).join("")}
            </div>

            <div class="lv-chips">
              <button class="lv-chip lv-chip-swing" type="button">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                  <path d="M4,12L8,8V11H16V8L20,12L16,16V13H8V16L4,12Z"/>
                </svg>
                <span>Swing</span>
              </button>

              <div class="lv-chip-group lv-chip-nl-group" data-active="false">
                <button class="lv-chip lv-chip-nl-toggle" type="button">
                  <span class="lv-swatch-dot lv-nl-dot"></span>
                  <span>Night light</span>
                </button>
                <button class="lv-chip-sub lv-chip-nl-tune" type="button" title="Adjust night light color & brightness" aria-label="Adjust night light">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                    <path d="M12,3A9,9 0 0,0 3,12A9,9 0 0,0 12,21A1.5,1.5 0 0,0 13.5,19.5C13.5,19.11 13.35,18.76 13.11,18.5C12.88,18.23 12.73,17.88 12.73,17.5A1.5,1.5 0 0,1 14.23,16H16A5,5 0 0,0 21,11C21,6.58 16.97,3 12,3M6.5,12A1.5,1.5 0 0,1 5,10.5A1.5,1.5 0 0,1 6.5,9A1.5,1.5 0 0,1 8,10.5A1.5,1.5 0 0,1 6.5,12M9.5,8A1.5,1.5 0 0,1 8,6.5A1.5,1.5 0 0,1 9.5,5A1.5,1.5 0 0,1 11,6.5A1.5,1.5 0 0,1 9.5,8M14.5,8A1.5,1.5 0 0,1 13,6.5A1.5,1.5 0 0,1 14.5,5A1.5,1.5 0 0,1 16,6.5A1.5,1.5 0 0,1 14.5,8M17.5,12A1.5,1.5 0 0,1 16,10.5A1.5,1.5 0 0,1 17.5,9A1.5,1.5 0 0,1 19,10.5A1.5,1.5 0 0,1 17.5,12Z"/>
                  </svg>
                </button>
              </div>

              <button class="lv-chip lv-chip-lock" type="button">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                  <path d="M12,17A2,2 0 0,0 14,15C14,13.89 13.1,13 12,13A2,2 0 0,0 10,15A2,2 0 0,0 12,17M18,8A2,2 0 0,1 20,10V20A2,2 0 0,1 18,22H6A2,2 0 0,1 4,20V10C4,8.89 4.9,8 6,8H7V6A5,5 0 0,1 12,1A5,5 0 0,1 17,6V8H18M12,3A3,3 0 0,0 9,6V8H15V6A3,3 0 0,0 12,3Z"/>
                </svg>
                <span>Child lock</span>
              </button>

              <button class="lv-chip lv-chip-more" type="button">
                <span class="lv-alert-pip" hidden></span>
                <span>More</span>
              </button>
            </div>
            </div>

            <p class="lv-empty" hidden>
              No heater found. Choose your heater in the card editor, or check that the Librevee integration or the ESPHome device is set up.
            </p>
          </div>
        </div>
      </ha-card>

      <dialog class="lv-dialog" aria-labelledby="lv-dlg-title">
        <div class="lv-dlg-head">
          <h3 class="lv-dlg-title" id="lv-dlg-title">Heater controls</h3>
          <button class="lv-dlg-close" type="button" aria-label="Close">&times;</button>
        </div>
        <div class="lv-dlg-body"></div>
      </dialog>
    `;

    const r = this.shadowRoot;
    this._els = {
      stage: r.querySelector(".lv-stage"),
      faultBadge: r.querySelector(".lv-fault-badge"),
      faultText: r.querySelector(".lv-fault-text"),
      shellBody: r.querySelector(".lv-shell-body"),
      shellRim: r.querySelector(".lv-shell-rim"),
      bevelLeft: r.querySelector(".lv-bevel-left"),
      bevelRight: r.querySelector(".lv-bevel-right"),
      ringWash: r.querySelector(".lv-ring-wash"),
      ringHalo: r.querySelector(".lv-ring-halo"),
      ringFoot: r.querySelector(".lv-ring-foot"),
      ringBar: r.querySelector(".lv-ring-bar"),
      ringCore: r.querySelector(".lv-ring-core"),
      basePlate: r.querySelector(".lv-base-plate"),
      segs: [...r.querySelectorAll(".lv-seg")],
      segGroup: r.querySelector(".lv-segs"),
      marks: [...r.querySelectorAll(".lv-mk")],
      ledLink: r.querySelector(".lv-led-link"),
      ledSwing: r.querySelector(".lv-led-swing"),
      ledLock: r.querySelector(".lv-led-lock"),
      coreGroup: r.querySelector(".lv-core-group"),
      fanShimmer: r.querySelector(".lv-fan-shimmer"),
      title: r.querySelector(".lv-title"),
      dot: r.querySelector(".lv-dot"),
      subtext: r.querySelector(".lv-subtext"),
      roomReadout: r.querySelector(".lv-room-readout"),
      roomTemp: r.querySelector(".lv-room-temp"),
      roomCaption: r.querySelector(".lv-room-caption"),
      gear: r.querySelector(".lv-gear"),
      powerBtn: r.querySelector(".lv-power-btn"),
      stepper: r.querySelector(".lv-stepper"),
      stepDown: r.querySelector(".lv-step-down"),
      stepUp: r.querySelector(".lv-step-up"),
      targetVal: r.querySelector(".lv-target-val"),
      targetLbl: r.querySelector(".lv-target-lbl"),
      modeBtns: [...r.querySelectorAll(".lv-mode-btn")],
      swingChip: r.querySelector(".lv-chip-swing"),
      nlGroup: r.querySelector(".lv-chip-nl-group"),
      nlToggle: r.querySelector(".lv-chip-nl-toggle"),
      nlTune: r.querySelector(".lv-chip-nl-tune"),
      nlDot: r.querySelector(".lv-nl-dot"),
      lockChip: r.querySelector(".lv-chip-lock"),
      moreChip: r.querySelector(".lv-chip-more"),
      morePip: r.querySelector(".lv-alert-pip"),
      dialog: r.querySelector(".lv-dialog"),
      dlgTitle: r.querySelector(".lv-dlg-title"),
      dlgBody: r.querySelector(".lv-dlg-body"),
      controls: r.querySelector(".lv-controls"),
      empty: r.querySelector(".lv-empty"),
      modes: r.querySelector(".lv-modes"),
      dlgClose: r.querySelector(".lv-dlg-close"),
    };

    const e = this._els;
    e.roomReadout.addEventListener("click", () =>
      this._fireMoreInfo(
        (this._lastModel?.roomSource === "room" && this._map.roomTemperature) ||
          this._map.temperature ||
          this._map.climate ||
          this._map.power
      )
    );
    e.gear.addEventListener("click", () => this._openSheet("all"));
    e.powerBtn.addEventListener("click", () => this._togglePower());
    e.stepDown.addEventListener("click", () => this._stepTarget(-1));
    e.stepUp.addEventListener("click", () => this._stepTarget(1));
    e.modeBtns.forEach((btn) => {
      btn.addEventListener("click", () => this._selectMode(btn.dataset.mode));
    });
    e.swingChip.addEventListener("click", () => this._toggleSwing());
    e.nlToggle.addEventListener("click", () => this._toggleNightLight());
    e.nlTune.addEventListener("click", () => this._openSheet("night_light"));
    e.lockChip.addEventListener("click", () => this._toggleChildLock());
    e.moreChip.addEventListener("click", () => this._openSheet("all"));

    e.dlgClose.addEventListener("click", () => e.dialog.close());
    // Close on a backdrop tap only when the press also started on the backdrop, so dragging a
    // slider and letting go outside the sheet never closes it.
    e.dialog.addEventListener("pointerdown", (ev) => {
      this._dlgBackdropDown = ev.target === e.dialog;
    });
    e.dialog.addEventListener("click", (ev) => {
      if (ev.target === e.dialog && this._dlgBackdropDown) e.dialog.close();
      this._dlgBackdropDown = false;
    });
    e.dlgBody.addEventListener("pointerdown", () => {
      this._dlgDown = true;
    });
    const release = () => {
      this._dlgDown = false;
    };
    e.dlgBody.addEventListener("pointerup", release);
    e.dlgBody.addEventListener("pointercancel", release);
    e.dialog.addEventListener("close", release);
  }

  _collectModel() {
    const st = (role) => this._state(role);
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

    const unit = this._hass?.config?.unit_system?.temperature || "°F";
    const isCelsius = unit.includes("C");

    const hasClimate = Boolean(climate);
    const hasPowerSw = Boolean(powerSw);
    const empty = !hasClimate && !hasPowerSw;

    // Online: the MCU link sensor when it reports, otherwise whether the main entity answers.
    const climateUsable = isUsableState(climate);
    const powerUsable = isUsableState(powerSw);
    const online = isUsableState(connBin) ? connBin.state === "on" : climateUsable || powerUsable;

    // Power and mode
    const hvacMode = climateUsable ? String(climate.state).toLowerCase() : "off";
    const hvacAction = String(attrs.hvac_action || "").toLowerCase();
    const fanMode = String(attrs.fan_mode || "").toLowerCase();
    const presetMode = String(attrs.preset_mode || "").toLowerCase();
    const sensorMode = isUsableState(modeSensor) ? String(modeSensor.state).toLowerCase() : "";

    const powerOn = climateUsable ? hvacMode !== "off" : powerUsable ? powerSw.state === "on" : false;
    if (powerOn && climateUsable && hvacMode !== "fan_only") this._lastHeatMode = hvacMode;

    // Canonical mode: "auto" | "low" | "medium" | "high" | "fan" | "" (heating, gear unknown) | "off"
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

    // Temperatures
    // The room sensor Auto regulates to (chosen in the card settings), else the heater's own.
    const roomFromRoomSensor = isUsableState(roomSensor) ? toNum(roomSensor.state) : null;
    const roomFromSensor = isUsableState(tempSensor) ? toNum(tempSensor.state) : null;
    const roomTemp = roomFromRoomSensor ?? roomFromSensor ?? toNum(attrs.current_temperature);
    const roomSource = roomFromRoomSensor !== null ? "room" : "heater";
    const minTemp = toNum(attrs.min_temp) ?? (isCelsius ? 5 : 41);
    const maxTemp = toNum(attrs.max_temp) ?? (isCelsius ? 30 : 86);
    const tempStep = toNum(attrs.target_temp_step) ?? (isCelsius ? 0.5 : 1);
    const liveTarget = toNum(attrs.temperature);
    let targetTemp = liveTarget;
    const pendTemp = this._getPending("temp");
    if (pendTemp !== null) {
      if (liveTarget !== null && Math.abs(liveTarget - pendTemp) < 1e-6) this._clearPending("temp");
      else targetTemp = pendTemp;
    }

    // Activity: "heating" | "holding" | "fan" | "off" | "offline"
    let activity;
    if (!online) activity = "offline";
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

    // Child lock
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
    // On with no colour attributes at all (white-only light): a warm white.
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

    // Control panel: the readout shows the target while heating, the room temperature otherwise.
    const displayBin = st("displayActive");
    let panelAwake = true;
    if (isUsableState(displayBin)) panelAwake = displayBin.state === "on";
    else if (isUsableState(displaySleep)) panelAwake = displaySleep.state !== "on";
    const displayLit = online && powerOn && panelAwake;
    const displayValue = !displayLit
      ? null
      : activeMode !== "fan" && targetTemp !== null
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

    const name =
      this._config.name || attrs.friendly_name || powerSw?.attributes?.friendly_name || "Space heater";

    // Status line
    const modeWord = { low: "low", medium: "medium", high: "high" };
    let subtitle;
    let dotTone;
    if (empty) {
      subtitle = "No heater found";
      dotTone = "muted";
    } else if (!online) {
      subtitle = "Offline";
      dotTone = "muted";
    } else if (inhibited) {
      subtitle = faults[0];
      dotTone = "fault";
    } else if (!powerOn) {
      subtitle = notices[0] ? `Off, ${notices[0].toLowerCase()}` : "Off";
      dotTone = notices[0] ? "amber" : "muted";
    } else if (activity === "fan") {
      subtitle = "Fan only";
      dotTone = "neutral";
    } else if (activity === "holding") {
      subtitle = targetTemp !== null ? `Holding ${this._formatTemp(targetTemp, tempStep)}°` : "Holding";
      dotTone = "ember";
    } else if (activeMode === "auto") {
      subtitle = "Heating on auto";
      dotTone = "ember";
    } else {
      subtitle = modeWord[activeMode] ? `Heating on ${modeWord[activeMode]}` : "Heating";
      dotTone = "ember";
    }

    return {
      empty,
      online,
      powerOn,
      hvacMode,
      activeMode,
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
      displayLit,
      displayValue,
      faults,
      notices,
      inhibited,
      name,
      subtitle,
      dotTone,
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
  }

  _formatTemp(val, step = 1) {
    const n = toNum(val);
    if (n === null) return "--";
    return step < 1 ? n.toFixed(1) : String(Math.round(n));
  }

  _togglePower() {
    const m = this._lastModel;
    if (!this._hass || !m || m.empty || !m.online) return;
    const now = Date.now();
    if (now < this._powerLockUntil) return;
    const { climate, powerSw, powerOn } = m;
    if (!powerOn && m.inhibited) return;
    this._powerLockUntil = now + 900;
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

  _stepTarget(dir) {
    const m = this._lastModel;
    if (!this._hass || !m?.climate || !m.online || m.inhibited) return;
    const { minTemp, maxTemp, tempStep } = m;
    const base = m.targetTemp ?? m.roomTemp ?? (minTemp + maxTemp) / 2;
    const snapped = minTemp + Math.round((base - minTemp) / tempStep) * tempStep;
    const decimals = tempStep < 1 ? 1 : 0;
    const next = Number(clamp(snapped + dir * tempStep, minTemp, maxTemp).toFixed(decimals));
    this._setPending("temp", next, 5000);
    this._render(true);
    window.clearTimeout(this._tempCommitTimer);
    this._tempCommitTimer = window.setTimeout(() => this._commitTemp(), 350);
  }

  _commitTemp() {
    window.clearTimeout(this._tempCommitTimer);
    this._tempCommitTimer = null;
    const climate = this._lastModel?.climate;
    const value = this._getPending("temp");
    if (value === null || !climate) return;
    this._setPending("temp", value, 5000);
    this._call("climate", "set_temperature", { entity_id: climate.entity_id, temperature: value });
  }

  _selectMode(modeKey) {
    const m = this._lastModel;
    if (!this._hass || !m || !m.online || !m.climate) return;
    if (m.inhibited && modeKey !== "fan") return;
    if (m.powerOn && m.activeMode === modeKey) return;

    const { climate } = m;
    const eid = climate.entity_id;
    const hvacModes = (climate.attributes?.hvac_modes || []).map((x) => String(x).toLowerCase());
    const fanModes = climate.attributes?.fan_modes || [];
    const presetModes = climate.attributes?.preset_modes || [];
    const setHvac = (mode) => this._call("climate", "set_hvac_mode", { entity_id: eid, hvac_mode: mode });
    const setPreset = (p) => this._call("climate", "set_preset_mode", { entity_id: eid, preset_mode: p });
    const setFan = (f) => this._call("climate", "set_fan_mode", { entity_id: eid, fan_mode: f });

    if (modeKey === "fan") {
      if (hvacModes.includes("fan_only")) return setHvac("fan_only");
      const pFan = matchOption(presetModes, ["fan_only", "fan"]);
      if (pFan) return setPreset(pFan);
      const fFan = matchOption(fanModes, ["fan_only", "fan"]);
      if (fFan) setFan(fFan);
      return;
    }

    if (modeKey === "auto") {
      if (hvacModes.includes("auto")) return setHvac("auto");
      if (hvacModes.includes("heat_cool")) return setHvac("heat_cool");
      const pAuto = matchOption(presetModes, ["auto"]);
      if (pAuto) return setPreset(pAuto);
      const fAuto = matchOption(fanModes, ["auto"]);
      if (fAuto) setFan(fAuto);
      return;
    }

    // Heating gear: low | medium | high. Setting a gear also powers the heater on.
    const gearPatterns = {
      low: ["low", "gear_1", "level_1"],
      medium: ["medium", "med", "mid", "gear_2", "level_2"],
      high: ["high", "gear_3", "level_3"],
    }[modeKey];
    if (!gearPatterns) return;
    const fGear = matchOption(fanModes, gearPatterns);
    if (fGear) return setFan(fGear);
    const pGear = matchOption(presetModes, gearPatterns);
    if (pGear) return setPreset(pGear);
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
      this._call("climate", "set_swing_mode", {
        entity_id: climate.entity_id,
        swing_mode: swingOn ? offOpt : onOpt,
      });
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

  _applyRingVisuals(m) {
    const e = this._els;
    if (!e) return;
    const on = m.nlOn;
    // Clearly visible even at 10%: brightness maps to 0.4..1 of full glow.
    const factor = on ? clamp(0.4 + (m.nlBriPct / 100) * 0.6, 0.4, 1) : 0;
    e.stage.style.setProperty("--lv-ring-color", on ? m.nlHex : "#64748b");
    e.ringBar.setAttribute("opacity", on ? factor.toFixed(2) : "0.3");
    e.ringCore.setAttribute("opacity", on ? (factor * 0.6).toFixed(2) : "0");
    e.ringWash.setAttribute("opacity", on ? (factor * 0.8).toFixed(2) : "0");
    e.ringHalo.setAttribute("opacity", on ? (factor * 0.5).toFixed(2) : "0");
    e.ringFoot.setAttribute("opacity", on ? (factor * 0.9).toFixed(2) : "0");
    e.stage.style.setProperty("--lv-ring-tint", on ? m.nlHex : "var(--lv-ember)");
    e.stage.style.setProperty("--lv-ring-stage-alpha", on ? `${Math.round(factor * 18)}%` : "0%");
    e.stage.dataset.nlEffect = on ? effectKind(m.nlEffect) : "steady";
  }

  _openSheet(section = "all") {
    this._populateDialog();
    if (!this._els.dialog.open) {
      this._els.dialog.showModal();
    }
    if (section === "night_light") {
      const nlEl = this._els.dlgBody.querySelector('[data-section="night_light"]');
      if (nlEl) nlEl.scrollIntoView({ behavior: "instant", block: "start" });
    }
  }

  _populateDialog() {
    const m = this._lastModel;
    if (!m) return;
    const body = this._els.dlgBody;

    // Keep keyboard focus and scroll position across a rebuild.
    const prevFocus = this.shadowRoot.activeElement?.dataset?.fk || "";
    const prevScroll = body.scrollTop;
    body.innerHTML = "";
    this._els.dlgTitle.textContent = m.name;

    const addSection = (title, sectionId = "") => {
      const grp = document.createElement("div");
      grp.className = "lv-dlg-group";
      if (sectionId) grp.dataset.section = sectionId;
      const lbl = document.createElement("div");
      lbl.className = "lv-dlg-label";
      lbl.textContent = title;
      grp.appendChild(lbl);
      const card = document.createElement("div");
      card.className = "lv-dlg-card";
      grp.appendChild(card);
      body.appendChild(grp);
      return card;
    };

    const addToggleRow = (card, label, checked, disabled, onToggle) => {
      const row = document.createElement("div");
      row.className = "lv-row";
      const lbl = document.createElement("span");
      lbl.className = "lv-row-label";
      lbl.textContent = label;
      row.appendChild(lbl);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lv-switch";
      btn.dataset.fk = `sw-${label}`;
      btn.setAttribute("role", "switch");
      btn.setAttribute("aria-label", label);
      btn.setAttribute("aria-checked", String(Boolean(checked)));
      btn.disabled = Boolean(disabled);
      btn.addEventListener("click", () => {
        const next = btn.getAttribute("aria-checked") !== "true";
        btn.setAttribute("aria-checked", String(next));
        onToggle(next);
      });
      row.appendChild(btn);
      card.appendChild(row);
    };

    const addStatusRow = (card, label, value, tone = "") => {
      const row = document.createElement("div");
      row.className = "lv-row";
      const l = document.createElement("span");
      l.className = "lv-row-label";
      l.textContent = label;
      const v = document.createElement("span");
      v.className = "lv-row-val";
      if (tone) v.dataset.tone = tone;
      v.textContent = value;
      row.append(l, v);
      card.appendChild(row);
    };

    const switchService = (entity, next) =>
      this._call("switch", next ? "turn_on" : "turn_off", { entity_id: entity.entity_id });
    const usable = (ent) => m.online && isUsableState(ent);

    // 1. Night light
    if (m.hasNightLight) {
      const nlCard = addSection("Night light", "night_light");
      addToggleRow(nlCard, "Ambient ring light", m.nlOn, !usable(m.nl), (next) => {
        this._call("light", next ? "turn_on" : "turn_off", { entity_id: m.nl.entity_id });
      });

      const sliderWrap = document.createElement("div");
      sliderWrap.className = "lv-slider-row";
      const briVal = m.nlOn ? m.nlBriPct : 0;
      sliderWrap.innerHTML = `
        <div class="lv-slider-head">
          <span>Brightness</span>
          <strong class="lv-bri-label">${briVal}%</strong>
        </div>
        <input class="lv-slider lv-bri-slider" data-fk="bri" type="range" min="0" max="100" step="1" value="${briVal}" aria-label="Night light brightness" aria-valuetext="${briVal}%" />
      `;
      const slider = sliderWrap.querySelector(".lv-bri-slider");
      const briLabel = sliderWrap.querySelector(".lv-bri-label");
      slider.style.setProperty("--lv-fill", `${briVal}%`);
      slider.style.setProperty("--lv-slider-accent", m.nlOn ? m.nlHex : "var(--lv-ember)");
      slider.disabled = !usable(m.nl);
      slider.addEventListener("input", () => {
        const v = Number(slider.value);
        briLabel.textContent = `${v}%`;
        slider.setAttribute("aria-valuetext", `${v}%`);
        slider.style.setProperty("--lv-fill", `${v}%`);
        this._setNightLightBrightness(v, false);
      });
      slider.addEventListener("change", () => {
        this._setNightLightBrightness(Number(slider.value), true);
      });
      nlCard.appendChild(sliderWrap);

      // Presets, effects and colours
      const nlOk = usable(m.nl);
      const hasFx = m.nlEffectList.length > 0;
      const nowKind = effectKind(m.nlEffect);
      const subLabel = (text) => {
        const d = document.createElement("div");
        d.className = "lv-sub-label";
        d.textContent = text;
        return d;
      };
      const makeChip = (key, label, pressed, onClick, dotCss) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "lv-fx-chip";
        b.dataset.fk = key;
        b.setAttribute("aria-pressed", String(pressed));
        b.disabled = !nlOk;
        if (dotCss) {
          const d = document.createElement("span");
          d.className = "lv-fx-dot";
          d.style.background = dotCss;
          d.setAttribute("aria-hidden", "true");
          b.appendChild(d);
        }
        b.appendChild(document.createTextNode(label));
        b.addEventListener("click", onClick);
        return b;
      };
      const makeBlock = (title, groupLabel) => {
        const block = document.createElement("div");
        block.className = "lv-fx-block";
        block.appendChild(subLabel(title));
        const row = document.createElement("div");
        row.className = "lv-fx-row";
        row.setAttribute("role", "group");
        row.setAttribute("aria-label", groupLabel);
        block.appendChild(row);
        nlCard.appendChild(block);
        return row;
      };

      const scenes = NIGHT_LIGHT_SCENES.filter(
        (s) => s.rgb || (s.effect && this._matchEffect(m.nlEffectList, s.effect))
      );
      if (scenes.length) {
        const row = makeBlock("Presets", "Night light presets");
        const cur = hexToRgb(m.nlHex);
        for (const s of scenes) {
          const wanted = s.effect ? this._matchEffect(m.nlEffectList, s.effect) : "";
          const effectOk = wanted ? m.nlEffect.toLowerCase() === wanted.toLowerCase() : nowKind === "steady";
          const colourOk = wanted || !s.rgb || s.rgb.every((v, i) => Math.abs(v - cur[i]) <= 8);
          const pressed = m.nlOn && Math.abs(m.nlBriPct - s.pct) <= 3 && effectOk && Boolean(colourOk);
          const dot = s.rgb
            ? `rgb(${s.rgb.join(",")})`
            : "conic-gradient(#ef4444, #eab308, #22c55e, #06b6d4, #6366f1, #ec4899, #ef4444)";
          row.appendChild(makeChip(`scene-${s.name}`, s.name, pressed, () => this._applyNightLightScene(s), dot));
        }
      }

      if (hasFx) {
        const row = makeBlock("Effect", "Night light effect");
        for (const eff of m.nlEffectList) {
          const isNone = eff.toLowerCase() === "none";
          const pressed = isNone ? nowKind === "steady" : eff.toLowerCase() === m.nlEffect.toLowerCase();
          row.appendChild(makeChip(`fx-${eff}`, sentenceCase(eff), pressed, () => this._setNightLightEffect(eff)));
        }
      }

      nlCard.appendChild(subLabel("Colour"));

      const swatchRow = document.createElement("div");
      swatchRow.className = "lv-swatches";
      for (const preset of NIGHT_LIGHT_PRESETS) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "lv-swatch-btn";
        b.dataset.fk = `color-${preset.name}`;
        b.style.background = preset.hex;
        b.title = preset.name;
        b.setAttribute("aria-label", preset.name);
        const selected = m.nlOn && m.nlHex.toLowerCase() === preset.hex.toLowerCase();
        b.dataset.selected = String(selected);
        b.setAttribute("aria-pressed", String(selected));
        b.disabled = !usable(m.nl);
        b.addEventListener("click", () => {
          swatchRow.querySelectorAll(".lv-swatch-btn").forEach((el) => {
            const on = el === b;
            el.dataset.selected = String(on);
            el.setAttribute("aria-pressed", String(on));
          });
          slider.style.setProperty("--lv-slider-accent", preset.hex);
          this._setNightLightColor(preset.rgb);
        });
        swatchRow.appendChild(b);
      }

      const customWrap = document.createElement("label");
      customWrap.className = "lv-color-picker-wrap";
      customWrap.title = "Custom color";
      const colorInp = document.createElement("input");
      colorInp.className = "lv-color-input";
      colorInp.dataset.fk = "color-custom";
      colorInp.type = "color";
      colorInp.value = m.nlHex;
      colorInp.setAttribute("aria-label", "Custom night light color");
      colorInp.disabled = !usable(m.nl);
      colorInp.addEventListener("change", () => {
        slider.style.setProperty("--lv-slider-accent", colorInp.value);
        swatchRow.querySelectorAll(".lv-swatch-btn").forEach((el) => {
          el.dataset.selected = "false";
          el.setAttribute("aria-pressed", "false");
        });
        this._setNightLightColor(hexToRgb(colorInp.value));
      });
      const dot = document.createElement("span");
      dot.className = "lv-color-picker-dot";
      customWrap.append(colorInp, dot);
      swatchRow.appendChild(customWrap);
      nlCard.appendChild(swatchRow);
    }

    // 2. Controls
    const hasControls =
      m.hasSwing ||
      m.hasChildLock ||
      m.displaySleep ||
      m.autoStop ||
      m.shutdownTimer ||
      (m.cutoffRemaining && isUsableState(m.cutoffRemaining));
    if (hasControls) {
      const ctrlCard = addSection("Controls", "controls");

      if (m.hasSwing) {
        addToggleRow(ctrlCard, "Oscillation", m.swingOn, !m.online, () => this._toggleSwing());
      }
      if (m.hasChildLock) {
        addToggleRow(ctrlCard, "Child lock", m.childLockOn, !usable(m.lockSw), () => this._toggleChildLock());
      }
      if (m.displaySleep) {
        addToggleRow(ctrlCard, "Display sleep", m.displaySleep.state === "on", !usable(m.displaySleep), (next) =>
          switchService(m.displaySleep, next)
        );
      }
      if (m.autoStop) {
        addToggleRow(ctrlCard, "Auto-stop at target", m.autoStop.state === "on", !usable(m.autoStop), (next) =>
          switchService(m.autoStop, next)
        );
      }
      if (m.shutdownTimer) {
        const st = m.shutdownTimer;
        const unitStr = String(st.attributes?.unit_of_measurement || "").toLowerCase();
        const inMinutes = !["s", "sec", "seconds", "h", "hr", "hours"].includes(unitStr);
        const min = toNum(st.attributes?.min) ?? 0;
        const max = toNum(st.attributes?.max) ?? 1440;
        const rawStep = toNum(st.attributes?.step) ?? 1;
        const step = inMinutes ? Math.max(rawStep, 15) : rawStep;
        const pendTimer = this._getPending("timer");
        const liveTimer = toNum(st.state) ?? 0;
        if (pendTimer !== null && pendTimer === liveTimer) this._clearPending("timer");
        const cur = this._getPending("timer") ?? liveTimer;
        const fill = (v) => (max > min ? clamp(((v - min) / (max - min)) * 100, 0, 100) : 0);
        const label = (v) => formatDurationMinutes(v, st.attributes?.unit_of_measurement);

        const timerWrap = document.createElement("div");
        timerWrap.className = "lv-slider-row";
        timerWrap.innerHTML = `
          <div class="lv-slider-head">
            <span>Shutdown timer</span>
            <strong class="lv-timer-val">${escapeHtml(label(cur))}</strong>
          </div>
          <input class="lv-slider lv-timer-slider" data-fk="timer" type="range" min="${min}" max="${max}" step="${step}" value="${cur}" aria-label="Shutdown timer" aria-valuetext="${escapeHtml(label(cur))}" />
          <div class="lv-timer-controls">
            <button type="button" class="lv-mini-btn lv-t-off" data-fk="t-off">Off</button>
            <button type="button" class="lv-mini-btn lv-t-dec" data-fk="t-dec" aria-label="Decrease shutdown timer">&minus;${escapeHtml(label(step))}</button>
            <button type="button" class="lv-mini-btn lv-t-inc" data-fk="t-inc" aria-label="Increase shutdown timer">+${escapeHtml(label(step))}</button>
          </div>
        `;
        const tSlider = timerWrap.querySelector(".lv-timer-slider");
        const tVal = timerWrap.querySelector(".lv-timer-val");
        const timerOk = usable(st);
        tSlider.style.setProperty("--lv-fill", `${fill(cur)}%`);
        tSlider.disabled = !timerOk;
        timerWrap.querySelectorAll(".lv-mini-btn").forEach((b) => (b.disabled = !timerOk));

        const applyTimer = (val, send) => {
          const next = clamp(Math.round(val / step) * step, min, max);
          tSlider.value = String(next);
          tSlider.style.setProperty("--lv-fill", `${fill(next)}%`);
          tSlider.setAttribute("aria-valuetext", label(next));
          tVal.textContent = label(next);
          if (send) {
            this._setPending("timer", next, 5000);
            this._call("number", "set_value", { entity_id: st.entity_id, value: next });
          }
        };

        tSlider.addEventListener("input", () => applyTimer(Number(tSlider.value), false));
        tSlider.addEventListener("change", () => applyTimer(Number(tSlider.value), true));
        timerWrap.querySelector(".lv-t-off").addEventListener("click", () => applyTimer(0, true));
        timerWrap
          .querySelector(".lv-t-dec")
          .addEventListener("click", () => applyTimer(Number(tSlider.value) - step, true));
        timerWrap
          .querySelector(".lv-t-inc")
          .addEventListener("click", () => applyTimer(Number(tSlider.value) + step, true));
        ctrlCard.appendChild(timerWrap);
      }
      if (m.cutoffRemaining && isUsableState(m.cutoffRemaining)) {
        addStatusRow(
          ctrlCard,
          "24-hour cutoff remaining",
          formatDurationMinutes(m.cutoffRemaining.state, m.cutoffRemaining.attributes?.unit_of_measurement)
        );
      }
    }

    // 3. Safety and diagnostics
    const diagCard = addSection("Safety and diagnostics", "diagnostics");
    addStatusRow(
      diagCard,
      m.connBin?.entity_id?.includes("mcu") ? "Controller link" : "Connection",
      m.online ? "Connected" : "Offline",
      m.online ? "ok" : "fault"
    );

    const safetyChecks = [
      ["Overheat", "overheat", "Triggered", "fault"],
      ["Tip-over", "tipOver", "Tipped", "fault"],
      ["Temperature sensor", "tempSensorFault", "Fault", "fault"],
      ["Safety guard", "safetyGuard", "Active", "fault"],
      ["Control inhibited", "controlInhibited", "Inhibited", "fault"],
      ["24-hour auto-shutdown", "autoShutdown24h", "Active", "amber"],
    ];
    for (const [label, role, alertWord, tone] of safetyChecks) {
      const s = this._state(role);
      if (!isUsableState(s)) continue;
      const tripped = s.state === "on";
      addStatusRow(diagCard, label, tripped ? alertWord : "Normal", tripped ? tone : "ok");
    }

    const displayBin = this._state("displayActive");
    if (isUsableState(displayBin)) {
      addStatusRow(diagCard, "Display panel", displayBin.state === "on" ? "On" : "Off");
    }
    if (isUsableState(m.firmware)) {
      addStatusRow(diagCard, "Firmware", m.firmware.state);
    }

    body.scrollTop = prevScroll;
    if (prevFocus) {
      const again = [...body.querySelectorAll("[data-fk]")].find((n) => n.dataset.fk === prevFocus);
      if (again && !again.disabled) again.focus({ preventScroll: true });
    }
  }

  _render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    this._buildDom();

    // Find the heater's entities again only when entities came or went (not on every state change).
    const states = hass.states || {};
    const key = String(Object.keys(states).length);
    if (this._mapKey !== key || this._entitiesRef !== hass.entities) {
      this._mapKey = key;
      this._entitiesRef = hass.entities;
      const primary = pickPrimary(hass, this._config);
      this._map = resolveHeaterEntities(hass, this._config, primary);
    }

    // Nothing the card shows changed? Leave the DOM alone (keeps focus, drags and animations intact).
    const eids = Object.values(this._map).filter((v) => typeof v === "string" && states[v] !== undefined);
    const refs = eids.map((eid) => states[eid]);
    const dark = Boolean(hass.themes?.darkMode);
    const unit = hass.config?.unit_system?.temperature || "";
    const eidKey = eids.join("|");
    if (
      !force &&
      this._refs &&
      this._refEids === eidKey &&
      this._dark === dark &&
      this._unit === unit &&
      this._refs.length === refs.length &&
      refs.every((r, i) => r === this._refs[i])
    ) {
      return;
    }
    this._refs = refs;
    this._refEids = eidKey;
    this._dark = dark;
    this._unit = unit;

    const m = this._collectModel();
    this._lastModel = m;
    const els = this._els;

    this.setAttribute("data-theme", dark ? "dark" : "light");

    // Finish styling (default: pearl-white Govee H7131)
    const isBlack = this._config.finish === "black";
    els.shellBody.setAttribute("fill", isBlack ? "url(#lv-shell-black)" : "url(#lv-shell-white)");
    els.shellRim.setAttribute(
      "stroke",
      isBlack ? "rgba(255,255,255,0.16)" : dark ? "rgba(255,255,255,0.68)" : "rgba(15,23,42,0.16)"
    );
    els.bevelLeft.setAttribute("opacity", isBlack ? "0.10" : "0.34");
    els.bevelRight.setAttribute("opacity", isBlack ? "0.28" : "0.16");
    els.basePlate.setAttribute("fill", isBlack ? "url(#lv-base-black)" : "url(#lv-base-white)");
    els.basePlate.setAttribute("stroke", isBlack ? "rgba(255,255,255,0.16)" : "rgba(15,23,42,0.16)");

    // Empty state: nothing to control yet
    els.controls.hidden = m.empty;
    els.empty.hidden = !m.empty;
    els.gear.hidden = m.empty;
    els.roomReadout.hidden = m.empty;

    // Stage state and ambient glow
    els.stage.dataset.activity = m.activity;
    els.stage.dataset.swing = m.powerOn && m.swingOn ? "on" : "off";
    els.stage.dataset.fault = String(m.faults.length > 0);

    if (m.activity === "heating") {
      els.stage.style.setProperty("--lv-stage-tint", "var(--lv-ember)");
      els.stage.style.setProperty("--lv-stage-alpha", `${Math.round(m.coreIntensity * 22)}%`);
    } else if (m.activity === "holding") {
      els.stage.style.setProperty("--lv-stage-tint", "var(--lv-ember)");
      els.stage.style.setProperty("--lv-stage-alpha", "8%");
    } else if (m.activity === "fan") {
      els.stage.style.setProperty("--lv-stage-tint", "var(--primary-text-color)");
      els.stage.style.setProperty("--lv-stage-alpha", "8%");
    } else {
      els.stage.style.setProperty("--lv-stage-alpha", "0%");
    }

    els.coreGroup.setAttribute("opacity", m.coreIntensity.toFixed(2));
    els.fanShimmer.setAttribute("opacity", m.activity === "fan" ? "0.92" : "0");

    this._applyRingVisuals(m);

    // Control panel: live seven-segment readout, mode marks and status dots
    const shown = m.displayValue === null ? "" : String(clamp(Math.round(m.displayValue), -99, 999));
    const cells = shown.padStart(3, " ");
    els.segGroup.setAttribute("transform", shown.length <= 2 ? "translate(-5.5 0)" : "translate(0 0)");
    els.segs.forEach((s) => {
      const lit = SEG_MAP[cells[Number(s.dataset.d)]];
      s.dataset.on = String(Boolean(lit && lit.includes(s.dataset.s)));
    });
    els.marks.forEach((mk) => {
      mk.dataset.on = String(m.displayLit && mk.dataset.mk === m.activeMode);
    });
    els.ledLink.setAttribute("fill", !m.online ? "#f87171" : m.displayLit ? "#34d399" : "#334155");
    els.ledSwing.setAttribute("fill", m.displayLit && m.swingOn ? "#f8fafc" : "#334155");
    els.ledLock.setAttribute("fill", m.displayLit && m.childLockOn ? "#f59e0b" : "#334155");

    // Alert badge on the hero: faults first, then notices
    const alertText = m.faults[0] || m.notices[0] || "";
    els.faultBadge.hidden = !alertText || !m.online;
    els.faultBadge.dataset.tone = m.faults.length ? "fault" : "notice";
    els.faultText.textContent = alertText;

    // Header
    els.title.textContent = m.name;
    els.dot.dataset.tone = m.dotTone;
    els.subtext.textContent = m.subtitle;
    const roomText =
      m.online && m.roomTemp !== null ? `${m.roomTemp.toFixed(m.isCelsius ? 1 : 0)}°` : "--°";
    els.roomTemp.textContent = roomText;
    const roomWord = m.roomSource === "room" ? "Room" : "Heater";
    els.roomCaption.textContent = roomWord;
    els.roomReadout.setAttribute(
      "aria-label",
      m.roomTemp !== null && m.online
        ? `${roomWord} temperature ${roomText} ${m.unit}. Show history`
        : `${roomWord} temperature unavailable`
    );

    // Power button: turning off is always allowed; turning on is blocked by a safety fault
    els.powerBtn.dataset.state = !m.powerOn ? "off" : m.activity === "fan" ? "fan" : "heating";
    els.powerBtn.disabled = !m.online || m.empty || (!m.powerOn && m.inhibited);
    els.powerBtn.setAttribute("aria-pressed", String(m.powerOn));
    els.powerBtn.setAttribute("aria-label", m.powerOn ? "Turn heater off" : "Turn heater on");
    els.powerBtn.title = m.powerOn ? "Turn off" : m.inhibited ? "Blocked by a safety fault" : "Turn on";

    // Target temperature stepper
    const canSetTemp = m.online && m.hasClimate && m.activeMode !== "fan" && !m.inhibited;
    els.stepper.dataset.dim = String(!m.powerOn || m.activeMode === "fan" || !m.online);
    els.targetVal.textContent =
      m.activeMode === "fan"
        ? "Fan"
        : m.targetTemp !== null && m.online
          ? `${this._formatTemp(m.targetTemp, m.tempStep)}°`
          : "--°";
    els.targetLbl.textContent =
      m.activeMode === "fan" ? "No heat" : m.activity === "holding" ? "Holding" : `Target ${m.unit}`;
    els.stepDown.disabled = !canSetTemp || (m.targetTemp !== null && m.targetTemp <= m.minTemp);
    els.stepUp.disabled = !canSetTemp || (m.targetTemp !== null && m.targetTemp >= m.maxTemp);

    // Mode selector: with a safety fault only fan-only stays available
    els.modes.hidden = !m.hasClimate;
    els.modeBtns.forEach((btn) => {
      const k = btn.dataset.mode;
      const isActive = m.powerOn && m.activeMode === k;
      btn.dataset.active = isActive ? (k === "fan" ? "neutral" : "ember") : "idle";
      btn.setAttribute("aria-pressed", String(isActive));
      btn.disabled = !m.online || !m.hasClimate || (m.inhibited && k !== "fan");
    });

    // Quick chips
    els.swingChip.hidden = !m.hasSwing;
    els.swingChip.dataset.active = m.swingOn ? "ember" : "idle";
    els.swingChip.setAttribute("aria-pressed", String(m.swingOn));
    els.swingChip.disabled = !m.online;

    els.nlGroup.hidden = !m.hasNightLight;
    els.nlGroup.dataset.active = String(m.nlOn);
    els.nlDot.style.background = m.nlOn ? m.nlHex : "transparent";
    els.nlToggle.title =
      m.nlOn && effectKind(m.nlEffect) !== "steady" ? `Night light: ${sentenceCase(m.nlEffect)}` : "Night light";
    els.nlToggle.setAttribute("aria-pressed", String(m.nlOn));
    els.nlToggle.disabled = !m.online || !m.nlUsable;
    els.nlTune.disabled = !m.online || !m.nlUsable;

    els.lockChip.hidden = !m.hasChildLock;
    els.lockChip.dataset.active = m.childLockOn ? "amber" : "idle";
    els.lockChip.setAttribute("aria-pressed", String(m.childLockOn));
    els.lockChip.disabled = !m.online;

    const timerVal = toNum(m.shutdownTimer?.state);
    const timerActive = timerVal !== null && timerVal > 0;
    const hasAlert = m.faults.length > 0 || m.notices.length > 0;
    els.morePip.hidden = !hasAlert;
    els.moreChip.dataset.active = m.faults.length ? "fault" : m.notices.length || timerActive ? "amber" : "idle";

    // Keep an open sheet live, but never rebuild it under a finger or an open colour picker.
    if (els.dialog.open) {
      const a = this.shadowRoot.activeElement;
      const pickerOpen = a?.tagName === "INPUT" && a.type === "color";
      if (!this._dlgDown && !pickerOpen) this._populateDialog();
    }
  }
}

class LibreveeHeaterCardEditor extends HTMLElement {
  constructor() {
    super();
    this._config = { finish: "white" };
    this._hass = null;
    this._built = false;
    // The room sensor is a heater setting kept by the Librevee integration, not card config.
    this._room = { climate: "", info: null, note: "", error: false, busy: false };
  }

  setConfig(config) {
    this._config = { finish: "white", ...(config || {}) };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _emit(next) {
    this._config = next;
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: next },
        bubbles: true,
        composed: true,
      })
    );
  }

  _build() {
    if (this._built) return;
    this._built = true;

    const inputStyle =
      "box-sizing:border-box;width:100%;min-height:44px;padding:8px 10px;border-radius:8px;border:1px solid var(--divider-color,rgba(148,163,184,0.3));background:var(--card-background-color,transparent);color:var(--primary-text-color);font:inherit;font-size:13.5px;";

    this.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:14px;padding:8px 0;">
        <label style="display:flex;flex-direction:column;gap:5px;font-size:13px;">
          <span style="font-weight:500;">Heater entity (climate or power switch)</span>
          <select data-k="entity" style="${inputStyle}"></select>
        </label>

        <label style="display:flex;flex-direction:column;gap:5px;font-size:13px;">
          <span style="font-weight:500;">Name (optional)</span>
          <input data-k="name" type="text" placeholder="Auto from entity" style="${inputStyle}" />
        </label>

        <label style="display:flex;flex-direction:column;gap:5px;font-size:13px;">
          <span style="font-weight:500;">Heater finish</span>
          <select data-k="finish" style="${inputStyle}">
            <option value="white">White (Govee H7131 pearl)</option>
            <option value="black">Black (charcoal)</option>
          </select>
        </label>

        <label style="display:flex;flex-direction:column;gap:5px;font-size:13px;">
          <span style="font-weight:500;">Room temperature sensor</span>
          <select data-room style="${inputStyle}"></select>
          <span data-room-note style="font-size:12px;line-height:1.4;color:var(--secondary-text-color);"></span>
        </label>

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

    this.querySelector("[data-room]").addEventListener("change", (ev) => this._setRoomSensor(ev.target.value));
  }

  _render() {
    this._build();

    const states = this._hass?.states || {};
    const allIds = Object.keys(states).sort();

    // Populate primary entity picker
    const entitySel = this.querySelector('[data-k="entity"]');
    const primaryCandidates = allIds.filter(
      (eid) => eid.startsWith("climate.") || (eid.startsWith("switch.") && /heater|h7131|govee|librevee/i.test(eid))
    );
    const currentEntity = this._config?.entity || "";
    const options = ["", ...primaryCandidates];
    if (currentEntity && !options.includes(currentEntity)) {
      options.push(currentEntity);
    }

    const sig = options.join("|");
    if (entitySel.dataset.sig !== sig) {
      entitySel.dataset.sig = sig;
      entitySel.innerHTML = options
        .map((eid) => {
          if (!eid) return `<option value="">Auto-detect heater</option>`;
          const fname = states[eid]?.attributes?.friendly_name;
          const label = fname ? `${fname} (${eid})` : eid;
          return `<option value="${escapeHtml(eid)}">${escapeHtml(label)}</option>`;
        })
        .join("");
    }
    entitySel.value = currentEntity;

    // Populate simple inputs
    const nameInp = this.querySelector('[data-k="name"]');
    if (document.activeElement !== nameInp) {
      nameInp.value = this._config?.name || "";
    }
    const finishSel = this.querySelector('[data-k="finish"]');
    finishSel.value = this._config?.finish || "white";

    this._renderRoom(states);

    // Populate override datalists & values
    for (const f of OVERRIDE_FIELDS) {
      const inp = this.querySelector(`[data-override="${f.configKey}"]`);
      if (inp && document.activeElement !== inp) {
        inp.value = this._config?.entities?.[f.configKey] || "";
      }
      const dl = this.querySelector(`#lv-list-${f.configKey}`);
      if (dl && !dl.dataset.filled && allIds.length > 0) {
        dl.dataset.filled = "1";
        const matches = allIds.filter((eid) => f.domains.some((d) => eid.startsWith(`${d}.`)));
        dl.innerHTML = matches.map((eid) => `<option value="${escapeHtml(eid)}"></option>`).join("");
      }
    }
  }

  // Room temperature sensor: read from and saved to the Librevee integration right away.
  _renderRoom(states) {
    const sel = this.querySelector("[data-room]");
    const note = this.querySelector("[data-room-note]");
    const hass = this._hass;
    if (!sel || !note || !hass) return;

    const map = resolveHeaterEntities(hass, this._config, pickPrimary(hass, this._config));
    const climate = map.climate || "";
    if (climate !== this._room.climate) {
      this._room = { climate, info: null, note: "", error: false, busy: false };
      if (climate) this._loadRoom(climate);
    }
    const info = this._room.info;
    const current = info?.sensor_entity_id || "";
    const reg = hass.entities || {};
    const label = (eid) => states[eid]?.attributes?.friendly_name || eid;
    const candidates = Object.keys(states)
      .filter(
        (eid) =>
          eid.startsWith("sensor.") &&
          states[eid]?.attributes?.device_class === "temperature" &&
          !(map.deviceId && reg[eid]?.device_id === map.deviceId)
      )
      .sort((a, b) => label(a).localeCompare(label(b)));
    const options = ["", ...candidates];
    if (current && !options.includes(current)) options.push(current);

    const sig = options.join("|");
    if (sel.dataset.sig !== sig) {
      sel.dataset.sig = sig;
      sel.innerHTML = options
        .map((eid) => {
          if (!eid) return `<option value="">Heater's own sensor</option>`;
          return `<option value="${escapeHtml(eid)}">${escapeHtml(`${label(eid)} (${eid})`)}</option>`;
        })
        .join("");
    }
    sel.value = current;
    sel.disabled = !info || !info.supported || this._room.busy;

    const setting = " This is a heater setting: it applies right away, on every dashboard.";
    let text;
    if (!climate) text = "Pick the heater first.";
    else if (this._room.error) text = this._room.note;
    else if (!info) text = "Checking the heater…";
    else if (!info.supported) {
      text =
        info.reason === "no_action"
          ? "The heater is offline, or its ESPHome YAML is older than Librevee 0.3.0 and lacks the set_room_temperature action."
          : "Only heaters running the Librevee ESPHome firmware can use a room sensor; the stock Govee firmware always uses its own.";
    } else if (this._room.busy) text = "Saving…";
    else if (current) {
      text = `${this._room.note}Auto heats until ${label(current)} reaches the target. If it stops reporting, the heater uses its own sensor.${setting}`;
    } else {
      text = `${this._room.note}Auto uses the heater's own sensor, which reads several degrees warmer than the room while heating.${setting}`;
    }
    note.textContent = text;
  }

  async _loadRoom(climate) {
    try {
      const info = await this._hass.callWS({ type: "librevee/room_sensor/get", entity_id: climate });
      if (this._room.climate === climate) this._room.info = info;
    } catch (_err) {
      if (this._room.climate === climate) {
        this._room.error = true;
        this._room.note = "Needs the Librevee integration (0.3.0 or newer) in Home Assistant.";
      }
    }
    this._render();
  }

  async _setRoomSensor(value) {
    const climate = this._room.climate;
    if (!climate || this._room.busy) return;
    this._room.busy = true;
    this._room.error = false;
    this._room.note = "";
    this._render();
    try {
      const info = await this._hass.callWS({
        type: "librevee/room_sensor/set",
        entity_id: climate,
        sensor_entity_id: value || null,
      });
      if (this._room.climate === climate) {
        this._room.info = info;
        this._room.note = "Saved. ";
      }
    } catch (err) {
      if (this._room.climate === climate) {
        this._room.error = true;
        this._room.note = `Not saved: ${err?.message || err}`;
      }
    }
    this._room.busy = false;
    this._render();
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
