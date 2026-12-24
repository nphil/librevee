/*
 * Mock Home Assistant for the Librevee light-card harness (see README.md).
 * Builds a `hass` object with two neutral demo lamps ("Demo Lyra" H6072, "Demo Uplighter" H60B0)
 * and answers the card's service calls and `librevee/*` WebSocket commands with plausible data.
 * Nothing here touches the network: it is plain in-memory state.
 *
 * Load order: this file first (it must patch matchMedia before the card is constructed), then the
 * card file, then the bootstrap in index.html.
 */
(function () {
  "use strict";

  const P = new URLSearchParams(location.search);
  const Q = {
    lamp: (P.get("lamp") || "h60b0").toLowerCase(),
    patched: P.get("patched") !== "0",
    state: (P.get("state") || "on").toLowerCase(),
    theme: P.get("theme") === "light" ? "light" : "dark",
    tab: P.get("tab") || "",
    ws: (P.get("ws") || "").toLowerCase(),
    sub: (P.get("sub") || "").toLowerCase(),
    adjust: P.get("adjust") === "1",
    target: (P.get("target") || "").toLowerCase(),
    preview: P.get("preview") === "1",
    src: (P.get("src") || "").toLowerCase(),
    row: (P.get("row") || "").toLowerCase(),
    open: (P.get("open") || "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean),
    rm: P.get("rm") === "1",
    admin: P.get("admin") !== "0",
    log: P.get("log") !== "0",
    stream: P.get("stream") === "1",
    live: P.get("live") === "1",
    long: P.get("long") === "1",
    chip: P.get("chip") || "",
    run: (P.get("run") || "").toLowerCase(),
    fail: (P.get("fail") || "").toLowerCase(),
    w: Number(P.get("w")) || 0,
  };

  // ---------------------------------------------------------------- reduced motion (JS side only)
  if (Q.rm && typeof window.matchMedia === "function") {
    const orig = window.matchMedia.bind(window);
    window.matchMedia = (q) =>
      /prefers-reduced-motion/.test(q)
        ? {
            matches: /reduce\s*\)/.test(q),
            media: q,
            onchange: null,
            addEventListener() {},
            removeEventListener() {},
            addListener() {},
            removeListener() {},
            dispatchEvent: () => false,
          }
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

  // ---------------------------------------------------------------- helpers
  const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const hex = (rgb) => "#" + rgb.map((v) => clamp(Math.round(v), 0, 255).toString(16).padStart(2, "0")).join("");
  const unhex = (h) => {
    const n = parseInt(String(h).replace("#", ""), 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  };
  const isoNow = (plusS = 0) => new Date(Date.now() + plusS * 1000).toISOString();
  const hsv = (h, s, v) => {
    const c = v * s;
    const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = v - c;
    const k = Math.floor((((h % 360) + 360) % 360) / 60);
    const t = [[c, x, 0], [x, c, 0], [0, c, x], [0, x, c], [x, 0, c], [c, 0, x]][k];
    return t.map((u) => Math.round((u + m) * 255));
  };
  const kelvinRgb = (k) => {
    const t = clamp(k, 1000, 40000) / 100;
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
  };
  const rainbow = (n, shift = 0) => Array.from({ length: n }, (_, i) => hsv(((i / n) * 300 + shift) % 360, 0.85, 1));
  const err = (code, message) => Object.assign(new Error(message), { code });
  const later = (fn, ms = 60) => new Promise((res, rej) => setTimeout(() => { try { res(fn()); } catch (e) { rej(e); } }, ms));

  // ---------------------------------------------------------------- scene catalogue (about 60 scenes)
  const CATEGORIES = {
    Life: ["Sunrise", "Sunset", "Morning Coffee", "Reading", "Study Time", "Cooking", "Dinner Party", "Cozy Evening", "Movie Night", "Bedtime", "Moonlight", "Night Light"],
    Nature: ["Forest", "Ocean Waves", "Aurora", "Rainforest", "Desert Dusk", "Meadow", "Waterfall", "Thunderstorm", "Starry Sky", "Sakura", "Autumn Leaves", "Glacier"],
    Mood: ["Calm", "Romantic", "Energetic", "Focus", "Relax", "Dreamy", "Cozy Fire", "Lava", "Jazz Club", "Lounge", "Zen Garden", "Candlelight"],
    Festival: ["Birthday", "Halloween", "Christmas", "New Year", "Valentine", "Diwali", "Easter", "Pride", "Fireworks", "Carnival"],
    Fun: ["Disco", "Party", "Rainbow", "Neon City", "Pulse", "Police", "Candy", "Lightning", "Retro Arcade", "Synthwave", "Plasma", "Confetti"],
  };
  if (Q.long) CATEGORIES.Life.unshift("Sunday Afternoon By The Window With Rain And Warm Tea");
  const SCENE_NAMES = Object.values(CATEGORIES).flat();
  const sceneColours = (name) => {
    let h = 2166136261;
    for (let i = 0; i < name.length; i++) h = Math.imul(h ^ name.charCodeAt(i), 16777619);
    const base = (h >>> 0) % 360;
    return Array.from({ length: 8 }, (_, i) => hsv((base + i * 18) % 360, 0.7, 0.95));
  };

  const MUSIC = {
    h6072: ["Energic", "Dynamic", "Calm", "Bounce", "Hopping", "Strike", "Vibrate"],
    h60b0: ["DIY", "Stippling", "Hopping", "Flowing Light", "Luminous", "Sprouting", "Rhythm", "Shiny"],
  };

  // ---------------------------------------------------------------- lamp model
  const LAMPS = [];
  const owner = new Map(); // entity id -> {m, role}

  function makeLamp(kind, shown) {
    const isUpl = kind === "h60b0";
    const basic = kind === "h6095";
    const slug = isUpl ? "demo_uplighter" : basic ? "demo_star" : "demo_lyra";
    const title = Q.long ? "Upstairs Reading Corner Floor Lamp" + (isUpl ? " Uplight" : basic ? " Star" : "") : isUpl ? "Demo Uplighter" : basic ? "Demo Star Projector" : "Demo Lyra";
    const sku = isUpl ? "H60B0" : basic ? "H6095" : "H6072";
    const patched = !basic && Q.patched;
    const wantOn = shown ? Q.state === "on" : true;
    const m = {
      kind, isUpl, basic, slug, title, sku, patched, shown,
      device: `dev_${slug}`,
      available: shown ? Q.state !== "unavailable" : true,
      on: wantOn,
      bri: 75,
      mode: "color",
      rgb: isUpl ? [255, 170, 80] : [255, 138, 48],
      kelvin: 2700,
      n: 8,
      segs: isUpl ? Array(8).fill([255, 170, 80]) : [[255, 90, 60], [255, 138, 48], [255, 190, 70], [160, 220, 80], [40, 200, 160], [50, 150, 255], [120, 90, 255], [220, 70, 200]],
      scene: "None", diy: "None", snap: "None",
      looks: { snapshot: ["Evening glow", "Reading nook", "Movie night"], diy: ["Aurora drift", "Candle"] },
      previews: {},
      musicOn: false,
      musicMode: isUpl ? "Rhythm" : "Energic",
      sens: 60,
      gradient: true,
      speed: 40,
      zones: {
        ripple: { on: true, bri: 70, rgb: [110, 172, 255], kelvin: 2700 },
        side: { on: true, bri: 80, rgb: [255, 150, 70], kelvin: 2700 },
        bottom: { on: false, bri: 60, rgb: [255, 255, 255], kelvin: 3200 },
      },
      mic: { enabled: true, level: 96, peak: 148, beat: false },
      motor: { mode: "stock", freq: 0, osc: 6, dir: 0 },
      budget: 100,
      wake: { enabled: true, hour: 7, minute: 30, final_brightness: 100, ramp_minutes: 30, repeat_mask: 62 },
      sleep: { enabled: false, start_brightness: 50, duration_minutes: 30 },
      eye: { enabled: false, r: 100, g: 82, b: 55 },
      activeStream: null,
      preview: null,
      lastRf: isUpl ? "" : "Button 3",
      lastBtn: isUpl ? { button: "B", event: "press" } : null,
    };
    for (const k of ["snapshot", "diy"]) for (const nm of m.looks[k]) m.previews[nm] = sceneColours(nm);
    if (Q.stream && patched) {
      m.activeStream = {
        stops: [{ pos: 0, color: [255, 90, 60] }, { pos: 0.5, color: [255, 190, 70] }, { pos: 1, color: [50, 150, 255] }],
        smooth: true, motion: "aurora", speed: 40, brightness: 75, warm_white: 12, cold_white: 0,
        ripple_warm_white: 0, ripple_cold_white: 0,
      };
    }
    return m;
  }

  const lampKinds = Q.lamp === "both" ? ["h6072", "h60b0"] : Q.lamp === "h6095" ? ["h6095"] : [Q.lamp === "h6072" ? "h6072" : "h60b0"];
  const shownKinds = new Set(lampKinds);
  const allKinds = ["h6072", "h60b0", ...(shownKinds.has("h6095") ? ["h6095"] : [])];
  for (const k of allKinds) LAMPS.push(makeLamp(k, shownKinds.has(k)));

  // entity table per lamp: [role, domain, suffix]
  function entityIds(m) {
    const o = (d, suf) => `${d}.${m.slug}${suf ? "_" + suf : ""}`;
    const ids = { primary: o("light", ""), connected: o("binary_sensor", "connected"), wifiFw: o("sensor", "wi_fi_firmware"), ctlFw: o("sensor", "controller_firmware") };
    if (m.basic) return ids;
    Object.assign(ids, {
      scene: o("select", "scene"), diy: o("select", "diy_scene"), looks: o("select", "snapshot"), musicMode: o("select", "music_mode"),
      musicSwitch: o("switch", "music_mode"), gradient: o("switch", "gradient"), musicSens: o("number", "music_sensitivity"), refresh: o("button", "refresh_scenes"),
    });
    if (m.isUpl) {
      Object.assign(ids, {
        lRipple: o("light", "ripple"), lSide: o("light", "side"), lBottom: o("light", "bottom"),
        swRipple: o("switch", "ripple_light"), swSide: o("switch", "side_light"), swBottom: o("switch", "bottom_light"), speed: o("number", "ripple_flow"),
      });
    }
    return ids;
  }
  for (const m of LAMPS) {
    m.ids = entityIds(m);
    for (const [role, eid] of Object.entries(m.ids)) owner.set(eid, { m, role });
  }

  // ---------------------------------------------------------------- state rendering
  const mk = (eid, state, attributes) => ({
    entity_id: eid, state, attributes,
    last_changed: "2026-12-16T00:00:00+00:00", last_updated: "2026-12-16T00:00:00+00:00",
    context: { id: "demo", parent_id: null, user_id: null },
  });

  function renderLamp(m) {
    const out = {};
    const id = m.ids;
    const name = (suffix) => `${m.title}${suffix ? " " + suffix : ""}`;
    const unavailable = !m.available;
    const put = (eid, state, attrs) => {
      out[eid] = unavailable ? mk(eid, "unavailable", { friendly_name: attrs.friendly_name }) : mk(eid, state, attrs);
    };
    const bri255 = Math.round((m.bri / 100) * 255);
    const kmin = m.isUpl ? 2700 : 2000;
    const kmax = m.isUpl ? 6500 : 9000;
    const light = { friendly_name: name(""), supported_color_modes: ["color_temp", "rgb"], min_color_temp_kelvin: kmin, max_color_temp_kelvin: kmax, supported_features: 0 };
    if (m.on) {
      light.color_mode = m.mode === "white" ? "color_temp" : "rgb";
      light.brightness = bri255;
      light.rgb_color = m.mode === "white" ? kelvinRgb(m.kelvin) : m.rgb;
      light.color_temp_kelvin = m.mode === "white" ? m.kelvin : null;
    } else {
      light.color_mode = null; light.brightness = null; light.rgb_color = null; light.color_temp_kelvin = null;
    }
    if (m.basic) {
      light.state_source = "esphome_push"; light.experimental = true;
    } else {
      Object.assign(light, {
        state_source: m.isUpl || m.patched ? "esphome_push" : "devStatus",
        active_look: m.diy !== "None" ? { kind: "diy", name: m.diy } : m.snap !== "None" ? { kind: "snapshot", name: m.snap } : null,
        looks: clone(m.looks), music_on: m.musicOn, preview: m.preview,
        eye_protection: { ...m.eye }, wake: { ...m.wake }, sleep: { ...m.sleep },
        supports_eye_protection: true, can_sync_hardware: true, controller_patched: m.patched,
      });
      if (m.patched) {
        Object.assign(light, {
          controller_patch_caps: m.isUpl ? 0x1b : 0x13,
          controller_num_pixels: m.isUpl ? 8 : 132,
          last_rf_key: m.lastRf,
          microphone_enabled: m.mic.enabled,
          active_stream: m.activeStream ? clone(m.activeStream) : null,
        });
        if (m.isUpl) {
          Object.assign(light, {
            supports_motor_control: true, supports_power_budget: true,
            motor_mode: m.motor.mode, motor_freq_hz: m.motor.freq, motor_osc_period_s: m.motor.osc, motor_dir: m.motor.dir,
            power_budget_pct: m.budget, last_button_event: m.lastBtn,
          });
        }
      }
      if (m.isUpl) light.zones = Object.fromEntries(Object.entries(m.zones).map(([k, z]) => [k, { on: z.on, brightness: z.bri, rgb: [...z.rgb], kelvin: k === "bottom" ? z.kelvin : null }]));
      else { light.segment_count = m.n; light.segment_colors = m.segs.map((c) => [...c]); }
    }
    put(id.primary, m.on ? "on" : "off", light);
    put(id.connected, m.available ? "on" : "off", { friendly_name: name("Connected"), device_class: "connectivity" });
    put(id.wifiFw, "1.4.0", { friendly_name: name("Wi-Fi firmware") });
    put(id.ctlFw, m.sku === "H6072" ? "2.04.10" : "1.00.15", { friendly_name: name("Controller firmware") });
    if (m.basic) return out;

    const sceneNames = SCENE_NAMES;
    put(id.scene, m.scene, { friendly_name: name("Scene"), options: ["None", ...sceneNames], categories: clone(CATEGORIES), icons: {} });
    put(id.diy, m.diy, { friendly_name: name("DIY Scene"), options: ["None", ...m.looks.diy], previews: Object.fromEntries(m.looks.diy.map((n) => [n, m.previews[n]])) });
    put(id.looks, m.snap, { friendly_name: name("Snapshot"), options: ["None", ...m.looks.snapshot], previews: Object.fromEntries(m.looks.snapshot.map((n) => [n, m.previews[n]])) });
    put(id.musicMode, m.musicMode || "unknown", { friendly_name: name("Music Mode"), options: MUSIC[m.kind] });
    put(id.musicSwitch, m.musicOn ? "on" : "off", { friendly_name: name("Music Mode") });
    put(id.gradient, m.gradient ? "on" : "off", { friendly_name: name("Gradient") });
    put(id.musicSens, String(m.sens), { friendly_name: name("Music Sensitivity"), min: 0, max: 100, step: 1, mode: "slider", unit_of_measurement: "%" });
    put(id.refresh, "unknown", { friendly_name: name("Refresh Scenes") });
    if (m.isUpl) {
      const zl = { ripple: id.lRipple, side: id.lSide, bottom: id.lBottom };
      const zs = { ripple: id.swRipple, side: id.swSide, bottom: id.swBottom };
      for (const [k, z] of Object.entries(m.zones)) {
        const white = k === "bottom";
        const a = {
          friendly_name: name(k === "side" ? "Side" : k === "ripple" ? "Ripple" : "Bottom"),
          supported_color_modes: white ? ["color_temp"] : ["rgb"], state_source: "esphome_push",
          min_color_temp_kelvin: 2700, max_color_temp_kelvin: 6500,
          zone: { on: z.on, brightness: z.bri, rgb: [...z.rgb], kelvin: white ? z.kelvin : null },
        };
        if (z.on) {
          a.brightness = Math.round((z.bri / 100) * 255);
          a.color_mode = white ? "color_temp" : "rgb";
          a.rgb_color = white ? kelvinRgb(z.kelvin) : [...z.rgb];
          a.color_temp_kelvin = white ? z.kelvin : null;
        }
        if (k === "side") { a.segment_count = 8; a.segment_colors = m.segs.map((c) => [...c]); }
        put(zl[k], z.on ? "on" : "off", a);
        put(zs[k], z.on ? "on" : "off", { friendly_name: name(`${k} light`) });
      }
      put(id.speed, String(m.speed), { friendly_name: name("Ripple Flow"), min: 0, max: 100, step: 1, mode: "slider" });
    }
    return out;
  }

  // ---------------------------------------------------------------- hass object
  const registry = { entities: {}, devices: {}, areas: { demo_room: { area_id: "demo_room", name: "Demo Room" } } };
  for (const m of LAMPS) {
    registry.devices[m.device] = { id: m.device, name: m.title, model: m.sku, manufacturer: "Govee", area_id: null };
    for (const eid of Object.values(m.ids)) {
      registry.entities[eid] = { entity_id: eid, device_id: m.device, platform: "librevee", area_id: null, disabled_by: null, hidden_by: null, entity_category: null };
    }
  }
  const states = {};
  for (const m of LAMPS) Object.assign(states, renderLamp(m));

  const SERVICES = {
    light: { turn_on: {}, turn_off: {}, toggle: {} },
    switch: { turn_on: {}, turn_off: {}, toggle: {} },
    select: { select_option: {} },
    number: { set_value: {} },
    button: { press: {} },
    librevee: Object.fromEntries(["set_segments", "send_frames", "save_look", "delete_look", "apply_look", "rename_look", "set_eye_protection", "set_wake", "set_sleep", "sync_hardware", "set_microphone", "stream_pixels", "stop_stream", "set_motor", "set_power_budget", "sync_stream", "stop_sync_stream"].map((k) => [k, {}])),
  };

  const hass = {
    states, entities: registry.entities, devices: registry.devices, areas: registry.areas, services: SERVICES,
    themes: { default_theme: "default", themes: {}, darkMode: Q.theme === "dark", theme: "default" },
    user: { id: "demo-user", name: "Demo User", is_admin: Q.admin, is_owner: Q.admin, credentials: [], mfa_modules: [] },
    language: "en", selectedLanguage: "en",
    locale: { language: "en", number_format: "language", time_format: "language", date_format: "language", first_weekday: "language", time_zone: "local" },
    config: { version: "2026.12.0", location_name: "Demo Home", unit_system: { temperature: "°C" }, state: "RUNNING" },
    connected: true, panelUrl: "lovelace",
    localize: (key) => key,
    formatEntityState: (st) => String(st?.state ?? ""),
    formatEntityAttributeValue: (_st, _attr, v) => String(v ?? ""),
    formatEntityAttributeName: (_st, attr) => String(attr),
    callService: null, callWS: null, connection: null,
  };

  // ---------------------------------------------------------------- debug log (fixed, off-canvas, collapsible)
  const logRows = [];
  let logEl = null;
  function logLine(kind, text, extra) {
    const row = { t: new Date().toISOString().slice(11, 23), kind, text, extra };
    logRows.push(row);
    if (logRows.length > 400) logRows.shift();
    if (logEl) {
      const line = document.createElement("div");
      line.className = `l-${kind}`;
      line.textContent = `${row.t}  ${kind.padEnd(5)} ${text}${extra ? "  " + extra : ""}`;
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
    st.textContent = `
      #harness-log{position:fixed;right:6px;bottom:6px;z-index:99999;width:min(460px,calc(100vw - 12px));font:11px/1.35 ui-monospace,Menlo,Consolas,monospace;
        background:rgba(15,16,22,.94);color:#d7dae2;border:1px solid #3a3e4c;border-radius:8px;box-shadow:0 6px 24px rgba(0,0,0,.5)}
      #harness-log summary{padding:5px 9px;cursor:pointer;user-select:none;list-style:none;opacity:.8}
      #harness-log summary b{background:#5b5bd6;color:#fff;border-radius:9px;padding:0 6px;margin-left:4px}
      #harness-log .rows{max-height:40vh;overflow:auto;padding:4px 9px 8px;white-space:pre-wrap;word-break:break-word}
      #harness-log .l-svc{color:#8fd3ff}#harness-log .l-ws{color:#b6f0a7}#harness-log .l-warn{color:#ffd37a}#harness-log .l-state{color:#8b90a0}`;
    document.head.appendChild(st);
    document.body.appendChild(d);
    logEl = d.querySelector(".rows");
    for (const r of logRows.splice(0)) logLine(r.kind, r.text, r.extra);
  }

  // ---------------------------------------------------------------- state changes -> new hass -> cards
  const cards = [];
  function commit() {
    const next = { ...states };
    let changed = false;
    for (const m of LAMPS) {
      const fresh = renderLamp(m);
      for (const [eid, st] of Object.entries(fresh)) {
        const old = states[eid];
        if (old && old.state === st.state && JSON.stringify(old.attributes) === JSON.stringify(st.attributes)) continue;
        next[eid] = st;
        states[eid] = st;
        changed = true;
      }
    }
    if (!changed) return;
    hass.states = { ...states };
    for (const c of cards) c.hass = hass;
  }
  let commitTimer = 0;
  const scheduleCommit = (ms = 70) => {
    clearTimeout(commitTimer);
    commitTimer = setTimeout(commit, ms);
  };

  // ---------------------------------------------------------------- services
  const eidList = (data, target) => {
    const raw = data?.entity_id ?? target?.entity_id;
    return (Array.isArray(raw) ? raw : String(raw ?? "").split(",")).map((s) => s.trim()).filter(Boolean);
  };
  const ZONE_LOSER = { ripple: "bottom", side: "bottom", bottom: "ripple" };

  function setZone(m, key, data, on) {
    const z = m.zones[key];
    if (on === true) {
      z.on = true;
      const lit = Object.values(m.zones).filter((x) => x.on).length;
      if (lit > 2) m.zones[ZONE_LOSER[key]].on = false;
      m.on = true;
    } else if (on === false) z.on = false;
    if (data) {
      if (data.brightness_pct != null) z.bri = clamp(Math.round(data.brightness_pct), 1, 100);
      if (data.brightness != null) z.bri = clamp(Math.round((data.brightness / 255) * 100), 1, 100);
      if (data.rgb_color) z.rgb = data.rgb_color.slice(0, 3);
      if (data.color_temp_kelvin) z.kelvin = clamp(Math.round(data.color_temp_kelvin), 2700, 6500);
    }
  }

  function applyMain(m, data, on) {
    if (on === false) { m.on = false; return; }
    m.on = true;
    if (data.brightness_pct != null) m.bri = clamp(Math.round(data.brightness_pct), 1, 100);
    if (data.brightness != null) m.bri = clamp(Math.round((data.brightness / 255) * 100), 1, 100);
    if (data.rgb_color) {
      m.mode = "color"; m.rgb = data.rgb_color.slice(0, 3);
      m.segs = m.segs.map(() => [...m.rgb]);
      if (m.isUpl) { m.zones.ripple.rgb = [...m.rgb]; m.zones.side.rgb = [...m.rgb]; }
      m.scene = "None"; m.diy = "None"; m.snap = "None";
    } else if (data.color_temp_kelvin) {
      m.mode = "white"; m.kelvin = clamp(Math.round(data.color_temp_kelvin), m.isUpl ? 2700 : 2000, m.isUpl ? 6500 : 9000);
      m.segs = m.segs.map(() => kelvinRgb(m.kelvin));
      if (m.isUpl) m.zones.bottom.kelvin = clamp(m.kelvin, 2700, 6500);
    }
  }

  function snapshotPreview(m) {
    const step = Math.max(1, Math.floor(m.segs.length / 8));
    return m.segs.filter((_, i) => i % step === 0).slice(0, 8).map((c) => [...c]);
  }

  function handleService(domain, service, data, target) {
    const ids = eidList(data, target);
    const known = SERVICES[domain]?.[service];
    if (!known) throw err("service_not_found", `Service ${domain}.${service} not found.`);
    const touched = new Set();
    const each = (fn) => {
      if (!ids.length) throw err("invalid_format", "required key not provided @ data['entity_id']");
      for (const eid of ids) {
        const o = owner.get(eid);
        if (!o) throw err("not_found", `Entity ${eid} not found`);
        fn(o.m, o.role, eid);
        touched.add(o.m);
      }
    };
    const zoneOf = (role) => ({ lRipple: "ripple", swRipple: "ripple", lSide: "side", swSide: "side", lBottom: "bottom", swBottom: "bottom" })[role];
    if (domain === "light" || domain === "switch") {
      const mode = service === "turn_on" ? true : service === "turn_off" ? false : null;
      each((m, role) => {
        const zone = zoneOf(role);
        const cur = zone ? m.zones[zone].on : role === "musicSwitch" ? m.musicOn : role === "gradient" ? m.gradient : m.on;
        const on = mode === null ? !cur : mode;
        if (zone) setZone(m, zone, domain === "light" ? data : null, on);
        else if (role === "musicSwitch") m.musicOn = on;
        else if (role === "gradient") m.gradient = on;
        else if (role === "primary") applyMain(m, data, on);
      });
    } else if (domain === "select") {
      const opt = data.option;
      each((m, role) => {
        const none = opt === "None";
        if (role === "scene") { m.scene = none ? "None" : opt; if (!none) { m.diy = "None"; m.snap = "None"; m.on = true; } }
        else if (role === "diy") { m.diy = none ? "None" : opt; if (!none) { m.scene = "None"; m.snap = "None"; m.on = true; m.segs = (m.previews[opt] || m.segs).slice(0, m.n); } }
        else if (role === "looks") { m.snap = none ? "None" : opt; if (!none) { m.scene = "None"; m.diy = "None"; m.on = true; } }
        else if (role === "musicMode") { m.musicMode = opt; m.musicOn = true; }
        else throw err("invalid_format", `${role} is not a select`);
      });
    } else if (domain === "number") {
      each((m, role) => {
        if (role === "musicSens") m.sens = clamp(Math.round(Number(data.value)), 0, 100);
        else if (role === "speed") m.speed = clamp(Math.round(Number(data.value)), 0, 100);
      });
    } else if (domain === "button") {
      each(() => {});
    } else if (domain === "librevee") {
      each((m) => {
        switch (service) {
          case "set_segments": {
            const rgb = data.rgb_color ? data.rgb_color.slice(0, 3) : data.color_temp_kelvin ? kelvinRgb(data.color_temp_kelvin) : null;
            for (const i of data.segments || []) if (rgb && m.segs[i]) m.segs[i] = [...rgb];
            m.scene = "None"; m.diy = "None"; m.snap = "None"; m.on = true;
            break;
          }
          case "set_microphone": m.mic.enabled = Boolean(data.enabled); break;
          case "set_power_budget": m.budget = clamp(Number(data.percent) || 100, 100, 150); break;
          case "set_motor":
            m.motor.mode = data.mode || "stock";
            m.motor.freq = m.motor.mode === "stock" ? 0 : data.speed_hz ?? m.motor.freq;
            if (data.osc_period_s != null) m.motor.osc = data.osc_period_s;
            break;
          case "set_wake": m.wake = { enabled: Boolean(data.enabled), hour: data.hour, minute: data.minute, final_brightness: data.final_brightness, ramp_minutes: data.ramp_minutes, repeat_mask: data.repeat_mask }; break;
          case "set_sleep": m.sleep = { enabled: Boolean(data.enabled), start_brightness: data.start_brightness, duration_minutes: data.duration_minutes }; break;
          case "set_eye_protection": m.eye = { enabled: Boolean(data.enabled), r: data.r, g: data.g, b: data.b }; break;
          case "save_look": {
            const kind = data.kind === "diy" ? "diy" : "snapshot";
            if (!m.looks[kind].includes(data.name)) m.looks[kind].push(data.name);
            m.previews[data.name] = snapshotPreview(m);
            break;
          }
          case "delete_look":
            for (const k of ["snapshot", "diy"]) m.looks[k] = m.looks[k].filter((n) => n !== data.name);
            break;
          case "rename_look":
            for (const k of ["snapshot", "diy"]) m.looks[k] = m.looks[k].map((n) => (n === data.name ? data.new_name : n));
            if (m.previews[data.name]) { m.previews[data.new_name] = m.previews[data.name]; delete m.previews[data.name]; }
            break;
          case "stop_stream": case "stop_sync_stream": m.activeStream = null; break;
          default: break; // apply_look, sync_hardware, send_frames, stream_pixels, sync_stream: logged only
        }
      });
    }
    scheduleCommit();
  }

  // fail.svc / fail.ws make every call reject (?fail=svc|ws|both, or flip them at runtime) so the card's error path can be driven.
  const fail = { svc: /svc|both/.test(Q.fail || ""), ws: /ws|both/.test(Q.fail || "") };
  hass.callService = (domain, service, data = {}, target) => {
    logLine("svc", `${domain}.${service}`, JSON.stringify(target ? { ...data, target } : data));
    if (fail.svc) { logLine("warn", `${domain}.${service} rejected (fail switch)`); return later(() => { throw err("failed", "Simulated service failure"); }, 30); }
    return later(() => handleService(domain, service, data, target), 40).catch((e) => {
      logLine("warn", `${domain}.${service} failed: ${e.message}`);
      throw e;
    });
  };

  // ---------------------------------------------------------------- WebSocket commands
  const lampOf = (msg) => {
    const o = owner.get(msg.entity_id);
    if (!o) throw err("not_found", `${msg.entity_id} is not a Librevee lamp`);
    return o.m;
  };

  function framesFor(m, item) {
    const px = m.isUpl ? 8 : 24;
    const count = item?.type === "stream" && item.spec?.motion === "still" ? 1 : 30;
    const frames = Array.from({ length: count }, (_, f) => {
      let base = item?.type === "scene" && item.name ? sceneColours(item.name) : item?.type === "palette" && Array.isArray(item.colors) ? item.colors.map(unhex) : null;
      return Array.from({ length: px }, (_, i) => {
        if (!base) return hex(hsv((((i / px) * 280 + f * 12) % 360), 0.85, 1));
        const t = (i / px + f / count) % 1;
        return hex(base[Math.floor(t * base.length) % base.length]);
      });
    });
    const out = { fps: 10, loop_ms: count > 1 ? count * 100 : 0, frames, approximate: false };
    if (m.isUpl) {
      out.ripple = frames.map((fr) => [fr[0]]);
      out.white_blend = { warm: item?.spec?.warm_white || 0, cold: item?.spec?.cold_white || 0, ripple_warm: 0, ripple_cold: 0 };
    }
    return out;
  }

  const PALETTES = (() => {
    const tags = { colorhunt: ["pastel", "neon", "sunset", "night", "warm", "cool", "nature"], wled: ["colorful", "gradient", "pastel", "monochrome", "striped", "thematic"] };
    const mkSwatch = (src, i, tag) => ({
      id: `${src}-${i}`, title: `${["Dusk", "Mint", "Coral", "Harbor", "Ember", "Lagoon", "Plum", "Saffron", "Fjord", "Orchid"][i % 10]} ${["Fade", "Mix", "Study", "Haze"][i % 4]}`,
      source: src, tags: [tag], likes: 120 + i * 37, attribution: "",
      colors: Array.from({ length: 4 }, (_, k) => hex(hsv((i * 47 + k * 28) % 360, 0.55 + (k % 2) * 0.2, 0.95 - k * 0.1))),
    });
    const mkGrad = (i, tag) => ({
      id: `wled-${i}`, title: `Gradient ${i + 1}`, source: "wled", tags: [tag], attribution: "",
      stops: Array.from({ length: 4 }, (_, k) => ({ pos: k / 3, hex: hex(hsv((i * 31 + k * 40) % 360, 0.8, 0.95)) })),
    });
    const all = { colorhunt: [], wled: [], lifx: [] };
    for (let i = 0; i < 120; i++) all.colorhunt.push(mkSwatch("colorhunt", i, tags.colorhunt[i % tags.colorhunt.length]));
    for (let i = 0; i < 36; i++) all.wled.push(mkGrad(i, tags.wled[i % tags.wled.length]));
    for (let i = 0; i < 12; i++) all.lifx.push({ ...mkSwatch("lifx", i, "mood"), title: ["Peaceful", "Focus", "Warm", "Cheerful", "Bright", "Soothing"][i % 6] + (i > 5 ? " 2" : "") });
    return all;
  })();

  const aiSpec = (prompt) => {
    const cols = rainbow(5, (prompt || "x").length * 23);
    return {
      v: 1, name: (prompt ? prompt.slice(0, 24) : "Demo glow") || "Demo glow", reason: "Warm base with a cool accent, from the demo generator.",
      palette: cols.map((c, i) => ({ hex: hex(c), role: ["base", "mid", "accent", "highlight", "mid"][i] })),
    };
  };

  const WS = {
    "librevee/ai/status": () => ({ configured: true, provider: "demo", model: "demo", ready: true, can_vision: true }),
    "librevee/ai/themes": () => ({ themes: [{ id: "cozy", name: "Cozy evening" }, { id: "forest", name: "Forest walk" }, { id: "neon", name: "Neon city" }] }),
    "librevee/ai/generate": (msg) => {
      const m = lampOf(msg);
      const spec = aiSpec(msg.prompt || msg.theme || "");
      const cols = spec.palette.map((p) => unhex(p.hex));
      const body = Array.from({ length: m.isUpl ? 8 : m.n }, (_, i) => cols[Math.floor((i / (m.isUpl ? 8 : m.n)) * cols.length)]);
      const render = {
        engine: m.patched ? "stream" : "segments",
        preview: { body: { on: true, colors: body }, projector: { on: m.isUpl, color: cols[2], motion: { speed: 45 } }, base: { on: false, kelvin: 2700 } },
      };
      if (m.patched) render.stream_spec = { stops: cols.map((c, i) => ({ pos: i / (cols.length - 1), color: c })), smooth: true, motion: "aurora", speed: 40, brightness: 80, warm_white: 0, cold_white: 0 };
      return { spec, explanation: spec.reason, source: "ai", renders: { [msg.entity_id]: render }, applied: false, undo_token: "demo-undo" };
    },
    "librevee/ai/apply": (msg) => ({ applied: true, report: { [msg.entity_id]: { engine: lampOf(msg).patched ? "stream" : "segments" } }, undo_token: "demo-undo" }),
    "librevee/ai/save": (msg) => {
      const m = lampOf(msg);
      const kind = msg.kind === "diy" ? "diy" : "snapshot";
      if (!m.looks[kind].includes(msg.name)) m.looks[kind].push(msg.name);
      m.previews[msg.name] = sceneColours(msg.name);
      scheduleCommit();
      return { saved: true, name: msg.name, looks: clone(m.looks) };
    },
    "librevee/ai/revert": () => ({ reverted: true }),
    "librevee/ai/cancel": () => ({ cancelled: true }),
    "librevee/palettes/search": (msg) => {
      const pool = PALETTES[msg.source];
      if (!pool) throw err("invalid_format", `unknown palette source ${msg.source}`);
      let items = pool.filter((p) => (!msg.tag || p.tags.includes(msg.tag)) && (!msg.query || p.title.toLowerCase().includes(String(msg.query).toLowerCase())));
      if (msg.sort === "new") items = items.slice().reverse();
      const page = msg.page || 0;
      const chunk = items.slice(page * 12, page * 12 + 12);
      return { items: clone(chunk), has_more: (page + 1) * 12 < items.length };
    },
    "librevee/palettes/apply": (msg) => {
      const m = lampOf(msg);
      const stops = msg.stops ? msg.stops.map((s) => ({ pos: s.pos ?? s.p, color: unhex(s.hex || s.color) })) : (msg.colors || []).map((c, i, a) => ({ pos: a.length > 1 ? i / (a.length - 1) : 0.5, color: unhex(c) }));
      const spec = { stops, smooth: msg.layout !== "bands", motion: msg.motion === "static" ? "still" : msg.motion, speed: msg.speed ?? 40, brightness: m.bri, warm_white: msg.warm_white || 0, cold_white: msg.cold_white || 0, ripple_warm_white: 0, ripple_cold_white: 0 };
      if (m.patched) { m.activeStream = spec; m.on = true; scheduleCommit(); }
      return { applied: true, name: msg.name || "Palette", ...(m.patched ? { stream_spec: spec } : {}) };
    },
    "librevee/effects/frames": (msg) => framesFor(lampOf(msg), msg.item),
    "librevee/preview/start": (msg) => {
      const m = lampOf(msg);
      const secs = msg.seconds || 20;
      const id = `pv-${Date.now().toString(36)}`;
      const until = isoNow(secs);
      m.preview = { name: msg.item?.name || msg.item?.type || "Preview", until };
      m._pv = id;
      clearTimeout(m._pvT);
      m._pvT = setTimeout(() => { if (m._pv === id) { m.preview = null; m._pv = null; scheduleCommit(); } }, secs * 1000);
      scheduleCommit();
      return { preview_id: id, until };
    },
    "librevee/preview/keep": (msg) => {
      const m = lampOf(msg);
      const had = Boolean(m.preview);
      clearTimeout(m._pvT); m.preview = null; m._pv = null;
      scheduleCommit();
      return { kept: had };
    },
    "librevee/preview/stop": (msg) => {
      const m = lampOf(msg);
      const had = Boolean(m.preview);
      clearTimeout(m._pvT); m.preview = null; m._pv = null;
      scheduleCommit();
      return { stopped: had };
    },
    "librevee/stream/apply": (msg) => {
      const m = lampOf(msg);
      if (!m.patched) throw err("unsupported_lamp", `${m.title} does not support live HD pixel streaming`);
      m.activeStream = clone(msg.spec); m.on = true;
      scheduleCommit();
      return { applied: true, spec: clone(msg.spec) };
    },
    "librevee/stream/save": (msg) => {
      const m = lampOf(msg);
      if (!m.looks.diy.includes(msg.name)) m.looks.diy.push(msg.name);
      m.previews[msg.name] = sceneColours(msg.name);
      scheduleCommit();
      return { saved: true, name: msg.name, looks: clone(m.looks), spec: clone(msg.spec) };
    },
    "librevee/stream/stop": (msg) => {
      lampOf(msg).activeStream = null;
      scheduleCommit();
      return { stopped: true };
    },
    "librevee/stream/sync": (msg) => {
      const ids = msg.entity_ids || [];
      sync.group = { group_id: "demo-group", entity_ids: ids, mode: msg.mode || "mirror", mic_source: msg.mic_source || ids[0], spec: clone(msg.spec), name: msg.name || null };
      for (const id of ids) { const o = owner.get(id); if (o) { o.m.activeStream = clone(msg.spec); o.m.on = true; } }
      scheduleCommit();
      return { synced: true, group_id: "demo-group", entity_ids: ids };
    },
    "librevee/stream/sync_stop": () => {
      if (sync.group) for (const id of sync.group.entity_ids) { const o = owner.get(id); if (o) o.m.activeStream = null; }
      sync.group = null;
      scheduleCommit();
      return { stopped: true };
    },
    "librevee/stream/sync_status": () => ({ active: Boolean(sync.group), groups: sync.group ? [clone(sync.group)] : [] }),
  };
  const sync = { group: null };

  hass.callWS = (msg) => {
    const fn = WS[msg?.type];
    logLine("ws", String(msg?.type), JSON.stringify(Object.fromEntries(Object.entries(msg).filter(([k]) => k !== "type"))).slice(0, 360));
    if (fail.ws) { logLine("warn", `${msg?.type} rejected (fail switch)`); return later(() => { throw err("failed", "Simulated WebSocket failure"); }, 30); }
    if (!fn) {
      logLine("warn", `unknown command ${msg?.type}`);
      return later(() => { throw err("unknown_command", "Unknown command."); }, 30);
    }
    return later(() => fn(msg), 60).catch((e) => {
      logLine("warn", `${msg.type} -> ${e.code || "error"}: ${e.message}`);
      throw e;
    });
  };
  hass.connection = {
    sendMessagePromise: (msg) => hass.callWS(msg),
    subscribeMessage: (cb, msg) => {
      logLine("ws", `subscribeMessage ${msg?.type}`);
      if (msg?.type !== "librevee/microphone/subscribe") return Promise.resolve(() => {});
      const { mic } = lampOf(msg);
      const send = () => cb({ level: mic.level, peak: mic.peak, beat: mic.beat });
      // One reading keeps the default page static for screenshots; ?live=1 moves like a real room.
      const iv = Q.live ? setInterval(() => {
        mic.level = clamp(Math.round(40 + Math.random() * 160), 0, 255);
        mic.peak = Math.max(Math.round(mic.peak * 0.97), mic.level);
        mic.beat = Math.random() > 0.8;
        send();
      }, 100) : 0;
      setTimeout(send);
      return Promise.resolve(() => { clearInterval(iv); logLine("ws", `unsubscribe ${msg.type}`); });
    },
    subscribeEvents: (_cb, type) => { logLine("ws", `subscribeEvents ${type}`); return Promise.resolve(() => {}); },
    addEventListener() {}, removeEventListener() {}, connected: true,
  };

  window.LibreveeHarness = {
    Q, hass, cards, fail, lamps: LAMPS, errors, log: logRows, commit, mountLog, logLine,
    shownEntities: () => LAMPS.filter((m) => m.shown).map((m) => m.ids.primary),
  };
})();
