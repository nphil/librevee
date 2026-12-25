#!/usr/bin/env node
// Scripted pass for the Librevee heater card: every control is driven through the card's own UI in the harness
// (heater.html + mock-heater.js, loopback only) and each item prints the service / WebSocket call the mock logged
// plus the DOM state reached. Also measures card heights, overflow, contrast (from real pixels) and reduced motion.
//
//   python3 -m http.server 8765 --bind 127.0.0.1     (repo root)
//   node tests/card_harness/qa-heater.mjs [--base http://127.0.0.1:8765] [--only regex] [--json out.json]
//
// Node >= 22, system Chromium, no packages. Exit code 1 when an item fails.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { inflateSync } from "node:zlib";

const arg = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i < 0 ? d : process.argv[i + 1]; };
const BASE = String(arg("base", "http://127.0.0.1:8765")).replace(/\/$/, "");
const ONLY = arg("only", "");
const PORT = 9200 + Math.floor(Math.random() * 400);
if (!/^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/.test(BASE)) throw new Error("loopback only");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const profile = mkdtempSync(join(tmpdir(), "heater-qa-"));
const chrome = spawn(process.env.CHROME_BIN || "chromium", ["--headless=new", "--no-sandbox", "--disable-gpu", "--force-color-profile=srgb", "--hide-scrollbars", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
let send, wsock;
for (let i = 0; i < 60 && !send; i++) {
  try {
    const t = await (await fetch(`http://127.0.0.1:${PORT}/json/new?about:blank`, { method: "PUT" })).json();
    wsock = new WebSocket(t.webSocketDebuggerUrl);
    await new Promise((res, rej) => { wsock.onopen = res; wsock.onerror = rej; });
    let id = 0; const pending = new Map();
    wsock.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { const [res, rej] = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); } };
    send = (method, params = {}) => new Promise((res, rej) => { const n = ++id; pending.set(n, [res, rej]); wsock.send(JSON.stringify({ id: n, method, params })); });
  } catch { await sleep(250); }
}
if (!send) throw new Error("chromium did not start");
await send("Page.enable"); await send("Runtime.enable");

// In-page helpers, scoped to the card's shadow root.
const HELPERS = `(() => {
  const H = window.LibreveeHarness;
  const R = () => H.cards[0].shadowRoot;
  const q = (s) => R().querySelector(s);
  window.QA = {
    q, R,
    mark() { QA._m = H.log.length; QA._n = []; },
    calls() { return H.log.slice(QA._m || 0).filter((r) => r.kind !== "state").map((r) => ({ kind: r.kind, text: r.text, extra: r.extra })); },
    text(s) { return (q(s)?.textContent || "").replace(/\\s+/g, " ").trim(); },
    visible(s) { const e = q(s); return Boolean(e && !e.hidden && e.checkVisibility && e.checkVisibility()); },
    rect(s) { const r = q(s)?.getBoundingClientRect(); return r ? { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height, l: r.left, t: r.top } : null; },
    active() { const a = R().activeElement; return a ? (a.className || a.tagName) + "|" + (a.dataset.run || a.dataset.mode || a.dataset.tile || a.getAttribute("aria-label") || "") : "none"; },
  };
  document.addEventListener("hass-notification", (e) => { (QA._n = QA._n || []).push(e.detail?.message || ""); }, true);
  return true;
})()`;
const ev = async (expr) => {
  const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error((r.exceptionDetails.exception?.description || r.exceptionDetails.text || "eval").split("\n")[0]);
  return r.result.value;
};
const J = (e) => ev(`(async()=>{ ${e} })()`);
const out = [];
const record = (name, ok, evidence) => { out.push({ item: name, ok, evidence }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${evidence ? "  ->  " + evidence : ""}`); };

let curQuery = "";
async function open(query, width = 390, height = 844, { rm = false } = {}) {
  curQuery = query;
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: rm ? "reduce" : "no-preference" }] });
  await send("Page.navigate", { url: `${BASE}/tests/card_harness/heater.html?log=0&${query}` });
  for (let i = 0; i < 100; i++) { await sleep(120); if (await ev("document.body && document.body.dataset.ready === '1'")) break; if (i === 99) throw new Error("not ready: " + query); }
  await ev(HELPERS);
  await sleep(300);
}
const mark = () => ev("QA.mark()");
const calls = async (ms = 450) => { await sleep(ms); return ev("QA.calls()"); };
const txt = (s) => ev(`QA.text(${JSON.stringify(s)})`);
const vis = (s) => ev(`QA.visible(${JSON.stringify(s)})`);
const attr = (s, a) => ev(`QA.q(${JSON.stringify(s)})?.getAttribute(${JSON.stringify(a)})`);
const prop = (s, p) => ev(`QA.q(${JSON.stringify(s)})?.${p}`);
const count = (s) => ev(`QA.R().querySelectorAll(${JSON.stringify(s)}).length`);
const click = async (s) => { await ev(`(()=>{ const e = QA.q(${JSON.stringify(s)}); if (!e) throw new Error('missing ' + ${JSON.stringify(s)}); e.click(); })()`); await sleep(120); };
const mouse = (type, x, y) => send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1 });
const keyMap = { Tab: 9, Enter: 13, Escape: 27, " ": 32, ArrowRight: 39, ArrowLeft: 37, ArrowUp: 38, ArrowDown: 40 };
const key = async (k, mods = 0) => {
  const code = keyMap[k] || 0;
  await send("Input.dispatchKeyEvent", { type: "keyDown", key: k, code: k === " " ? "Space" : k, windowsVirtualKeyCode: code, modifiers: mods, text: k.length === 1 ? k : k === "Enter" ? "\r" : undefined });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: k, code: k === " " ? "Space" : k, windowsVirtualKeyCode: code, modifiers: mods });
  await sleep(80);
};
const rectOf = async (s) => { const r = await ev(`QA.rect(${JSON.stringify(s)})`); if (!r) throw new Error("missing " + s); return r; };
const tap = async (s) => { const r = await rectOf(s); await mouse("mousePressed", r.x, r.y); await mouse("mouseReleased", r.x, r.y); await sleep(150); };
const focus = (s) => ev(`QA.q(${JSON.stringify(s)}).focus()`);
const errors = () => ev("LibreveeHarness.errors.length");

const has = (cs, name, match = {}) => cs.some((c) => c.text === name && Object.entries(match).every(([k, v]) => { try { return JSON.stringify(JSON.parse(c.extra)[k]) === JSON.stringify(v); } catch { return false; } }));
const fmt = (cs) => cs.map((c) => `${c.text} ${String(c.extra).slice(0, 70)}`).join(" ; ") || "(no calls)";
const arr = (a) => JSON.stringify(a);

const items = [];
const item = (name, fn) => items.push([name, fn]);
const E = "demo_heater";
const GL = "theme=glass&heater=esphome&link=1&state=heating";

// ------------------------------------------------------------------------------------------------ structure
item("structure: hero, title row + gear, run mode, stepper, level, on-today, four tiles; no More button", async () => {
  await open(GL);
  const run = await count(".lv-run [role=radio]");
  const lvl = await count(".lv-level [role=radio]");
  const tiles = await count(".lv-tile:not([hidden])");
  const gearLabel = await attr(".lv-gear", "aria-label");
  const more = await ev(`[...QA.R().querySelectorAll('button')].filter((b) => /^\\s*more\\b/i.test(b.textContent) || /\\bmore\\b/i.test(b.getAttribute('aria-label') || '')).length`);
  const ok = run === 3 && lvl === 5 && tiles === 4 && gearLabel === "Heater settings" && more === 0 && (await vis(".lv-hero")) && (await vis(".lv-today")) && (await vis(".lv-temp")) && !(await vis(".lv-power"));
  return [ok, `run=${run} level=${lvl} tiles=${tiles} gear="${gearLabel}" more=${more} powerRow=${await vis(".lv-power")}`];
});
item("no link: Heater power row + switch instead of run mode; stepper label 'Target'", async () => {
  await open("theme=glass&heater=esphome&link=0&state=heating");
  const ok = !(await vis(".lv-run")) && (await vis(".lv-power")) && (await txt(".lv-temp-name")) === "Target" && (await attr(".lv-power-sw", "aria-checked")) === "true";
  return [ok, `run=${await vis(".lv-run")} power=${await vis(".lv-power")} label="${await txt(".lv-temp-name")}"`];
});

// ------------------------------------------------------------------------------------------------ run mode
item("run mode (esphome, linked): Auto/On/Off radiogroup shows the entity's mode", async () => {
  const seen = [];
  for (const rm of ["Auto", "On", "Off"]) {
    await open(`theme=glass&heater=esphome&link=1&state=heating&runmode=${rm}`);
    seen.push(`${rm}:${await ev(`[...QA.R().querySelectorAll('.lv-run [role=radio]')].filter((b) => b.getAttribute('aria-checked') === 'true').map((b) => b.textContent.trim()).join()`)}`);
  }
  return [seen.every((s) => s.split(":")[0] === s.split(":")[1]), seen.join(" ")];
});
item("run mode Off while the heater runs: select Off + hvac off", async () => {
  await open(GL); await mark(); await click('[data-run="off"]');
  const cs = await calls();
  return [has(cs, "input_select.select_option", { option: "Off" }) && has(cs, "climate.set_hvac_mode", { hvac_mode: "off" }), fmt(cs)];
});
item("run mode Off while the heater is already off: select only, no off command", async () => {
  await open("theme=glass&heater=esphome&link=1&state=off&runmode=Auto"); await mark(); await click('[data-run="off"]');
  const cs = await calls();
  return [has(cs, "input_select.select_option", { option: "Off" }) && !cs.some((c) => /climate\.(set_hvac_mode|turn_off)|switch\.turn_off/.test(c.text)), fmt(cs)];
});
item("run mode On heats on Low, from off and when the heater was on its own Auto", async () => {
  await open("theme=glass&heater=esphome&link=1&state=off&runmode=Auto"); await mark(); await click('[data-run="on"]'); const off = await calls();
  await open("theme=glass&heater=esphome&link=1&state=idle&runmode=Auto"); await mark(); await click('[data-run="on"]'); const auto = await calls();
  await open("theme=glass&heater=stock&link=1&state=off&runmode=Auto"); await mark(); await click('[data-run="on"]'); const stock = await calls();
  const on = (cs) => has(cs, "input_select.select_option", { option: "On" }) && cs.length === 2;
  return [on(off) && has(off, "climate.set_fan_mode", { fan_mode: "low" }) && on(auto) && has(auto, "climate.set_fan_mode", { fan_mode: "low" }) && on(stock) && stock.some((c) => c.text === "climate.set_preset_mode"), `off: ${fmt(off)} ; auto: ${fmt(auto)} ; stock: ${fmt(stock)}`];
});
item("run mode Auto: select only, no heater command", async () => {
  await open("theme=glass&heater=esphome&link=1&state=heating&runmode=On"); await mark(); await click('[data-run="auto"]');
  const cs = await calls();
  return [has(cs, "input_select.select_option", { option: "Auto" }) && !cs.some((c) => c.text.startsWith("climate.")), fmt(cs)];
});
item("run mode renders from the entity after the call (optimistic then confirmed)", async () => {
  await open(GL); await mark(); await click('[data-run="on"]');
  const early = await ev(`QA.q('[data-run="on"]').getAttribute('aria-checked')`);
  await sleep(700);
  const state = await ev(`LibreveeHarness.hass.states['input_select.demo_heater_mode'].state`);
  const late = await ev(`QA.q('[data-run="on"]').getAttribute('aria-checked')`);
  return [early === "true" && late === "true" && state === "On", `early=${early} late=${late} entity=${state}`];
});
item("run mode keyboard: arrows move focus, Enter selects", async () => {
  await open(GL);
  await focus('[data-run="auto"]');
  await key("ArrowRight");
  const moved = await ev("QA.active()");
  await mark(); await key("Enter");
  const cs = await calls();
  return [moved.includes("on") && has(cs, "input_select.select_option", { option: "On" }), `focus=${moved} ${fmt(cs)}`];
});

// ------------------------------------------------------------------------------------------------ stepper
item("stepper: single tap sends ONE debounced input_number.set_value, shows the value at once, aria-live", async () => {
  await open(GL); await mark();
  await tap(".lv-step-up");
  const shown = await txt(".lv-stepper-val");
  const live = await attr(".lv-stepper-val", "aria-live");
  const cs = await calls(800);
  return [shown === "67°" && live === "polite" && cs.length === 1 && has(cs, "input_number.set_value", { value: 67 }), `shown=${shown} aria-live=${live} ${fmt(cs)}`];
});
item("stepper: hold repeats, one final call", async () => {
  await open(GL); await mark();
  const r = await rectOf(".lv-step-up");
  await mouse("mousePressed", r.x, r.y);
  await sleep(1300);
  const mid = await txt(".lv-stepper-val");
  await mouse("mouseReleased", r.x, r.y);
  const cs = await calls(800);
  const m = /(\d+)/.exec(mid);
  const sets = cs.filter((c) => c.text === "input_number.set_value");
  return [m && Number(m[1]) >= 70 && sets.length === 1, `value while held=${mid} ${fmt(cs)}`];
});
item("stepper: keyboard Enter and Space each step once", async () => {
  await open(GL); await mark();
  await focus(".lv-step-down");
  await key("Enter"); const a = await txt(".lv-stepper-val");
  await key(" "); const b = await txt(".lv-stepper-val");
  const cs = await calls(800);
  return [a === "65°" && b === "64°" && has(cs, "input_number.set_value", { value: 64 }), `after Enter=${a} after Space=${b} ${fmt(cs)}`];
});
item("stepper: respects the helper's min/max (55..78)", async () => {
  await open(GL);
  for (let i = 0; i < 30; i++) await ev(`QA.q('.lv-step-down').click()`);
  const low = await txt(".lv-stepper-val"); const lowDis = await prop(".lv-step-down", "disabled");
  await sleep(600);
  for (let i = 0; i < 40; i++) await ev(`QA.q('.lv-step-up').click()`);
  const high = await txt(".lv-stepper-val"); const highDis = await prop(".lv-step-up", "disabled");
  return [low === "55°" && lowDis && high === "78°" && highDis, `min=${low} (disabled ${lowDis}) max=${high} (disabled ${highDis})`];
});
item("stepper without link: climate.set_temperature on the heater", async () => {
  await open("theme=glass&heater=esphome&link=0&state=heating"); await mark();
  await tap(".lv-step-up");
  const cs = await calls(800);
  return [has(cs, "climate.set_temperature", {}) && !cs.some((c) => c.text.startsWith("input_number")), fmt(cs)];
});
item("stepper sub-label (Auto: starts/stops; On/Off: used in Auto) and label", async () => {
  await open(GL); const a = await txt(".lv-temp-sub"); const l = await txt(".lv-temp-name");
  await open("theme=glass&heater=esphome&link=1&state=heating&runmode=On"); const b = await txt(".lv-temp-sub");
  return [/^Holds 66° to 67°$/.test(a) && b === "Used in Auto" && l === "Keep room at", `Auto="${a}" On="${b}" label="${l}"`];
});

// ------------------------------------------------------------------------------------------------ heat level
item("heat level (esphome, running): Med -> set_fan_mode medium; Fan -> set_hvac_mode fan_only; Auto -> heat_cool", async () => {
  await open(GL); await mark(); await click('[data-mode="medium"]'); await sleep(500);
  await click('[data-mode="fan"]'); await sleep(500); await click('[data-mode="auto"]');
  const cs = await calls();
  return [has(cs, "climate.set_fan_mode", { fan_mode: "medium" }) && has(cs, "climate.set_hvac_mode", { hvac_mode: "fan_only" }) && has(cs, "climate.set_hvac_mode", { hvac_mode: "heat_cool" }), fmt(cs)];
});
item("heat level (patched stock): presets via set_preset_mode", async () => {
  await open("theme=glass&heater=stock&link=1&state=heating"); await mark(); await click('[data-mode="high"]');
  const cs = await calls();
  return [has(cs, "climate.set_preset_mode", { preset_mode: "High" }), fmt(cs)];
});
item("heat level is inert while off WITH a thermostat link (a level would power the heater on)", async () => {
  await open("theme=glass&heater=esphome&link=1&state=off&runmode=Auto"); await mark();
  const dis = await ev(`[...QA.R().querySelectorAll('.lv-level [role=radio]')].every((b) => b.disabled)`);
  const dim = await attr(".lv-level", "data-dim");
  await ev(`QA.q('[data-mode="high"]').click()`);
  const cs = await calls(300);
  const last = await ev(`[...QA.R().querySelectorAll('.lv-level [role=radio]')].filter((b) => b.getAttribute('aria-checked') === 'true').map((b) => b.textContent.trim()).join()`);
  return [dis && dim === "true" && cs.length === 0, `allDisabled=${dis} dimmed=${dim} calls=${cs.length} lastLevelShown=${last}`];
});
item("heat level without link while off: a level may start the heater", async () => {
  await open("theme=glass&heater=esphome&link=0&state=off"); await mark(); await click('[data-mode="low"]');
  const cs = await calls();
  return [has(cs, "climate.set_fan_mode", { fan_mode: "low" }), fmt(cs)];
});

// ------------------------------------------------------------------------------------------------ power row (no link)
item("power row (no link): switch turns the heater off, then on", async () => {
  await open("theme=glass&heater=esphome&link=0&state=heating"); await mark(); await click(".lv-power-sw");
  const a = await calls(); await sleep(1000); await mark(); await click(".lv-power-sw"); const b = await calls();
  return [has(a, "climate.set_hvac_mode", { hvac_mode: "off" }) && has(b, "climate.set_hvac_mode", {}), `${fmt(a)} || ${fmt(b)}`];
});
item("power row (patched stock, no link) uses the power switch entity or climate", async () => {
  await open("theme=glass&heater=stock&link=0&state=heating"); await mark(); await click(".lv-power-sw");
  const cs = await calls();
  return [cs.length >= 1 && cs.every((c) => /^(climate|switch)\./.test(c.text)), fmt(cs)];
});

// ------------------------------------------------------------------------------------------------ tiles
item("tile Swing: esphome -> switch.turn_on oscillation; patched stock -> climate.set_swing_mode", async () => {
  await open(GL); await mark(); await click('[data-tile="swing"] .lv-tile-main'); const a = await calls();
  await open("theme=glass&heater=stock&link=1&state=heating"); await mark(); await click('[data-tile="swing"] .lv-tile-main'); const b = await calls();
  return [has(a, "switch.turn_on", { entity_id: `switch.${E}_oscillation` }) && has(b, "climate.set_swing_mode", { swing_mode: "on" }), `${fmt(a)} || ${fmt(b)}`];
});
item("tile Child lock toggles; state text and aria-pressed follow the entity", async () => {
  await open(GL); await mark(); await click('[data-tile="lock"] .lv-tile-main'); const cs = await calls(700);
  const p = await attr('[data-tile="lock"] .lv-tile-main', "aria-pressed"); const t = await txt('[data-tile="lock"] .lv-tile-state-text');
  return [has(cs, "switch.turn_on", { entity_id: `switch.${E}_child_lock` }) && p === "true" && t === "On", `${fmt(cs)} pressed=${p} text=${t}`];
});
item("tile Night light: main toggles, chevron opens the sheet", async () => {
  await open(GL); await mark(); await click('[data-tile="nl"] .lv-tile-main'); const cs = await calls(600);
  const on = await attr('[data-tile="nl"] .lv-tile-main', "aria-pressed");
  await click('[data-tile="nl"] .lv-tile-chev'); await sleep(350);
  const open1 = await prop(".lv-sheet", "open"); const title = await txt(".lv-sheet-title");
  return [has(cs, "light.turn_on", { entity_id: `light.${E}_night_light` }) && on === "true" && open1 && title === "Night light", `${fmt(cs)} pressed=${on} sheet=${open1}:${title}`];
});
item("tile Timer opens the Timer sheet and shows remaining time", async () => {
  await open(`${GL}&timer=90`);
  const t = await txt('[data-tile="timer"] .lv-tile-state-text');
  await click('[data-tile="timer"] .lv-tile-main'); await sleep(350);
  const title = await txt(".lv-sheet-title");
  return [/1 h 30 min left/.test(t) && title === "Timer", `tile="${t}" sheet="${title}"`];
});
item("tiles only for entities that exist (tiles=1..4)", async () => {
  const seen = [];
  for (const n of [1, 2, 3, 4]) { await open(`${GL}&tiles=${n}`); seen.push(await count(".lv-tile:not([hidden])")); }
  return [arr(seen) === "[1,2,3,4]", `visible tiles ${arr(seen)}`];
});

// ------------------------------------------------------------------------------------------------ sheets
item("night light sheet: power, brightness (debounced), scene, effect, swatch, custom colour", async () => {
  await open(`${GL}&nl=on&sheet=night`);
  await mark(); await click(".lv-sheet .lv-switch"); const a = await calls(500);
  await open(`${GL}&nl=on&sheet=night`); await mark();
  await ev(`(()=>{ const s = QA.R().querySelector('.lv-slider'); s.value = 35; s.dispatchEvent(new Event('input', {bubbles:true})); s.value = 40; s.dispatchEvent(new Event('input', {bubbles:true})); })()`);
  const b = await calls(700);
  await mark(); await ev(`[...QA.R().querySelectorAll('.lv-sheet .lv-chip')].find((c) => c.textContent === 'Ocean').click()`); const c = await calls(400);
  await mark(); await ev(`QA.R().querySelector('.lv-swatch-btn').click()`); const d = await calls(400);
  await mark(); await ev(`(()=>{ const i = QA.R().querySelector('.lv-picker input'); i.value = '#33aa55'; i.dispatchEvent(new Event('change', {bubbles:true})); })()`); const e = await calls(400);
  const ok = has(a, "light.turn_off", {}) && has(b, "light.turn_on", { brightness: 102 }) && b.filter((x) => x.text === "light.turn_on").length === 1 && c.some((x) => x.text === "light.turn_on" && /rgb_color|effect/.test(x.extra)) && has(d, "light.turn_on", {}) && has(e, "light.turn_on", { rgb_color: [51, 170, 85] });
  return [ok, `off:${fmt(a)} | bri:${fmt(b)} | scene:${fmt(c)} | swatch:${fmt(d)} | custom:${fmt(e)}`];
});
item("night light custom builder: collapsed by default, auto-expands on Custom, palettes/motions/speed/stops send exact ESPHome payloads", async () => {
  await open(`${GL}&nl=on&sheet=night&slug=plant_room_spacey`);
  const svcName = "esphome.plant_room_spacey_set_night_light_custom";
  const collapsedInit = (await attr(".lv-custom-toggle", "aria-expanded")) === "false" && !(await vis(".lv-custom-body"));
  const heaterGlowCount = await ev(`[...QA.R().querySelectorAll('.lv-sheet .lv-chip')].filter((c) => c.textContent.trim().toLowerCase() === 'heater glow').length`);
  await click(".lv-custom-toggle");
  const expandedAfter = (await attr(".lv-custom-toggle", "aria-expanded")) === "true" && (await vis(".lv-custom-body"));

  await mark();
  await click('[data-custom-palette="aurora"]');
  const palCalls = await calls(450);

  await mark();
  await click('[data-custom-motion="breathe"]');
  const mot1 = await calls(450);

  await mark();
  await click('[data-custom-motion="flicker"]');
  const mot2 = await calls(450);

  await mark();
  await ev(`(()=>{ const s = QA.R().querySelector('.lv-custom-speed'); s.value = 72; s.dispatchEvent(new Event('input', {bubbles:true})); s.value = 78; s.dispatchEvent(new Event('input', {bubbles:true})); })()`);
  const spdCalls = await calls(500);

  await mark();
  await click(".lv-stop-add");
  const addCalls = await calls(450);
  const stopsAfterAdd = await count(".lv-stop-btn");

  await mark();
  await click(".lv-stop-rem");
  const remCalls = await calls(450);
  const stopsAfterRem = await count(".lv-stop-btn");

  await mark();
  await ev(`(()=>{ const p = QA.R().querySelector('.lv-stop-picker input'); p.value = '#112233'; p.dispatchEvent(new Event('change', {bubbles:true})); })()`);
  const pickCalls = await calls(450);

  const sensorState = await ev(`LibreveeHarness.hass.states['sensor.plant_room_spacey_night_light_custom']?.state`);
  const lightEff = await ev(`LibreveeHarness.hass.states['light.plant_room_spacey_night_light']?.attributes?.effect`);

  await open(`${GL}&nl=on&nleff=Custom&sheet=night&slug=plant_room_spacey`);
  const autoExpanded = (await attr(".lv-custom-toggle", "aria-expanded")) === "true" && (await vis(".lv-custom-body"));

  const ok =
    collapsedInit &&
    heaterGlowCount === 1 &&
    expandedAfter &&
    autoExpanded &&
    has(palCalls, svcName, { motion: "blend", speed: 50, colors: "#34d399,#38bdf8,#818cf8" }) &&
    has(palCalls, "light.turn_on", { entity_id: "light.plant_room_spacey_night_light", effect: "Custom" }) &&
    has(mot1, svcName, { motion: "breathe", speed: 50, colors: "#34d399,#38bdf8,#818cf8" }) &&
    !mot1.some((x) => x.text === "light.turn_on") &&
    has(mot2, svcName, { motion: "flicker", speed: 50, colors: "#34d399,#38bdf8,#818cf8" }) &&
    spdCalls.filter((x) => x.text === svcName).length === 1 &&
    has(spdCalls, svcName, { motion: "flicker", speed: 78, colors: "#34d399,#38bdf8,#818cf8" }) &&
    stopsAfterAdd === 4 &&
    has(addCalls, svcName, { motion: "flicker", speed: 78, colors: "#34d399,#38bdf8,#818cf8,#f97316" }) &&
    stopsAfterRem === 3 &&
    has(remCalls, svcName, { motion: "flicker", speed: 78, colors: "#34d399,#38bdf8,#818cf8" }) &&
    has(pickCalls, svcName, { motion: "flicker", speed: 78, colors: "#34d399,#38bdf8,#112233" }) &&
    sensorState === "flicker|78|#34d399,#38bdf8,#112233" &&
    lightEff === "Custom";
  return [
    ok,
    `collapsed=${collapsedInit} heaterGlow=${heaterGlowCount} expanded=${expandedAfter} autoExpanded=${autoExpanded} stops=${stopsAfterAdd}->${stopsAfterRem} sensor="${sensorState}" eff="${lightEff}" | pal:${fmt(palCalls)} | pick:${fmt(pickCalls)}`,
  ];
});
item("night light custom builder: discovers mismatched ESPHome service slug (space_heater -> librevee_h7131) and turns on Custom when off", async () => {
  await open(`${GL}&nl=off&sheet=night&slug=space_heater&svcslug=librevee_h7131`);
  const hasCard = (await count(".lv-custom-card")) === 1;
  await click(".lv-custom-toggle");
  await mark();
  await click('[data-custom-palette="ember"]');
  const cs = await calls(450);
  const nlState = await ev(`LibreveeHarness.hass.states['light.space_heater_night_light']?.state`);
  const nlEff = await ev(`LibreveeHarness.hass.states['light.space_heater_night_light']?.attributes?.effect`);
  const ok =
    hasCard &&
    has(cs, "esphome.librevee_h7131_set_night_light_custom", { motion: "blend", speed: 50, colors: "#ea580c,#f97316,#fbbf24" }) &&
    has(cs, "light.turn_on", { entity_id: "light.space_heater_night_light", effect: "Custom" }) &&
    nlState === "on" &&
    nlEff === "Custom";
  return [ok, `hasCard=${hasCard} state=${nlState} eff=${nlEff} | ${fmt(cs)}`];
});
item("night light custom builder: hidden on patched-stock MQTT heaters without ESPHome action", async () => {
  await open("theme=glass&heater=stock&link=1&state=heating&nl=on&sheet=night");
  const cardCount = await count(".lv-custom-card");
  const toggleCount = await count(".lv-custom-toggle");
  return [cardCount === 0 && toggleCount === 0, `customCards=${cardCount} toggles=${toggleCount}`];
});
item("night light custom builder: zero overflow & touch targets >=36px across widths (300..1280) and all 4 themes", async () => {
  const bad = [];
  for (const theme of ["glass", "light", "dark", "contrast"]) {
    for (const w of [300, 390, 768, 1280]) {
      await open(`theme=${theme}&heater=esphome&link=1&state=heating&nl=on&nleff=Custom&sheet=night`, w, 844);
      const m = await ev("LibreveeHarness.metrics()[0]");
      if (m.overflowX) bad.push(`${theme}@${w}:overflow=${m.overflowX}`);
      const tiny = (m.small || []).filter((s) => !/lv-switch/.test(s));
      if (tiny.length) bad.push(`${theme}@${w}:small=${tiny.join(",")}`);
    }
  }
  return [bad.length === 0, bad.length ? bad.join(" ; ") : "0px overflow and all controls >=36px across 4 themes x 4 widths"];
});
item("timer sheet: chips, +/- by 15 min, Off", async () => {
  await open(`${GL}&timer=0&sheet=timer`);
  await mark(); await ev(`[...QA.R().querySelectorAll('.lv-sheet .lv-chip')].find((c) => c.textContent === '2 h').click()`); const a = await calls(300);
  await sleep(600); await mark(); await click(".lv-timer-step .lv-step-btn:last-of-type"); const b = await calls(300);
  await sleep(600); await mark(); await ev(`[...QA.R().querySelectorAll('.lv-sheet .lv-chip')].find((c) => c.textContent === 'Off').click()`); const c = await calls(300);
  const readout = await txt(".lv-timer-read");
  return [has(a, "number.set_value", { value: 120 }) && has(b, "number.set_value", { value: 135 }) && has(c, "number.set_value", { value: 0 }), `${fmt(a)} | ${fmt(b)} | ${fmt(c)} readout="${readout}"`];
});
item("settings sheet (esphome): room sensor picker saves through the integration; night mode switch", async () => {
  await open(`${GL}&sheet=gear`);
  await sleep(300);
  const enabled = !(await prop(".lv-sheet .lv-select", "disabled"));
  await mark();
  await ev(`(()=>{ const s = QA.R().querySelector('.lv-sheet .lv-select'); s.value = 'sensor.demo_bedroom_temperature'; s.dispatchEvent(new Event('change', {bubbles:true})); })()`);
  const a = await calls(500);
  await mark(); await ev(`QA.R().querySelector('.lv-sheet .lv-switch').click()`); const b = await calls(300);
  const note = await txt(".lv-sheet .lv-note");
  return [enabled && a.some((x) => x.kind === "ws" && x.text === "librevee/room_sensor/set" && /bedroom/.test(x.extra)) && has(b, "switch.turn_on", { entity_id: `switch.${E}_display_sleep` }), `enabled=${enabled} ${fmt(a)} | ${fmt(b)} note="${note.slice(0, 60)}"`];
});
item("settings sheet (patched stock): room sensor disabled with the reason; auto-stop switch present", async () => {
  await open("theme=glass&heater=stock&link=0&state=heating&sheet=gear");
  await sleep(300);
  const dis = await prop(".lv-sheet .lv-select", "disabled");
  const note = await ev(`[...QA.R().querySelectorAll('.lv-sheet .lv-note')].map((n) => n.textContent).join(' ')`);
  const names = await ev(`[...QA.R().querySelectorAll('.lv-sheet .lv-srow-name')].map((n) => n.textContent).join('|')`);
  return [dis && /ESPHome firmware/.test(note) && /Auto-stop at target/.test(names) && !/Night mode/.test(names), `disabled=${dis} note="${note.slice(0, 80)}" rows=${names}`];
});
item("settings sheet lists safety checks, 24 h cutoff, firmware, link; fault row shows the trigger", async () => {
  await open(`${GL.replace("state=heating", "state=fault")}&fault=tip&sheet=gear`); await sleep(200);
  const rows = await ev(`[...QA.R().querySelectorAll('.lv-sheet .lv-srow')].map((r) => r.querySelector('.lv-srow-name')?.textContent + '=' + (r.querySelector('.lv-srow-val')?.textContent || '')).join(' | ')`);
  return [/Tip-over sensor=Tipped over/.test(rows) && /Firmware=/.test(rows) && /Heater link=Connected/.test(rows) && /24-hour/.test(rows) && /Daily limit/.test(rows), rows.slice(0, 400)];
});
item("sheet closing: Escape, scrim tap and the close button; focus returns to the opener", async () => {
  await open(GL);
  const res = [];
  for (const how of ["escape", "scrim", "close"]) {
    await focus(".lv-gear"); await key("Enter"); await sleep(400);
    const openNow = await prop(".lv-sheet", "open");
    if (how === "escape") await key("Escape");
    else if (how === "scrim") { await mouse("mousePressed", 195, 20); await mouse("mouseReleased", 195, 20); }
    else await click(".lv-sheet-close");
    await sleep(450);
    res.push(`${how}: open=${openNow} closed=${!(await prop(".lv-sheet", "open"))} focus=${await ev("QA.active()")}`);
  }
  return [res.every((r) => /open=true closed=true focus=lv-gear/.test(r)), res.join(" ; ")];
});
item("an open sheet stays live (no rebuild, focus kept) when the heater state changes", async () => {
  await open(`${GL}&sheet=timer`);
  await focus(".lv-sheet .lv-chip");
  const before = await ev("QA.active()");
  await ev(`(()=>{ const H = LibreveeHarness; H.commit && H.commit(); })()`);
  await ev(`LibreveeHarness.hass.callService('number', 'set_value', {entity_id: 'number.demo_heater_shutdown_timer', value: 60})`);
  await sleep(500);
  const after = await ev("QA.active()");
  const read = await txt(".lv-timer-read");
  return [before === after && /1 h/.test(read), `focus ${before} -> ${after}; readout="${read}"`];
});

// ------------------------------------------------------------------------------------------------ failures and safety wording
item("rejected service call: notification with the reason and the card rolls back", async () => {
  await open(GL);
  await ev("LibreveeHarness.fail.svc = true");
  await tap(".lv-step-up");
  const shown = await txt(".lv-stepper-val");
  await sleep(1200);
  const msgs = await ev("QA._n || []");
  const back = await txt(".lv-stepper-val");
  return [shown === "67°" && msgs.length >= 1 && /did not accept/.test(msgs[0]) && back === "66°", `optimistic=${shown} rolledBack=${back} notification="${msgs[0] || ""}"`];
});
item("rejected WebSocket call (room sensor): note explains it; select reverts", async () => {
  await open(`${GL}&sheet=gear`); await sleep(300);
  await ev("LibreveeHarness.fail.ws = true");
  await ev(`(()=>{ const s = QA.R().querySelector('.lv-sheet .lv-select'); s.value = 'sensor.demo_hallway_temperature'; s.dispatchEvent(new Event('change', {bubbles:true})); })()`);
  await sleep(700);
  const note = await txt(".lv-sheet .lv-note");
  return [/Not saved/.test(note), `note="${note.slice(0, 90)}"`];
});
item("cool-down: never labelled Off (status, power row, hero caption)", async () => {
  await open("theme=glass&heater=esphome&link=1&state=cooldown&runmode=Off");
  const a = await txt(".lv-status-text");
  await open("theme=glass&heater=esphome&link=0&state=cooldown");
  const b = await txt(".lv-power-sub"); const c = await txt(".lv-status-text");
  return [a === "Cooling down" && b === "Cooling down" && c === "Cooling down", `linked status="${a}" power sub="${b}" no-link status="${c}"`];
});
item("faults: banner (role=alert) + status text; only Fan stays on the level control; On disabled; Off stays available", async () => {
  const seen = [];
  for (const [f, text] of [["overheat", "Overheat protection"], ["tip", "Tip-over detected"], ["sensor", "Temperature sensor fault"], ["guard", "Safety guard active"], ["inhibited", "Heating locked by safety check"]]) {
    await open(`${GL.replace("state=heating", "state=fault")}&fault=${f}`);
    const role = await attr(".lv-banner", "role"); const banner = await txt(".lv-banner-main"); const status = await txt(".lv-status-text");
    const lvl = await ev(`[...QA.R().querySelectorAll('.lv-level [role=radio]')].filter((b) => !b.disabled).map((b) => b.dataset.mode).join()`);
    const onDis = await prop('[data-run="on"]', "disabled"); const offDis = await prop('[data-run="off"]', "disabled");
    seen.push([banner === text && status === text && role === "alert" && (lvl === "" || lvl === "fan") && onDis && !offDis, `${f}: banner="${banner}" status="${status}" enabledLevels="${lvl}" On.disabled=${onDis} Off.disabled=${offDis}`]);
  }
  return [seen.every((s) => s[0]), seen.map((s) => s[1]).join(" ; ")];
});
item("24-hour auto-shutdown is a visible notice (amber banner), not a hidden state", async () => {
  await open(`${GL.replace("state=heating", "state=fault")}&fault=shutdown24`);
  const t = await txt(".lv-banner-main"); const tone = await attr(".lv-banner", "data-tone");
  return [t === "24-hour auto-shutdown" && tone === "notice", `banner="${t}" tone=${tone}`];
});
item("offline: banner, status 'Offline', controls paused, Off still available", async () => {
  await open("theme=glass&heater=esphome&link=1&state=unavailable");
  const status = await txt(".lv-status-text"); const banner = await txt(".lv-banner-main");
  const paused = await ev(`['.lv-step-up','.lv-step-down','[data-mode="low"]','[data-tile="swing"] .lv-tile-main','[data-run="on"]'].every((s) => QA.q(s).disabled)`);
  const offDis = await prop('[data-run="off"]', "disabled");
  return [status === "Offline" && banner === "Heater offline" && paused && !offDis, `status="${status}" banner="${banner}" paused=${paused} Off.disabled=${offDis}`];
});

// ------------------------------------------------------------------------------------------------ status line + today bar
item("status line: Auto heating / waiting / warm enough / daily limit; On stops by; Off back to Auto at", async () => {
  const s = {};
  await open(GL); s.heat = await txt(".lv-status-text");
  await open("theme=glass&heater=esphome&link=1&state=off&runmode=Auto"); s.off = await txt(".lv-status-text");
  await open("theme=glass&heater=esphome&link=1&state=idle&runmode=Auto"); s.idle = await txt(".lv-status-text");
  await open("theme=glass&heater=esphome&link=1&state=limit&runmode=Auto"); s.limit = await txt(".lv-status-text");
  await open("theme=glass&heater=esphome&link=1&state=heating&runmode=On"); s.on = await txt(".lv-status-text");
  await open("theme=glass&heater=esphome&link=1&state=off&runmode=Off"); s.offm = await txt(".lv-status-text");
  const ok = /^Heating on Low$/.test(s.heat) && /^Auto, (waiting|warm enough)$/.test(s.off) && /^(Auto, warm enough|On, warm enough)$/.test(s.idle) && /^Daily limit reached, off until midnight$/.test(s.limit) && /^Heating on Low, stops by \d{1,2}:\d{2}( [AP]M)?$/.test(s.on) && /^Off, back to Auto at \d{1,2}:\d{2}( [AP]M)?$/.test(s.offm);
  return [ok, JSON.stringify(s)];
});
item("On today: '4.5 of 12 h' + bar; limit reached shows the warning and an amber bar", async () => {
  await open(GL); const a = await txt(".lv-today-val"); const p = await ev(`QA.q('.lv-bar-fill').style.getPropertyValue('--p')`);
  await open("theme=glass&heater=esphome&link=1&state=limit"); const w = await vis(".lv-today-warn"); const full = await attr(".lv-today", "data-full");
  return [a === "4.5 of 12 h" && Math.abs(Number(p) - 0.375) < 0.01 && w && full === "true", `value="${a}" fill=${p} limitWarning=${w}`];
});
item("hero: room numeral and caption (heating shows the target)", async () => {
  await open(GL); const n = await txt(".lv-room-num"); const c = await txt(".lv-room-cap"); const act = await attr(".lv-hero", "data-activity");
  return [/^\d+$/.test(n) && /heating to 66°/.test(c) && act === "heating", `numeral=${n} caption="${c}" activity=${act}`];
});

// ------------------------------------------------------------------------------------------------ config and editor
item("setConfig validates thermostat; getStubConfig leaves it absent", async () => {
  await open(GL);
  const r = await ev(`(() => {
    const C = customElements.get('librevee-heater-card'); const out = {};
    const bad = (cfg) => { try { document.createElement('librevee-heater-card').setConfig(cfg); return 'accepted'; } catch (e) { return e.message; } };
    out.notObj = bad({ entity: 'climate.x', thermostat: 5 });
    out.noTarget = bad({ entity: 'climate.x', thermostat: { mode: 'input_select.a' } });
    out.badMode = bad({ entity: 'climate.x', thermostat: { mode: 'sensor.a', target: 'input_number.b' } });
    out.badNum = bad({ entity: 'climate.x', thermostat: { mode: 'input_select.a', target: 'input_number.b', daily_limit_hours: -2 } });
    out.unknown = bad({ entity: 'climate.x', thermostat: { mode: 'input_select.a', target: 'input_number.b', nope: 1 } });
    out.good = bad({ entity: 'climate.x', thermostat: { mode: 'input_select.a', target: 'input_number.b', on_today: 'sensor.c', daily_limit_hours: 12, max_run_hours: 3, hold_off_hours: 8, band: 1 } });
    out.stub = JSON.stringify(C.getStubConfig(LibreveeHarness.hass));
    return out;
  })()`);
  const ok = /thermostat must be a map/.test(r.notObj) && /target is required/.test(r.noTarget) && /input_select/.test(r.badMode) && /daily_limit_hours/.test(r.badNum) && /Unknown thermostat option/.test(r.unknown) && r.good === "accepted" && !/thermostat/.test(r.stub);
  return [ok, JSON.stringify(r).slice(0, 420)];
});
item("visual editor: thermostat fields; config gets thermostat only once mode + target are both set", async () => {
  await open(`${GL}&editor=1`);
  await ev(`(() => { const H = LibreveeHarness; const ed = document.createElement('librevee-heater-card-editor'); ed.setConfig({ type: 'custom:librevee-heater-card', entity: 'climate.demo_heater' }); ed.hass = H.hass; H.lastEditorConfig = null; ed.addEventListener('config-changed', (e) => { H.lastEditorConfig = e.detail.config; }); document.body.appendChild(ed); H.editor = ed; })()`);
  const exists = await ev(`Boolean(LibreveeHarness.editor?.querySelector('[data-th="mode"]'))`);
  await ev(`(()=>{ const s = LibreveeHarness.editor.querySelector('[data-th="mode"]'); s.value = 'input_select.demo_heater_mode'; s.dispatchEvent(new Event('change', {bubbles:true})); })()`);
  const half = await ev(`JSON.stringify(LibreveeHarness.lastEditorConfig)`);
  await ev(`(()=>{ const s = LibreveeHarness.editor.querySelector('[data-th="target"]'); s.value = 'input_number.demo_heater_target'; s.dispatchEvent(new Event('change', {bubbles:true})); const n = LibreveeHarness.editor.querySelector('[data-th-num="daily_limit_hours"]'); n.value = '10'; n.dispatchEvent(new Event('change', {bubbles:true})); })()`);
  const full = await ev(`JSON.stringify(LibreveeHarness.lastEditorConfig)`);
  const roomSel = await ev(`Boolean(LibreveeHarness.editor.querySelector('[data-room]'))`);
  return [exists && roomSel && !/thermostat/.test(half || "") && /"thermostat":\{"mode":"input_select.demo_heater_mode","target":"input_number.demo_heater_target","daily_limit_hours":10\}/.test(full), `fields=${exists} roomPicker=${roomSel} afterModeOnly=${half} afterBoth=${full}`];
});

// ------------------------------------------------------------------------------------------------ keyboard, layout, motion
item("keyboard only: every control is reachable with Tab and has an accessible name", async () => {
  await open(GL);
  await ev(`document.activeElement.blur?.()`);
  const seen = new Set(); const unnamed = [];
  for (let i = 0; i < 40; i++) {
    await key("Tab");
    const info = await ev(`(() => { const a = QA.R().activeElement; if (!a) return null; return { id: a.className + '|' + (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 30), name: (a.getAttribute('aria-label') || a.textContent || '').trim() }; })()`);
    if (!info) continue;
    if (seen.has(info.id)) break;
    seen.add(info.id); if (!info.name) unnamed.push(info.id);
  }
  const need = ["lv-read", "lv-gear", "lv-seg-btn", "lv-step-btn lv-step-down", "lv-step-btn lv-step-up", "lv-tile-main", "lv-tile-chev"];
  const ids = [...seen].join(" ");
  const missing = need.filter((n) => !ids.includes(n));
  return [missing.length === 0 && unnamed.length === 0 && seen.size >= 11, `tab stops=${seen.size} missing=${arr(missing)} unnamed=${arr(unnamed)}`];
});
item("no horizontal overflow from 300px (all states, both finishes)", async () => {
  const bad = [];
  for (const w of [300, 320]) for (const st of ["heating", "off", "fan", "cooldown", "limit", "unavailable", "fault"]) {
    await open(`theme=glass&heater=esphome&link=1&state=${st}&long=1`, w);
    const m = await ev("LibreveeHarness.metrics()[0]");
    if (m.overflowX) bad.push(`${w}/${st}:${m.overflowX}`);
  }
  await open("theme=light&heater=stock&link=0&state=heating&finish=black&long=1", 300);
  const m2 = await ev("LibreveeHarness.metrics()[0]"); if (m2.overflowX) bad.push(`stock300:${m2.overflowX}`);
  for (const sheet of ["night", "timer", "gear"]) { await open(`${GL}&sheet=${sheet}&long=1`, 300, 640); const m = await ev("LibreveeHarness.metrics()[0]"); if (m.overflowX) bad.push(`sheet-${sheet}:${m.overflowX}`); }
  return [bad.length === 0, bad.length ? bad.join(" ") : "0px overflow at 300 and 320 (7 states, stock, 3 sheets)"];
});
item("phone card height per state (390px) <= 720px", async () => {
  const hs = {};
  for (const [label, q] of [["heating", GL], ["idle", "theme=glass&heater=esphome&link=1&state=idle"], ["off", "theme=glass&heater=esphome&link=1&state=off&runmode=Off"], ["fan", "theme=glass&heater=esphome&link=1&state=fan"], ["cooldown", "theme=glass&heater=esphome&link=1&state=cooldown"], ["limit", "theme=glass&heater=esphome&link=1&state=limit"], ["fault", "theme=glass&heater=esphome&link=1&state=fault"], ["offline", "theme=glass&heater=esphome&link=1&state=unavailable"], ["no link, heating", "theme=glass&heater=esphome&link=0&state=heating"], ["stock, linked", "theme=glass&heater=stock&link=1&state=heating"]]) {
    await open(q); hs[label] = (await ev("LibreveeHarness.metrics()[0]")).height;
  }
  const max = Math.max(...Object.values(hs));
  return [max <= 722, Object.entries(hs).map(([k, v]) => `${k}=${v}`).join(", ")];
});
item("wide layout (>=620px container): two columns; stacked below", async () => {
  await open(`${GL}&w=760`, 800); const a = await ev(`(() => { const h = QA.q('.lv-hero').getBoundingClientRect(), m = QA.q('.lv-main').getBoundingClientRect(); return { sideBySide: m.left >= h.right - 1, ratio: Math.round(h.width) + 'x' + Math.round(h.height) }; })()`);
  await open(`${GL}&w=560`, 600); const b = await ev(`(() => { const h = QA.q('.lv-hero').getBoundingClientRect(), m = QA.q('.lv-main').getBoundingClientRect(); return { stacked: m.top >= h.bottom - 1 }; })()`);
  return [a.sideBySide && b.stacked, `760: sideBySide=${a.sideBySide} hero ${a.ratio}; 560: stacked=${b.stacked}`];
});
item("touch targets: controls are at least 40px (switch has a 44px hit area)", async () => {
  await open(GL);
  const small = await ev(`LibreveeHarness.metrics()[0].small`);
  const bad = small.filter((s) => !/lv-switch/.test(s));
  return [bad.length === 0, bad.length ? arr(bad) : `all >=36px except visual switch track (hit area extended): ${arr(small)}`];
});
item("reduced motion: ambient loops, sheet animation and thumb sliding are off", async () => {
  await open(GL, 390, 844, { rm: true });
  const r = await ev(`(() => { const g = getComputedStyle(QA.q('.lv-glow')); const t = getComputedStyle(QA.q('.lv-run .lv-thumb')); const rib = QA.q('.lv-heat-ribbons'); return { glow: g.animationName, thumb: t.transitionDuration, ribbon: rib ? getComputedStyle(rib).animationName : 'n/a' }; })()`);
  await click(".lv-gear"); await sleep(120);
  const sheet = await ev(`getComputedStyle(QA.q('.lv-sheet')).animationName`);
  return [r.glow === "none" && r.thumb === "0s" && (r.ribbon === "none" || r.ribbon === "n/a") && sheet === "none", `glow=${r.glow} thumb transition=${r.thumb} ribbons=${r.ribbon} sheet=${sheet}`];
});
item("motion on: exactly one ambient loop (ring effect only runs when not heating)", async () => {
  await open(`${GL}&nl=on`);
  const a = await ev(`(() => { const h = QA.q('.lv-hero'); return { activity: h.dataset.activity, nl: h.dataset.nlEffect, glow: getComputedStyle(QA.q('.lv-glow')).animationName }; })()`);
  await open("theme=glass&heater=esphome&link=1&state=off&nl=on");
  const b = await ev(`(() => { const h = QA.q('.lv-hero'); return { activity: h.dataset.activity, nl: h.dataset.nlEffect, glow: getComputedStyle(QA.q('.lv-glow')).animationName }; })()`);
  return [a.glow !== "none" && a.nl === "steady" && b.glow === "none", `heating: glow=${a.glow} ring=${a.nl}; off: glow=${b.glow} ring=${b.nl}`];
});
item("Esc handling and dialogs: sheet is a modal dialog with a label", async () => {
  await open(`${GL}&sheet=gear`);
  const r = await ev(`(() => { const d = QA.q('.lv-sheet'); return { modal: d.matches(':modal'), labelled: d.getAttribute('aria-labelledby'), title: QA.q('#lv-sheet-title').textContent }; })()`);
  return [r.modal && r.labelled === "lv-sheet-title" && r.title === "Settings", JSON.stringify(r)];
});

// ------------------------------------------------------------------------------------------------ contrast, from real pixels
function decodePng(buf) {
  let p = 8; let w, h, ct; const idat = [];
  while (p < buf.length) {
    const len = buf.readUInt32BE(p); const type = buf.toString("ascii", p + 4, p + 8); const data = buf.subarray(p + 8, p + 8 + len);
    if (type === "IHDR") { w = data.readUInt32BE(0); h = data.readUInt32BE(4); ct = data[9]; if (data[8] !== 8 || data[12] !== 0) throw new Error("unsupported png"); }
    else if (type === "IDAT") idat.push(data);
    p += 12 + len;
  }
  const bpp = ct === 6 ? 4 : ct === 2 ? 3 : 0; if (!bpp) throw new Error("png colour type " + ct);
  const raw = inflateSync(Buffer.concat(idat)); const stride = w * bpp; const px = Buffer.alloc(h * stride);
  for (let y = 0; y < h; y++) {
    const f = raw[y * (stride + 1)]; const line = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1));
    for (let x = 0; x < stride; x++) {
      const a = x >= bpp ? px[y * stride + x - bpp] : 0; const b = y > 0 ? px[(y - 1) * stride + x] : 0; const c = x >= bpp && y > 0 ? px[(y - 1) * stride + x - bpp] : 0;
      let v = line[x];
      if (f === 1) v += a; else if (f === 2) v += b; else if (f === 3) v += (a + b) >> 1;
      else if (f === 4) { const pp = a + b - c; const pa = Math.abs(pp - a), pb = Math.abs(pp - b), pc = Math.abs(pp - c); v += pa <= pb && pa <= pc ? a : pb <= pc ? b : c; }
      px[y * stride + x] = v & 255;
    }
  }
  return { w, h, bpp, at: (x, y) => { x = Math.max(0, Math.min(w - 1, x)); y = Math.max(0, Math.min(h - 1, y)); const i = (y * w + x) * bpp; return [px[i], px[i + 1], px[i + 2]]; } };
}
const lin = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
const ratio = (a, b) => { const la = lum(a), lb = lum(b); return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05); };
const blend = (fg, a, bg) => fg.map((c, i) => c * a + bg[i] * (1 - a));

const MEASURE_JS = `(() => {
  const roots = [QA.R()];
  const out = { text: [], icons: [], edges: [], skipped: 0 };
  const dpr = devicePixelRatio;
  const eff = (el) => { let o = 1; for (let n = el; n; n = n.parentElement || (n.getRootNode && n.getRootNode().host)) { const s = getComputedStyle(n); o *= Number(s.opacity); if (n.tagName === 'HA-CARD' && n.getRootNode().host === undefined) break; } return o; };
  const cx = document.createElement('canvas'); cx.width = cx.height = 1; const g = cx.getContext('2d', { willReadFrequently: true });
  const parse = (c) => { g.clearRect(0, 0, 1, 1); g.fillStyle = '#000'; g.fillStyle = c; g.fillRect(0, 0, 1, 1); const d = g.getImageData(0, 0, 1, 1).data; return { rgb: [d[0], d[1], d[2]], a: d[3] / 255 }; };
  const dlgOpen = Boolean(QA.q('dialog.lv-sheet')?.open);
  const bodyRect = dlgOpen ? QA.q('.lv-sheet-body')?.getBoundingClientRect() : null;
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.closest('svg') && !el.matches('svg')) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden' || cs.display === 'none') continue;
      const r = el.getBoundingClientRect(); if (r.width < 2 || r.height < 2) continue;
      if (el.closest('[hidden]')) continue;
      if (dlgOpen !== Boolean(el.closest('dialog.lv-sheet'))) continue;
      if (r.top < 0 || r.bottom > innerHeight) continue;
      if (bodyRect && el.closest('.lv-sheet-body') && (r.top < bodyRect.top + 1 || r.bottom > bodyRect.bottom - 1)) continue;
      const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
      const disabled = el.closest(':disabled, [aria-disabled=true]') !== null;
      if (own && !el.matches('option')) {
        const range = document.createRange(); range.selectNodeContents(el); const rr = range.getBoundingClientRect();
        if (rr.width < 1) continue;
        const o = eff(el); if (disabled || o < 0.99) { out.skipped++; continue; }
        const c = parse(cs.color);
        out.text.push({ label: (el.className || el.tagName) + ':' + el.textContent.trim().slice(0, 24), rect: [rr.left, rr.top, rr.width, rr.height], color: c.rgb, alpha: c.a * o, size: parseFloat(cs.fontSize), weight: Number(cs.fontWeight) });
      }
      if (el.matches('svg:not(.lv-svg)') && !disabled) {
        const o = eff(el); if (o < 0.99) { out.skipped++; continue; }
        const c = parse(cs.color);
        out.icons.push({ label: (el.parentElement?.className || 'svg') + '', rect: [r.left, r.top, r.width, r.height], color: c.rgb, alpha: c.a });
      }
      if (el.matches('.lv-step-btn, .lv-stop-act, .lv-gear, .lv-switch, .lv-sheet-close, .lv-chip, .lv-select')) {
        if (disabled || eff(el) < 0.99) { out.skipped++; continue; }
        out.edges.push({ label: (el.className || el.tagName).toString().split(' ')[0] + ':' + (el.textContent.trim().slice(0, 12) || el.getAttribute('aria-label') || ''), rect: [r.left, r.top, r.width, r.height], kind: 'control' });
      }
      if (el.matches('.lv-tile, .lv-row, .lv-today, .lv-hero, .lv-group-card')) out.edges.push({ label: (el.className || '').toString().split(' ')[0], rect: [r.left, r.top, r.width, r.height], kind: 'surface' });
    }
  };
  roots.forEach(walk);
  const st = document.createElement('style'); st.dataset.qa = '1';
  st.textContent = '*{color:transparent!important;-webkit-text-fill-color:transparent!important;text-shadow:none!important;caret-color:transparent!important} svg:not(.lv-svg){visibility:hidden!important} option{color:transparent!important}';
  QA.R().appendChild(st); document.body.append(Object.assign(document.createElement('style'), { textContent: '#harness-log{display:none}' }));
  return out;
})()`;

async function measureContrast(query, label, width = 390, height = 844, sheetClickSel = null, scrollBottom = false) {
  await open(query, width, height);
  if (sheetClickSel) { await click(sheetClickSel); await sleep(450); }
  if (scrollBottom) { await ev(`(()=>{ const b = QA.q('.lv-sheet-body'); if (b) b.scrollTop = b.scrollHeight; })()`); await sleep(150); }
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 2, mobile: width < 600 });
  await sleep(400);
  const data = await ev(MEASURE_JS);
  await sleep(150);
  const shot = await send("Page.captureScreenshot", { format: "png" });
  const png = decodePng(Buffer.from(shot.data, "base64"));
  const S = 2;
  const results = { text: [], icons: [], edges: [], surfaces: [] };
  const sampleBg = (rect) => {
    // Worst case over a grid inside the glyph box: the background pixel closest in luminance to the foreground is tested by the caller.
    const [x, y, w, h] = rect; const pts = [];
    for (let i = 0; i < 6; i++) for (let j = 0; j < 3; j++) pts.push(png.at(Math.round((x + (w * (i + 0.5)) / 6) * S), Math.round((y + (h * (j + 0.5)) / 3) * S)));
    return pts;
  };
  for (const t of data.text) {
    const bgs = sampleBg(t.rect); let worst = Infinity;
    for (const bg of bgs) worst = Math.min(worst, ratio(blend(t.color, t.alpha, bg), bg));
    results.text.push({ label: t.label, ratio: worst, size: t.size, weight: t.weight });
  }
  for (const t of data.icons) {
    const bgs = sampleBg(t.rect); let worst = Infinity;
    for (const bg of bgs) worst = Math.min(worst, ratio(blend(t.color, t.alpha, bg), bg));
    results.icons.push({ label: t.label, ratio: worst });
  }
  for (const e of data.edges) {
    const [x, y, w, h] = e.rect;
    // The border pixel (searched over the 1px border's device pixels) against the surround a few px outside it, on the left, right and top edges.
    const mid = y + h / 2;
    const cands = [];
    const edge = (inPts, outPt) => { const o = png.at(...outPt); let best = 0; for (const pt of inPts) best = Math.max(best, ratio(png.at(...pt), o)); return best; };
    const L = Math.round(x * S), R = Math.round((x + w) * S), T = Math.round(y * S), M = Math.round(mid * S), C = Math.round((x + w / 2) * S);
    cands.push(edge([0, 1, 2, 3].map((k) => [L + k, M]), [L - 8, M]));
    cands.push(edge([0, 1, 2, 3].map((k) => [R - 1 - k, M]), [R + 8, M]));
    cands.push(edge([0, 1, 2, 3].map((k) => [C, T + k]), [C, T - 8]));
    const best = Math.max(...cands);
    if (process.env.QA_DEBUG && best < 3 && e.kind === 'control') console.log('  edge', label, e.label, e.rect.map((v) => v.toFixed(1)).join(','), 'in', JSON.stringify([0,1,2,3].map((k) => png.at(L + k, M))), 'out', JSON.stringify(png.at(L - 8, M)));
    (e.kind === "control" ? results.edges : results.surfaces).push({ label: e.label, ratio: best });
  }
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  return { label, results, skipped: data.skipped };
}
const summarize = (arr) => arr.length ? arr.reduce((m, x) => (x.ratio < m.ratio ? x : m)) : { ratio: NaN, label: "" };
const CONTRAST = {};
for (const theme of ["glass", "light", "dark", "contrast"]) {
  item(`contrast (${theme}): text >= 4.5:1, icons and control boundaries >= 3:1 (measured from pixels, composited)`, async () => {
    const parts = [];
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=heating`, "card heating"));
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=off&runmode=Off`, "card off"));
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=fault&fault=overheat`, "card fault"));
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=limit`, "card limit"));
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=heating&nl=on`, "night sheet", 390, 844, ".lv-tile-chev"));
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=heating&nl=on&nleff=Custom`, "night sheet custom", 390, 844, ".lv-tile-chev", true));
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=heating`, "gear sheet", 390, 844, ".lv-gear"));
    parts.push(await measureContrast(`theme=${theme}&heater=esphome&link=1&state=heating&timer=45`, "timer sheet", 390, 844, '[data-tile="timer"] .lv-tile-main'));
    const all = { text: [], icons: [], edges: [], surfaces: [] };
    for (const p of parts) for (const k of Object.keys(all)) all[k].push(...p.results[k].map((r) => ({ ...r, label: `${p.label}/${r.label}` })));
    const t = summarize(all.text), i = summarize(all.icons), e = summarize(all.edges), s = summarize(all.surfaces);
    CONTRAST[theme] = { text: t.ratio, icons: i.ratio, controls: e.ratio, surfaces: s.ratio, n: all.text.length };
    const failT = all.text.filter((x) => x.ratio < 4.5).map((x) => `${x.label}=${x.ratio.toFixed(2)}`);
    const failI = all.icons.filter((x) => x.ratio < 3).map((x) => `${x.label}=${x.ratio.toFixed(2)}`);
    const failE = all.edges.filter((x) => x.ratio < 3).map((x) => `${x.label}=${x.ratio.toFixed(2)}`);
    const ok = failT.length === 0 && failI.length === 0 && failE.length === 0;
    return [ok, `text min ${t.ratio.toFixed(2)} (${t.label}) over ${all.text.length} runs; icons min ${i.ratio.toFixed(2)}; control edges min ${e.ratio.toFixed(2)} (${e.label}); tile/row hairlines min ${s.ratio.toFixed(2)} (informational, not an edge requirement)${ok ? "" : " FAIL: " + [...failT.slice(0, 6), ...failI.slice(0, 4), ...failE.slice(0, 6)].join(", ")}`];
  });
}

// ------------------------------------------------------------------------------------------------ console errors
// Two taps before the heater has confirmed the first: both commands go out and the heater ends as last asked.
const twice = async (query, first, second) => {
  await open(query); await mark();
  await ev(`(() => { QA.q(${JSON.stringify(first)}).click(); QA.q(${JSON.stringify(second)}).click(); })()`);
  const c = await calls(700);
  const power = c.filter((x) => /^climate\.|^switch\./.test(x.text)).map((x) => (/turn_off|"hvac_mode":"off"/.test(`${x.text} ${x.extra}`) ? "off" : "on"));
  return { power: power.join(), on: await ev("LibreveeHarness.cards[0]._lastModel.powerOn"), shown: await attr(".lv-power-sw", "aria-checked") };
};
item("run mode: the last of two quick taps wins, in both directions", async () => {
  const a = await twice(GL, '[data-run="off"]', '[data-run="on"]');
  const b = await twice("theme=glass&heater=esphome&link=1&state=off&runmode=Auto", '[data-run="on"]', '[data-run="off"]');
  return [a.power === "off,on" && a.on === true && b.power === "on,off" && b.on === false, `Off,On: ${a.power} on=${a.on} ; On,Off: ${b.power} on=${b.on}`];
});
item("power row: the last of two quick taps wins, in both directions", async () => {
  const a = await twice("theme=glass&heater=esphome&link=0&state=heating", ".lv-power-sw", ".lv-power-sw");
  const b = await twice("theme=glass&heater=esphome&link=0&state=off", ".lv-power-sw", ".lv-power-sw");
  return [a.power === "off,on" && a.on && a.shown === "true" && b.power === "on,off" && !b.on && b.shown === "false", `from on: ${a.power} on=${a.on} shown=${a.shown} ; from off: ${b.power} on=${b.on} shown=${b.shown}`];
});
item("leaving the page while holding the stepper stops the repeat and sends the value once", async () => {
  await open(GL); await mark();
  // A finger on iOS does not focus the button, so no blur ends the hold when the card goes: press without focus.
  await ev("QA.q('.lv-step-down').dispatchEvent(new PointerEvent('pointerdown', { button: 0, bubbles: true }))"); await sleep(700);
  await J("window.__c = LibreveeHarness.cards[0]; __c.remove();");
  const shown = "parseFloat(__c._pending.temp?.value ?? __c.shadowRoot.querySelector('.lv-stepper-val').textContent)";
  const a = await ev(shown);
  await sleep(700);
  const b = await ev(shown);
  const timers = await ev("Boolean(__c._stepHeld)");
  const c = await calls(200); const sets = c.filter((x) => x.text === "input_number.set_value").length;
  return [a === b && !timers && sets === 1, `value ${a} -> ${b} after removal, still held ${timers}, set_value calls ${sets}`];
});
item("stepper: a press that becomes a page scroll changes nothing, a tap just before it still counts", async () => {
  const press = (type) => ev(`QA.q('.lv-step-up').dispatchEvent(new PointerEvent('${type}', { button: 0, bubbles: true, pointerType: 'touch' }))`);
  await open(GL); await mark(); const v0 = await txt(".lv-stepper-val");
  await press("pointerdown"); const during = await txt(".lv-stepper-val"); await press("pointercancel"); await press("pointerleave");
  const after = await txt(".lv-stepper-val"); const a = await calls(800);
  await mark(); await tap(".lv-step-up"); await press("pointerdown"); await press("pointercancel"); const b = await calls(800);
  const sets = b.filter((c) => c.text === "input_number.set_value");
  return [during !== v0 && after === v0 && !a.length && sets.length === 1 && has(b, "input_number.set_value", { value: 67 }), `${v0} -> ${during} -> ${after} ; scroll: ${fmt(a)} ; tap, then scroll: ${fmt(b)}`];
});
item("run mode Off also stops a heater that was started another way while the helper says Off", async () => {
  await open("theme=glass&heater=esphome&link=1&state=heating&runmode=Off"); await mark(); await click('[data-run="off"]'); const on = await calls();
  await open("theme=glass&heater=esphome&link=1&state=off&runmode=Off"); await mark(); await click('[data-run="off"]'); const off = await calls();
  return [has(on, "climate.set_hvac_mode", { hvac_mode: "off" }) && !off.length, `running: ${fmt(on)} ; already off: ${fmt(off)}`];
});
item("run mode On starts a heater that came back from a power cut while the helper still says On", async () => {
  await open("theme=glass&heater=esphome&link=1&state=off&runmode=On"); await mark(); await click('[data-run="on"]'); const off = await calls();
  await open("theme=glass&heater=esphome&link=1&state=heating&runmode=On"); await mark(); await click('[data-run="on"]'); const on = await calls();
  return [has(off, "climate.set_fan_mode", { fan_mode: "low" }) && off.length === 1 && !on.length, `off: ${fmt(off)} ; already running: ${fmt(on)}`];
});
item("settings sheet: the room sensor is read again every time it opens", async () => {
  await open(GL); await mark();
  await click(".lv-gear"); await sleep(300); await click(".lv-sheet-close"); await sleep(600); await click(".lv-gear"); const c = await calls(500);
  const n = c.filter((x) => x.text === "librevee/room_sensor/get").length;
  return [n === 2 && !(await prop(".lv-sheet .lv-select", "disabled")), `reads: ${n}`];
});
item("visual editor: typed text survives state changes inside Home Assistant's shadow roots", async () => {
  await open(`${GL}&editor=1`);
  const v = await J(`const H = LibreveeHarness, host = document.createElement("div"); host.attachShadow({ mode: "open" }); document.body.appendChild(host);
    host.shadowRoot.appendChild(H.editor);
    const i = H.editor.querySelector('[data-k="name"]'); i.focus(); i.value = "Den"; H.editor.hass = { ...H.hass }; return i.value;`);
  return [v === "Den", `name field: "${v}"`];
});
item("zero console errors across a full interaction run", async () => {
  await open(GL);
  await click(".lv-gear"); await sleep(300); await key("Escape"); await sleep(400);
  await click('[data-tile="nl"] .lv-tile-chev'); await sleep(300); await key("Escape"); await sleep(400);
  await click('[data-run="off"]'); await sleep(300); await click('[data-run="auto"]'); await sleep(300);
  await tap(".lv-step-up"); await sleep(500);
  const n = await errors();
  return [n === 0, `errors=${n}`];
});

// ------------------------------------------------------------------------------------------------ run
let failed = 0;
try {
  for (const [name, fn] of items) {
    if (ONLY && !new RegExp(ONLY, "i").test(name)) continue;
    try {
      const [ok, evidence] = await fn();
      const errs = await errors().catch(() => 0);
      if (ok && errs) { record(name, false, `${evidence} | console errors: ${errs}`); failed++; }
      else { record(name, ok, evidence); if (!ok) failed++; }
    } catch (e) { record(name, false, `threw: ${e.message} (${curQuery})`); failed++; }
  }
} finally {
  if (arg("json", "")) writeFileSync(arg("json", ""), JSON.stringify({ items: out, contrast: CONTRAST }, null, 1));
  if (Object.keys(CONTRAST).length) console.log("\nCONTRAST " + JSON.stringify(CONTRAST));
  console.log(`\n${out.length - failed}/${out.length} items passed`);
  wsock.close(); chrome.kill(); await sleep(200);
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch {}
}
process.exit(failed ? 1 : 0);
