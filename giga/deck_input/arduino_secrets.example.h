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

// Leave empty to find the UNO Q automatically (deckd announces itself by UDP broadcast). Or set a fixed address, e.g. "192.168.1.184".
#define DECK_HOST ""
#define DECK_CTRL_PORT 47801
