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

const CARD_VERSION = "0.1.0";

const ROLE_CANDIDATES = {
  climate: [["climate", "heater"], ["climate", "space_heater"], ["climate", "climate"], ["climate", ""]],
  power: [["switch", "power"], ["switch", "heater"]],
  oscillation: [["switch", "oscillation"], ["switch", "swing"], ["switch", "oscillate"]],
  childLock: [["switch", "child_lock"], ["switch", "lock"], ["lock", "child_lock"]],
  displaySleep: [["switch", "display_sleep"], ["switch", "sleep_display"], ["switch", "display_off"]],
  autoStop: [["switch", "auto_stop"], ["switch", "thermostat_auto_stop"]],
  nightLight: [["light", "night_light"], ["light", "ambient_light"], ["light", "rgb_light"], ["light", "light"]],
  temperature: [["sensor", "temperature"], ["sensor", "current_temperature"], ["sensor", "room_temperature"]],
  mode: [["sensor", "mode"], ["sensor", "heat_mode"], ["sensor", "working_mode"]],
  firmware: [
    ["sensor", "mcu_firmware_version"],
    ["text_sensor", "mcu_firmware_version"],
    ["sensor", "firmware_version"],
    ["text_sensor", "firmware_version"],
    ["sensor", "firmware"],
  ],
  shutdownTimer: [["number", "shutdown_timer"], ["number", "auto_off_timer"], ["number", "timer"]],
  cutoffRemaining: [
    ["sensor", "24_hour_cutoff_remaining"],
    ["sensor", "24h_cutoff_remaining"],
    ["sensor", "cutoff_remaining"],
  ],
  connected: [
    ["binary_sensor", "mcu_connected"],
    ["binary_sensor", "connected"],
    ["binary_sensor", "status"],
  ],
  overheat: [["binary_sensor", "overheat"], ["binary_sensor", "overheat_fault"]],
  tipOver: [["binary_sensor", "tip_over"], ["binary_sensor", "tipover"], ["binary_sensor", "fall_down"]],
  tempSensorFault: [
    ["binary_sensor", "temperature_sensor_fault"],
    ["binary_sensor", "temp_sensor_fault"],
    ["binary_sensor", "sensor_fault"],
  ],
  autoShutdown24h: [
    ["binary_sensor", "24_hour_auto_shutdown"],
    ["binary_sensor", "24h_auto_shutdown"],
    ["binary_sensor", "auto_shutdown"],
  ],
  controlInhibited: [["binary_sensor", "control_inhibited"], ["binary_sensor", "inhibited"]],
  displayActive: [["binary_sensor", "display"], ["binary_sensor", "display_on"]],
};

const NIGHT_LIGHT_PRESETS = [
  { name: "Warm Ember", hex: "#f97316", rgb: [249, 115, 22] },
  { name: "Soft White", hex: "#ffedd5", rgb: [255, 237, 213] },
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
  { key: "firmware", configKey: "firmware", label: "Firmware sensor", domains: ["sensor", "text_sensor"] },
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

function derivePrefixes(entityId) {
  if (!entityId || !entityId.includes(".")) return [];
  const obj = entityId.split(".")[1] || "";
  const prefixes = new Set();
  if (obj) prefixes.add(obj);
  const stripped = obj.replace(/_(heater|space_heater|climate|power|thermostat)$/, "");
  if (stripped && stripped !== obj) prefixes.add(stripped);
  return [...prefixes];
}

function resolveHeaterEntities(hass, config) {
  const reg = hass?.entities || {};
  const states = hass?.states || {};
  const overrides = config?.entities || {};

  // 1. Determine primary entity
  let primary = config?.entity || "";
  if (!primary) {
    // Prefer librevee platform climate, then esphome h7131/librevee climate, then any heater climate
    const regEntries = Object.entries(reg);
    const libreveeClimate = regEntries.find(
      ([eid, e]) => eid.startsWith("climate.") && e?.platform === "librevee"
    );
    if (libreveeClimate) {
      primary = libreveeClimate[0];
    } else {
      const stateIds = Object.keys(states);
      primary =
        stateIds.find(
          (eid) => eid.startsWith("climate.") && /(librevee|h7131|govee|heater)/i.test(eid)
        ) ||
        stateIds.find((eid) => eid.startsWith("climate.")) ||
        stateIds.find(
          (eid) => eid.startsWith("switch.") && /(librevee|h7131|govee).*power/i.test(eid)
        ) ||
        "";
    }
  }

  const deviceId = config?.device_id || reg[primary]?.device_id || "";
  const prefixes = derivePrefixes(primary);

  // Build sibling pool: same device_id first, then prefix-matched entities
  const devicePool = deviceId
    ? Object.keys(reg).filter((eid) => reg[eid]?.device_id === deviceId)
    : [];

  const allStateIds = Object.keys(states);
  const prefixPool = prefixes.length
    ? allStateIds.filter((eid) => {
        const obj = eid.split(".")[1] || "";
        return prefixes.some((p) => obj === p || obj.startsWith(`${p}_`));
      })
    : [];

  const pool = [...new Set([...devicePool, ...prefixPool])];

  const map = { primary, deviceId };
  if (primary.startsWith("climate.")) map.climate = primary;
  if (primary.startsWith("switch.")) map.power = primary;

  const overrideKeyMap = {
    climate: ["climate"],
    power: ["power"],
    oscillation: ["oscillation"],
    childLock: ["child_lock", "childLock"],
    displaySleep: ["display_sleep", "displaySleep"],
    autoStop: ["auto_stop", "autoStop"],
    nightLight: ["night_light", "nightLight"],
    temperature: ["temperature"],
    mode: ["mode"],
    firmware: ["firmware", "firmware_version", "mcu_firmware_version"],
    shutdownTimer: ["shutdown_timer", "shutdownTimer"],
    cutoffRemaining: ["cutoff_remaining", "cutoffRemaining", "24_hour_cutoff_remaining"],
    connected: ["connected", "mcu_connected"],
    overheat: ["overheat"],
    tipOver: ["tip_over", "tipOver"],
    tempSensorFault: ["temperature_sensor_fault", "tempSensorFault"],
    autoShutdown24h: ["24_hour_auto_shutdown", "autoShutdown24h"],
    controlInhibited: ["control_inhibited", "controlInhibited"],
    displayActive: ["display", "displayActive"],
  };

  for (const [role, pairs] of Object.entries(ROLE_CANDIDATES)) {
    // Explicit override takes priority
    let explicit = "";
    for (const k of overrideKeyMap[role] || [role]) {
      if (overrides[k]) {
        explicit = overrides[k];
        break;
      }
    }
    if (explicit) {
      map[role] = explicit;
      continue;
    }
    if (map[role]) continue;

    let found = null;
    for (const [domain, suffix] of pairs) {
      // Direct prefix + suffix check in states
      if (suffix) {
        for (const p of prefixes) {
          const direct = `${domain}.${p}_${suffix}`;
          if (states[direct]) {
            found = direct;
            break;
          }
        }
        if (found) break;
      }

      // Exact suffix match inside sibling pool (device_id + prefix)
      const inPool = pool.find((eid) => {
        if (!eid.startsWith(`${domain}.`)) return false;
        const obj = eid.split(".")[1] || "";
        if (!suffix) return true;
        return obj === suffix || obj.endsWith(`_${suffix}`);
      });
      if (inPool) {
        found = inPool;
        break;
      }
    }

    if (found) map[role] = found;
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
  --lv-ember-ink: #ffffff;
  --lv-sky: #38bdf8;
  --lv-sky-soft: rgba(56, 189, 248, 0.15);
  --lv-sky-ink: #041d2c;
  --lv-ok: #34d399;
  --lv-amber: #f59e0b;
  --lv-amber-soft: rgba(245, 158, 11, 0.15);
  --lv-fault: #f87171;
  --lv-fault-soft: rgba(248, 113, 113, 0.16);
  --lv-surface: color-mix(in srgb, var(--primary-text-color) 4.5%, transparent);
  --lv-surface-hover: color-mix(in srgb, var(--primary-text-color) 8.5%, transparent);
  --lv-border: color-mix(in srgb, var(--primary-text-color) 10%, transparent);
  --lv-border-strong: color-mix(in srgb, var(--primary-text-color) 18%, transparent);
  --lv-radius: var(--ha-card-border-radius, 14px);
  --lv-ease: cubic-bezier(0.16, 1, 0.3, 1);
}

:host([data-theme="light"]) {
  --lv-ember: #ea580c;
  --lv-ember-bright: #f97316;
  --lv-ember-soft: rgba(234, 88, 12, 0.12);
  --lv-ember-ink: #ffffff;
  --lv-sky: #0284c7;
  --lv-sky-soft: rgba(2, 132, 199, 0.12);
  --lv-sky-ink: #ffffff;
  --lv-ok: #059669;
  --lv-amber: #d97706;
  --lv-amber-soft: rgba(217, 119, 6, 0.13);
  --lv-fault: #dc2626;
  --lv-fault-soft: rgba(220, 38, 38, 0.12);
  --lv-surface: color-mix(in srgb, var(--primary-text-color) 3.8%, transparent);
  --lv-surface-hover: color-mix(in srgb, var(--primary-text-color) 7.5%, transparent);
  --lv-border: color-mix(in srgb, var(--primary-text-color) 11%, transparent);
}

*,
*::before,
*::after {
  box-sizing: border-box;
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
  border-radius: 13px;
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
      ellipse 70% 34% at 50% 24%,
      color-mix(in srgb, var(--lv-ring-tint, var(--lv-ember)) var(--lv-ring-stage-alpha, 0%), transparent),
      transparent 72%
    ),
    var(--lv-surface);
  border: 1px solid var(--lv-border);
  transition: background 260ms ease, border-color 220ms ease;
}

.lv-stage[data-fault="true"] {
  border-color: color-mix(in srgb, var(--lv-fault) 46%, transparent);
}

.lv-svg {
  width: 100%;
  max-width: 248px;
  height: auto;
  display: block;
}

@container (max-width: 459px) {
  .lv-svg {
    max-width: 206px;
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
  border-radius: 10px;
  background: color-mix(in srgb, var(--lv-fault) 90%, #0f172a);
  color: #ffffff;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.2;
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.28);
  z-index: 2;
}

.lv-fault-badge[hidden] {
  display: none;
}

/* SVG Live Animations */
.lv-core-group,
.lv-ring-bar,
.lv-ring-wash,
.lv-fan-shimmer,
.lv-osc-arc {
  transition: opacity 280ms ease, fill 260ms ease, stroke 260ms ease;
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
  transform-origin: 160px 262px;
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
    transform: translateX(-26px);
    opacity: 0.55;
  }
  50% {
    transform: translateX(26px);
    opacity: 0.95;
  }
}

@media (prefers-reduced-motion: reduce) {
  .lv-stage * {
    animation: none !important;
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
  font-size: 17px;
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
  background: #64748b;
  transition: background 200ms ease, box-shadow 200ms ease;
}

.lv-dot[data-tone="ember"] {
  background: var(--lv-ember);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--lv-ember) 24%, transparent);
}
.lv-dot[data-tone="sky"] {
  background: var(--lv-sky);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--lv-sky) 24%, transparent);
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
  background: #64748b;
  box-shadow: none;
}

.lv-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.lv-room-readout {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  line-height: 1.1;
  cursor: pointer;
  padding: 2px 4px;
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
  width: 38px;
  height: 38px;
  border-radius: 11px;
  display: grid;
  place-items: center;
  cursor: pointer;
  flex: none;
  transition: background 140ms ease, color 140ms ease;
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
  background: var(--lv-sky);
  border-color: var(--lv-sky);
  color: var(--lv-sky-ink);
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
  min-height: 36px;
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

.lv-mode-btn[data-active="sky"] {
  background: var(--lv-sky);
  color: var(--lv-sky-ink);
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
  min-height: 36px;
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
  min-height: 36px;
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

/* Hover & Focus states */
.lv-gear:focus,
.lv-power-btn:focus,
.lv-step-btn:focus,
.lv-mode-btn:focus,
.lv-chip:focus,
.lv-chip-sub:focus,
.lv-room-readout:focus {
  outline: none;
}

@media (hover: hover) and (pointer: fine) {
  .lv-gear:hover,
  .lv-step-btn:hover:not(:disabled),
  .lv-chip:hover:not(:disabled),
  .lv-chip-sub:hover:not(:disabled),
  .lv-room-readout:hover {
    background: var(--lv-surface-hover);
    color: var(--primary-text-color);
  }
  .lv-mode-btn:hover:not(:disabled):not([data-active="ember"]):not([data-active="sky"]) {
    background: var(--lv-surface-hover);
    color: var(--primary-text-color);
  }
  .lv-power-btn:hover:not(:disabled):not([data-state="heating"]):not([data-state="fan"]) {
    background: var(--lv-surface-hover);
  }
  .lv-gear:focus-visible,
  .lv-power-btn:focus-visible,
  .lv-step-btn:focus-visible,
  .lv-mode-btn:focus-visible,
  .lv-chip:focus-visible,
  .lv-chip-sub:focus-visible,
  .lv-room-readout:focus-visible {
    outline: 2px solid var(--lv-ember);
    outline-offset: 2px;
  }
}

/* Controls, Night Light & Safety Sheet (<dialog>) */
dialog.lv-dialog {
  border: 1px solid var(--lv-border-strong);
  border-radius: 16px;
  background: var(--ha-card-background, var(--card-background-color, #1e242d));
  color: var(--primary-text-color);
  padding: 0;
  max-width: 460px;
  width: calc(100vw - 32px);
  max-height: 86dvh;
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.45);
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
  width: 36px;
  height: 36px;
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
  min-height: 36px;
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
  height: 8px;
  border-radius: 999px;
  background: linear-gradient(
    to right,
    var(--lv-slider-accent, var(--lv-ember)) 0%,
    var(--lv-slider-accent, var(--lv-ember)) var(--lv-fill, 0%),
    color-mix(in srgb, var(--primary-text-color) 14%, transparent) var(--lv-fill, 0%),
    color-mix(in srgb, var(--primary-text-color) 14%, transparent) 100%
  );
  cursor: pointer;
  margin: 4px 0;
}

.lv-slider::-webkit-slider-thumb {
  -webkit-appearance: none;
  appearance: none;
  width: 22px;
  height: 22px;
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
  width: 34px;
  height: 34px;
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
  width: 34px;
  height: 34px;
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
  min-width: 34px;
  height: 34px;
  padding: 0 10px;
  border-radius: 9px;
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
`;

const SVG_MARKUP = `
<svg class="lv-svg" viewBox="0 0 320 296" role="img" aria-label="Govee H7131 space heater illustration">
  <defs>
    <radialGradient id="lv-floor-shadow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#000000" stop-opacity="0.36"/>
      <stop offset="62%" stop-color="#000000" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="#000000" stop-opacity="0"/>
    </radialGradient>

    <!-- Pearl-white sculptural matte housing (default) -->
    <linearGradient id="lv-shell-white" x1="0" y1="0" x2="1" y2="0.18">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="46%" stop-color="#f3f6fa"/>
      <stop offset="82%" stop-color="#e3eaf2"/>
      <stop offset="100%" stop-color="#d2dce8"/>
    </linearGradient>

    <!-- Sleek charcoal-black housing (finish: "black") -->
    <linearGradient id="lv-shell-black" x1="0" y1="0" x2="1" y2="0.18">
      <stop offset="0%" stop-color="#334155"/>
      <stop offset="45%" stop-color="#1f2937"/>
      <stop offset="85%" stop-color="#151c27"/>
      <stop offset="100%" stop-color="#0f151f"/>
    </linearGradient>

    <linearGradient id="lv-base-collar" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#2a3547"/>
      <stop offset="100%" stop-color="#0c121d"/>
    </linearGradient>

    <linearGradient id="lv-grille-cavity" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#090e17"/>
      <stop offset="100%" stop-color="#141e2e"/>
    </linearGradient>

    <!-- Live PTC ceramic heating core glow -->
    <radialGradient id="lv-ptc-core" cx="50%" cy="52%" r="54%">
      <stop offset="0%" stop-color="#fef3c7" stop-opacity="0.98"/>
      <stop offset="28%" stop-color="#fb923c" stop-opacity="0.94"/>
      <stop offset="64%" stop-color="#ea580c" stop-opacity="0.68"/>
      <stop offset="100%" stop-color="#7c2d12" stop-opacity="0"/>
    </radialGradient>

    <!-- Cool sky shimmer for Fan-Only mode -->
    <radialGradient id="lv-fan-core" cx="50%" cy="52%" r="54%">
      <stop offset="0%" stop-color="#e0f2fe" stop-opacity="0.86"/>
      <stop offset="35%" stop-color="#38bdf8" stop-opacity="0.62"/>
      <stop offset="72%" stop-color="#0284c7" stop-opacity="0.28"/>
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

    <filter id="lv-ring-glow" x="-30%" y="-120%" width="160%" height="340%">
      <feGaussianBlur stdDeviation="4.2" result="blur"/>
      <feMerge>
        <feMergeNode in="blur"/>
        <feMergeNode in="SourceGraphic"/>
      </feMerge>
    </filter>

    <filter id="lv-core-blur" x="-25%" y="-25%" width="150%" height="150%">
      <feGaussianBlur stdDeviation="5.5"/>
    </filter>

    <clipPath id="lv-shell-clip">
      <rect x="94" y="40" width="132" height="214" rx="28"/>
    </clipPath>

    <clipPath id="lv-grille-clip">
      <rect x="114" y="102" width="92" height="132" rx="16"/>
    </clipPath>
  </defs>

  <!-- Grounded ambient floor shadow -->
  <ellipse cx="160" cy="278" rx="86" ry="10" fill="url(#lv-floor-shadow)"/>

  <!-- Gentle oscillating base arc cue (visible when Swing is active) -->
  <g class="lv-osc-group">
    <path class="lv-osc-arc"
          d="M92,265 Q160,282 228,265"
          fill="none" stroke="var(--lv-ember)" stroke-width="2" stroke-linecap="round"
          stroke-dasharray="4 5" opacity="0.55"/>
    <circle class="lv-osc-dot" cx="160" cy="272" r="3.4" fill="var(--lv-ember)"/>
  </g>

  <!-- Dark recessed circular pedestal / oscillating base collar -->
  <rect x="118" y="248" width="84" height="24" rx="9" fill="url(#lv-base-collar)" stroke="rgba(255,255,255,0.12)" stroke-width="1.2"/>
  <rect x="132" y="259" width="56" height="2.8" rx="1.4" fill="rgba(148,163,184,0.30)"/>

  <!-- Main Govee H7131 sculptural rounded-square tower housing -->
  <rect class="lv-shell-body" x="94" y="40" width="132" height="214" rx="28" fill="url(#lv-shell-white)"/>

  <!-- Shell interior details (bevels + floating RGB ambient light ring + soft wash) -->
  <g clip-path="url(#lv-shell-clip)">
    <!-- Subtle sculptural side shading -->
    <rect class="lv-bevel-left" x="94" y="40" width="12" height="214" fill="#ffffff" opacity="0.34"/>
    <rect class="lv-bevel-right" x="212" y="40" width="14" height="214" fill="#64748b" opacity="0.16"/>

    <!-- Ambient night-light soft wash spilling onto white/dark shell -->
    <rect class="lv-ring-wash" x="90" y="61" width="140" height="36" fill="#f97316" opacity="0.22" filter="url(#lv-core-blur)"/>

    <!-- Recessed dark upper neck groove -->
    <rect x="94" y="74" width="132" height="10" fill="#182232"/>

    <!-- Signature floating RGB ambient light ring -->
    <rect class="lv-ring-bar" x="94" y="76" width="132" height="6" fill="#f97316" opacity="0.92" filter="url(#lv-ring-glow)"/>
    <rect class="lv-ring-core" x="108" y="77.8" width="104" height="2.4" rx="1.2" fill="#ffffff" opacity="0.52"/>
  </g>

  <!-- Crisp outer rim highlight -->
  <rect class="lv-shell-rim" x="94" y="40" width="132" height="214" rx="28" fill="none" stroke="rgba(255,255,255,0.68)" stroke-width="1.6"/>

  <!-- Angled dark top touch-control panel with 5 live micro-LED indicators -->
  <rect x="122" y="51" width="76" height="13" rx="6.5" fill="#172130" stroke="rgba(255,255,255,0.12)" stroke-width="0.9"/>
  <g class="lv-top-leds">
    <!-- 1: Wi-Fi / MCU link, 2: Mode, 3: Power (center), 4: Swing, 5: Child lock -->
    <circle class="lv-led-link" cx="134" cy="57.5" r="2.1" fill="#34d399"/>
    <circle class="lv-led-mode" cx="147" cy="57.5" r="2.1" fill="#64748b"/>
    <circle class="lv-led-power" cx="160" cy="57.5" r="2.7" fill="#fb923c"/>
    <circle class="lv-led-swing" cx="173" cy="57.5" r="2.1" fill="#64748b"/>
    <circle class="lv-led-lock" cx="186" cy="57.5" r="2.1" fill="#64748b"/>
  </g>

  <!-- Front recessed dark mesh grille -->
  <rect x="114" y="102" width="92" height="132" rx="16" fill="url(#lv-grille-cavity)"/>
  <g clip-path="url(#lv-grille-clip)">
    <!-- Live PTC ceramic heating core glow -->
    <g class="lv-core-group" opacity="0">
      <rect x="124" y="116" width="72" height="104" rx="10" fill="#f97316" opacity="0.34" filter="url(#lv-core-blur)"/>
      <ellipse cx="160" cy="170" rx="54" ry="64" fill="url(#lv-ptc-core)"/>
    </g>

    <!-- Live Fan-Only cool sky shimmer -->
    <g class="lv-fan-shimmer" opacity="0">
      <ellipse cx="160" cy="168" rx="52" ry="62" fill="url(#lv-fan-core)"/>
    </g>

    <!-- Vertical louver slats -->
    <g fill="#0b111c" opacity="0.86">
      <rect x="122" y="102" width="5" height="132"/>
      <rect x="133.5" y="102" width="5" height="132"/>
      <rect x="145" y="102" width="5" height="132"/>
      <rect x="157.5" y="102" width="5" height="132"/>
      <rect x="170" y="102" width="5" height="132"/>
      <rect x="181.5" y="102" width="5" height="132"/>
      <rect x="193" y="102" width="5" height="132"/>
    </g>

    <!-- Subtle horizontal structural baffle crossbars -->
    <rect x="114" y="135" width="92" height="2.8" fill="#080d16" opacity="0.72"/>
    <rect x="114" y="168" width="92" height="2.8" fill="#080d16" opacity="0.72"/>
    <rect x="114" y="201" width="92" height="2.8" fill="#080d16" opacity="0.72"/>
  </g>

  <!-- Grille recessed bevel outline -->
  <rect x="114" y="102" width="92" height="132" rx="16" fill="none" stroke="rgba(15,23,42,0.42)" stroke-width="2"/>

  <!-- Subtle rising warm heat ribbons (animated when heating) -->
  <g class="lv-heat-ribbons" fill="none" stroke="url(#lv-ribbon-grad)" stroke-width="2.4" stroke-linecap="round">
    <path class="lv-heat-ribbon lv-heat-ribbon-1" d="M68,198 Q60,174 69,150 Q78,126 68,104"/>
    <path class="lv-heat-ribbon lv-heat-ribbon-2" d="M252,196 Q260,172 251,148 Q242,124 252,102"/>
    <path class="lv-heat-ribbon lv-heat-ribbon-3" d="M160,34 Q154,23 161,13"/>
  </g>

  <!-- Subtle cool airflow wisps (animated in Fan-Only mode) -->
  <g class="lv-fan-wisps" fill="none" stroke="url(#lv-wisp-grad)" stroke-width="2.2" stroke-linecap="round">
    <path class="lv-fan-wisp lv-fan-wisp-1" d="M234,136 Q254,130 274,136"/>
    <path class="lv-fan-wisp lv-fan-wisp-2" d="M238,166 Q260,160 282,166"/>
    <path class="lv-fan-wisp lv-fan-wisp-3" d="M234,196 Q254,190 274,196"/>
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
    this._pendingTemp = null;
    this._tempCommitTimer = null;
    this._pendingBri = null;
    this._briCommitTimer = null;
    this._dlgOpenSection = null;
    this._lastModel = null;
  }

  static getStubConfig(hass) {
    const states = hass?.states || {};
    const found =
      Object.keys(states).find(
        (eid) => eid.startsWith("climate.") && /(librevee|h7131|govee|heater)/i.test(eid)
      ) || Object.keys(states).find((eid) => eid.startsWith("climate."));
    return {
      ...(found ? { entity: found } : {}),
      finish: "white",
    };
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
    return 4;
  }

  setConfig(config) {
    this._config = { finish: "white", ...(config || {}) };
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  disconnectedCallback() {
    window.clearTimeout(this._tempCommitTimer);
    window.clearTimeout(this._briCommitTimer);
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

  _buildDom() {
    if (this._built) return;
    this._built = true;

    this.shadowRoot.innerHTML = `
      <style>${STYLES}</style>
      <ha-card>
        <div class="lv-shell">
          <div class="lv-stage" data-activity="off" data-swing="off" data-fault="false">
            <div class="lv-fault-badge" hidden>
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
                <p class="lv-subtitle">
                  <span class="lv-dot" data-tone="muted"></span>
                  <span class="lv-subtext">Standby</span>
                </p>
              </div>
              <div class="lv-header-right">
                <div class="lv-room-readout" role="button" tabindex="0" title="Room temperature">
                  <span class="lv-room-temp">--°</span>
                  <span class="lv-room-caption">Room</span>
                </div>
                <button class="lv-gear" type="button" title="Heater settings" aria-label="Heater settings">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                    <path d="M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z"/>
                  </svg>
                </button>
              </div>
            </div>

            <div class="lv-primary-bar">
              <button class="lv-power-btn" type="button" data-state="off" aria-label="Power">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                  <path d="M16.56,5.44L15.11,6.89C16.84,7.94 18,9.83 18,12A6,6 0 0,1 12,18A6,6 0 0,1 6,12C6,9.83 7.16,7.94 8.88,6.88L7.44,5.44C5.36,6.88 4,9.28 4,12A8,8 0 0,0 12,20A8,8 0 0,0 20,12C20,9.28 18.64,6.88 16.56,5.44M13,3H11V13H13"/>
                </svg>
              </button>

              <div class="lv-stepper" data-dim="false">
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
        </div>
      </ha-card>

      <dialog class="lv-dialog">
        <div class="lv-dlg-head">
          <h3 class="lv-dlg-title">Heater controls</h3>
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
      ringBar: r.querySelector(".lv-ring-bar"),
      ringCore: r.querySelector(".lv-ring-core"),
      ledLink: r.querySelector(".lv-led-link"),
      ledMode: r.querySelector(".lv-led-mode"),
      ledPower: r.querySelector(".lv-led-power"),
      ledSwing: r.querySelector(".lv-led-swing"),
      ledLock: r.querySelector(".lv-led-lock"),
      coreGroup: r.querySelector(".lv-core-group"),
      fanShimmer: r.querySelector(".lv-fan-shimmer"),
      title: r.querySelector(".lv-title"),
      dot: r.querySelector(".lv-dot"),
      subtext: r.querySelector(".lv-subtext"),
      roomReadout: r.querySelector(".lv-room-readout"),
      roomTemp: r.querySelector(".lv-room-temp"),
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
    };

    // Event bindings
    this._els.roomReadout.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._fireMoreInfo(this._map.temperature || this._map.climate);
    });
    this._els.roomReadout.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        this._fireMoreInfo(this._map.temperature || this._map.climate);
      }
    });

    this._els.gear.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._openSheet("all");
    });

    this._els.powerBtn.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._togglePower();
    });

    this._els.stepDown.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._stepTarget(-1);
    });

    this._els.stepUp.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._stepTarget(1);
    });

    this._els.modeBtns.forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.currentTarget.blur();
        this._selectMode(btn.dataset.mode);
      });
    });

    this._els.swingChip.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._toggleSwing();
    });

    this._els.nlToggle.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._toggleNightLight();
    });

    this._els.nlTune.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._openSheet("night_light");
    });

    this._els.lockChip.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._toggleChildLock();
    });

    this._els.moreChip.addEventListener("click", (e) => {
      e.currentTarget.blur();
      this._openSheet("all");
    });

    r.querySelector(".lv-dlg-close").addEventListener("click", () => this._els.dialog.close());
    this._els.dialog.addEventListener("click", (e) => {
      if (e.target === this._els.dialog) this._els.dialog.close();
    });
  }

  _collectModel() {
    const climate = this._state("climate");
    const powerSw = this._state("power");
    const oscSw = this._state("oscillation");
    const lockSw = this._state("childLock");
    const nl = this._state("nightLight");
    const tempSensor = this._state("temperature");
    const modeSensor = this._state("mode");
    const connBin = this._state("connected");
    const displaySleep = this._state("displaySleep");
    const autoStop = this._state("autoStop");
    const shutdownTimer = this._state("shutdownTimer");
    const cutoffRemaining = this._state("cutoffRemaining");
    const firmware = this._state("firmware");

    const unit = this._hass?.config?.unit_system?.temperature || "°F";
    const isCelsius = unit.includes("C");

    // Online status
    const climateUsable = isUsableState(climate);
    const powerUsable = isUsableState(powerSw);
    const hasEntities = Boolean(climate || powerSw || nl);
    let online = true;
    if (connBin && isUsableState(connBin)) {
      online = connBin.state === "on";
    } else if (hasEntities) {
      online = climateUsable || powerUsable;
    }

    // Power & HVAC mode
    const hvacMode = climateUsable ? String(climate.state).toLowerCase() : "off";
    const hvacAction = String(climate?.attributes?.hvac_action || "").toLowerCase();
    const fanMode = String(climate?.attributes?.fan_mode || "").toLowerCase();
    const presetMode = String(climate?.attributes?.preset_mode || "").toLowerCase();
    const sensorMode = isUsableState(modeSensor) ? String(modeSensor.state).toLowerCase() : "";

    let powerOn = false;
    if (climateUsable) {
      powerOn = hvacMode !== "off";
    } else if (powerUsable) {
      powerOn = powerSw.state === "on";
    }

    // Canonical mode: "auto" | "low" | "medium" | "high" | "fan" | "off"
    let activeMode = "off";
    if (powerOn) {
      const combined = `${presetMode} ${fanMode} ${sensorMode}`;
      if (hvacMode === "fan_only" || /\bfan\b/.test(sensorMode)) {
        activeMode = "fan";
      } else if (hvacMode === "auto" || hvacMode === "heat_cool" || /\bauto\b/.test(combined)) {
        activeMode = "auto";
      } else if (/\bhigh\b|gear_?3|\b3\b/.test(combined)) {
        activeMode = "high";
      } else if (/\bmed|\bmedium\b|gear_?2|\b2\b/.test(combined)) {
        activeMode = "medium";
      } else if (/\blow\b|gear_?1|\b1\b/.test(combined)) {
        activeMode = "low";
      } else {
        activeMode = "high";
      }
    }

    // Room & Target temperatures
    const roomFromClimate = Number(climate?.attributes?.current_temperature);
    const roomFromSensor = isUsableState(tempSensor) ? Number(tempSensor.state) : NaN;
    const roomTemp = Number.isFinite(roomFromSensor)
      ? roomFromSensor
      : Number.isFinite(roomFromClimate)
        ? roomFromClimate
        : null;

    const minTemp = Number.isFinite(Number(climate?.attributes?.min_temp))
      ? Number(climate.attributes.min_temp)
      : isCelsius
        ? 5
        : 41;
    const maxTemp = Number.isFinite(Number(climate?.attributes?.max_temp))
      ? Number(climate.attributes.max_temp)
      : isCelsius
        ? 30
        : 86;
    const tempStep = Number.isFinite(Number(climate?.attributes?.target_temp_step))
      ? Number(climate.attributes.target_temp_step)
      : isCelsius
        ? 0.5
        : 1;

    const attrTarget = Number(climate?.attributes?.temperature);
    const liveTarget = Number.isFinite(attrTarget) ? attrTarget : isCelsius ? 21 : 70;
    const targetTemp = this._pendingTemp !== null ? this._pendingTemp : liveTarget;

    // Activity: "heating" | "holding" | "fan" | "off" | "offline"
    let activity = "off";
    if (!online) {
      activity = "offline";
    } else if (!powerOn) {
      activity = "off";
    } else if (activeMode === "fan" || hvacAction === "fan") {
      activity = "fan";
    } else if (hvacAction === "idle") {
      activity = "holding";
    } else if (hvacAction === "heating") {
      activity = "heating";
    } else if (activeMode === "auto" && roomTemp !== null && roomTemp >= targetTemp) {
      activity = "holding";
    } else {
      activity = "heating";
    }

    // Heat intensity (0..1) for ceramic core glow
    let coreIntensity = 0;
    if (activity === "heating") {
      if (activeMode === "low") coreIntensity = 0.48;
      else if (activeMode === "medium") coreIntensity = 0.74;
      else if (activeMode === "high") coreIntensity = 1.0;
      else coreIntensity = 0.78; // auto heating
    } else if (activity === "holding") {
      coreIntensity = 0.22;
    }

    // Oscillation / Swing
    const swingModes = climate?.attributes?.swing_modes || [];
    const climateSwingMode = String(climate?.attributes?.swing_mode || "").toLowerCase();
    const hasSwing = Boolean(oscSw || swingModes.length > 0);
    const swingOn = oscSw
      ? oscSw.state === "on"
      : Boolean(climateSwingMode && climateSwingMode !== "off" && climateSwingMode !== "none");

    // Child lock
    const hasChildLock = Boolean(lockSw);
    const childLockOn = lockSw
      ? lockSw.state === "on" || lockSw.state === "locked"
      : false;

    // Night light
    const hasNightLight = Boolean(nl);
    const nlOn = nl?.state === "on";
    const nlRgb = Array.isArray(nl?.attributes?.rgb_color)
      ? nl.attributes.rgb_color
      : [249, 115, 22];
    const nlHex = rgbToHex(nlRgb);
    const nlBriRaw = Number(nl?.attributes?.brightness ?? (nlOn ? 204 : 0));
    const nlBriPct =
      this._pendingBri !== null
        ? this._pendingBri
        : nlOn
          ? Math.max(1, Math.round((nlBriRaw * 100) / 255))
          : 0;

    // Safety faults
    const faults = [];
    if (this._state("overheat")?.state === "on") faults.push("Overheat protection");
    if (this._state("tipOver")?.state === "on") faults.push("Tip-over triggered");
    if (this._state("tempSensorFault")?.state === "on") faults.push("Temp sensor fault");
    if (this._state("autoShutdown24h")?.state === "on") faults.push("24h auto-shutdown");
    if (this._state("controlInhibited")?.state === "on") faults.push("Controls inhibited");

    // Title
    const name =
      this._config.name ||
      climate?.attributes?.friendly_name ||
      powerSw?.attributes?.friendly_name ||
      "Space heater";

    // Subtitle
    const modeDisplay = {
      auto: "Auto",
      low: "Low",
      medium: "Medium",
      high: "High",
      fan: "Fan only",
    };
    let subtitle = "Standby";
    let dotTone = "muted";
    if (!online) {
      subtitle = "Offline";
      dotTone = "muted";
    } else if (faults.length > 0) {
      subtitle = faults[0];
      dotTone = "fault";
    } else if (!powerOn) {
      subtitle = "Standby";
      dotTone = "muted";
    } else if (activity === "fan") {
      subtitle = "Fan only";
      dotTone = "sky";
    } else if (activity === "holding") {
      const tStr = this._formatTemp(targetTemp, tempStep);
      subtitle = `Auto · Holding ${tStr}°`;
      dotTone = "ember";
    } else if (activeMode === "auto") {
      subtitle = `Heating · Auto`;
      dotTone = "ember";
    } else {
      subtitle = `Heating · ${modeDisplay[activeMode] || "On"}`;
      dotTone = "ember";
    }

    return {
      hasEntities,
      online,
      powerOn,
      hvacMode,
      activeMode,
      activity,
      coreIntensity,
      unit,
      isCelsius,
      roomTemp,
      targetTemp,
      minTemp,
      maxTemp,
      tempStep,
      hasClimate: Boolean(climate),
      hasSwing,
      swingOn,
      hasChildLock,
      childLockOn,
      hasNightLight,
      nlOn,
      nlRgb,
      nlHex,
      nlBriPct,
      faults,
      name,
      subtitle,
      dotTone,
      displaySleep,
      autoStop,
      shutdownTimer,
      cutoffRemaining,
      firmware,
      climate,
      powerSw,
      oscSw,
      lockSw,
      nl,
    };
  }

  _formatTemp(val, step = 1) {
    if (!Number.isFinite(Number(val))) return "--";
    return step < 1 ? Number(val).toFixed(1) : String(Math.round(Number(val)));
  }

  _togglePower() {
    if (!this._hass || !this._lastModel) return;
    const { climate, powerSw, powerOn } = this._lastModel;
    if (climate) {
      const modes = climate.attributes?.hvac_modes || [];
      if (powerOn) {
        if (modes.includes("off")) {
          this._hass.callService("climate", "set_hvac_mode", {
            entity_id: climate.entity_id,
            hvac_mode: "off",
          });
        } else {
          this._hass.callService("climate", "turn_off", { entity_id: climate.entity_id });
        }
      } else {
        const targetMode =
          (this._lastActiveHvacMode && modes.includes(this._lastActiveHvacMode)
            ? this._lastActiveHvacMode
            : null) ||
          (modes.includes("heat")
            ? "heat"
            : modes.includes("auto")
              ? "auto"
              : modes.includes("heat_cool")
                ? "heat_cool"
                : modes.find((m) => m !== "off"));
        if (targetMode) {
          this._hass.callService("climate", "set_hvac_mode", {
            entity_id: climate.entity_id,
            hvac_mode: targetMode,
          });
        } else {
          this._hass.callService("climate", "turn_on", { entity_id: climate.entity_id });
        }
      }
    } else if (powerSw) {
      this._hass.callService("switch", powerOn ? "turn_off" : "turn_on", {
        entity_id: powerSw.entity_id,
      });
    }
  }

  _stepTarget(dir) {
    if (!this._hass || !this._lastModel?.climate) return;
    const { climate, targetTemp, minTemp, maxTemp, tempStep } = this._lastModel;
    const next = clamp(
      Math.round((targetTemp + dir * tempStep) / tempStep) * tempStep,
      minTemp,
      maxTemp
    );
    this._pendingTemp = next;
    this._els.targetVal.textContent = `${this._formatTemp(next, tempStep)}°`;
    window.clearTimeout(this._tempCommitTimer);
    this._tempCommitTimer = window.setTimeout(() => {
      const committed = this._pendingTemp;
      this._pendingTemp = null;
      if (committed === null || !this._hass) return;
      this._hass.callService("climate", "set_temperature", {
        entity_id: climate.entity_id,
        temperature: committed,
      });
    }, 260);
  }

  _selectMode(modeKey) {
    if (!this._hass || !this._lastModel) return;
    const { climate, powerSw } = this._lastModel;
    if (!climate) {
      if (powerSw && powerSw.state !== "on") {
        this._hass.callService("switch", "turn_on", { entity_id: powerSw.entity_id });
      }
      return;
    }

    const eid = climate.entity_id;
    const hvacModes = (climate.attributes?.hvac_modes || []).map((m) => String(m).toLowerCase());
    const fanModes = climate.attributes?.fan_modes || [];
    const presetModes = climate.attributes?.preset_modes || [];

    if (modeKey === "fan") {
      if (hvacModes.includes("fan_only")) {
        this._lastActiveHvacMode = "fan_only";
        this._hass.callService("climate", "set_hvac_mode", { entity_id: eid, hvac_mode: "fan_only" });
        return;
      }
      const pFan = matchOption(presetModes, ["fan_only", "fan"]);
      if (pFan) {
        this._hass.callService("climate", "set_preset_mode", { entity_id: eid, preset_mode: pFan });
        return;
      }
      const fFan = matchOption(fanModes, ["fan_only", "fan"]);
      if (fFan) {
        this._hass.callService("climate", "set_fan_mode", { entity_id: eid, fan_mode: fFan });
      }
      return;
    }

    if (modeKey === "auto") {
      if (hvacModes.includes("auto")) {
        this._lastActiveHvacMode = "auto";
        this._hass.callService("climate", "set_hvac_mode", { entity_id: eid, hvac_mode: "auto" });
        return;
      }
      if (hvacModes.includes("heat_cool")) {
        this._lastActiveHvacMode = "heat_cool";
        this._hass.callService("climate", "set_hvac_mode", { entity_id: eid, hvac_mode: "heat_cool" });
        return;
      }
      if (hvacModes.includes("heat") && climate.state !== "heat") {
        this._lastActiveHvacMode = "heat";
        this._hass.callService("climate", "set_hvac_mode", { entity_id: eid, hvac_mode: "heat" });
      }
      const pAuto = matchOption(presetModes, ["auto", "eco"]);
      if (pAuto) {
        this._hass.callService("climate", "set_preset_mode", { entity_id: eid, preset_mode: pAuto });
        return;
      }
      const fAuto = matchOption(fanModes, ["auto"]);
      if (fAuto) {
        this._hass.callService("climate", "set_fan_mode", { entity_id: eid, fan_mode: fAuto });
      }
      return;
    }

    // Heating gear: low | medium | high
    const gearPatterns = {
      low: ["low", "gear_1", "level_1", "1"],
      medium: ["medium", "med", "mid", "gear_2", "level_2", "2"],
      high: ["high", "gear_3", "level_3", "3"],
    }[modeKey] || [modeKey];

    const runAfterHeat = (fn) => {
      if (hvacModes.includes("heat") && String(climate.state).toLowerCase() !== "heat") {
        this._lastActiveHvacMode = "heat";
        Promise.resolve(
          this._hass.callService("climate", "set_hvac_mode", { entity_id: eid, hvac_mode: "heat" })
        )
          .catch(() => {})
          .finally(() => fn());
      } else {
        fn();
      }
    };

    const matchedFan = matchOption(fanModes, gearPatterns);
    if (matchedFan) {
      runAfterHeat(() => {
        this._hass.callService("climate", "set_fan_mode", { entity_id: eid, fan_mode: matchedFan });
      });
      return;
    }
    const matchedPreset = matchOption(presetModes, gearPatterns);
    if (matchedPreset) {
      runAfterHeat(() => {
        this._hass.callService("climate", "set_preset_mode", {
          entity_id: eid,
          preset_mode: matchedPreset,
        });
      });
    } else {
      runAfterHeat(() => {});
    }
  }

  _toggleSwing() {
    if (!this._hass || !this._lastModel) return;
    const { oscSw, climate, swingOn } = this._lastModel;
    if (oscSw) {
      this._hass.callService("switch", swingOn ? "turn_off" : "turn_on", {
        entity_id: oscSw.entity_id,
      });
      return;
    }
    const swingModes = climate?.attributes?.swing_modes || [];
    if (climate && swingModes.length) {
      const offOpt = matchOption(swingModes, ["off", "none"]) || swingModes[0];
      const onOpt =
        matchOption(swingModes, ["horizontal", "on", "both", "swing"]) ||
        swingModes.find((m) => m !== offOpt) ||
        swingModes[0];
      this._hass.callService("climate", "set_swing_mode", {
        entity_id: climate.entity_id,
        swing_mode: swingOn ? offOpt : onOpt,
      });
    }
  }

  _toggleNightLight() {
    if (!this._hass || !this._lastModel?.nl) return;
    const { nl, nlOn } = this._lastModel;
    this._hass.callService("light", nlOn ? "turn_off" : "turn_on", {
      entity_id: nl.entity_id,
    });
  }

  _setNightLightColor(rgb) {
    if (!this._hass || !this._lastModel?.nl) return;
    this._applyRingVisuals(true, rgbToHex(rgb), Math.max(25, this._lastModel.nlBriPct || 80));
    this._hass.callService("light", "turn_on", {
      entity_id: this._lastModel.nl.entity_id,
      rgb_color: rgb,
    });
  }

  _setNightLightBrightness(pct, immediate = false) {
    if (!this._hass || !this._lastModel?.nl) return;
    const clamped = clamp(Math.round(pct), 0, 100);
    this._pendingBri = clamped;
    this._applyRingVisuals(clamped > 0, this._lastModel.nlHex, clamped);
    window.clearTimeout(this._briCommitTimer);
    const commit = () => {
      const val = this._pendingBri;
      this._pendingBri = null;
      if (val === null || !this._hass || !this._lastModel?.nl) return;
      if (val <= 0) {
        this._hass.callService("light", "turn_off", { entity_id: this._lastModel.nl.entity_id });
      } else {
        this._hass.callService("light", "turn_on", {
          entity_id: this._lastModel.nl.entity_id,
          brightness: Math.max(1, Math.round((val * 255) / 100)),
        });
      }
    };
    if (immediate) commit();
    else this._briCommitTimer = window.setTimeout(commit, 160);
  }

  _toggleChildLock() {
    if (!this._hass || !this._lastModel?.lockSw) return;
    const { lockSw, childLockOn } = this._lastModel;
    if (lockSw.entity_id.startsWith("lock.")) {
      this._hass.callService("lock", childLockOn ? "unlock" : "lock", {
        entity_id: lockSw.entity_id,
      });
    } else {
      this._hass.callService("switch", childLockOn ? "turn_off" : "turn_on", {
        entity_id: lockSw.entity_id,
      });
    }
  }

  _applyRingVisuals(on, hex, briPct) {
    if (!this._els) return;
    const factor = on ? clamp(0.28 + (briPct / 100) * 0.72, 0.25, 1) : 0;
    this._els.ringBar.setAttribute("fill", on ? hex : "#475569");
    this._els.ringBar.setAttribute("opacity", on ? factor.toFixed(2) : "0.26");
    this._els.ringCore.setAttribute("opacity", on ? (factor * 0.56).toFixed(2) : "0");
    this._els.ringWash.setAttribute("fill", on ? hex : "#fb923c");
    this._els.ringWash.setAttribute("opacity", on ? (factor * 0.30).toFixed(2) : "0");
    this._els.stage.style.setProperty("--lv-ring-tint", on ? hex : "var(--lv-ember)");
    this._els.stage.style.setProperty(
      "--lv-ring-stage-alpha",
      on ? `${Math.round(factor * 15)}%` : "0%"
    );
  }

  _openSheet(section = "all") {
    this._dlgOpenSection = section;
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
    body.innerHTML = "";
    this._els.dlgTitle.textContent = `${m.name}`;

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
      row.innerHTML = `<span class="lv-row-label">${escapeHtml(label)}</span>`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lv-switch";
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
      row.innerHTML = `
        <span class="lv-row-label">${escapeHtml(label)}</span>
        <span class="lv-row-val" ${tone ? `data-tone="${tone}"` : ""}>${escapeHtml(value)}</span>
      `;
      card.appendChild(row);
    };

    // 1. Night light section
    if (m.hasNightLight) {
      const nlCard = addSection("Night light", "night_light");
      addToggleRow(nlCard, "Ambient ring light", m.nlOn, !m.online, (next) => {
        this._hass.callService("light", next ? "turn_on" : "turn_off", {
          entity_id: m.nl.entity_id,
        });
      });

      // Brightness slider
      const sliderWrap = document.createElement("div");
      sliderWrap.className = "lv-slider-row";
      const briVal = m.nlOn ? m.nlBriPct : 0;
      sliderWrap.innerHTML = `
        <div class="lv-slider-head">
          <span>Brightness</span>
          <strong class="lv-bri-label">${briVal}%</strong>
        </div>
        <input class="lv-slider lv-bri-slider" type="range" min="0" max="100" step="1" value="${briVal}" aria-label="Night light brightness" />
      `;
      const slider = sliderWrap.querySelector(".lv-bri-slider");
      const briLabel = sliderWrap.querySelector(".lv-bri-label");
      slider.style.setProperty("--lv-fill", `${briVal}%`);
      slider.style.setProperty("--lv-slider-accent", m.nlOn ? m.nlHex : "var(--lv-ember)");
      slider.disabled = !m.online;
      slider.addEventListener("input", () => {
        const v = Number(slider.value);
        briLabel.textContent = `${v}%`;
        slider.style.setProperty("--lv-fill", `${v}%`);
        this._setNightLightBrightness(v, false);
      });
      slider.addEventListener("change", () => {
        this._setNightLightBrightness(Number(slider.value), true);
      });
      nlCard.appendChild(sliderWrap);

      // RGB preset swatches + native color picker
      const swatchRow = document.createElement("div");
      swatchRow.className = "lv-swatches";
      for (const preset of NIGHT_LIGHT_PRESETS) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "lv-swatch-btn";
        b.style.background = preset.hex;
        b.title = preset.name;
        b.setAttribute("aria-label", preset.name);
        if (m.nlOn && m.nlHex.toLowerCase() === preset.hex.toLowerCase()) {
          b.dataset.selected = "true";
        }
        b.disabled = !m.online;
        b.addEventListener("click", () => {
          swatchRow.querySelectorAll(".lv-swatch-btn").forEach((el) => {
            el.dataset.selected = el === b ? "true" : "false";
          });
          slider.style.setProperty("--lv-slider-accent", preset.hex);
          this._setNightLightColor(preset.rgb);
        });
        swatchRow.appendChild(b);
      }

      const customWrap = document.createElement("label");
      customWrap.className = "lv-color-picker-wrap";
      customWrap.title = "Custom color";
      customWrap.innerHTML = `
        <input class="lv-color-input" type="color" value="${escapeHtml(m.nlHex)}" aria-label="Custom night light color" />
        <span class="lv-color-picker-dot"></span>
      `;
      const colorInp = customWrap.querySelector(".lv-color-input");
      colorInp.disabled = !m.online;
      colorInp.addEventListener("change", () => {
        const rgb = hexToRgb(colorInp.value);
        slider.style.setProperty("--lv-slider-accent", colorInp.value);
        swatchRow.querySelectorAll(".lv-swatch-btn").forEach((el) => (el.dataset.selected = "false"));
        this._setNightLightColor(rgb);
      });
      swatchRow.appendChild(customWrap);
      nlCard.appendChild(swatchRow);
    }

    // 2. Controls section
    const hasControls =
      m.hasSwing || m.hasChildLock || m.displaySleep || m.autoStop || m.shutdownTimer || m.cutoffRemaining;
    if (hasControls) {
      const ctrlCard = addSection("Controls", "controls");

      if (m.hasSwing) {
        addToggleRow(ctrlCard, "Oscillation", m.swingOn, !m.online, () => this._toggleSwing());
      }
      if (m.hasChildLock) {
        addToggleRow(ctrlCard, "Child lock", m.childLockOn, !m.online, () => this._toggleChildLock());
      }
      if (m.displaySleep) {
        addToggleRow(
          ctrlCard,
          "Display sleep",
          m.displaySleep.state === "on",
          !m.online,
          (next) => {
            this._hass.callService("switch", next ? "turn_on" : "turn_off", {
              entity_id: m.displaySleep.entity_id,
            });
          }
        );
      }
      if (m.autoStop) {
        addToggleRow(
          ctrlCard,
          "Auto-stop at target",
          m.autoStop.state === "on",
          !m.online,
          (next) => {
            this._hass.callService("switch", next ? "turn_on" : "turn_off", {
              entity_id: m.autoStop.entity_id,
            });
          }
        );
      }
      if (m.shutdownTimer) {
        const st = m.shutdownTimer;
        const min = Number(st.attributes?.min ?? 0);
        const max = Number(st.attributes?.max ?? 1440);
        const step = Number(st.attributes?.step ?? 15);
        const cur = Number.isFinite(Number(st.state)) ? Number(st.state) : 0;
        const pct = max > min ? clamp(((cur - min) / (max - min)) * 100, 0, 100) : 0;

        const timerWrap = document.createElement("div");
        timerWrap.className = "lv-slider-row";
        timerWrap.innerHTML = `
          <div class="lv-slider-head">
            <span>Shutdown timer</span>
            <strong class="lv-timer-val">${escapeHtml(formatDurationMinutes(cur, st.attributes?.unit_of_measurement))}</strong>
          </div>
          <input class="lv-slider lv-timer-slider" type="range" min="${min}" max="${max}" step="${step}" value="${cur}" aria-label="Shutdown timer" />
          <div class="lv-timer-controls">
            <button type="button" class="lv-mini-btn lv-t-off">Off</button>
            <button type="button" class="lv-mini-btn lv-t-dec">&minus;${step}m</button>
            <button type="button" class="lv-mini-btn lv-t-inc">+${step}m</button>
          </div>
        `;
        const tSlider = timerWrap.querySelector(".lv-timer-slider");
        const tVal = timerWrap.querySelector(".lv-timer-val");
        tSlider.style.setProperty("--lv-fill", `${pct}%`);
        tSlider.disabled = !m.online;

        const applyTimer = (val, send) => {
          const next = clamp(Math.round(val / step) * step, min, max);
          const nextPct = max > min ? clamp(((next - min) / (max - min)) * 100, 0, 100) : 0;
          tSlider.value = String(next);
          tSlider.style.setProperty("--lv-fill", `${nextPct}%`);
          tVal.textContent = formatDurationMinutes(next, st.attributes?.unit_of_measurement);
          if (send) {
            this._hass.callService("number", "set_value", {
              entity_id: st.entity_id,
              value: next,
            });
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
          formatDurationMinutes(
            m.cutoffRemaining.state,
            m.cutoffRemaining.attributes?.unit_of_measurement
          )
        );
      }
    }

    // 3. Safety & Diagnostics section
    const diagCard = addSection("Safety & diagnostics", "diagnostics");
    addStatusRow(
      diagCard,
      this._state("connected")?.entity_id?.includes("mcu") ? "MCU link" : "Connection",
      m.online ? "Connected" : "Offline",
      m.online ? "ok" : "fault"
    );

    const safetyChecks = [
      ["Overheat", "overheat", "Triggered"],
      ["Tip-over", "tipOver", "Tipped"],
      ["Temperature sensor", "tempSensorFault", "Fault"],
      ["24-hour auto-shutdown", "autoShutdown24h", "Active"],
      ["Control inhibited", "controlInhibited", "Inhibited"],
    ];
    for (const [label, role, alertWord] of safetyChecks) {
      const st = this._state(role);
      if (!st) continue;
      const tripped = st.state === "on";
      addStatusRow(diagCard, label, tripped ? alertWord : "Normal", tripped ? "fault" : "ok");
    }

    const displayBin = this._state("displayActive");
    if (displayBin && isUsableState(displayBin)) {
      addStatusRow(diagCard, "Display panel", displayBin.state === "on" ? "On" : "Off");
    }

    if (m.firmware && isUsableState(m.firmware)) {
      addStatusRow(diagCard, "Firmware", m.firmware.state);
    }
  }

  _render() {
    if (!this._hass) return;
    this._buildDom();
    this._map = resolveHeaterEntities(this._hass, this._config);
    const m = this._collectModel();
    this._lastModel = m;

    const isDark = Boolean(this._hass.themes?.darkMode);
    this.setAttribute("data-theme", isDark ? "dark" : "light");

    // Finish styling (default: pearl-white Govee H7131)
    const isBlack = String(this._config?.finish || "white").toLowerCase() === "black";
    this._els.shellBody.setAttribute("fill", isBlack ? "url(#lv-shell-black)" : "url(#lv-shell-white)");
    this._els.shellRim.setAttribute(
      "stroke",
      isBlack ? "rgba(255,255,255,0.16)" : isDark ? "rgba(255,255,255,0.68)" : "rgba(15,23,42,0.16)"
    );
    this._els.bevelLeft.setAttribute("opacity", isBlack ? "0.10" : "0.34");
    this._els.bevelRight.setAttribute("opacity", isBlack ? "0.28" : "0.16");

    // Stage state & ambient glow
    this._els.stage.dataset.activity = m.activity;
    this._els.stage.dataset.swing = m.powerOn && m.swingOn ? "on" : "off";
    this._els.stage.dataset.fault = String(m.faults.length > 0);

    if (m.activity === "heating") {
      this._els.stage.style.setProperty("--lv-stage-tint", "var(--lv-ember)");
      this._els.stage.style.setProperty("--lv-stage-alpha", `${Math.round(m.coreIntensity * 22)}%`);
    } else if (m.activity === "holding") {
      this._els.stage.style.setProperty("--lv-stage-tint", "var(--lv-ember)");
      this._els.stage.style.setProperty("--lv-stage-alpha", "8%");
    } else if (m.activity === "fan") {
      this._els.stage.style.setProperty("--lv-stage-tint", "var(--lv-sky)");
      this._els.stage.style.setProperty("--lv-stage-alpha", "16%");
    } else {
      this._els.stage.style.setProperty("--lv-stage-alpha", "0%");
    }

    // Hero ceramic core glow + fan shimmer
    this._els.coreGroup.setAttribute("opacity", m.coreIntensity.toFixed(2));
    this._els.fanShimmer.setAttribute("opacity", m.activity === "fan" ? "0.92" : "0");

    // Hero floating RGB ambient ring
    this._applyRingVisuals(m.nlOn, m.nlHex, m.nlBriPct);

    // Top control panel 5 live micro-LEDs
    this._els.ledLink.setAttribute("fill", m.online ? "#34d399" : "#f87171");
    this._els.ledPower.setAttribute(
      "fill",
      !m.online
        ? "#64748b"
        : m.activity === "fan"
          ? "#38bdf8"
          : m.powerOn
            ? "#fb923c"
            : "#475569"
    );
    this._els.ledMode.setAttribute(
      "fill",
      m.powerOn ? (m.activeMode === "fan" ? "#38bdf8" : "#fed7aa") : "#475569"
    );
    this._els.ledSwing.setAttribute("fill", m.powerOn && m.swingOn ? "#f8fafc" : "#475569");
    this._els.ledLock.setAttribute("fill", m.childLockOn ? "#f59e0b" : "#475569");

    // Fault overlay badge on hero
    if (m.faults.length > 0) {
      this._els.faultBadge.hidden = false;
      this._els.faultText.textContent = m.faults[0];
    } else {
      this._els.faultBadge.hidden = true;
    }

    // Header
    this._els.title.textContent = m.name;
    this._els.dot.dataset.tone = m.dotTone;
    this._els.subtext.textContent = m.subtitle;
    this._els.roomTemp.textContent =
      m.roomTemp !== null ? `${Math.round(m.roomTemp)}°` : "--°";

    // Power button
    this._els.powerBtn.dataset.state = !m.powerOn
      ? "off"
      : m.activity === "fan"
        ? "fan"
        : "heating";
    this._els.powerBtn.disabled = !m.online || (!m.hasClimate && !m.powerSw);
    this._els.powerBtn.setAttribute("aria-pressed", String(m.powerOn));

    // Target temperature stepper
    const canSetTemp = m.online && m.hasClimate && m.activeMode !== "fan";
    this._els.stepper.dataset.dim = String(!m.powerOn || m.activeMode === "fan");
    this._els.targetVal.textContent =
      m.activeMode === "fan"
        ? "Fan"
        : `${this._formatTemp(m.targetTemp, m.tempStep)}°`;
    this._els.targetLbl.textContent =
      m.activeMode === "fan"
        ? "No heat"
        : m.activity === "holding"
          ? "Holding"
          : `Target (${m.unit})`;
    this._els.stepDown.disabled = !canSetTemp || m.targetTemp <= m.minTemp;
    this._els.stepUp.disabled = !canSetTemp || m.targetTemp >= m.maxTemp;

    // Segmented mode selector
    this._els.modeBtns.forEach((btn) => {
      const key = btn.dataset.mode;
      const isActive = m.powerOn && m.activeMode === key;
      btn.dataset.active = isActive ? (key === "fan" ? "sky" : "ember") : "idle";
      btn.setAttribute("aria-pressed", String(isActive));
      btn.disabled = !m.online || !m.hasClimate;
    });

    // Quick action chips
    this._els.swingChip.hidden = !m.hasSwing;
    this._els.swingChip.dataset.active = m.swingOn ? "ember" : "idle";
    this._els.swingChip.disabled = !m.online || !m.hasSwing;

    this._els.nlGroup.hidden = !m.hasNightLight;
    this._els.nlGroup.dataset.active = String(m.nlOn);
    this._els.nlDot.style.background = m.nlOn ? m.nlHex : "transparent";
    this._els.nlToggle.disabled = !m.online || !m.hasNightLight;
    this._els.nlTune.disabled = !m.online || !m.hasNightLight;

    this._els.lockChip.hidden = !m.hasChildLock;
    this._els.lockChip.dataset.active = m.childLockOn ? "amber" : "idle";
    this._els.lockChip.disabled = !m.online || !m.hasChildLock;

    const timerActive =
      m.shutdownTimer && Number.isFinite(Number(m.shutdownTimer.state)) && Number(m.shutdownTimer.state) > 0;
    this._els.morePip.hidden = m.faults.length === 0;
    this._els.moreChip.dataset.active =
      m.faults.length > 0 ? "fault" : timerActive ? "amber" : "idle";

    // Keep open sheet live when user isn't actively dragging a slider or picker
    if (this._els.dialog.open) {
      const activeTag = this.shadowRoot.activeElement?.tagName;
      if (activeTag !== "INPUT") {
        this._populateDialog();
      }
    }
  }
}

class LibreveeHeaterCardEditor extends HTMLElement {
  constructor() {
    super();
    this._config = { finish: "white" };
    this._hass = null;
    this._built = false;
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
      "width:100%;padding:8px 10px;border-radius:8px;border:1px solid var(--divider-color,rgba(148,163,184,0.3));background:var(--card-background-color,transparent);color:var(--primary-text-color);font:inherit;font-size:13.5px;";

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
            <option value="white">White (Govee H7131 Pearl)</option>
            <option value="black">Black (Charcoal)</option>
          </select>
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
    description: "Local Govee space heater control card for Librevee & ESPHome",
  });
}

console.info(
  `%c LIBREVEE-HEATER-CARD %c v${CARD_VERSION} `,
  "color:#fff;background:#ea580c;font-weight:700;padding:2px 6px;border-radius:4px 0 0 4px;",
  "color:#f8fafc;background:#192434;font-weight:600;padding:2px 6px;border-radius:0 4px 4px 0;"
);
