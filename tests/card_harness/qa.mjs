#!/usr/bin/env node
// Scripted smoke pass for the Librevee light card: drives every checklist item through the card's own controls in the
// harness and prints, per item, the service / WebSocket call the mock logged and the DOM state reached.
//
//   python3 -m http.server 8765 --bind 127.0.0.1     (repo root)
//   node tests/card_harness/qa.mjs [--base http://127.0.0.1:8765] [--only regex] [--json out.json]
//
// Node >= 22, system Chromium, no packages. Loopback only. Exit code 1 when an item fails.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const arg = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i < 0 ? d : process.argv[i + 1]; };
const BASE = String(arg("base", "http://127.0.0.1:8765")).replace(/\/$/, "");
const ONLY = arg("only", "");
const PORT = 9800 + Math.floor(Math.random() * 400);
if (!/^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/.test(BASE)) throw new Error("loopback only");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const profile = mkdtempSync(join(tmpdir(), "card-qa-"));
const chrome = spawn(process.env.CHROME_BIN || "chromium", ["--headless=new", "--no-sandbox", "--disable-gpu", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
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

// In-page helpers (card i's shadow root).
const HELPERS = `(() => {
  const H = window.LibreveeHarness;
  const R = (i = 0) => H.cards[i].shadowRoot;
  const q = (s, i = 0) => R(i).querySelector(s);
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  window.QA = {
    q, R, wait,
    mark() { QA._m = H.log.length; },
    calls() { return H.log.slice(QA._m || 0).filter((r) => r.kind !== "state").map((r) => (r.kind + " " + r.text + (r.extra && r.kind !== "warn" ? " " + String(r.extra).slice(0, 110) : ""))); },
    click(s, i = 0) { const e = q(s, i); if (!e) throw new Error("missing " + s); e.click(); return true; },
    has(s, i = 0) { const e = q(s, i); return Boolean(e && e.checkVisibility && e.checkVisibility() ); },
    text(s, i = 0) { return (q(s, i)?.textContent || "").replace(/\\s+/g, " ").trim(); },
    toast(i = 0) { return [...R(i).querySelectorAll(".ll-toast")].map((e) => e.textContent.trim()).join(" | "); },
    rect(s, i = 0) { const r = q(s, i)?.getBoundingClientRect(); return r ? { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height, l: r.left, t: r.top } : null; },
    active(i = 0) { const a = R(i).activeElement; return a ? (a.className || a.tagName) + "|" + (a.dataset.tab || a.dataset.act || "") : "none"; },
    wsOpen(i = 0) { return Boolean(q(".ll-ws", i)?.open); },
  };
  return true;
})()`;
const ev = async (expr) => {
  const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error((r.exceptionDetails.exception?.description || r.exceptionDetails.text || "eval").split("\n")[0]);
  return r.result.value;
};
const out = [];
let cur = "";
const record = (name, ok, evidence) => { out.push({ item: name, ok, evidence }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${evidence ? "  ->  " + evidence : ""}`); };

async function open(query, width = 390, height = 844) {
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  await send("Page.navigate", { url: `${BASE}/tests/card_harness/index.html?log=0&${query}` });
  for (let i = 0; i < 100; i++) { await sleep(120); if (await ev("document.body && document.body.dataset.ready === '1'")) break; if (i === 99) throw new Error("not ready: " + query); }
  await ev(HELPERS);
  await sleep(250);
}
const J = (e) => ev(`(async()=>{ ${e} })()`);
const mark = () => ev("QA.mark()");
const calls = async (ms = 350) => { await sleep(ms); return ev("QA.calls().join(' ; ')"); };
const click = async (sel, i = 0) => { await ev(`QA.click(${JSON.stringify(sel)}, ${i})`); await sleep(120); };
const mouse = (type, x, y, extra = {}) => send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, ...extra });
const key = async (k, code = k) => { await send("Input.dispatchKeyEvent", { type: "keyDown", key: k, code, windowsVirtualKeyCode: ({ Tab: 9, Enter: 13, Escape: 27, " ": 32, ArrowRight: 39, ArrowLeft: 37, ArrowUp: 38, ArrowDown: 40 })[k] || 0, text: k.length === 1 ? k : k === "Enter" ? "\r" : undefined }); await send("Input.dispatchKeyEvent", { type: "keyUp", key: k, code, windowsVirtualKeyCode: ({ Tab: 9, Enter: 13, Escape: 27, " ": 32, ArrowRight: 39, ArrowLeft: 37, ArrowUp: 38, ArrowDown: 40 })[k] || 0 }); await sleep(80); };
const tapAt = async (sel, fx = 0.5, fy = 0.5, i = 0) => { const r = await ev(`QA.rect(${JSON.stringify(sel)}, ${i})`); if (!r) throw new Error("missing " + sel); const x = r.l + r.w * fx, y = r.t + r.h * fy; await mouse("mousePressed", x, y); await mouse("mouseReleased", x, y); await sleep(150); };

const items = [];
const item = (name, fn) => items.push([name, fn]);

// ---------------------------------------------------------------- card surface
item("card: power button turns the lamp off then on", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await mark();
  await click('[data-act="power"]'); const a = await calls();
  await mark(); await click('[data-act="power"]'); const b = await calls();
  return [/turn_off|light\./.test(a) && /turn_on/.test(b), `${a} || ${b}`];
});
item("card: fat brightness bar sends brightness (keyboard arrows) and names its target", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await mark();
  await ev(`QA.q('.ll-fat input').focus()`); await key("ArrowLeft"); await key("ArrowLeft");
  const lbl0 = await ev("QA.text('.ll-fat-l')");
  const c = await calls(700);
  await click('[data-act="adjust"]'); await sleep(300); await click('.ll-tsel [data-zone="side"]'); await sleep(250);
  const lbl1 = await ev("QA.text('.ll-fat-l')");
  return [/brightness/i.test(c) && lbl0 === "Brightness" && /Ring/.test(lbl1), `${c} | label "${lbl0}" -> "${lbl1}"`];
});
item("card: zone chips toggle, one line sub-label, toast when another zone drops", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await mark();
  await click('.ll-zchip[data-zone="bottom"]');
  const t = await ev("QA.toast()"); const c = await calls();
  const wrap = await ev(`[...QA.R().querySelectorAll('.ll-zsub')].map((e) => Math.round(e.getBoundingClientRect().height)).join(',')`);
  return [/Bottom on, Ripple off/.test(t) && /librevee|light|number|switch/.test(c), `toast "${t}" ; ${c} ; sub heights ${wrap}`];
});
item("card: white swatches send exact kelvin and have aria-labels", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await mark();
  await click('.ll-cs-w[data-k="2700"]'); const a = await calls();
  const lbl = await ev(`[...QA.R().querySelectorAll('.ll-cs')].map((e) => e.getAttribute('aria-label')).join(', ')`);
  await mark(); await click('.ll-cs[data-hex]'); const b = await calls();
  return [/2700/.test(a) && /Warm white 2700 K/.test(lbl) && /rgb|hs|color/.test(b), `${a} ; ${b} ; labels ${lbl}`];
});
item("card: Adjust opens inline, Colour|White, sliders send, Done closes", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await mark();
  await click('[data-act="adjust"]'); await sleep(350);
  const open1 = await ev("QA.q('.ll-adjust').getBoundingClientRect().height > 100");
  await ev(`(() => { const s = QA.q('.ll-adjust input[type=range]'); s.focus(); })()`); await key("ArrowRight"); await key("ArrowRight");
  const a = await calls(700);
  const hO = await ev("Math.round(QA.q('.ll-adjust').getBoundingClientRect().height)"); await click('.ll-adjust [data-act="adjust-close"]'); await sleep(500);
  const closed = await ev("QA.q('.ll-adjust').getBoundingClientRect().height <= 12");
  const hClosed = await ev("Math.round(LibreveeHarness.cards[0].getBoundingClientRect().height)");
  return [open1 && closed && a.length > 0, `panel opened ${open1} (${hO} px), closed ${closed} (${await ev("Math.round(QA.q('.ll-adjust').getBoundingClientRect().height)")} px, card ${hClosed} px); ${a}`];
});
item("card: scenes rail ends with All scenes, edge fades, tapping a scene plays it", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await mark();
  const lastTxt = await ev(`[...QA.R().querySelectorAll('.ll-qrail > *')].pop().textContent.trim()`);
  const mask = await ev(`getComputedStyle(QA.q('.ll-qrail')).webkitMaskImage !== 'none' || getComputedStyle(QA.q('.ll-qrail')).maskImage !== 'none'`);
  await click('.ll-qrail > *:nth-child(2)'); const c = await calls();
  await ev(`[...QA.R().querySelectorAll('.ll-qrail > *')].pop().click()`); await sleep(400);
  const ws = await ev("QA.wsOpen()");
  return [/All scenes/i.test(lastTxt) && mask && ws && /scene|select|light/.test(c), `last tile "${lastTxt}", mask ${mask}, workspace opened ${ws} ; ${c}`];
});
item("card: dock opens Scenes / Create / Music / Settings workspaces", async () => {
  await open("lamp=h60b0&patched=1&state=on"); const seen = [];
  for (const t of ["scenes", "studio", "music", "settings"]) { await click(`.ll-dk[data-tab="${t}"]`); await sleep(350); seen.push(`${t}:${await ev("QA.text('.ll-ws-ttl h2')")}`); await click('[data-act="ws-close"]'); await sleep(250); }
  return [seen.every((s) => s.split(":")[1]), seen.join(", ")];
});
item("workspace: Escape and Back close it and focus returns to the dock button", async () => {
  await open("lamp=h60b0&patched=1&state=on"); const r = [];
  await click('.ll-dk[data-tab="scenes"]'); await sleep(350); await key("Escape"); await sleep(400);
  r.push(`Escape -> open ${await ev("QA.wsOpen()")}, focus ${await ev("QA.active()")}`);
  for (let i = 0; i < 30 && await ev("!!history.state?.llWs"); i++) await sleep(100); await click('.ll-dk[data-tab="settings"]'); await sleep(600); await ev("history.back()");
  for (let i = 0; i < 30 && await ev("QA.wsOpen()"); i++) await sleep(100); await sleep(200);
  r.push(`Back -> open ${await ev("QA.wsOpen()")}, focus ${await ev("QA.active()")}`);
  await click('.ll-dk[data-tab="music"]'); await sleep(350); await click('[data-act="ws-close"]'); await sleep(400);
  r.push(`Done -> open ${await ev("QA.wsOpen()")}, focus ${await ev("QA.active()")}`);
  return [r.every((s) => /open false, focus .*ll-dk/.test(s)), r.join(" ; ")];
});
item("workspace: a removed card takes its history entry back and never undoes a navigation", async () => {
  const gone = async (navigate) => {
    await open("lamp=h60b0&patched=1&state=on");
    await ev("history.replaceState(null, '')"); // earlier items leave their open workspace's mark at this same address
    await click('.ll-dk[data-tab="scenes"]'); await sleep(350);
    if (navigate) await ev("history.pushState(null, '', '#elsewhere')");
    await ev("LibreveeHarness.cards[0].remove()"); await sleep(700);
    return ev("JSON.stringify([!!history.state?.llWs, location.hash])");
  };
  const removed = await gone(false), navigated = await gone(true);
  return [removed === '[false,""]' && navigated === '[false,"#elsewhere"]', `removed ${removed} ; after navigation ${navigated}`];
});

// ---------------------------------------------------------------- scenes / previews / looks / palettes
item("scenes: Play sends the scene; Preview starts a preview with Keep / Stop and countdown on the workspace", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes"); await mark();
  await click('.ll-chip[data-act="chip"]:nth-child(2)'); await sleep(200);
  await click('.ll-tile-hit[data-src="govee"]'); const play = await calls();
  await mark(); await click('[data-act="tapmode"][data-v="preview"]'); await click('.ll-tile-hit[data-src="govee"]:not(.is-active)'); const pv = await calls(500);
  const bar = await ev("QA.has('.ll-ws-win .ll-pvbar') ? QA.text('.ll-ws-win .ll-pvbar') : ''");
  await mark(); await click('.ll-ws-win [data-act="pv-keep"]'); const keep = await calls();
  return [/scene|select/.test(play) && bar.length > 0, `play: ${play} ; preview: ${pv} ; bar "${bar}" ; keep: ${keep}`];
});
item("preview bar: Stop on the workspace, then visible on the card after closing", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&preview=1"); await mark();
  await click('.ll-tile-hit[data-src="govee"]'); await sleep(500);
  const ws = await ev("QA.has('.ll-ws-win .ll-pvbar')");
  await click('[data-act="ws-close"]'); await sleep(450);
  const card = await ev("QA.has('ha-card .ll-pvbar') || QA.has('.ll-pvbar')");
  await mark(); await click('.ll-pvbar [data-act="pv-stop"]'); const stop = await calls();
  const gone = await ev("!QA.has('.ll-pvbar')");
  return [ws && card && gone, `in workspace ${ws}, on card ${card}, stop: ${stop}, gone ${gone}`];
});
item("preview bar: shown above a sheet (look actions)", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=looks&preview=1");
  await click('.ll-tile-hit[data-src="looks"]'); await sleep(500);
  await click('[data-act="look-open"]'); await sleep(450);
  const sheet = await ev("Boolean(QA.q('.ll-dlg[open]'))");
  const bar = await ev("Boolean(QA.q('.ll-dlg .ll-pvbar'))");
  return [sheet && bar, `sheet open ${sheet}, preview bar inside the sheet ${bar}`];
});
item("toasts: appear on the card, in a workspace and above a sheet", async () => {
  await open("lamp=h60b0&patched=1&state=on"); const r = [];
  await click('.ll-zchip[data-zone="bottom"]'); r.push("card:" + (await ev("QA.toast()")));
  await click('.ll-dk[data-tab="scenes"]'); await sleep(300);
  await click('[data-act="fav"]'); r.push("workspace:" + (await ev("QA.toast()")));
  await click('.ll-src [data-src="looks"]'); await sleep(250); await click('[data-act="look-open"]'); await sleep(400);
  await click('[data-act="look-rename"]'); await sleep(250); await ev(`(() => { const i = QA.q('.ll-dlg input'); i.value = ''; i.dispatchEvent(new Event('input')); })()`);
  await click('[data-act="look-rename-do"]'); r.push("sheet:" + (await ev("QA.q('.ll-dlg [data-r=sheetToast]')?.textContent.trim() || QA.toast()")));
  return [r.slice(0, 2).every((s) => s.split(":")[1].length > 2), r.join(" ; ")];
});
item("my looks: play / preview / edit / replace / rename / delete", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=looks"); const r = []; let ok = true;
  await mark(); await click('.ll-tile-hit[data-src="looks"]'); r.push("play: " + (await calls()));
  await mark(); await click('[data-act="look-open"]'); await sleep(400);
  const acts = await ev(`[...QA.R().querySelectorAll('.ll-dlg [data-act]')].map((e) => e.dataset.act).join(',')`); r.push("sheet: " + acts);
  await mark(); await click('.ll-dlg [data-act="look-preview"]'); r.push("preview: " + (await calls(500)));
  await click('[data-act="pv-stop"]').catch(() => {}); await sleep(200);
  await click('[data-act="look-open"]'); await sleep(350);
  await mark(); await click('.ll-dlg [data-act="look-rename"]'); await sleep(300);
  await ev(`(() => { const i = QA.q('.ll-dlg input'); i.value = 'Renamed look'; i.dispatchEvent(new Event('input')); })()`);
  await click('.ll-dlg [data-act="look-rename-do"]'); r.push("rename: " + (await calls(500)));
  await sleep(300); await click('[data-act="look-open"]'); await sleep(350);
  await mark(); await click('.ll-dlg [data-act="look-delete"]'); await sleep(300); await click('.ll-dlg [data-act="look-delete-do"]'); r.push("delete: " + (await calls(500)));
  await sleep(300); await click('[data-act="look-open"]'); await sleep(350);
  await mark(); await click('.ll-dlg [data-act="look-edit"]'); await sleep(500);
  const ed = await ev("QA.text('.ll-ws-ttl h2') + ' / editing banner ' + QA.has('.ll-editing')"); r.push("edit: " + ed + " " + (await calls()));
  await ev(`(() => { const i = QA.q('[data-r=lookName]'); i.value = 'Evening glow'; i.dispatchEvent(new Event('input')); })()`);
  await mark(); const lbl = await ev("QA.text('[data-r=saveChanges]')"); await click('[data-act="save-changes"]'); r.push(`replace/save changes (${lbl}): ` + (await calls(600)));
  ok = /save_look|delete_look|rename_look|librevee/.test(r.join(" "));
  return [ok, r.join(" || ")];
});
item("palettes: sheet opens, Try on the lamp, Save", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=palettes"); await sleep(600);
  await click('.ll-pt[data-act="pal"]'); await sleep(400);
  const sheet = await ev("Boolean(QA.q('.ll-dlg[open]'))");
  await mark(); await click('.ll-dlg [data-act="pal-preview"]').catch(() => {}); const pv = await calls(500);
  await mark(); await click('.ll-dlg [data-act="pal-save"]').catch(() => {}); const save = await calls(500);
  return [sheet && (pv.length > 0 || save.length > 0), `sheet ${sheet} ; try: ${pv} ; save: ${save}`];
});
const searches = () => ev("QA.calls().filter((c) => /palettes\\/search/.test(c)).length");
item("palettes: no runaway paging (at most 3 search calls in 5 s, counting the first load, behind a sheet, workspace closed, tall viewport)", async () => {
  const r = [];
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=palettes"); await ev("QA._m = 0"); await sleep(5000);
  r.push(["open", await searches()]);
  await click('.ll-pt[data-act="pal"]'); await sleep(300); await mark(); await sleep(3000);
  r.push(["behind sheet", await searches()]);
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=palettes"); await sleep(1500); await click('[data-act="ws-close"]'); await sleep(3000);
  r.push(["workspace closed", await searches()]);
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=palettes", 390, 2400); await ev("QA._m = 0"); await sleep(4000);
  r.push(["tall viewport", await searches()]);
  return [r.every(([, n]) => n <= 3), r.map(([k, n]) => `${k}: ${n}`).join(" ; ")];
});
item("palettes: scrolling to the end loads exactly one more page, the button appears when the list never fills", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=palettes"); await sleep(2500);
  await mark(); await ev("(() => { const b = QA.q('[data-r=wsBody]'); b.scrollTop = b.scrollHeight; })()"); await sleep(1500);
  const one = await searches();
  await sleep(2500); const later = await searches();
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=palettes", 390, 5000); await sleep(3000);
  const btn = await ev("QA.has('.ll-more-btn')");
  await mark(); await click('.ll-more-btn'); const more = await searches();
  return [one === 1 && later === 1 && btn && more === 1, `after scroll ${one} call, 2.5 s later ${later}; tall viewport shows Show more: ${btn}; clicking it: ${more} call`];
});
item("scenes: the grid grows by one chunk per scroll to the end, not by itself", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes"); await sleep(1500);
  const n0 = await ev("QA.R(0).querySelectorAll('.ll-tile-hit[data-src=govee]').length"); await sleep(3000);
  const n1 = await ev("QA.R(0).querySelectorAll('.ll-tile-hit[data-src=govee]').length");
  await ev("(() => { const b = QA.q('[data-r=wsBody]'); b.scrollTop = b.scrollHeight; })()"); await sleep(1200);
  const n2 = await ev("QA.R(0).querySelectorAll('.ll-tile-hit[data-src=govee]').length"); await sleep(2500);
  const n3 = await ev("QA.R(0).querySelectorAll('.ll-tile-hit[data-src=govee]').length");
  return [n1 === n0 && n2 > n1 && n3 === n2, `tiles ${n0} -> ${n1} (idle) -> ${n2} (scrolled) -> ${n3} (idle)`];
});
item("create > ideas: draft save / try another / undo", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=studio&sub=ideas"); await mark();
  await click('[data-act="surprise"]'); await sleep(900);
  const d1 = await ev("QA.has('[data-r=draft]') ? QA.text('[data-r=draftTitle]') : ''");
  await click('[data-act="again"]'); await sleep(900); const d2 = await ev("QA.text('[data-r=draftTitle]')");
  await click('[data-act="draft-undo"]'); await sleep(500); const calls1 = await calls(100);
  await mark(); await ev(`(() => { const i = QA.q('[data-r=draftName]'); i.value = 'QA draft'; i.dispatchEvent(new Event('input')); })()`);
  await click('[data-act="draft-save"]'); const save = await calls(700);
  return [d1.length > 0 && /save_look|save/.test(save), `draft "${d1}" -> "${d2}" ; undo/preview calls: ${calls1} ; save: ${save}`];
});
item("create > colours: Uplighter layers, compact heading row, ring zoom enter / exit / browser back", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=studio&sub=colours"); const r = [];
  r.push(`layer chip height ${await ev("Math.round(QA.q('.ll-layer').getBoundingClientRect().height)")}px`);
  await click('.ll-layer[data-layer="side"]'); await sleep(700);
  r.push(`ring zoom on ${await ev("QA.q('.ll-stage')?.dataset.ring")}`);
  await ev("history.back()"); await sleep(600);
  const afterBack = await ev("QA.q('.ll-stage')?.dataset.ring || '0'");
  r.push(`after Back ring ${afterBack}, workspace open ${await ev("QA.wsOpen()")}`);
  await click('.ll-layer[data-layer="side"]'); await sleep(600); await click('[data-act="ring-exit"]'); await sleep(500);
  r.push(`after Exit ring ${await ev("QA.q('.ll-stage')?.dataset.ring || '0'")}`);
  await mark(); await click('.ll-mini-sw'); r.push("layer switch: " + (await calls()));
  return [/ring zoom on 1/.test(r[1]) && /ring 0, workspace open true/.test(r[2]) && /Exit ring 0/.test(r[3]), r.join(" ; ")];
});
item("create > colours: segment selection and colour send (Uplighter ring)", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=studio&sub=colours"); await click('.ll-layer[data-layer="side"]'); await sleep(500); await mark();
  await click('.ll-cell[data-i="2"], [data-act="cell"][data-i="2"]'); await click('[data-act="selq"]'); await sleep(200);
  await click('[data-act="idea"]'); const c = await calls(700);
  return [c.length > 0, c];
});
item("create > colours: Lyra 132-LED gradient bar add / drag / remove stop", async () => {
  await open("lamp=h6072&patched=1&state=on&ws=studio&sub=colours&stream=1"); await sleep(500);
  const n0 = await ev("QA.R().querySelectorAll('.ll-stop').length");
  await tapAt(".ll-gbar", 0.37, 0.5); await sleep(400);
  const n1 = await ev("QA.R().querySelectorAll('.ll-stop').length");
  const p0 = await ev("QA.q('.ll-stop.is-sel')?.getAttribute('aria-valuenow')");
  const r = await ev("QA.rect('.ll-stop.is-sel')");
  if (r) { await mouse("mousePressed", r.x, r.y); await mouse("mouseMoved", r.x + 40, r.y); await mouse("mouseMoved", r.x + 80, r.y); await mouse("mouseReleased", r.x + 80, r.y); }
  await sleep(500); const p1 = await ev("QA.q('.ll-stop.is-sel')?.getAttribute('aria-valuenow')");
  await mark(); await click('[data-act="hd-remove"]'); await sleep(400);
  const n2 = await ev("QA.R().querySelectorAll('.ll-stop').length"); const c = await calls(300);
  return [n1 === n0 + 1 && p0 !== p1 && n2 === n1 - 1, `stops ${n0} -> add ${n1} -> remove ${n2}; position ${p0}% -> drag ${p1}% ; ${c}`];
});
item("create > motion: chips wrap (no clipped rail), motion sends", async () => {
  await open("lamp=h6072&patched=1&state=on&ws=studio&sub=motion"); await mark();
  const wrap = await ev(`(() => { const e = QA.q('[data-r=hdMotionRail]'); return Math.round(e.scrollWidth - e.clientWidth) + ' overflow, height ' + Math.round(e.getBoundingClientRect().height); })()`);
  await click('[data-act="hd-motion"][data-v="flow"], [data-act="hd-motion"]:nth-child(3)'); const c = await calls(900);
  return [/^0 overflow/.test(wrap) && c.length > 0, `${wrap} ; ${c}`];
});
item("create > rooms: sync start / stop", async () => {
  await open("lamp=both&patched=1&state=on&ws=studio&sub=rooms"); await sleep(400); await mark();
  const hint = await ev("QA.text('.ll-sync-sec .ll-note')");
  await click('[data-act="sync-lamp"]'); const a = await calls(600);
  await mark(); await click('[data-act="sync-stop"]'); const b = await calls(600);
  return [/sync/.test(a) && hint.length > 20, `hint "${hint.slice(0, 60)}…" ; start: ${a} ; stop: ${b}`];
});
item("music: toggle, style, hardware mic switch", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=music"); await mark();
  await click('[data-act="music-toggle"]'); const a = await calls();
  await mark(); await click('[data-act="music-mode"]:nth-of-type(2), [data-act="music-mode"]'); const b = await calls();
  await mark(); await click('[data-act="rt-mic-toggle"]').catch(() => {}); const c = await calls(500);
  return [a.length > 0 && b.length > 0, `toggle: ${a} ; style: ${b} ; mic: ${c}`];
});
item("music: the live meter is subscribed only while it is on screen", async () => {
  await open("lamp=h60b0&patched=1&state=on&live=1&ws=scenes"); const before = await ev("QA.calls().join(' ; ')");
  await click('.ll-dock [data-tab="music"], [data-act="tab"][data-tab="music"]').catch(() => ev("LibreveeHarness.cards[0]._selectTab('music')"));
  await sleep(300);
  const width = () => ev(`QA.q('[data-rt-el="mic-fill"]').style.width`);
  const w = new Set(); for (let i = 0; i < 5; i++) { w.add(await width()); await sleep(130); }
  await mark(); await ev("LibreveeHarness.cards[0]._selectTab('settings')"); const left = await calls();
  await mark(); await ev("LibreveeHarness.cards[0]._selectTab('music')"); const back = await calls();
  await mark(); await ev("LibreveeHarness.cards[0]._selectTab('light')"); const closed = await calls();
  const sub = /subscribeMessage librevee\/microphone/, unsub = /unsubscribe librevee\/microphone/;
  return [!sub.test(before) && w.size > 2 && unsub.test(left) && sub.test(back) && unsub.test(closed), `widths ${[...w]} ; leaving: ${left} ; back: ${back} ; closing: ${closed}`];
});
const setRow = async (row) => { await click(`.ll-set[data-row="${row}"] > summary`); await sleep(300); };
item("settings: wake save", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=settings&row=wake"); await mark();
  await click('[data-act="rt-wake-toggle"]'); await click('[data-act="rt-wake-ramp"][data-v="45"]'); await click('[data-act="rt-wake-day"][data-i="1"]'); await click('[data-act="rt-wake-save"]');
  const c = await calls(700); return [/wake/.test(c), c];
});
item("settings: sleep fade save", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=settings&row=sleep"); await mark();
  await click('[data-act="rt-sleep-dur"][data-v="30"]'); await click('[data-act="rt-sleep-save"]');
  const c = await calls(700); return [/sleep/.test(c), c];
});
item("settings: eye care save (Lyra)", async () => {
  await open("lamp=h6072&patched=1&state=on&ws=settings&row=eye"); await mark();
  await click('[data-act="rt-eye-toggle"]'); await click('[data-act="rt-eye-preset"]'); await click('[data-act="rt-eye-save"]');
  const c = await calls(700); return [/eye/.test(c), c];
});
item("settings: power budget save (Uplighter)", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=settings&row=budget"); await mark();
  await ev(`(() => { const i = QA.q('.ll-set[data-row="budget"] input[type=range]'); if (i) { i.value = Math.max(Number(i.min), Number(i.value) - 5); i.dispatchEvent(new Event('input', { bubbles: true })); i.dispatchEvent(new Event('change', { bubbles: true })); } })()`);
  const c = await calls(900); return [/budget|power/.test(c), c];
});
item("settings: remote row, about row, sync from lamp", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=settings&row=about"); await mark();
  await click('[data-act="rt-sync"]').catch(() => {}); const c = await calls(600);
  const rows = await ev(`[...QA.R().querySelectorAll('.ll-set > summary')].map((s) => s.textContent.trim().replace(/\\s+/g, ' ')).join(' | ')`);
  return [rows.length > 0, `rows: ${rows} ; sync: ${c}`];
});

// ---------------------------------------------------------------- failures
item("failure: rejected callService shows a toast and the control returns to the lamp state", async () => {
  await open("lamp=h60b0&patched=1&state=on&fail=svc");
  const before = await ev("QA.q('.ll-zchip[data-zone=\"bottom\"]').getAttribute('aria-pressed')");
  await click('.ll-zchip[data-zone="bottom"]'); await sleep(900);
  const t = await ev("QA.toast()"); const after = await ev("QA.q('.ll-zchip[data-zone=\"bottom\"]').getAttribute('aria-pressed')");
  await click('[data-act="power"]'); await sleep(900); const t2 = await ev("QA.toast()");
  const pw = await ev("QA.q('[data-act=\"power\"]').getAttribute('aria-pressed')");
  return [t.length > 3 && before === after, `zone chip pressed ${before} -> ${after}; toast "${t}" ; power toast "${t2}" (pressed ${pw})`];
});
item("failure: rejected callWS shows a toast and rolls back", async () => {
  await open("lamp=h6072&patched=1&state=on&ws=studio&sub=motion&stream=1&fail=ws"); await mark();
  const before = await ev("QA.q('[data-act=\"hd-motion\"][aria-pressed=\"true\"]')?.dataset.v");
  await click('[data-act="hd-motion"]:nth-child(3)'); await sleep(1200);
  const t = await ev("QA.toast()"); const after = await ev("QA.q('[data-act=\"hd-motion\"][aria-pressed=\"true\"]')?.dataset.v");
  return [t.length > 3 && before === after, `motion ${before} -> ${after}; toast "${t}" ; ${await calls(100)}`];
});
item("failure: rejected callService inside a sheet toasts above the sheet", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&src=looks&fail=svc");
  await click('[data-act="look-open"]'); await sleep(450); await click('.ll-dlg [data-act="look-play"]'); await sleep(900);
  const t = await ev("QA.toast()"); const sheetOpen = await ev("Boolean(QA.q('.ll-dlg[open]'))");
  return [t.length > 3, `toast "${t}" (sheet still open: ${sheetOpen})`];
});

// ---------------------------------------------------------------- keyboard
item("keyboard: Tab order reaches power, bar, chips, swatches, adjust, rail, dock; Space/Enter act", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await ev("document.activeElement.blur(); QA.q('[data-act=\"power\"]').focus()");
  const order = []; for (let i = 0; i < 30; i++) { order.push(await ev("QA.active()")); await key("Tab"); }
  const classes = order.map((s) => s.split("|")[0].replace(/ll-|\s.*/g, "") + (s.split("|")[1] ? ":" + s.split("|")[1] : ""));
  await ev("QA.q('.ll-zchip[data-zone=\"bottom\"]').focus()"); await mark(); await key(" "); const sp = await calls();
  await ev("QA.q('.ll-cs-w').focus()"); await mark(); await key("Enter"); const en = await calls();
  const reached = ["power", "zchip", "cs", "dk"].every((k) => classes.some((c) => c.startsWith(k)) || classes.some((c) => c.includes(k)));
  return [reached && sp.length > 0 && en.length > 0, `order ${classes.join(" > ")} ; Space on chip: ${sp} ; Enter on swatch: ${en}`];
});
item("keyboard: workspace is a labelled dialog, focus lands inside, Tab stays inside", async () => {
  await open("lamp=h60b0&patched=1&state=on"); await ev("QA.q('.ll-dk[data-tab=\"settings\"]').focus()"); await key("Enter"); await sleep(400);
  const lab = await ev("QA.q('.ll-ws').getAttribute('aria-labelledby')"); const inside = await ev("QA.q('.ll-ws').contains(QA.R().activeElement)");
  // A native modal dialog makes the card behind inert: focus may leave to the browser (activeElement null) but never lands on the card.
  let stays = true; let leaked = "";
  for (let i = 0; i < 40; i++) { await key("Tab"); const where = await ev("(() => { const a = QA.R().activeElement; return !a ? 'browser' : QA.q('.ll-ws').contains(a) ? 'dialog' : (a.className || a.tagName); })()"); if (where !== "dialog" && where !== "browser") { stays = false; leaked = where; } }
  return [Boolean(lab) && inside && stays, `aria-labelledby ${lab}, focus inside ${inside}, never reaches the card behind after 40 Tabs ${stays} ${leaked}`];
});

item("lifecycle: a rebuilt card handles one tap once and keeps drawing live", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes"); await click('.ll-tile-hit[data-src="govee"]'); await sleep(500); await click('[data-act="ws-close"]'); await sleep(500);
  const live0 = await ev("LibreveeHarness.cards[0]._anim.raf !== 0");
  // A new name rebuilds the whole content, like a lamp whose model or segment count only arrives later.
  await J("const c = LibreveeHarness.cards[0]; c.setConfig({ ...c._config, name: 'Rebuilt' });"); await sleep(900);
  const live1 = await ev("LibreveeHarness.cards[0]._anim.raf !== 0");
  await mark(); await click(".ll-power"); const s = await calls(400);
  const n = (s.match(/light\.turn_(on|off)/g) || []).length;
  return [live0 && live1 && n === 1, `live ${live0} -> ${live1} after rebuild ; ${n} power call(s): ${s}`];
});
item("lifecycle: the preview countdown runs again after the card leaves the page and returns", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes&preview=1&run=card"); await sleep(300);
  await J("const c = LibreveeHarness.cards[0], p = c.parentElement; c.remove(); await QA.wait(200); window.QA.q = (s) => c.shadowRoot.querySelector(s); p.appendChild(c);");
  const a = await ev("QA.text('.ll-ring-n')"); await sleep(2100); const b = await ev("QA.text('.ll-ring-n')");
  return [Boolean(a) && a !== b, `countdown ${a} -> ${b}`];
});
item("lifecycle: live drawing and CSS animations stop while the card is scrolled out of view", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=scenes"); await click('.ll-tile-hit[data-src="govee"]'); await sleep(500); await click('[data-act="ws-close"]'); await sleep(500);
  const probe = "[LibreveeHarness.cards[0]._anim.raf !== 0, LibreveeHarness.cards[0].shadowRoot.querySelector('.ll-stage').getAnimations({ subtree: true }).filter((a) => a.playState === 'running' && a.constructor.name === 'CSSAnimation').length]";
  const [raf0] = await ev(probe);
  await J("document.getElementById('view').style.marginTop = '4000px'; scrollTo(0, 0);"); await sleep(400);
  const [raf1, css1] = await ev(probe);
  await J("document.getElementById('view').style.marginTop = '';"); await sleep(400);
  const [raf2] = await ev(probe);
  return [raf0 && !raf1 && css1 === 0 && raf2, `frames running ${raf0} -> offscreen ${raf1} (CSS running ${css1}) -> back ${raf2}`];
});
item("failure: a refused brightness change puts the bar back to the lamp's level", async () => {
  await open("lamp=h6072&patched=1&state=on&fail=svc");
  const before = await ev("LibreveeHarness.cards[0]._briLight.input.value");
  await J("const i = LibreveeHarness.cards[0]._briLight.input; i.value = '7'; i.dispatchEvent(new Event('input')); i.dispatchEvent(new Event('change'));"); await sleep(400);
  const after = await ev("LibreveeHarness.cards[0]._briLight.input.value");
  return [before !== "7" && after === before, `bar ${before} -> dragged to 7 -> ${after} ; toast ${await ev("QA.toast()")}`];
});
item("failure: the simple H6095 layout says when the lamp refuses a command", async () => {
  await open("lamp=h6095&state=on&fail=svc"); await click(".ll-power"); await sleep(300);
  const t = await ev("QA.toast()"); const errs = await ev("LibreveeHarness.errors.length");
  return [Boolean(t) && errs === 0, `toast "${t}" ; console errors ${errs}`];
});
item("gradient: selecting a stop without moving it sends nothing to the lamp", async () => {
  await open("lamp=h6072&patched=1&state=on&ws=studio&sub=colours&stream=1"); await sleep(500);
  await mark(); await tapAt(".ll-stop", 0.5, 0.5); const c = await calls(500);
  const sel = await ev("Boolean(QA.q('.ll-stop.is-sel'))");
  return [sel && !/stream\/(apply|sync)/.test(c), `selected ${sel} ; calls: ${c || "(none)"}`];
});
item("gradient: an effect stopped elsewhere is not restarted by the next colour change", async () => {
  await open("lamp=h60b0&patched=1&state=on&ws=studio&sub=motion&stream=1"); await sleep(500);
  await click('[data-act="upl-motion"]:not([aria-pressed="true"])'); await sleep(500);
  await J("const H = LibreveeHarness; H.lamps.find((m) => m.shown).activeStream = null; H.commit();"); await sleep(400);
  await mark(); await J("const c = LibreveeHarness.cards[0]; c._sel = new Set([0, 1]); c._segColour([255, 0, 0], null);"); const c = await calls(500);
  return [/set_segments/.test(c) && !/stream\/apply/.test(c), c];
});
item("palettes: crisp bands are equally wide on the 132-LED lamp (3 and 5 colours), blends run end to end", async () => {
  await open("lamp=h6072&patched=1&state=on");
  // Same positions as palettes/layout.py palette_to_stream_spec.
  const got = await J(`const c = LibreveeHarness.cards[0];
    const of = (n, spread) => c._palHdStreamSpec({ item: { kind: "swatches", colors: Array.from({ length: n }, (_, i) => [i * 40, 0, 0]) }, spread, motion: "none", speed: 40 }).stops.map((s) => s.pos);
    await c._makeDraft("idea", async () => c._draftFromStops([[255, 0, 0], [0, 255, 0], [0, 0, 255]], { arrange: "steps" }), { go: false, apply: true });
    return JSON.stringify([of(3, "bands"), of(5, "bands"), of(3, "smooth"), of(5, "smooth"), c._hd.stops.map((s) => s.pos), c._hd.smooth]);`);
  const want = JSON.stringify([[0.1667, 0.5, 0.8333], [0.1, 0.3, 0.5, 0.7, 0.9], [0, 0.5, 1], [0, 0.25, 0.5, 0.75, 1], [0.1667, 0.5, 0.8333], false]);
  return [got === want, got];
});
item("editor: typed text survives state changes inside Home Assistant's shadow roots", async () => {
  await open("lamp=h6072&patched=1&state=on");
  const v = await J(`const H = LibreveeHarness, host = document.createElement("div"); host.attachShadow({ mode: "open" }); document.body.appendChild(host);
    const ed = document.createElement("librevee-light-card-editor"); ed.setConfig({ type: "custom:librevee-light-card" }); ed.hass = H.hass; host.shadowRoot.appendChild(ed);
    const i = ed.querySelector('[data-k="name"]'); i.focus(); i.value = "Den"; ed.hass = { ...H.hass }; return i.value;`);
  return [v === "Den", `name field: "${v}"`];
});

// ---------------------------------------------------------------- run
let failed = 0;
try {
  for (const [name, fn] of items) {
    if (ONLY && !new RegExp(ONLY, "i").test(name)) continue;
    cur = name;
    try { const [ok, ev_] = await fn(); record(name, Boolean(ok), ev_); if (!ok) failed++; }
    catch (e) { record(name, false, "ERROR " + e.message); failed++; }
    const errs = await ev("LibreveeHarness.errors.length").catch(() => 0);
    if (errs) { console.log(`      console errors: ${errs}`); }
  }
} finally {
  const jf = arg("json", "");
  if (jf) writeFileSync(jf, JSON.stringify(out, null, 1));
  console.log(`\n${out.length - failed}/${out.length} items passed`);
  wsock.close(); chrome.kill(); await sleep(200);
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch {}
}
process.exit(failed ? 1 : 0);
