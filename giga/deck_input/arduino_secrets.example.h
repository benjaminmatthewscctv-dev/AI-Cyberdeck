// Copy this to arduino_secrets.h and fill it in. That file is gitignored: it holds the WiFi credentials and the deck token.
// One copy serves the whole deck - tools/build_av.sh points the ESP32 satellite's build at this same file.
#pragma once

// Networks tried in order: { "ssid", "password" }. Put the home network first and the deck's own hotspot second so it also works away from home.
#define WIFI_NETWORKS \
  { "", "" }, \
  { "", "" }

// Shared secret for the link to deckd. Must equal  net.token  in the UNO Q's ~/.config/deckd/config.yaml.
// deckd refuses WiFi clients while its token is empty, and the ESP32 satellite uses it on every request.
#define DECK_TOKEN "change-me"

// Optional, gauge link (DiaGauge-FX/link) only: the WPA2 password of its own "Gauge-Link" network, opened when none of the
// networks above can be joined (8-63 characters). Without it the link uses DECK_TOKEN (if 8+ characters), else "gaugelink".
// #define LINK_AP_PASS "change-me-too"

// Leave empty to find the UNO Q automatically (deckd announces itself by UDP broadcast). Or set a fixed address, e.g. "192.168.1.184".
#define DECK_HOST ""
// Optional: addresses to knock on when neither the beacon nor the "DECK?" probe is answered (an access point that swallows
// broadcasts) - the UNO Q's home address, a reserved hotspot address. Without it the GIGA sweeps its own /24. Quoted, comma after each:
// #define DECK_HOSTS "192.168.1.184", "10.57.95.10",
#define DECK_CTRL_PORT 47801
