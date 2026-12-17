/*
 * Mock Home Assistant for the Librevee heater-card harness (see README.md).
 * One neutral demo heater ("Demo Heater"), either the ESPHome firmware or a patched-stock unit, with or without
 * the optional thermostat link (input_select + input_number + usage sensor). It answers the card's service calls
 * and the `librevee/room_sensor/*` WebSocket commands from plain in-memory state. Nothing here touches the network.
 *
 * Load order: this file, then librevee-heater-card.js, then the bootstrap in heater.html.
 *
 * Query: heater=esphome|stock  link=1|0  runmode=Auto|On|Off  level=low|medium|high|auto
 *        state=heating|idle|off|fan|cooldown|fault|unavailable|limit  fault=overheat|tip|sensor|guard|inhibited|shutdown24|offline
 *        finish=white|black  theme=glass|light|dark|contrast  sheet=night|timer|gear  tiles=1..4  long=1  w=  rm=1  fail=svc|ws|both
 *        log=0  admin=0  nl=on|off  timer=<minutes>  stale=1 (select/heater without last_changed)
 */
(function () {
  "use strict";

  const P = new URLSearchParams(location.search);
  const Q = {
    heater: P.get("heater") === "stock" ? "stock" : "esphome",
    link: P.get("link") !== "0",
    runmode: P.get("runmode") || "",
    level: (P.get("level") || "low").toLowerCase(),
    state: (P.get("state") || "heating").toLowerCase(),
    fault: (P.get("fault") || "").toLowerCase(),
    finish: P.get("finish") === "black" ? "black" : "white",
    theme: ["glass", "light", "dark", "contrast"].includes(P.get("theme")) ? P.get("theme") : "glass",
    sheet: (P.get("sheet") || "").toLowerCase(),
    tiles: Number(P.get("tiles")) || 4,
    long: P.get("long") === "1",
    w: Number(P.get("w")) || 0,
    rm: P.get("rm") === "1",
    fail: (P.get("fail") || "").toLowerCase(),
    log: P.get("log") !== "0",
    admin: P.get("admin") !== "0",
    nl: (P.get("nl") || "").toLowerCase(),
    nleff: P.get("nleff") || "",
    slug: (P.get("slug") || "").replace(/[^a-z0-9_]/gi, "").toLowerCase(),
    svcslug: (P.get("svcslug") || "").replace(/[^a-z0-9_]/gi, "").toLowerCase(),
    timer: P.get("timer") === null ? null : Number(P.get("timer")),
    stale: P.get("stale") === "1",
    limit: P.get("limit") || "",
    room: (P.get("room") || "").toLowerCase(),
  };

  // ---------------------------------------------------------------- reduced motion (JS side only)
  if (Q.rm && typeof window.matchMedia === "function") {
    const orig = window.matchMedia.bind(window);
    window.matchMedia = (q) =>
      /prefers-reduced-motion/.test(q)
        ? { matches: /reduce\s*\)/.test(q), media: q, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false }
        : orig(q);
  }

  // ---------------------------------------------------------------- error capture
  const errors = [];
  const noteError = (kind, msg) => {
    errors.push(`${kind}: ${msg}`);
    if (document.body) document.body.dataset.errors = String(errors.length);
  };
  window.addEventListener("error", (e) => noteError("error", `${e.message} @${(e.filename || "").split("/").pop()}:${e.lineno}`));
  window.addEventListener("unhandledrejection", (e) => noteError("rejection", e.reason?.stack || e.reason?.message || e.reason));
  const origConsoleError = console.error.bind(console);
  console.error = (...a) => {
    noteError("console.error", a.map((x) => (x && x.message) || String(x)).join(" "));
    origConsoleError(...a);
  };

  const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const later = (fn, ms) => sleep(ms).then(fn);
  const err = (code, message) => Object.assign(new Error(message), { code });
  const iso = (agoMin) => new Date(Date.now() - agoMin * 60000).toISOString();

  // ---------------------------------------------------------------- call log
  const logRows = [];
  let logEl = null;
  function logLine(kind, text, extra = "") {
    const row = { kind, text, extra, t: Date.now() };
    logRows.push(row);
    if (logEl) {
      const line = document.createElement("div");
      line.className = `l-${kind}`;
      line.textContent = `${text} ${extra}`.trim();
      logEl.appendChild(line);
      logEl.scrollTop = logEl.scrollHeight;
      logEl.parentElement.querySelector("summary b").textContent = String(logRows.length);
    }
    if (document.body) document.body.dataset.calls = String(logRows.filter((r) => r.kind !== "state").length);
  }
  function mountLog() {
    if (!Q.log) return;
    const d = document.createElement("details");
    d.id = "harness-log";
    d.innerHTML = `<summary>Mock HA log <b>${logRows.length}</b></summary><div class="rows"></div>`;
    const st = document.createElement("style");
    st.textContent = `#harness-log{position:fixed;right:6px;bottom:6px;z-index:99999;width:min(460px,calc(100vw - 12px));font:11px/1.35 ui-monospace,Menlo,Consolas,monospace;background:rgba(15,16,22,.94);color:#d7dae2;border:1px solid #3a3e4c;border-radius:8px}
      #harness-log summary{padding:5px 9px;cursor:pointer;opacity:.8}#harness-log .rows{max-height:40vh;overflow:auto;padding:4px 9px 8px;white-space:pre-wrap;word-break:break-word}
      #harness-log .l-svc{color:#8fd3ff}#harness-log .l-ws{color:#b6f0a7}#harness-log .l-warn{color:#ffd37a}`;
    document.head.appendChild(st);
    document.body.appendChild(d);
    logEl = d.querySelector(".rows");
    for (const r of logRows.splice(0)) logLine(r.kind, r.text, r.extra);
  }

  // ---------------------------------------------------------------- the demo heater
  const stock = Q.heater === "stock";
  const ID = Q.slug || "demo_heater";
  const SVC_ID = Q.svcslug || ID;
  const E = {
    climate: `climate.${ID}`,
    power: `switch.${ID}`,
    osc: `switch.${ID}_oscillation`,
    lock: `switch.${ID}_child_lock`,
    dsleep: `switch.${ID}_display_sleep`,
    autostop: `switch.${ID}_auto_stop`,
    nl: `light.${ID}_night_light`,
    nlCustom: `sensor.${ID}_night_light_custom`,
    temp: `sensor.${ID}_temperature`,
    room: `sensor.${ID}_room_temperature`,
    timer: `number.${ID}_shutdown_timer`,
    cutoff: `sensor.${ID}_24h_cutoff_remaining`,
    fw: `sensor.${ID}_mcu_firmware_version`,
    conn: stock ? `binary_sensor.${ID}_connected` : `binary_sensor.${ID}_mcu_connected`,
    overheat: `binary_sensor.${ID}_overheat`,
    tip: `binary_sensor.${ID}_tip_over`,
    sensorFault: `binary_sensor.${ID}_sensor_fault`,
    sd24: `binary_sensor.${ID}_24h_auto_shutdown`,
    guard: `binary_sensor.${ID}_safety_guard_flag`,
    inhibited: `binary_sensor.${ID}_control_inhibited`,
    display: `binary_sensor.${ID}_display`,
    sel: "input_select.demo_heater_mode",
    target: "input_number.demo_heater_target",
    today: "sensor.demo_heater_on_today",
    bedroom: "sensor.demo_bedroom_temperature",
    hall: "sensor.demo_hallway_temperature",
  };
  const NAME = Q.long ? "Master bedroom corner space heater (the tall one)" : "Space heater";

  const S = {
    hvac: "heat", level: Q.level, action: "heating", swing: false, lock: false,
    nl: { on: Q.nl === "on", rgb: [249, 115, 22], bri: 153, effect: Q.nleff || "None" },
    nlCustom: "blend|50|#f97316,#fb7185,#a78bfa",
    timer: Q.timer ?? 0, room: 65, target: 66, roomSensor: stock || Q.room === "none" ? null : E.bedroom,
    dsleep: false, autostop: true, online: true, unavailable: false,
    faults: { overheat: false, tip: false, sensorFault: false, guard: false, inhibited: false, sd24: false },
    sel: Q.runmode || "Auto", onToday: 4.5,
    selChanged: Q.stale ? null : iso(25), heaterChanged: Q.stale ? null : iso(48),
    cooldown: false,
  };
  // Initial scenario
  switch (Q.state) {
    case "idle": Object.assign(S, { hvac: "heat_cool", level: "auto", action: "idle", room: 67 }); break;
    case "off": Object.assign(S, { hvac: "off", action: "off", room: 63, sel: Q.runmode || (Q.link ? "Off" : "Auto") }); break;
    case "fan": Object.assign(S, { hvac: "fan_only", level: "low", action: "fan", sel: Q.runmode || "On" }); break;
    case "cooldown": Object.assign(S, { hvac: "off", action: "fan", cooldown: true, room: 64 }); break;
    case "limit": Object.assign(S, { hvac: "off", action: "off", room: 62, onToday: 12.0, sel: Q.runmode || "Auto" }); break;
    case "unavailable": S.unavailable = true; break;
    case "fault": {
      Object.assign(S, { hvac: "off", action: "off" });
      const f = { overheat: "overheat", tip: "tip", sensor: "sensorFault", guard: "guard", inhibited: "inhibited", shutdown24: "sd24" }[Q.fault || "overheat"];
      if (Q.fault === "offline") S.online = false;
      else if (f) S.faults[f] = true;
      break;
    }
    default: break;
  }
  if (Q.state === "heating" && Q.level === "auto") S.hvac = "heat_cool";
  if (Q.state === "heating" && Q.runmode === "On") S.sel = "On";
  if (Q.state === "heating" && !Q.link) S.sel = "Auto";
  if (Q.limit) S.onToday = Number(Q.limit) || S.onToday;

  const mk = (eid, state, attributes = {}, changed = 0) => ({
    entity_id: eid, state: String(state), attributes, last_changed: iso(changed), last_updated: iso(changed), context: { id: "x", parent_id: null, user_id: null },
  });
  const un = (eid, attrs = {}) => mk(eid, "unavailable", attrs);

  function renderStates() {
    const out = {};
    const put = (s) => { out[s.entity_id] = s; };
    const ua = S.unavailable;
    const on = (b) => (b ? "on" : "off");
    const powered = S.hvac !== "off";
    const fm = { low: "low", medium: "medium", high: "high", auto: "auto" }[S.level] || "low";
    const heaterState = (() => {
      if (ua) return "unavailable";
      return S.hvac;
    })();
    const attrs = {
      friendly_name: NAME,
      supported_features: 1 | 8 | 16 | 32,
      hvac_action: S.action,
      current_temperature: S.room,
      temperature: S.target,
      min_temp: 41, max_temp: 86, target_temp_step: 1,
    };
    if (stock) {
      Object.assign(attrs, {
        hvac_modes: ["off", "heat", "fan_only"],
        preset_modes: ["Auto", "Low", "Medium", "High", "Fan"],
        preset_mode: { auto: "Auto", low: "Low", medium: "Medium", high: "High" }[S.level] || "Low",
        swing_modes: Q.tiles >= 1 ? ["off", "on"] : [], swing_mode: S.swing ? "on" : "off",
      });
      if (S.hvac === "fan_only") attrs.preset_mode = "Fan";
    } else {
      Object.assign(attrs, {
        hvac_modes: ["off", "heat", "heat_cool", "fan_only"],
        fan_modes: ["low", "medium", "high", "auto"], fan_mode: fm,
        swing_modes: Q.tiles >= 1 ? ["off", "horizontal"] : [], swing_mode: S.swing ? "horizontal" : "off",
      });
    }
    put(ua ? un(E.climate, attrs) : mk(E.climate, heaterState, attrs, 0));
    if (S.heaterChanged) out[E.climate].last_changed = S.heaterChanged;
    if (stock) put(ua ? un(E.power, { friendly_name: NAME }) : mk(E.power, on(powered), { friendly_name: NAME }));
    if (!stock && Q.tiles >= 1) put(ua ? un(E.osc) : mk(E.osc, on(S.swing), { friendly_name: `${NAME} Oscillation` }));
    if (Q.tiles >= 3) put(ua ? un(E.lock) : mk(E.lock, on(S.lock), { friendly_name: `${NAME} Child lock` }));
    if (!stock) put(ua ? un(E.dsleep) : mk(E.dsleep, on(S.dsleep), { friendly_name: `${NAME} Display sleep` }));
    if (stock) put(ua ? un(E.autostop) : mk(E.autostop, on(S.autostop), { friendly_name: `${NAME} Auto stop` }));
    if (Q.tiles >= 2) {
      put(ua ? un(E.nl) : mk(E.nl, on(S.nl.on), {
        friendly_name: `${NAME} Night light`, supported_color_modes: ["rgb"], color_mode: "rgb",
        rgb_color: S.nl.on ? S.nl.rgb : null, brightness: S.nl.on ? S.nl.bri : null,
        effect_list: stock
          ? ["None", "Ember Glow", "Ocean", "Rainbow", "Breathing"]
          : ["None", "Ember Glow", "Ocean", "Rainbow", "Breathing", "Heater Glow", "Custom"],
        effect: S.nl.on ? S.nl.effect : null,
      }));
      if (!stock) {
        put(ua ? un(E.nlCustom) : mk(E.nlCustom, S.nlCustom, { friendly_name: `${NAME} Night light custom` }));
      }
    }
    put(ua ? un(E.temp) : mk(E.temp, S.room, { friendly_name: `${NAME} Temperature`, device_class: "temperature", unit_of_measurement: "°F" }));
    if (S.roomSensor && !ua) {
      put(mk(E.room, S.roomSensor === E.hall ? S.room - 1 : S.room, { friendly_name: `${NAME} Room temperature`, device_class: "temperature", unit_of_measurement: "°F" }));
    }
    if (Q.tiles >= 4) put(ua ? un(E.timer, { min: 0, max: 1440, step: 1, unit_of_measurement: "min" }) : mk(E.timer, S.timer, { friendly_name: `${NAME} Shutdown timer`, min: 0, max: 1440, step: 1, unit_of_measurement: "min", mode: "box" }));
    if (!stock) {
      put(ua ? un(E.cutoff) : mk(E.cutoff, 1180, { friendly_name: `${NAME} 24h cutoff remaining`, unit_of_measurement: "min" }));
      put(ua ? un(E.fw) : mk(E.fw, "1.0.4", { friendly_name: `${NAME} MCU firmware version` }));
      put(ua ? un(E.display) : mk(E.display, on(powered && !S.dsleep), { friendly_name: `${NAME} Display` }));
      put(ua ? un(E.guard) : mk(E.guard, on(S.faults.guard), { friendly_name: `${NAME} Safety guard` }));
      put(ua ? un(E.inhibited) : mk(E.inhibited, on(S.faults.inhibited), { friendly_name: `${NAME} Control inhibited` }));
    }
    put(ua ? un(E.conn) : mk(E.conn, on(S.online), { friendly_name: `${NAME} Connected`, device_class: "connectivity" }));
    put(ua ? un(E.overheat) : mk(E.overheat, on(S.faults.overheat), { friendly_name: `${NAME} Overheat` }));
    put(ua ? un(E.tip) : mk(E.tip, on(S.faults.tip), { friendly_name: `${NAME} Tip over` }));
    put(ua ? un(E.sensorFault) : mk(E.sensorFault, on(S.faults.sensorFault), { friendly_name: `${NAME} Sensor fault` }));
    put(ua ? un(E.sd24) : mk(E.sd24, on(S.faults.sd24), { friendly_name: `${NAME} 24h auto shutdown` }));
    put(mk(E.bedroom, (S.room - 2).toFixed(1), { friendly_name: "Bedroom sensor", device_class: "temperature", unit_of_measurement: "°F" }));
    put(mk(E.hall, (S.room - 1).toFixed(1), { friendly_name: "Hallway sensor", device_class: "temperature", unit_of_measurement: "°F" }));
    if (Q.link) {
      put(mk(E.sel, S.sel, { friendly_name: "Heater mode", options: ["Auto", "On", "Off"] }, 0));
      if (S.selChanged) out[E.sel].last_changed = S.selChanged;
      put(mk(E.target, S.target, { friendly_name: "Heater room target", min: 55, max: 78, step: 1, mode: "box", unit_of_measurement: "°F" }));
      put(mk(E.today, S.onToday, { friendly_name: "Heater on today", unit_of_measurement: "h", state_class: "total_increasing" }));
    }
    return out;
  }

  const entities = (() => {
    const reg = {};
    const dev = (eid) => { reg[eid] = { entity_id: eid, device_id: "dev-heater", platform: stock ? "librevee" : "esphome" }; };
    for (const k of Object.keys(E)) if (!["sel", "target", "today", "bedroom", "hall", "room"].includes(k)) dev(E[k]);
    dev(E.room);
    reg[E.bedroom] = { entity_id: E.bedroom, device_id: "dev-bedroom", platform: "zha" };
    reg[E.hall] = { entity_id: E.hall, device_id: "dev-hall", platform: "zha" };
    return reg;
  })();

  const states = {};
  const hass = {
    states,
    entities,
    services: stock
      ? { light: { turn_on: {}, turn_off: {} } }
      : {
          light: { turn_on: {}, turn_off: {} },
          esphome: {
            [`${SVC_ID}_set_night_light_custom`]: {
              name: "Set night light custom",
              fields: { motion: {}, speed: {}, colors: {} },
            },
          },
        },
    devices: { "dev-heater": { id: "dev-heater", name: NAME } },
    themes: { darkMode: Q.theme !== "light" },
    locale: { language: "en", number_format: "language", time_format: "12", time_zone: "local", first_weekday: "language" },
    config: { unit_system: { temperature: "°F" }, time_zone: "America/Toronto", language: "en" },
    user: { id: "u1", name: "Demo", is_admin: Q.admin },
    language: "en",
  };
  Object.assign(states, renderStates());

  const cards = [];
  let commitTimer = 0;
  function commit() {
    const fresh = renderStates();
    let changed = false;
    for (const eid of Object.keys(states)) if (!(eid in fresh)) { delete states[eid]; changed = true; }
    for (const [eid, st] of Object.entries(fresh)) {
      const old = states[eid];
      if (old && old.state === st.state && old.last_changed === st.last_changed && JSON.stringify(old.attributes) === JSON.stringify(st.attributes)) continue;
      states[eid] = st;
      changed = true;
    }
    if (!changed) return;
    hass.states = { ...states };
    for (const c of cards) c.hass = hass;
  }
  const scheduleCommit = (ms = 70) => { clearTimeout(commitTimer); commitTimer = setTimeout(commit, ms); };

  // ---------------------------------------------------------------- services
  const idsOf = (data, target) => {
    const raw = data?.entity_id ?? target?.entity_id;
    return (Array.isArray(raw) ? raw : String(raw ?? "").split(",")).map((s) => s.trim()).filter(Boolean);
  };
  const blocked = () => Object.values(S.faults).some(Boolean) || !S.online;
  function powerHeater(on, mode) {
    if (on) {
      if (blocked() && mode !== "fan_only") throw err("blocked", "Heating is locked by a safety check");
      S.hvac = mode || (S.level === "auto" ? "heat_cool" : "heat");
      S.action = S.hvac === "fan_only" ? "fan" : S.room < S.target ? "heating" : "idle";
    } else {
      S.hvac = "off";
      S.action = "off";
    }
    S.heaterChanged = iso(0);
  }
  function applyLevel(level) {
    S.level = level;
    if (blocked()) throw err("blocked", "Heating is locked by a safety check");
    // Firmware: choosing a level always powers the heater on.
    powerHeater(true, level === "auto" ? "heat_cool" : "heat");
  }
  const PRESET = { Auto: "auto", Low: "low", Medium: "medium", High: "high" };

  function handleService(domain, service, data, target) {
    if (!stock && domain === "esphome" && service === `${SVC_ID}_set_night_light_custom`) {
      const motion = String(data.motion || "blend").toLowerCase();
      const speed = clamp(Math.round(Number(data.speed ?? 50)), 1, 100);
      const colors = String(data.colors || "#f97316")
        .split(",")
        .map((c) => c.trim().toLowerCase())
        .filter((c) => /^#[0-9a-f]{6}$/.test(c))
        .slice(0, 8);
      S.nlCustom = `${motion}|${speed}|${colors.length ? colors.join(",") : "#f97316"}`;
      scheduleCommit();
      return;
    }
    const ids = idsOf(data, target);
    const one = ids[0] || "";
    switch (`${domain}.${service}`) {
      case "climate.set_hvac_mode":
        if (data.hvac_mode === "off") powerHeater(false);
        else if (data.hvac_mode === "fan_only") { S.level = S.level === "auto" ? "low" : S.level; powerHeater(true, "fan_only"); }
        else { if (data.hvac_mode === "heat_cool") S.level = "auto"; powerHeater(true, data.hvac_mode); }
        break;
      case "climate.turn_on": powerHeater(true); break;
      case "climate.turn_off": powerHeater(false); break;
      case "climate.set_fan_mode": applyLevel(String(data.fan_mode).toLowerCase()); break;
      case "climate.set_preset_mode":
        if (data.preset_mode === "Fan") powerHeater(true, "fan_only");
        else applyLevel(PRESET[data.preset_mode] || "low");
        break;
      case "climate.set_temperature": S.target = Number(data.temperature); break;
      case "climate.set_swing_mode": S.swing = !["off", "none"].includes(String(data.swing_mode)); break;
      case "switch.turn_on": case "switch.turn_off": case "switch.toggle": {
        const v = service === "toggle" ? null : service === "turn_on";
        const flip = (cur) => (v === null ? !cur : v);
        if (one === E.osc) S.swing = flip(S.swing);
        else if (one === E.lock) S.lock = flip(S.lock);
        else if (one === E.dsleep) S.dsleep = flip(S.dsleep);
        else if (one === E.autostop) S.autostop = flip(S.autostop);
        else if (one === E.power) powerHeater(flip(S.hvac !== "off"));
        break;
      }
      case "light.turn_on":
        S.nl.on = true;
        if (data.rgb_color) S.nl.rgb = data.rgb_color;
        if (data.brightness_pct != null) S.nl.bri = Math.round((data.brightness_pct * 255) / 100);
        if (data.brightness != null) S.nl.bri = data.brightness;
        if (data.effect) S.nl.effect = data.effect;
        break;
      case "light.turn_off": S.nl.on = false; break;
      case "number.set_value": if (one === E.timer) S.timer = Number(data.value); break;
      case "input_select.select_option": S.sel = String(data.option); S.selChanged = iso(0); break;
      case "input_number.set_value": S.target = Number(data.value); break;
      default: throw err("not_found", `Service ${domain}.${service} not found.`);
    }
    scheduleCommit();
  }

  const fail = { svc: /svc|both/.test(Q.fail), ws: /ws|both/.test(Q.fail) };
  hass.callService = (domain, service, data = {}, target) => {
    logLine("svc", `${domain}.${service}`, JSON.stringify(target ? { ...data, target } : data));
    if (fail.svc) { logLine("warn", `${domain}.${service} rejected (fail switch)`); return later(() => { throw err("failed", "Simulated service failure"); }, 30); }
    return later(() => handleService(domain, service, data, target), 40).catch((e) => {
      logLine("warn", `${domain}.${service} failed: ${e.message}`);
      throw e;
    });
  };

  const roomInfo = () => (stock
    ? { sensor_entity_id: null, supported: false, reason: "stock_firmware" }
    : { sensor_entity_id: S.roomSensor, supported: true, reason: null });
  const WS = {
    "librevee/room_sensor/get": (msg) => { if (msg.entity_id !== E.climate) throw err("not_found", "not a Librevee heater"); return roomInfo(); },
    "librevee/room_sensor/set": (msg) => {
      if (!Q.admin) throw err("unauthorized", "Admin access required");
      if (stock) throw err("not_supported", "Stock firmware has no room sensor");
      S.roomSensor = msg.sensor_entity_id || null;
      scheduleCommit();
      return roomInfo();
    },
  };
  hass.callWS = (msg) => {
    const fn = WS[msg?.type];
    logLine("ws", String(msg?.type), JSON.stringify(Object.fromEntries(Object.entries(msg).filter(([k]) => k !== "type"))));
    if (fail.ws) { logLine("warn", `${msg?.type} rejected (fail switch)`); return later(() => { throw err("failed", "Simulated WebSocket failure"); }, 30); }
    if (!fn) return later(() => { throw err("unknown_command", "Unknown command."); }, 30);
    return later(() => fn(msg), 50).catch((e) => { logLine("warn", `${msg.type} -> ${e.code}: ${e.message}`); throw e; });
  };
  hass.connection = { sendMessagePromise: hass.callWS, subscribeMessage: () => Promise.resolve(() => {}), subscribeEvents: () => Promise.resolve(() => {}), addEventListener() {}, removeEventListener() {}, connected: true };

  // Config the dashboard would hold for this scenario.
  const cardConfig = () => {
    const cfg = { type: "custom:librevee-heater-card", entity: E.climate, finish: Q.finish };
    if (Q.long) cfg.name = NAME;
    if (Q.link) cfg.thermostat = { mode: E.sel, target: E.target, on_today: E.today, daily_limit_hours: 12, max_run_hours: 3, hold_off_hours: 8, band: 1 };
    return cfg;
  };

  window.LibreveeHarness = { Q, hass, cards, fail, errors, log: logRows, S, E, commit, mountLog, logLine, cardConfig, sleep, state: S };
})();
