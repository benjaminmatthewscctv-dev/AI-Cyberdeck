# God's Eye View on the cyberdeck

[God's Eye View](https://github.com/bilawalsidhu/gods-eye-view) (MIT, by Bilawal Sidhu) is the maker-community
"intelligence console for planet Earth": a CesiumJS globe with live flights, ships, satellites, quakes, weather, cameras,
routing and an AI tool server. On the deck it is **the drive, mapped**: the Pi 5 ("cyberdeck") shows it in the MAP tab of
the cyberdeck window, the deck's GPS is the position on the globe, driving directions are spoken through the deck's own
voice, and BIMO's mind on the PC (the home LLM on the GPU) is its AI.

Upstream is cloned **untouched** and pinned (`setup.sh`, `GEV_PIN`); everything deck-specific sits beside it:

| piece | where | what |
|---|---|---|
| `setup.sh` | this folder | Node 24 under `~/.nvm`, clone + `npm ci` at the pin, `.env`, user unit `godseye.service` on 127.0.0.1:4173 |
| `vite.deck.config.mjs` | `~/godseye/` on the Pi | upstream's Vite config wrapped: `POST /api/hud-summary` goes to the mind (`DECK_MIND_URL`) instead of OpenAI |
| `godseye.env` | `~/godseye/`, copied to `~/gods-eye-view/.env` | `HOST/PORT`, `GEV_EMBED_FRAME_ANCESTORS` (the window may frame it), `DECK_MIND_URL`, optional upstream keys |
| `pi/cyberdeck/nav.py` | the cyberdeck app | `GevClient` (`/api/geocode`, `/api/route` with steps, `/mcp` tools) and `Nav` (turn-by-turn, re-routing, arrival, the view the globe shows) |
| MAP tab | `pi/cyberdeck/front.html` | frames `http://127.0.0.1:4173/?embed=1` and posts `gev:view` messages (upstream's documented embed API, `src/app/embed.js`) |
| NAV page + buttons | `pi/cyberdeck/cyberdeck.yaml` | the same next-turn / ETA tiles on the window and on cyberbuff; `nav:repeat`, `nav:stop`, `nav:home` |

## How the pieces talk

```
cyberbuff (GIGA, USB)  <- NAV page tiles, "NAV turn left..." status line, spoken turns on the Pi speaker
cyberdeck window :8130  MAP tab --iframe--> God's Eye View :4173 (?embed=1)   <- postMessage gev:view {camera, annotations, layers}
cyberdeck.py  /gev/view   chase camera behind the deck, pin "cyberdeck", pin destination, route annotation (the globe draws it street-following)
              /nav/go {to | lat,lon}  /nav/stop  /nav      GET /gev/tools  POST /gev/tool {name, arguments}
nav.py        GPS (deck hub's u-blox, else cyberbuff's) -> nearest point on the OSRM route -> next maneuver, distance, ETA,
              announcements at ~1 mi (fast roads), ~10 s out, and at the turn; off route > 60 m for 12 s -> re-route; < 35 m -> arrived
the mind      ASK AI sends the globe's MCP tools (tools/list) + navigate_to / stop_navigation / where_am_i as OpenAI `tools`;
(PC, :8121)   the mind answers with tool_calls, the deck runs them (the MCP server answers loopback only) and continues;
              a show_in_gods_eye_view answer is applied to the MAP tab (its `view`).
HUD caption   the globe's five-word HUD summary -> the mind (vite.deck.config.mjs); upstream's voice console stays OpenAI Realtime
              (WebRTC, no base URL to redirect) - the deck's voice path is the voice of the map.
```

## Install on the Pi (no sudo)

```bash
bash ~/deck-stage/flash.sh godseye      # or: bash ~/deck-stage/godseye/setup.sh
bash ~/deck-stage/flash.sh cyberdeck    # the app + window with the MAP tab and nav.py
```

Then on the window: MAP tab, type a destination (address, place, or `lat,lon`), GO. Or ask the deck: *"take me to the
Huntsville airport"*, *"where am I"*, *"show Huntsville with flights"*, *"what's the weather here"*.

Keyless by default (OSM/Esri 2D basemap, OSRM routing on the FOSSGIS servers, Photon/Nominatim geocoding, OpenSky, USGS).
Keys in `~/godseye/godseye.env` (then `bash setup.sh` again) turn on photoreal 3D tiles (Cesium ion), Google Places search,
ships (AISstream), fires (FIRMS) and traffic (TomTom).

## Known limits

- The Pi 5 renders the globe in software-assisted WebGL: keep the window small or the layers few; `NODE_OPTIONS` caps Vite's
  memory in the unit.
- A view post (every 3 s while driving) is a 2 s camera flight plus a redraw of the pins and route; the FOLLOW button frees
  the camera for looking around.
- The route annotation is drawn by the globe from the route's **start** to the destination (not from the moving deck), so
  the globe's OSRM cache holds; after a re-route the start moves to where the deck was.
- No GPS fix: the MAP tab shows the destination from above and the NAV page says *waiting for GPS*.
- Upstream moves fast; bump `GEV_PIN` deliberately and re-check the embed API (`src/app/embed.js`), `/api/route` and `/mcp`.
