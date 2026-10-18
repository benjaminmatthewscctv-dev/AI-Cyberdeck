# Pin / UART sniffing tools (Road Scout bring-up)

Tools for identifying pins and TX connections on salvaged boards (the Cobra Road Scout GPS/radar board) by
streaming the GIGA's observations to the Pi 5. These run **standalone on the Pi** and are **not deployed by
`flash.sh cyberdeck`** - keep them in git so they survive, copy them to the Pi by hand when needed.

## The pieces

- **`../giga/giga_deck_pro/giga_deck_pro.ino`** - the "deck pro" GIGA firmware (reports on the deck line as
  `deck_input,0.28`). Tabs HOME / DEVICES / GPS / MIC / **SNIFF** / RADAR / LOG. The SNIFF tab is a passive UART
  sniffer on Serial4 (D15 RX) with a baud sweep, TX-pin detection (edges / idle% / pull-down% / bit-cycle ->
  estimated baud), and a passthrough that streams the captured bytes to the Pi. Flash with
  `deckctl flash giga giga_deck_pro`.
- **`pinid.py`** - ask the GIGA for a pin-ID report over `/dev/ttyACM0` (115200): `pinid.py` = quick `PINS` look,
  `pinid.py boot` = `PINID` with a 25 s power-cycle window. This is the "streamed to the Pi" reader.
- **`pins_check.sh`** - flash `giga_deck_pro`, open the port, capture the `PID` lines (`~/pins_check.log`).
- **`flash_pinid.sh`** - just (re)flash `giga_deck_pro`.
- **`pinid_swap.sh`** - swap helper for the pin-ID runs.
- **`mic_receiver.py`** - receive the MIC-tab audio stream from the GIGA.
- **`ospree_cap.py` / `ospree_live.py`** - capture / live-view helpers for the Ospree-class board.
- **`v028_probe.py`** - probe the `deck_input 0.28` deck app.

## In the deck app

`giga_deck_pro`'s SNIFF page streams `U` lines (base64 UART bytes) and `D,pinid,...` reports over USB to the
cyberdeck app (`../cyberdeck/cyberdeck.py`): `Giga._sniff()` writes one file per burst under `~/sniff/`, the SNIFF
tab in `../cyberdeck/front.html` shows it, and `GET/POST /screen`'s neighbour `GET/POST /sniff`
(`sniff:on|off|stat|clear|pins|pinid|baud=<n>`) drives it. Those two files ARE in the bundle, so the sniff
integration ships with `flash.sh cyberdeck`; the tools above do not.
