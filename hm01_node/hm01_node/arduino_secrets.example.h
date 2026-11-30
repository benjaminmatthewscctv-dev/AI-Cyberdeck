// Copy this to arduino_secrets.h (same folder) and fill it in. arduino_secrets.h is gitignored.
// Same layout as giga/deck_input/arduino_secrets.h, so the values can be copied from there.
#pragma once

// Networks tried in order: { "ssid", "password" }. A password of "" joins an open network.
#define WIFI_NETWORKS \
  { "TechUP Huntsville", "" }, \
  { "", "" }

// Shared secret for deckd. Must equal  net.token  in the UNO Q's ~/.config/deckd/config.yaml (the GIGA uses the same one).
// Empty = the node never sends.
#define DECK_TOKEN ""

// Leave empty to find deckd automatically (it broadcasts on UDP 47800). Or a fixed address, e.g. "192.168.1.184".
// The web page can change this later; the page's value is kept in EEPROM and wins after the first save.
#define DECK_HOST ""

// Password for the node's web page (user name "admin"). Empty = the page stays locked.
#define ADMIN_PASSWORD ""
