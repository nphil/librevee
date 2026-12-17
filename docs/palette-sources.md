# Free online palette and effect sources for the Explore "Community" slot

Research date: **2026-12-14**. Scope: free libraries of colour palettes, gradients, themes and light effects that Librevee can browse and download for the two floor lamps (H6072 and H60B0), instead of Govee's own community. Pattern followed: the Sources table in the PixelClock gallery contract (API, sorts, licence, how an item is adapted).

All requests below were real unauthenticated `GET`/`POST`s from the Cody server with a plain `User-Agent: librevee-research/0.1`. No accounts, no keys, no bypassing of bot protection. Licence notes are a reading of public terms, not legal advice.

## Status (what is built)

v1 is in `custom_components/librevee/palettes/`: sources `wled` (downloaded, kept 7 days in `.storage/librevee.palettes`, serves the old list if a refresh fails), `colorhunt` (backend POST feed, cached 1 h per sort/tag/page, one request at a time and at least one second apart, at most 25 pages, marked `experimental`, tags limited to the list in `sources.py`) and `lifx` (24 themes bundled in `lifx.json`, MIT, attribution in each item). A failing source answers `source_unavailable`; the others keep working. Nothing is fetched by the browser.

WebSocket commands:

- `librevee/palettes/search` `{source, sort?, query?, tag?, page?}` returns `{items: [{id, title, colors: [hex], stops?: [{pos, hex}], tags, source, attribution}], has_more, experimental?}`, 40 per page (`page` counts from 0). Sorts: `wled` name, class, author; `colorhunt` popular, popular_month, popular_year, new; `lifx` name, featured. `tag` is a WLED class or a Color Hunt tag; `query` matches title/author (WLED, LIFX; ignored by Color Hunt). Color Hunt items also carry `likes` and `added`.
- `librevee/palettes/apply` accepts a lamp, colours or stops, layout and optional motion. Static palettes use bands or a smooth gradient across the bar or closed ring. Native flow, breathe, twinkle, chase and step use Librevee's own [effect encoder](ai-effects.md); the feed provides the colours, not executable animations. The result includes a preview, a report and an undo token for `librevee/ai/revert`. See [hardware verification limits](lamps.md#verified-and-unverified).

Not built: the Hue-style scenes (v2), the bundled cpt-city set and FastLED palettes, Colormind. The sections below are research and proposals, not a list of enabled sources.

## 1. Result in one paragraph

There is **no free online library of portable animated light-effect definitions** (Govee, Hue, Nanoleaf, Twinkly and LIFX keep theirs in the cloud behind an account; xLights and OpenRGB share code, not data). What does exist is large, free and easy to fetch: **gradient and palette libraries**. Combined with our own small set of motions (the `flow`, `chase`, `breathe`, `twinkle`, `fade_cycle`, `flicker` vocabulary already in [`ai-effects.md`](ai-effects.md) section 5), **every gradient becomes an animation** (shift where each segment samples the gradient over time), which is exactly how WLED and Nanoleaf make "animated palettes". So the plan is *palette libraries x our motion set*, with WLED/Hyperion/Nanoleaf used as the **vocabulary** for which motions to build, never as code to copy.

## 2. Recommendation for v1

| # | Source | Why | Delivery |
| --- | --- | --- | --- |
| **1** | **WLED palette set** (739 hand-picked cpt-city gradients as JSON + the 73 built-in WLED palette names) | Real multi-stop gradients, named, authored, tagged (`colorful`, `gradient`, `monochrome`, `pastel`, `striped`, `thematic`), made for LED strips, so they map straight onto 8 segments and animate well as `flow`. One 241 KB JSON, no login, still maintained by the WLED project. | **Fetch** at runtime (cache 7 days). Bundle only the permissively licensed subset (section 6). |
| **2** | **Color Hunt** (popular and new 4-colour palettes) | The best "popular / new" browse experience of anything free; 40 per page, tags (neon, sunset, night, pastel...), all-time/year/month popularity. Closest match to the PixelClock gallery feel. Site states: "Each palette is a public property and not owned by a specific creator, nor by Color Hunt." | **Fetch** only, from the integration backend, cached 1 h, 1 request/second. Unofficial endpoint, so it must degrade quietly. |
| **3** | **LIFX themes** (24 named mood palettes: Autumn, Peaceful, Halloween, Holly...) | Tiny (1.5 KB), curated, MIT repo, 3-7 colours each, matches the "Themes" dimension in `ai-effects.md`. | **Bundle** (with attribution). |

Next (v1.5/v2): Hue-style scene gallery data (146 scenes in 23 categories, Apache-2.0 repo), a build-time curated bundle of public-domain / CC0 / MIT scientific colormaps from cpt-city, Colormind for a "complete my palette" button. Skip: Lospec (terms forbid scraping, official API needs a key), ColourLovers (blocked, non-commercial licence), LedFx (GPL).

## 3. Ranked table (all candidates)

"Live" = tested with a real request on 2026-12-14.

| Rank | Source | Offers | Format / access (no login) | Sorts | Size | Licence / terms (short) | Live | Fit to lamps |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | **WLED palettes**: [`cpt_city_selection.json`](https://wled.github.io/wled-web-tools/cpt_city_selection.json) plus [`palettes.cpp`](https://github.com/wled/WLED/blob/main/wled00/palettes.cpp) | 739 gradients (avg 8.2 stops, max 16) with name, author, class; 73 built-in palette names (ids 0-72: 6 colour-based/virtual, 7 FastLED, 60 gradient) | Static JSON over HTTPS; C arrays in the repo | none native (name, class, author) | 241 KB; 26 KB | WLED code EUPL-1.2 (v0.14 and older MIT). Data comes from cpt-city authors, mostly "Free to use": use yes, redistribution no. FastLED palettes MIT. | yes (200) | **Excellent** (gradient to 8 segments; flow animation) |
| 2 | **Color Hunt** | 4-colour designer palettes, all-time popular down to new | Undocumented site feed `POST /php/feed.php` | popular (month/year/all time), new, tags | 40 per page | "Public property", terms page not machine-readable; unofficial endpoint | yes (200) | Good (4 swatches to bands or gradient) |
| 3 | **LIFX themes** ([wborn/lifx-themes](https://github.com/wborn/lifx-themes)) | 24 named themes, 3-7 colours | JSON in repo | curated | 1.5 KB | Repo MIT; underlying themes are LIFX content (colour lists only) | yes (200) | Good |
| 4 | **Hue-style scene gallery** ([Hypfer/hass-scene_presets](https://github.com/Hypfer/hass-scene_presets) `presets.json`) | 146 scenes, 23 categories (Cozy, Party vibes, Serenity...), 133 have 5 colours, as CIE xy + brightness | JSON in repo | by category | 85 KB | Repo Apache-2.0; scene names and colours are Philips Hue gallery contents (clean-room transcription) | yes (200) | Good (v2; names are trademark-adjacent, fetch rather than bundle) |
| 5 | **cpt-city** ([site](https://phillips.shef.ac.uk/pub/cpt-city/), [repo](https://gitlab.com/jjg/cpt-city)) | Thousands of gradients in 100+ collections | Per-scheme download (CSS gradient, GIMP, SVG...), no list API; bulk via GitLab repo | rank history on page only | big | **Per collection**: public domain, CC0, MIT, Apache, GPL, CC BY-SA, "Free to use" (no redistribution) | yes (200) | Excellent as raw material; use for a build-time curated bundle |
| 6 | **uiGradients** / **webgradients** | 382 + 180 web gradients (mostly 2 stops) | Raw JSON in GitHub repos | none | 32 KB | Repos MIT | yes (200) | Low-medium (screen-style 2-stop gradients; fine as filler) |
| 7 | **Nanoleaf Open API motion appendix** | 15 documented motions with options (`transTime`, `delayTime`, `loop`, direction, `nColorsPerFrame`, `blockSize`) | Public docs, no data | n/a | n/a | Docs | yes (200) | **Vocabulary only**: the palette x motion model to copy |
| 8 | **Hyperion effects** ([hyperion.ng/effects](https://github.com/hyperion-project/hyperion.ng/tree/master/effects)) | 42 effect JSONs (name, script, args): Knight rider, Breath, Candle, Fire, Rainbow swirl, Mood blobs, Sea waves, Police... | JSON + Python scripts | none | small | MIT | yes (200) | Motion ideas; logic must be re-implemented |
| 9 | **WLED effect list** (`FX.cpp` metadata strings) | 220 effect names with parameter labels, e.g. `Blink@!,Duty cycle;!,!;!;01` | C++ source | none | 505 KB source | EUPL-1.2 code | yes (200) | Vocabulary only; about 165 declare 1-D support |
| 10 | **Colormind** | Generates/completes 5-colour palettes; models `default`, `ui`, `flame_photography`, `lego_movie`, `city_photography`, `makoto_shinkai` | `GET /list/`, `POST /api/` | n/a (generator) | tiny | Terms not found; treat as personal-use | yes (200) | "Surprise me" / lock-and-complete |
| 11 | **Huemint** | Generator with creativity control | `POST /color` | n/a | tiny | Terms not reviewed | partial (200 with an input error) | v2 at most |
| 12 | **Lospec** palette list | 1,900+ pixel-art palettes (per colour-count filter), likes, downloads | Official API v1 needs a key; site list endpoint undocumented; single palette `.json` documented | downloads, newest, alphabetical, default | 39 KB per page of 10 | Terms forbid "spider, crawl, or scrape"; palettes have no stated licence | yes (200) | Poor (pixel-art palettes, 16-64 colours) |
| 13 | **ColourLovers** | Palettes/patterns, once the big one | API documented (`/api/palettes/top`, `new`) | top, new, random | n/a | **CC BY-NC-SA 3.0** (non-commercial, share-alike; not compatible with MIT bundling) | **403 Cloudflare challenge** on 2 requests | Blocked |
| 14 | **LedFx** gradients and presets | 14 built-in gradients, effect presets | Python source | n/a | tiny | **GPL-3.0** | yes | Do not bundle (MIT project) |
| 15 | **Coolors, Adobe Color, color-hex, Paletton, Pantone** | Big palette sites | No public API found; color-hex returned **403** (Cloudflare) | n/a | n/a | Site terms, no download grant | partial | Skip |
| 16 | **Twinkly, xLights, OpenRGB Effects, Pixelblaze, Glimmer** | Effect sharing | Account/cloud (Twinkly), sequence files (xLights, GPL-3.0), plugin code (OpenRGB), forum code (Pixelblaze), JS modules ([FruitieX/glimmer](https://github.com/FruitieX/glimmer), MIT, tiny) | n/a | n/a | Mixed | not tested in depth | No portable data |
| n/a | nice-color-palettes (npm, MIT) | Top 100/200/500 palettes | JSON | by rank | small | Data is derived from ColourLovers (NC-SA), so the MIT label does not clear it | n/a | Avoid |

## 4. Tested requests (copy-paste)

### 4.1 WLED cpt-city selection (rank 1)

```
GET https://wled.github.io/wled-web-tools/cpt_city_selection.json
-> 200 application/json; charset=utf-8, 241607 bytes
(the integration reads the body in chunks up to a 2 MB cap; one network read is not enough for it)
```

Shape: a JSON array of 739 objects.

```json
{"name":"trove","author":"Restless Concepts",
 "colors":[0,"51574a",24,"6cb88c",39,"948f6e", ... ,255,"9abf88"],
 "class":"colorful"}
```

`colors` alternates **position 0-255, hex without #**. Classes: gradient 368, striped 94, thematic 83, colorful 76, pastel 65, monochrome 53. Authors: Peggy Jentoft 230, David Gowers 145, Michele Albert 138, Ingerlise 87, Hult 62, Restless Concepts 59, Loadboy Ltd 9, a handful of others. This is the same file WLED's own web UI downloads for its palette editor ([`wled00/data/cpal`, `index.js` line ~591](https://github.com/wled/WLED/blob/main/wled00/data/index.js)). The repo [wled/wled-web-tools](https://github.com/wled/wled-web-tools) has no licence file; provenance is cpt-city (section 5).

Built-in palettes (names and data):

```
GET https://raw.githubusercontent.com/wled/WLED/main/wled00/palettes.cpp   -> 200, 26021 bytes
GET https://raw.githubusercontent.com/wled/WLED/main/wled00/FX_fcn.cpp     -> 200 (JSON_palette_names, 73 names)
```

Gradient palettes are `uint8_t` arrays of `pos, r, g, b` rows (pos 0-255). The header says the cpt-city ones are gamma-adjusted for WLED (gammas 1.182, 1.0, 1.136) and the FastLED ones carry an inverse gamma of 2.2, so **do not reuse WLED's numbers if you want original colours**; take the original from cpt-city or FastLED. Custom WLED palettes (Tiamat, April Night, Orangery, C9, Sakura, Aurora, Atlantica...) are WLED-authored.

### 4.2 Color Hunt (rank 2)

```
POST https://colorhunt.co/php/feed.php
Content-Type: application/x-www-form-urlencoded
step=0&sort=popular&tags=&timeframe=9999
-> 200, 40 items
[{"code":"222831393e4600adb5eeeeee","likes":"74087","date":"11 years"},
 {"code":"e3fdfdcbf1f5a6e3e971c9ce","likes":"48381","date":"10 years"}, ...]
```

- `code` = **four 6-digit hex colours concatenated** (`222831`, `393e46`, `00adb5`, `eeeeee`). The code is the stable id.
- `likes` is a string; `date` is a relative string ("2 hours", "Yesterday", "4 days", "1 month", "11 years"), so there is no exact created time.
- `sort=new` returned the newest first (`"date":"2 hours"` at the top). `sort=popular` with `timeframe=30`, `365` and `9999` all returned 200 with different orderings (I read 30 as month, 365 as year, 9999 as all time; the site's own tabs are Month, Year, All time). The site also has a Random tab; I did not test it through the feed.
- `tags=neon` (also pastel, vintage, retro, gold, dark, warm, cold, summer, fall, winter, spring, nature, night, space, rainbow, gradient, sunset, sky, sea, christmas, halloween...) filters. `step=1` returns the next 40.
- Terms: `robots.txt` disallows only `/c/*`, `/create`, `/likes`, `/blog*`, `/tab*`; the feed path is not listed. The [About page](https://colorhunt.co/about) says palettes are public property. The Terms of Service page is rendered by script and I could not read it from a plain fetch, so **review it before shipping**. It is an undocumented endpoint and can change without notice.

### 4.3 LIFX themes (rank 3)

```
GET https://raw.githubusercontent.com/wborn/lifx-themes/master/json/lifx-themes-hex.min.json -> 200, 1569 bytes
{"Autumn":["#804200","#4f8000","#806800","#807b00"],"Blissful":["#d1abcf","#495187", ...], ...}
```

24 themes. Same folder has `-hsbk`, `-rgb` and `-hex-hsbk-rgb` variants. Repo licence MIT (last push 2021, so it is frozen; fine for a bundle).

### 4.4 Hue-style scene gallery (rank 4)

```
GET https://raw.githubusercontent.com/Hypfer/hass-scene_presets/master/custom_components/scene_presets/presets.json
-> 200, 84545 bytes
{"categories":[{"id":"...","name":"Defaults"}, ... 23 total],
 "presets":[{"id":"e03267e7-...","categoryId":"aa328226-...","name":"Rest","bri":90,"lights":[{"x":0.561,"y":0.4042}]}, ... 146 total]}
```

133 of 146 presets list 5 lights (a 5-colour palette); 9 list one. Colours are CIE 1931 `x,y` plus a 0-254 brightness. The repo also ships 146 scene JPEGs (Philips artwork): **do not use them**. Origin story: [clean-room transcription of the Hue app gallery](https://gist.github.com/Hypfer/a0a8b5b9429831a7306ec4300077eaaa) (2023-09-28).

### 4.5 cpt-city (rank 5)

```
GET https://phillips.shef.ac.uk/pub/cpt-city/                        -> 200 (Rails app, replaces the old static site)
GET http://seaviewsensing.com/pub/cpt-city/...                       -> redirects to the home page above (old deep links no longer work)
GET https://phillips.shef.ac.uk/pub/cpt-city/ds/rgi/rgi_15           -> 200 HTML; lists formats c3g cpt ggr gpf inc map pg psp qgs sao svg
GET https://phillips.shef.ac.uk/pub/cpt-city/resource/schemes/1877742 -> 200 text/plain, filename rgi_15.c3g (CSS gradient)
GET https://phillips.shef.ac.uk/pub/cpt-city/ds/rgi/rgi_15.json      -> 500 (no JSON API)
GET https://phillips.shef.ac.uk/pub/cpt-city/ds/rgi/copying          -> 200 HTML: "Free to use, link requested"
```

A downloaded `.c3g` file begins with a comment block (author, copyright, year, url) then `linear-gradient(0deg, rgb(54, 14, 111) 0.000%, rgb(142, 24, 86) 12.500%, ...)`. For bulk work use the GitLab source instead of scraping HTML: `https://gitlab.com/api/v4/projects/65859057` (`jjg/cpt-city`, 200). Every collection has `src/0/<collection>/COPYING.yaml` with `licence.informal`. GitLab's unauthenticated API returned **429 after about 60 quick requests**, so clone the repo once instead of calling the API in a loop.

Collection licences I read (`licence.informal`), to choose a bundle:

| Licence | Collections (code) |
| --- | --- |
| Public domain | `dca`, `gery`, `imagej`, `km`; `dg` (Dave Green, citation requested) |
| CC0 | `kmo`, `mpl` (matplotlib, attribution requested) |
| MIT | `cmocean`, `fc`, `h5` |
| BSD-like / Apache-style | `cividis`, `gist`, `cb` (ColorBrewer) |
| CC BY 3.0 / 4.0 | `bhw`, `gacruxa`, `hj` |
| CC BY-SA | `fvl`, `gps`, `heine` |
| GPL (v2 or unversioned) | `ds9`, `fme`, `ggr`, `gmt`, `grass`, `kst`, `mby`, `nd` |
| "Free to use" (use yes, **redistribution no**) | `cl`, `cw`, `ds`, `em`, `erj`, `hult`, `ing`, `jmn`, `lb`, `ma`, `mjf`, `pj` (checked `pj/classic`), `rc` |
| Credit/attribution wording | `arendal`, `es`, `fg`, `jm`, `fractint` (excludes fractal programs) |

The checks for the remaining collections hit the rate limit; read each collection's `COPYING.yaml` before including it. The site's [copyright note](https://phillips.shef.ac.uk/pub/cpt-city/notes/copyright) says gradients are free to download and use, but **"Free use does not include the further distribution of the gradients, modified or unmodified"** unless the licence permits it.

### 4.6 Lospec (rank 12, not recommended)

```
GET https://lospec.com/palette-list/pico-8.json -> 200 {"name":"PICO-8","author":"","colors":["000000","1D2B53", ...]}   (documented, single palette)
GET https://lospec.com/palette-list/load?colorNumberFilterType=any&colorNumber=8&page=0&tag=&sortingType=downloads
  -> 200 {"palettes":[10 items],"totalCount":1906}   (undocumented, the website's own call)
     item fields: slug, title, colors/colorsArray, downloads ("87,687" string), likes, tags, user, publishedAt, numberOfColors
GET same URL with only page=0&sortingType=downloads -> 500 (all parameters required)
Valid sortingType values (from the page): default, downloads, newest, alphabetical
GET https://api.lospec.com/docs/openapi.json -> 200; every route requires "Authorization: Bearer <key>" (free key needs a Lospec account)
```

Terms of Service (clause on prohibited use) forbid to "spider, crawl, or scrape". The documented use is one palette by slug. Pixel-art palettes also fit lamps badly (dark and muted, 16-64 colours). Only worth a "paste a Lospec slug" box, if at all.

### 4.7 Generators

```
GET  http://colormind.io/list/   -> 200 {"result":["ui","default","flame_photography","lego_movie","city_photography","makoto_shinkai"]}
POST http://colormind.io/api/ {"model":"default","input":["N","N","N","N","N"]}
     -> 200 {"result":[[23,30,28],[99,140,104],[188,168,138],[172,146,85],[46,19,17]]}
     (an input entry may be an [r,g,b] list to lock that slot)
GET  https://api.huemint.com/color  -> 405 (POST only; a request with a wrong adjacency array returned 200 with the text
     "adjacency matrix must be a flat array of length 25", so the shape is n x n for n colours)
```

Colormind is plain `http`. Use only from the backend, for an optional "complete my palette" button.

### 4.8 Other checks

```
GET https://www.colourlovers.com/api/palettes/top?format=json&numResults=2         -> 403 text/html "Attention Required! | Cloudflare"
GET https://www.colourlovers.com/api/palettes?format=json&numResults=2&orderCol=dateCreated&sortBy=DESC -> 403
GET https://www.color-hex.com/color-palettes/  -> 403 ("Just a moment...")
GET https://raw.githubusercontent.com/ghosh/uiGradients/master/gradients.json -> 200, 32495 bytes, 382 gradients (337 have 2 stops)
     [{"name":"Omolon","colors":["#091E3A","#2F80ED","#2D9EE0"]}, ...]
GET https://raw.githubusercontent.com/itmeo/webgradients/master/gradients.json -> 200, 180 gradients, objects with name, deg, gradient:[{color,pos}]
GET https://raw.githubusercontent.com/hyperion-project/hyperion.ng/master/effects/rainbow-swirl.json -> 200
     {"name":"Rainbow swirl","script":"swirl.py","args":{"rotation-time":20.0,"center_x":0.5,"reverse":false,...}}
```

ColourLovers' documentation (when it could be read via search) names the licence **Attribution-Noncommercial-Share Alike 3.0**, which an MIT project cannot bundle, and the API is behind a Cloudflare challenge from our server. Do not try to get round it.

## 5. Licence notes that decide bundle vs fetch

- **Librevee is MIT.** Anything GPL (LedFx, GIMP `ggr`, GMT, DS9, `nd`), share-alike (CC BY-SA, ColourLovers NC-SA) or "no redistribution" ("Free to use" cpt-city collections) must not be copied into the repo. **Runtime fetch into the user's own Home Assistant is a download by that user**, which "Free to use" and the cpt-city copyright note allow; it is not redistribution by us.
- **WLED** current `main` and v0.15+ are **EUPL-1.2**; **v0.14.0 and older are MIT** (checked the `LICENSE` file at tags v0.14.0, v0.15.0, v0.15.3). WLED's gradient numbers are gamma-adjusted derivatives, so the clean route is: FastLED palettes from [FastLED](https://github.com/FastLED/FastLED) (MIT) and cpt-city palettes from cpt-city with their per-collection licence. Treat the WLED-authored ones (Tiamat, April Night, Orange and Teal, Orangery, C9, Sakura, Aurora, Atlantica) as "re-create our own".
- **Never port WLED effect code** (EUPL copyleft); write our own motions from the descriptions. Effect *names* and parameter labels are fine vocabulary.
- **Attribution travels with the item.** Each normalised palette carries `source`, `author`, `licence`, `url`; the card shows "Peggy Jentoft, cpt-city, free to use" in the detail sheet, and the repo keeps a `NOTICE`-style attribution file for the bundled sets.
- **Hue scene data** is a transcription of Philips' gallery. Names (Cozy, Party vibes) are descriptive, but the artwork is not ours: fetch the JSON on demand, never ship the JPEGs, show our own gradient thumbnails.

## 6. What to bundle offline, what to fetch

**Bundle (under about 60 KB, works with no internet):**

1. LIFX themes (24, 1.5 KB) with MIT attribution.
2. The seven FastLED palettes (Party, Cloud, Lava, Ocean, Forest, Rainbow, Rainbow Bands), taken from FastLED itself (MIT).
3. A curated pick of **public-domain / CC0 / MIT cpt-city colormaps** (matplotlib viridis, plasma, inferno, magma; cmocean thermal, haline, solar, ice, ...; a few ColorBrewer), produced once by a dev script `tools/build_palettes.py` that reads `COPYING.yaml` and refuses any collection not on an allow-list. Output: `palettes.bundled.json`, plus `NOTICE`.
4. Our own themes (`themes.json` in `ai-effects.md` section 6.2: Christmas, Halloween, Valentine's, ...).

**Fetch (backend, cached, optional, fail-quiet):**

| Source | Cache | Politeness |
| --- | --- | --- |
| WLED `cpt_city_selection.json` | 7 days, ETag if sent | one file |
| Color Hunt feed | 1 h per (sort, timeframe, tag, step) | at most 1 request/second, descriptive `User-Agent`, cap pages per session |
| Hue-style `presets.json` (v2) | 7 days | one file |
| Colormind (v2) | none | per click |

If a fetch fails the source pill shows a quiet "unavailable, try later"; bundled sets keep working. Fetching happens in the integration (aiohttp through Home Assistant's session), **not in the browser** (CORS, and Cloudflare-fronted sites).

## 7. Gallery adapter shape (mirrors the PixelClock Sources table)

| id | Name | Access | Sorts offered | Item | Thumbnail |
| --- | --- | --- | --- | --- | --- |
| `wled` | WLED palettes | static JSON, cached | A-Z, class (6), author | gradient | CSS gradient strip from the stops, rendered in the card |
| `colorhunt` | Color Hunt | feed `POST`, paged by 40 | popular (month/year/all), new, tags | 4 swatches, `likes` | 4-colour strip |
| `lifx` | LIFX themes | bundled | curated order | 3-7 swatches | swatch strip |
| `hue` (v2) | Hue-style scenes | static JSON | category | 5 swatches + brightness | swatch strip |
| `bundled` | Librevee classics | bundled | theme, A-Z | gradient or swatches | gradient strip |

Native popularity exists only for Color Hunt (and Lospec, rejected). For WLED and LIFX the honest sorts are A-Z, class and "featured"; do not invent a popularity number. All thumbnails are drawn locally from the colours, so the gallery needs no image downloads and no image licences.

Normalised item (what the backend returns, whatever the source):

```json
{"id":"colorhunt:cb7087edbecaffd6dcfff1e4","source":"colorhunt","name":"Pink sorbet","author":null,
 "licence":"public property (Color Hunt)","url":"https://colorhunt.co/palette/cb7087edbecaffd6dcfff1e4",
 "kind":"swatches","stops":[{"pos":0.0,"hex":"#cb7087"},{"pos":0.333,"hex":"#edbeca"},{"pos":0.667,"hex":"#ffd6dc"},{"pos":1.0,"hex":"#fff1e4"}],
 "tags":["pastel"],"likes":1721,"added":"2 weeks"}
```

`kind` is `gradient` (stops are continuous, from WLED/cpt-city) or `swatches` (discrete colours, from Color Hunt/LIFX/Hue). The palette `url` follows the Color Hunt pattern `https://colorhunt.co/palette/<code>` (a request returned 200).

## 8. Adaptation plan

Targets: H6072 (8 segments, index 0 top, optional `segment_count` 1-8, RGB or 2000-9000 K); H60B0 (ripple projector RGB/white, 8-slot side ring clockwise from top, bottom light **white only**, **at most two of the three on**). See `lamps.md` and `ai-effects.md` section 4.2.

### 8.1 Gradient to 8 segments (static)

1. Normalise stops to `pos` 0-1 (WLED 0-255 divided by 255; CSS percentages divided by 100; swatches evenly spaced).
2. Sample at `t = i / (n - 1)` for `i = 0..n-1` (n = `segment_count`, 8 by default).
3. **Interpolate in OKLab**, not raw sRGB (avoids muddy midpoints between, say, magenta and teal), then convert back to sRGB.
4. Clamp to what an LED can do: floor the brightest-channel at about 3 % (same floor as `ai-effects.md`), and for very near-black stops keep the hue so a dark gradient still reads as a gradient.

Verified by running the algorithm on real data (OKLab, n = 8):

```
WLED "trove" (16 stops, 0-255)  -> #51574a #8f9673 #e4a769 #d35956 #9c4370 #673c8b #c96b95 #9abf88
```

### 8.2 Swatches to zones

For N swatches (Color Hunt 4, LIFX 3-7, Hue 5) the card offers two layouts, default chosen by N:

- **Bands** (default for N <= 4): contiguous blocks, `colour = swatch[floor(i * N / n)]`. Color Hunt `cb7087 edbeca ffd6dc fff1e4` gives `#cb7087 #cb7087 #edbeca #edbeca #ffd6dc #ffd6dc #fff1e4 #fff1e4`.
- **Smooth** (default for N >= 5): treat swatches as evenly spaced stops and use 8.1. The same palette smooth: `#cb7087 #db91a3 #e9b3c0 #f2c5cf #facfd7 #ffdadd #ffe5e1 #fff1e4`.
- Options that cost nothing: **mirror** (symmetric about the middle), **reverse**, **rotate** by k segments.
- Pastel, near-white swatches (Color Hunt has many) look washed out and cold on RGB LEDs. Offer "Boost saturation" (OKLab chroma x 1.2-1.4, off by default for gradients, on for pastel class) and show it in the preview.

### 8.3 H60B0 parts

| Part | Rule |
| --- | --- |
| Side ring (8 slots) | Sample the palette as a **closed loop**: `t = i / 8` and blend the last stop back to the first so the seam at the top disappears; palettes that are not loop-friendly are mirrored instead. |
| Ripple projector | The most chromatic swatch (highest OKLab chroma) as a solid colour, with ripple speed from the energy setting. |
| Bottom light | White only: take the warmest or lightest swatch, convert to the nearest colour temperature (clamp 2700-6500 K), low brightness. Never RGB. |
| Pair rule | Prefer ring + projector; otherwise ring + bottom, otherwise projector + bottom. Report the part that was dropped (already specified in `ai-effects.md` 5.2). |

### 8.4 Palette to animation

A gradient is already an animation:

- `flow`: at time t the segment i shows `gradient((i / n + phase(t)) mod 1)` with `phase(t) = speed x t`, closed loop on the ring, ping-pong on the bar if the gradient does not wrap. Speed 0-100 maps to a full cycle in about 60 s down to 4 s.
- `fade_cycle`: all segments show the same position, which walks along the gradient.
- `breathe`: brightness x `0.35 + 0.65 x (0.5 + 0.5 sin(2 pi t / T))`, minimum period 6 s.
- `chase`: a band of width w = 1-3 segments travels over a dim base colour.
- `twinkle`: each segment independently jumps to a random stop with random fade times (rate-limited).
- `flicker`: small random brightness and hue wobble around the stop colour (fire, candle), depth capped.

Engine order is the one already decided in `ai-effects.md`: native effect format (once decoded), then razer streaming (10-20 fps is enough for `flow` with the gradient flag; the measured Wi-Fi judder at 30-45 fps hides in slow motion), then `ptReal` stepping. The safety rules still apply: no more than three flashes per second, depth cap, night clamp. That is also why **strobe-like effects from the libraries are not imported**.

### 8.5 External effect vocabularies to our spec

| Library term | Our `motion.type` | Notes |
| --- | --- | --- |
| WLED: Palette, Colorwaves, Pride 2015, Gradient, Rainbow, Stream | `flow` | The majority use a palette. 203 of 220 effect metadata strings declare palette use. |
| WLED: Colorloop, Fade, Dynamic, Random Colors | `fade_cycle` | |
| WLED: Breathe; Nanoleaf Pulse, Melt | `breathe` | |
| WLED: Scan, Running, Theater, Saw, Comet/Meteor, Sweep; Hyperion Knight rider; Nanoleaf Racers, Bounce | `chase` (`dir`: fwd, back, alternate) | |
| WLED: Twinkle, Sparkle, Fairy, Twinklefox, Colortwinkles, Dissolve; Nanoleaf Random, Highlight | `twinkle` | |
| WLED: Fire 2012, Fire Flicker, Candle, Lava; Hyperion Candle, Fire; Nanoleaf Organic | `flicker` | Depth capped. |
| WLED: Blink, Strobe, Lightning, Police; Hyperion Police, Strobe | **not imported** | Fails the flash rule. |
| WLED 2-D matrix effects (55 of 220 are 2-D only), audio-reactive effects (about 18 carry a volume flag in their metadata), text, clock, Game of Life | **not applicable** | Our lamps are 1-D and have no live audio source in v1. |
| Nanoleaf Burst | `chase` with `dir: out` | Projector/ring only. |
| Nanoleaf Intertwine | `chase` from both ends, mirrored | |

The counts come from my keyword and flag parse of `FX.cpp` (220 `_data_FX_MODE_*` strings; `MODE_COUNT` is 223), so treat them as approximate. WLED's latest release at the time of writing is v16.0.1.

### 8.6 Sharing format

There is no portable standard to adopt. Saved results and any import/export use the **Librevee effect spec** (`ai-effects.md` section 5, `v: 1`) with `source` and `licence` added. A palette item plus a chosen motion produces a spec; nothing from WLED or Hyperion is executed.

## 9. Gaps and checks before building

1. **Read the Color Hunt Terms of Service** in a browser (page is script-rendered) and decide whether an undocumented feed is acceptable. Mitigation already designed: backend-only, cached, rate-limited, fail-quiet, no mass download or redistribution.
2. **Licences of the remaining cpt-city collections** (the rate limit stopped the check) must be read from a clone of `gitlab.com/jjg/cpt-city` before extending the bundle allow-list. David Gowers' collection (145 palettes in the WLED file) was **not** matched to a licence; treat as fetch-only.
3. WLED v16 mentions "over 100 custom palettes" and an in-UI palette editor; the format is `[pos, r, g, b, ...]` JSON (`{"palette":[0,255,33,4, 43,255,68,25, ...]}`), so exporting one of our looks as a WLED palette file is trivial if ever wanted.
4. Lamp-side limits for the animation steps (colours per stage, speed levels) still wait for `devices/effect-format.md`; the adaptation above is lamp-agnostic until then.

## 10. Source links

- WLED: [palettes.cpp](https://github.com/wled/WLED/blob/main/wled00/palettes.cpp), [palette docs](https://kno.wled.ge/features/palettes/), [wled-web-tools](https://github.com/wled/wled-web-tools), [effects and palettes list](https://github.com/wled/WLED/wiki/List-of-effects-and-palettes)
- cpt-city: [site](https://phillips.shef.ac.uk/pub/cpt-city/), [copyright note](https://phillips.shef.ac.uk/pub/cpt-city/notes/copyright), [source repo](https://gitlab.com/jjg/cpt-city)
- Color Hunt: [site](https://colorhunt.co/), [about](https://colorhunt.co/about)
- LIFX themes: [wborn/lifx-themes](https://github.com/wborn/lifx-themes)
- Hue-style scenes: [Hypfer/hass-scene_presets](https://github.com/Hypfer/hass-scene_presets), [scene list gist](https://gist.github.com/Hypfer/a0a8b5b9429831a7306ec4300077eaaa)
- Nanoleaf: [Open API](https://nanoleaf.atlassian.net/wiki/spaces/nlapid/pages/2789310530), [Motion Appendix](https://nanoleaf.atlassian.net/wiki/spaces/nlapid/pages/2298052616/Motion+Appendix)
- Hyperion: [effects folder](https://github.com/hyperion-project/hyperion.ng/tree/master/effects) (MIT)
- Lospec: [palette API note](https://lospec.com/palettes/api), [API v1 docs](https://api.lospec.com/docs/), [terms](https://lospec.com/terms-and-conditions)
- ColourLovers: [API docs](https://www.colourlovers.com/api), [terms](https://www.colourlovers.com/terms)
- Colormind: [colormind.io](http://colormind.io/); Huemint: [huemint.com](https://huemint.com/)
- uiGradients: [ghosh/uiGradients](https://github.com/ghosh/uiGradients); webgradients: [itmeo/webgradients](https://github.com/itmeo/webgradients)
- LedFx (GPL-3.0, reference only): [LedFx/LedFx](https://github.com/LedFx/LedFx)
