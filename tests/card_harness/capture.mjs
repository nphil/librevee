#!/usr/bin/env node
// Screenshot + metrics driver for the card harness. Node >= 22 (built-in WebSocket/fetch), system Chromium, no packages.
//
//   node tests/card_harness/capture.mjs --base http://127.0.0.1:8765 --out captures/card-review/<name> --review [--only <regex>]
//   node tests/card_harness/capture.mjs --base ... --out DIR --name one --width 390 --height 844 --query "lamp=h60b0&ws=studio&sub=colours"
//
// Per scenario it opens the harness page at the given viewport width, waits for `body[data-ready]`, records the card
// metrics (height, visible controls, sections, headings) and console errors, grows the viewport to the whole page
// (capped at 6000 px) and writes a PNG. `--review` runs the review matrix and writes metrics.json.
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const arg = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i < 0 ? d : (process.argv[i + 1]?.startsWith("--") || process.argv[i + 1] === undefined ? true : process.argv[i + 1]); };
const BASE = String(arg("base", "http://127.0.0.1:8765")).replace(/\/$/, "");
const OUT = String(arg("out", "captures/card-review/shots"));
const CHROME = String(arg("chrome", process.env.CHROME_BIN || "chromium"));
const PORT = 9300 + Math.floor(Math.random() * 500);
const CAP = 6000;
if (!/^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/.test(BASE)) throw new Error("loopback only");
mkdirSync(OUT, { recursive: true });

const profile = mkdtempSync(join(tmpdir(), "card-harness-"));
const chrome = spawn(CHROME, ["--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--force-color-profile=srgb",
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function connect() {
  for (let i = 0; i < 60; i++) {
    try {
      const t = await (await fetch(`http://127.0.0.1:${PORT}/json/new?about:blank`, { method: "PUT" })).json();
      const ws = new WebSocket(t.webSocketDebuggerUrl);
      await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
      let id = 0;
      const pending = new Map();
      ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { const [res, rej] = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); } };
      const send = (method, params = {}) => new Promise((res, rej) => { const n = ++id; pending.set(n, [res, rej]); ws.send(JSON.stringify({ id: n, method, params })); });
      return { send, ws };
    } catch { await sleep(250); }
  }
  throw new Error("chromium did not start");
}

const { send, ws } = await connect();
await send("Page.enable");
await send("Runtime.enable");
const ev = async (expr) => (await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true })).result.value;

async function shot({ name, query, width, vh }) {
  const q = new URLSearchParams(query);
  q.set("log", "0");
  const rm = q.get("rm") === "1";
  // A workspace is a dialog sized to the viewport, so those shots keep a fixed viewport; card shots grow to the page.
  const fixed = Boolean(q.get("ws") || (q.get("tab") && q.get("tab") !== "light"));
  const startH = vh || (width < 600 ? 844 : 900);
  await send("Emulation.setDeviceMetricsOverride", { width, height: startH, deviceScaleFactor: 1, mobile: width < 600 });
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: rm ? "reduce" : "no-preference" }] });
  await send("Page.navigate", { url: `${BASE}/tests/card_harness/index.html?${q}` });
  for (let i = 0; i < 100; i++) { await sleep(150); if (await ev("document.body && document.body.dataset.ready === '1'")) break; if (i === 99) throw new Error(`${name}: not ready`); }
  await sleep(300);
  const pageH = Number(await ev("Math.ceil(document.body.getBoundingClientRect().bottom)"));
  const height = fixed ? startH : Math.min(CAP, pageH + 16);
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  await sleep(450);
  const info = JSON.parse(await ev("JSON.stringify({m: LibreveeHarness.metrics(), errors: LibreveeHarness.errors})"));
  const png = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  const file = `${name}.png`;
  writeFileSync(join(OUT, file), Buffer.from(png.data, "base64"));
  return { name, query: q.toString().replace(/&?log=0/, ""), width, file, viewportHeight: height, capped: !fixed && pageH + 16 > CAP, cards: info.m, errors: info.errors };
}

const results = [];
try {
  if (arg("review", false)) {
    // The review matrix: card heights at every width, both lamps and both together, then each workspace on phone and wide.
    const base = "patched=1&state=on&theme=dark";
    const plan = [];
    const widths = [320, 390, 500, 768, 1280];
    for (const lamp of ["h6072", "h60b0", "both"]) {
      for (const width of widths) {
        plan.push({ name: `${lamp}-card-${width}`, query: `lamp=${lamp}&${base}`, width });
        plan.push({ name: `${lamp}-card-${width}-adjust`, query: `lamp=${lamp}&${base}&adjust=1`, width });
      }
      plan.push({ name: `${lamp}-card-960x480`, query: `lamp=${lamp}&${base}`, width: 960, vh: 480 });
      plan.push({ name: `${lamp}-card-960x480-adjust`, query: `lamp=${lamp}&${base}&adjust=1`, width: 960, vh: 480 });
    }
    for (const lamp of ["h6072", "h60b0"]) {
      for (const theme of ["dark", "light"]) plan.push({ name: `${lamp}-card-390-${theme}`, query: `lamp=${lamp}&patched=1&state=on&theme=${theme}&adjust=1&target=${lamp === "h60b0" ? "side" : "all"}`, width: 390 });
      for (const state of ["off", "unavailable"]) plan.push({ name: `${lamp}-card-390-${state}`, query: `lamp=${lamp}&patched=1&state=${state}&theme=dark`, width: 390 });
      plan.push({ name: `${lamp}-card-390-stock`, query: `lamp=${lamp}&patched=0&state=on&theme=dark`, width: 390 });
      const wss = [["scenes", ""], ["scenes", "&src=looks"], ["scenes", "&src=palettes"], ["scenes", "&preview=1"], ["studio", "&sub=ideas"], ["studio", "&sub=colours"], ["studio", "&sub=motion"], ["studio", "&sub=rooms"], ["music", ""], ["settings", "&row=wake"], ["settings", "&row=about"], ["settings", "&row=eye"], ["settings", "&row=budget"], ["settings", "&row=remote"]];
      for (const width of [390, 1280]) for (const [ws, extra] of wss) plan.push({ name: `${lamp}-${ws}${extra.replace(/[&=]/g, "-")}-${width}`, query: `lamp=${lamp}&${base}&ws=${ws}${extra}`, width });
      plan.push({ name: `${lamp}-studio-320`, query: `lamp=${lamp}&${base}&ws=studio&sub=colours`, width: 320 });
      plan.push({ name: `${lamp}-settings-320`, query: `lamp=${lamp}&${base}&ws=settings&row=wake`, width: 320 });
      plan.push({ name: `${lamp}-scenes-light-390`, query: `lamp=${lamp}&patched=1&state=on&theme=light&ws=scenes`, width: 390 });
      plan.push({ name: `${lamp}-reduced-390`, query: `lamp=${lamp}&${base}&rm=1&adjust=1`, width: 390 });
    }
    plan.push({ name: "h6095-card-390", query: "lamp=h6095&state=on&theme=dark", width: 390 });
    // wide card (two columns) at several card widths, then each workspace at 768, light theme, stock lamps, long names, running preview
    for (const lamp of ["h6072", "h60b0"]) for (const w of [640, 760, 1000]) {
      plan.push({ name: `${lamp}-wide-${w}`, query: `lamp=${lamp}&${base}&w=${w}`, width: w + 40 });
      plan.push({ name: `${lamp}-wide-${w}-adjust`, query: `lamp=${lamp}&${base}&w=${w}&adjust=1`, width: w + 40 });
    }
    plan.push({ name: "both-wide-760", query: `lamp=both&${base}&w=760`, width: 1600 });
    for (const lamp of ["h6072", "h60b0"]) {
      for (const [ws, extra] of [["scenes", ""], ["studio", "&sub=ideas"], ["studio", "&sub=colours"], ["studio", "&sub=motion"], ["studio", "&sub=rooms"], ["music", ""], ["settings", "&row=wake"]]) {
        const tag = `${ws}${extra.replace(/[&=]/g, "-")}`;
        plan.push({ name: `${lamp}-${tag}-768`, query: `lamp=${lamp}&${base}&ws=${ws}${extra}`, width: 768, vh: 800 });
        plan.push({ name: `${lamp}-${tag}-light-390`, query: `lamp=${lamp}&patched=1&state=on&theme=light&ws=${ws}${extra}`, width: 390 });
        plan.push({ name: `${lamp}-${tag}-stock-390`, query: `lamp=${lamp}&patched=0&state=on&theme=dark&ws=${ws}${extra}`, width: 390 });
      }
      plan.push({ name: `${lamp}-scenes-chip-390`, query: `lamp=${lamp}&${base}&ws=scenes&chip=c:Life`, width: 390 });
      plan.push({ name: `${lamp}-card-light-wide`, query: `lamp=${lamp}&patched=1&state=on&theme=light&w=760`, width: 800 });
      plan.push({ name: `${lamp}-long-card-320`, query: `lamp=${lamp}&${base}&long=1`, width: 320 });
      plan.push({ name: `${lamp}-long-scenes-390`, query: `lamp=${lamp}&${base}&long=1&ws=scenes`, width: 390 });
      plan.push({ name: `${lamp}-preview-card-390`, query: `lamp=${lamp}&${base}&ws=scenes&preview=1&run=card`, width: 390 });
      plan.push({ name: `${lamp}-preview-ws-390`, query: `lamp=${lamp}&${base}&ws=scenes&preview=1&run=ws`, width: 390 });
      plan.push({ name: `${lamp}-card-stock-320`, query: `lamp=${lamp}&patched=0&state=on&theme=dark`, width: 320 });
    }
    plan.push({ name: "both-long-390", query: `lamp=both&${base}&long=1`, width: 390 });
    plan.push({ name: "both-stock-390", query: "lamp=both&patched=0&state=on&theme=dark", width: 390 });
    plan.push({ name: "h6095-card-light-390", query: "lamp=h6095&state=on&theme=light", width: 390 });
    const only = arg("only", "");
    for (const p of plan) {
      if (only && !new RegExp(String(only)).test(p.name)) continue;
      try {
        const r = await shot(p); results.push(r);
        console.log(r.name.padEnd(34), r.cards.map((c) => `${c.height}${c.overflowX ? ` OVERFLOW${c.overflowX}` : ""}${c.small.length ? ` small:${c.small.length}` : ""}`).join(" "), r.errors.length ? `ERRORS ${r.errors.length}` : "");
      } catch (e) { console.log(p.name, "FAILED", e.message); }
    }
    writeFileSync(join(OUT, "metrics.json"), JSON.stringify(results, null, 1));
  } else {
    const r = await shot({ name: String(arg("name", "shot")), query: String(arg("query", "lamp=h60b0")), width: Number(arg("width", 390)), vh: Number(arg("height", 0)) || undefined });
    results.push(r);
    console.log(JSON.stringify(r, null, 1));
  }
} finally {
  ws.close();
  chrome.kill();
  await sleep(200);
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch {}
}
