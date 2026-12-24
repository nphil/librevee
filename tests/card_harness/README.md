# Card harness

Renders the real `librevee-light-card.js` in a browser against a mocked Home Assistant (`mock-hass.js`). It never talks to a lamp, Home Assistant or the network: services and `librevee/*` WebSocket commands are answered from in-memory demo lamps ("Demo Lyra" H6072, "Demo Uplighter" H60B0, "Demo Star Projector" H6095).

Serve the repo root on loopback and open the page:

    python3 -m http.server 8765 --bind 127.0.0.1
    http://127.0.0.1:8765/tests/card_harness/index.html?lamp=h60b0&patched=1&state=on&theme=dark&ws=studio&sub=colours

URL parameters (all optional):

| Parameter | Values | Effect |
|---|---|---|
| `lamp` | `h6072`, `h60b0` (default), `h6095`, `both` | which demo lamp(s) |
| `patched` | `1` (default), `0` | custom controller firmware on or off |
| `state` | `on`, `off`, `unavailable` | lamp state |
| `theme` | `dark`, `light` | Home Assistant theme variables |
| `w` | card width in px (e.g. `640`, `760`, `1000`) | lets a card be wider than the 500 px a sections column gives it; a width of at least 620 px shows the two-column card |
| `adjust` | `1` | opens the inline Adjust panel; `target=ripple|side|bottom|all` also picks the target |
| `ws` | `scenes`, `studio` (or `create`), `music`, `settings` | opens that workspace through the dock button |
| `sub` | `ideas`, `colours`, `motion`, `rooms` | Create sub-tab |
| `src` | `govee`, `looks`, `palettes` | Scenes source |
| `chip` | e.g. `c:Life` | selects a Scenes filter chip |
| `preview` | `1` | sets the Scenes switch to Preview; `run=ws|card` also starts a preview from the first tile (`card` closes the workspace so the bar sits on the card) |
| `row` | `wake`, `sleep`, `eye`, `budget`, `remote`, `about` | opens that Settings row |
| `long` | `1` | long lamp name and a long scene name |
| `fail` | `svc`, `ws`, `both` | every service call and/or WebSocket command rejects (`LibreveeHarness.fail.svc/ws` can be flipped at runtime) |
| `rm` | `1` | reduced motion (JS side; `capture.mjs` also emulates the CSS media query) |
| `stream` | `1` | start with an active 132-LED/3-zone stream |
| `live` | `1` | the mic meter moves (10 messages a second over its subscription) |
| `admin`, `log` | `0` | non-admin user; hide the mock call log (bottom right, every service call and WS command lands there) |
| `tab` | `light|scenes|studio|music` | old name for `ws`, still accepted |

After render `document.body.dataset.cardHeights` holds each card's height in px, `dataset.ready="1"` marks the end of setup, `LibreveeHarness.metrics()` returns height, width, visible controls, `overflowX`, workspace size and controls under 36 px per card, `LibreveeHarness.log` is the call log and `LibreveeHarness.errors` lists uncaught errors and `console.error` calls.

## Screenshots and metrics

Node 22+, system Chromium, no packages:

    node tests/card_harness/capture.mjs --out captures/card-review/<name> --review            # the whole matrix + metrics.json
    node tests/card_harness/capture.mjs --out DIR --review --only "h60b0-wide"                 # a subset (metrics.json then holds only that subset)
    node tests/card_harness/capture.mjs --out DIR --name one --width 390 --height 844 --query "lamp=h6072&ws=music"

Card shots are as tall as the page (capped at 6000 px); workspace shots keep a fixed viewport.

## Smoke pass

`qa.mjs` is the card's smoke check. It drives every feature through the card's own controls (real clicks, keyboard events and pointer drags over the DevTools protocol) and prints, per item, the service or WebSocket call the mock logged and the DOM state reached:

    node tests/card_harness/qa.mjs [--only regex] [--json out.json]

It covers: power, brightness bar (keyboard), zone chips and their toast, white and colour swatches, Adjust, scenes rail and All scenes, the dock, Escape / Back / Done closing a workspace and returning focus, scene Play and Preview, the preview bar (workspace, card, above a sheet), toasts on every surface, My looks (play, preview, edit, replace, rename, delete), palettes (try, save), Create draft (save, try another, undo), Uplighter layers and ring zoom (enter, exit, browser Back), segment colours, the Lyra gradient bar (add, drag, remove stop), motion, sync rooms (start, stop), Music (toggle, style, hardware mic), Settings (wake, sleep, eye care, power budget, remote and about), a rejected service call and a rejected WebSocket command (toast and rollback), and keyboard-only use (Tab order, Space / Enter, focus inside the dialog). The exit code is 1 when an item fails.

## Heater card

`heater.html` + `mock-heater.js` mount `librevee-heater-card` against a mock Space heater (loopback only, no real device). Query parameters:

- `heater=esphome|stock` firmware flavour, `link=1|0` thermostat link (`input_select` mode, `input_number` target, "on today" sensor), `runmode=Auto|On|Off`, `level=low|medium|high|auto`, `room=none` (start with no room sensor)
- `state=heating|idle|off|fan|cooldown|fault|unavailable|limit`, `fault=overheat|tip|sensor|guard|inhibited|shutdown24|offline`, `limit=<hours>`
- `theme=glass|light|dark|contrast`, `finish=white|black`, `w=<card px>`, `long=1` (long names), `tiles=1..4`, `rm=1`, `stale=1`
- `sheet=night|timer|gear` opens a sheet, `nl=on|off`, `timer=<min>`, `fail=svc|ws|both`, `log=0`, `editor=1` (also mounts the visual editor)

    node tests/card_harness/capture.mjs --out captures/card-review/<name> --review --card heater   # the heater matrix (states, widths, themes, sheets)
    node tests/card_harness/qa-heater.mjs [--only regex] [--json out.json]                          # drives every control; also measures heights, overflow, reduced motion and contrast from real pixels (QA_DEBUG=1 prints failing edges)
