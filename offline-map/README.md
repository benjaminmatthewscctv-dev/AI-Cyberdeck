# Offline map (the PC)

A complete street map that works with no internet: every road, building, house number, park, lake and label, plus a
search box for **addresses, places, businesses, streets, coordinates and your own waypoints**. It runs in the browser
from a small Python server on the PC (`http://127.0.0.1:8150`). Once it is set up, it makes no requests to the internet.

* **Map**: Protomaps vector tiles (OpenStreetMap data) cut to your region, drawn by MapLibre GL. Five colour schemes
  (dark, black, light, white, grayscale), zoom 0-15 kept at full detail, readable when zoomed in further.
* **Search**: an SQLite full-text index of every OpenStreetMap address, named place, point of interest and street in the
  region. Abbreviations work both ways (`1200 n main st` finds *1200 North Main Street*), `TX` and `Texas` both match, accents
  don't matter, and results near the map centre rank first. Type coordinates (`32.78, -96.80`) to jump there.
* **What's here**: click anywhere on the map for the nearest address, with a button to save it as a waypoint.
* **Waypoints**: name, notes, colour; shown on the map, listed and filterable in the panel, found by the main search too.
  GPX import and export (Garmin, OsmAnd, Gaia, etc.). They live in `data/waypoints.db`; re-importing map data never touches them.

## Set it up on the Windows PC (once, needs internet)

1. Install Python 3.9 or newer from python.org (tick *Add python.exe to PATH*).
2. Find your region's name: `py -3 offline_map.py regions texas` (any [Geofabrik](https://download.geofabrik.de) region:
   a state such as `texas` or `illinois`, a country such as `us` or `germany`, a continent, or `planet`).
3. Open a command prompt in this folder and run **`setup-windows.bat texas`** (use your own region).
   It installs pyosmium, then downloads and builds everything into `offline-map\data\`.
4. Double-click **`start-map.bat`**. The map opens in your browser.

Linux, the Pi 5 or a Mac work the same way: `python3 -m pip install osmium`, then
`python3 offline_map.py setup --region texas` and `python3 offline_map.py serve --open`.

**Space and time.** These are rough sizes at full detail (`--maxzoom 15`):

| Region | Map tiles | Download for search | Search index | Build time |
|---|---|---|---|---|
| one US state | 0.5-3 GB | 0.2-1.5 GB (deleted after) | 0.2-2 GB | minutes |
| whole US | ~25 GB | ~10 GB | ~10-15 GB | 1-3 hours |
| planet | ~120 GB | ~80 GB | very large | most of a day, 32 GB+ RAM (use `--node-index dense_file_array,D:\nodes.bin`) |

`--maxzoom 13` makes the tiles about four times smaller, but it drops buildings and house numbers from the map. Search
still finds every address either way. To keep the data on another drive, add `--data D:\maps` to every command, or set
`OFFLINE_MAP_DATA=D:\maps`.

## Using it

| | |
|---|---|
| `/` | jump to the search box; ↑ ↓ to pick a result, Enter to go there, Esc to clear it |
| click the map | nearest address, with the option to save a waypoint |
| click a waypoint | edit (name, notes, colour) or delete it |
| Waypoints tab | filter, fly to, *+ Waypoint at map centre*, Export / Import GPX |
| ☰ | hide the panel |

You can also use it from the command line:

```
python offline_map.py search 1200 n main st dallas --near 32.78,-96.80
python offline_map.py gpx-import my-waypoints.gpx
python offline_map.py gpx-export backup.gpx
```

## More addresses

OpenStreetMap address coverage in the US is good in cities and patchy in rural areas. To fill the gaps, download your state's
files from [OpenAddresses](https://batch.openaddresses.io) (free account) and add each one:
`python offline_map.py openaddresses us_tx_dallas-addresses-county.geojson.gz`. You can run this as often as you like.
Re-importing a file replaces its earlier copy.

## Updating

`python offline_map.py tiles` refreshes the map from the newest Protomaps build. `python offline_map.py addresses` re-downloads
and re-indexes the search for the installed region. Use `--region` to add or change a region, or `--pbf file.osm.pbf` to index
an extract you already have.

## Sharing it with the deck or a phone

`python offline_map.py serve --host 0.0.0.0` makes it reachable at `http://<pc address>:8150` on the home network and over
Tailscale. Other devices can view and search the map. Only the PC itself can change waypoints unless you also pass
`--allow-remote-edits`. The search API (`/api/search?q=...&lat=&lon=`, `/api/reverse?lat=&lon=`) answers JSON, so other
programs can use it too.

## Files

| | |
|---|---|
| `offline_map.py` | command line and the web server (tiles with range requests, search, reverse lookup, waypoints, GPX) |
| `geoindex.py` | OpenStreetMap / OpenAddresses import, the search index, waypoints |
| `mapdata.py` | the downloads: Geofabrik regions and extracts, Protomaps tiles (via the `pmtiles` tool, fetched automatically), web assets |
| `web/` | the page (`index.html`, `app.js`, `app.css`); `vendor/` and `assets/` are downloaded by setup |
| `test_offline_map.py` | `python -m unittest test_offline_map` |

Map data © OpenStreetMap contributors (ODbL). Tiles by Protomaps. MapLibre GL JS (BSD-3-Clause).
