# God's Eye View on the cyberdeck

[God's Eye View](https://github.com/bilawalsidhu/gods-eye-view) (MIT, by Bilawal Sidhu) is the maker-community
"intelligence console for planet Earth": a CesiumJS globe with live flights, ships, satellites, quakes, weather, cameras,
routing and an AI tool server. On the deck it is **the drive, mapped**: the Pi 5 ("cyberdeck") shows it in the MAP tab of
the cyberdeck window, the deck's GPS is the position on the globe, driving directions are spoken through the deck's own
voice, and BIMO's mind on the PC (the home LLM on the GPU) is its AI.

The globe itself lives in its own fork, **[benjaminmatthewscctv-dev/gods-eye-view](https://github.com/benjaminmatthewscctv-dev/gods-eye-view)**,
branch `cyberdeck` (see its CYBERDECK.md): `main` tracks upstream untouched, `cyberdeck` adds the `deck/` wrapper and any
change that has to live inside the globe. This folder is only the pointer the staging bundle carries (`setup.sh` clones that
branch to `~/gods-eye-view` on the Pi and runs its `deck/setup.sh`). The deck's app side stays here in `pi/cyberdeck/`.

| piece | where | what |
|---|---|---|
| `setup.sh` | this folder | clones the fork's `cyberdeck` branch to `~/gods-eye-view`, then runs its `deck/setup.sh` |
| `deck/setup.sh` | the fork | Node 24 under `~/.nvm`, `npm ci`, the wrapper, user unit `godseye.service` on 127.0.0.1:4173 |
| `deck/vite.deck.config.mjs` | the fork, copied to `~/godseye/` | upstream's Vite config wrapped: `POST /api/hud-summary` goes to the mind (`DECK_MIND_URL`) instead of OpenAI |
| `deck/godseye.env` | the fork, copied to `~/godseye/` and `~/gods-eye-view/.env` | `HOST/PORT`, `GEV_EMBED_FRAME_ANCESTORS` (the window may frame it), `DECK_MIND_URL`, optional upstream keys |
| `pi/cyberdeck/nav.py` | the cyberdeck app | `GevClient` (`/api/geocode`, `/api/route` with steps, `/mcp` tools) and `Nav` (turn-by-turn, re-routing, arrival, the view the globe shows) |
| MAP tab | `pi/cyberdeck/front.html` | the globe fills the page (next turn, STOP, FOLLOW float over it; tap MAP again to hide the tab bar); posts `gev:view` messages (upstream's embed API, `src/app/embed.js`) |
| MAP SET tab | `pi/cyberdeck/front.html` | destination, camera mode, units, the globe's layers as chips (traffic flow, cameras, ALPR readers on by default; marked when a key is missing), style, map stack, key status; saved in `~/.config/cyberdeck/gev.json` via `/gev/settings`, catalog at `/gev/layers` |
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

Keyless by default (OSM/Esri 2D basemap, OSRM routing on the FOSSGIS servers, Photon/Nominatim geocoding, OpenSky, USGS, ALPR readers from OpenStreetMap). Traffic flow needs a TomTom key (free tier); the public traffic-camera feeds upstream ships cover TxDOT, Caltrans, DelDOT, NYC, Ontario, BC, NSW, London, Finland, Norway, Estonia and Calgary - not Alabama yet (ALDOT's feed could be added through `CCTV_SOURCES_JSON`).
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
- Upstream moves fast; take updates on the fork's `main` and merge into `cyberdeck` deliberately, then re-check the embed API (`src/app/embed.js`), `/api/route` and `/mcp`.
