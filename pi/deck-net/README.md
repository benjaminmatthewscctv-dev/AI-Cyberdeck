# deck-net - offline mode: the deck's own WiFi, hosted by the Pi 5

When neither the home WiFi nor the phone hotspot is in range, the Pi 5 turns its WiFi into an access point, **DeckNet**
(10.42.0.1/24, WPA2), and every board joins it: the GIGA (second `WIFI_NETWORKS` slot), the UNO Q (a NetworkManager profile
with a lower priority than home), the radar Nano (its saved `wifi DeckNet ...`). deckd on the UNO Q is then found by the
GIGA the usual way (beacon / probe / sweep, all on one subnet), and the Pi's deck relay (`pi/radar/radar_ingest.py`) pipes
the deck ports to the UNO Q over Tailscale when it can, otherwise over the USB cable (`adb forward`) - so a deck where
**only the Pi** has a network still works end to end.

| Piece | Where | What |
|---|---|---|
| `install.sh` | run once on the Pi with sudo | creates the `DeckNet` AP profile, installs `decknet.py` as the `decknet` root service and the `deck-net` command |
| `decknet.py` | `/usr/local/lib`, root service | online while an uplink is connected; after 90 s without one, DeckNet goes up; every 10 min with no clients it drops the AP for a scan and rejoins an uplink if one is in range. Writes `/run/deck-net/mode` |
| `psk.local` | beside `install.sh`, **never in git** | the DeckNet passphrase. `tools/deck-net-psk.py` on the PC makes it and puts the same value into the GIGA's secrets |
| `deck-net status / online / offline` | the Pi | look, force an uplink scan, force the AP |

The passphrase is generated on the PC by `python tools/deck-net-psk.py`, which writes `pi/deck-net/psk.local` (gitignored), fills
the GIGA's second network slot in `giga/deck_input/arduino_secrets.h`, and prints the two commands for the UNO Q and the Nano.
The radar bridge's `/status` reports `deck_net` (the mode file), and the GIGA's INFO page shows which network it joined.

Not done here: the Pi cannot be a client and an access point at the same time, so while DeckNet is up the Pi has no internet
(no Tailscale, no BIMO mind). deckd falls back along its profile chain to the models on the boards themselves.
