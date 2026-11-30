// HM01-GPS: configure the MAX-6Q for 5 Hz, trimmed NMEA, 38400 baud, then
// print position like gps_fix.
//
// Needs both directions: wire 7 -> D0, and D1 -> 2.2k/3.3k divider -> wire 8.
//
// On every boot it finds the GPS baud (38400 if already configured, else 9600),
// then applies:
//   UART1 38400 baud      (5 Hz output does not fit in 9600 baud)
//   RMC + GGA every fix   (5 per second)
//   GSV once per second   (satellites in view)
//   GLL, GSA, VTG off
//   measurement rate 200 ms (5 Hz)
// and asks the GPS to save it. The MAX-6Q has no flash; the save only survives
// a power cycle if the board's backup supply (V_BCKP) holds. Either way this
// sketch reapplies the settings at every start, so it does not matter.
//
// Serial Monitor at 115200.

const unsigned long BAUD_DEFAULT = 9600;
const unsigned long BAUD_FAST    = 38400;

// Re-open Serial1 at a new baud. Never call end() on a port that was not opened:
// on the UNO R4 core that can lock up the sketch.
bool gpsPortOpen = false;
void gpsBegin(unsigned long baud) {
  if (gpsPortOpen) { Serial1.flush(); Serial1.end(); }
  Serial1.begin(baud);
  gpsPortOpen = true;
}

// ---------------- UBX helpers ----------------
// Builds the whole frame, then sends it through a const pointer so the core
// transmits it byte by byte. (Mixing the UNO R4 core's multi-byte
// write(uint8_t*, len) with single-byte writes did not reach the GPS on the bench.)
void sendUbx(uint8_t cls, uint8_t id, const uint8_t *payload, uint16_t len) {
  uint8_t frame[64];
  if (len > sizeof(frame) - 8) return;
  frame[0] = 0xB5; frame[1] = 0x62; frame[2] = cls; frame[3] = id;
  frame[4] = (uint8_t)(len & 0xFF); frame[5] = (uint8_t)(len >> 8);
  memcpy(frame + 6, payload, len);
  uint8_t a = 0, b = 0;
  for (uint16_t i = 2; i < 6 + len; i++) { a += frame[i]; b += a; }
  frame[6 + len] = a;
  frame[7 + len] = b;
  const uint8_t *p = frame;
  Serial1.write(p, 8 + len);
}

// Wait for ACK-ACK (1) / ACK-NAK (0) for the given message; -1 on timeout.
int waitAck(uint8_t cls, uint8_t id, unsigned long timeoutMs) {
  enum { S1, S2, CLS, ID, L1, L2, PL, CA, CB } st = S1;
  uint8_t fc = 0, fi = 0, a = 0, b = 0, ra = 0, pl[2] = {0, 0};
  int len = 0, pos = 0;
  unsigned long start = millis();
  while (millis() - start < timeoutMs) {
    if (!Serial1.available()) continue;
    uint8_t c = Serial1.read();
    switch (st) {
      case S1:  if (c == 0xB5) st = S2; break;
      case S2:  st = (c == 0x62) ? CLS : S1; break;
      case CLS: fc = c; a = c; b = a; st = ID; break;
      case ID:  fi = c; a += c; b += a; st = L1; break;
      case L1:  len = c; a += c; b += a; st = L2; break;
      case L2:  len |= c << 8; a += c; b += a; pos = 0; st = len ? PL : CA; break;
      case PL:  if (pos < 2) pl[pos] = c; pos++; a += c; b += a; if (pos >= len) st = CA; break;
      case CA:  ra = c; st = CB; break;
      case CB:
        if (ra == a && c == b && fc == 0x05 && len == 2 && pl[0] == cls && pl[1] == id)
          return fi == 0x01 ? 1 : 0;
        st = S1;
        break;
    }
  }
  return -1;
}

bool sendAndAck(const char *what, uint8_t cls, uint8_t id, const uint8_t *p, uint16_t len) {
  for (int attempt = 0; attempt < 3; attempt++) {
    sendUbx(cls, id, p, len);
    int r = waitAck(cls, id, 600);
    if (r == 1) { Serial.print(F("  OK   ")); Serial.println(what); return true; }
    if (r == 0) { Serial.print(F("  NAK  ")); Serial.println(what); return false; }
  }
  Serial.print(F("  no ACK  ")); Serial.println(what);
  return false;
}

void setNmeaRate(const char *name, uint8_t nmeaId, uint8_t rate) {
  uint8_t p[3] = {0xF0, nmeaId, rate};      // CFG-MSG, rate on the current port
  char what[32];
  snprintf(what, sizeof(what), "%s every %d fix(es)%s", name, rate, rate ? "" : " = off");
  sendAndAck(what, 0x06, 0x01, p, 3);
}

// ---------------- baud detection ----------------
int hexVal(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

int countValidNmea(unsigned long baud, unsigned long ms) {
  gpsBegin(baud);
  delay(20);
  while (Serial1.available()) Serial1.read();
  int valid = 0, state = 0, hi = 0;
  uint8_t sum = 0;
  unsigned long start = millis();
  while (millis() - start < ms) {
    if (!Serial1.available()) continue;
    char c = Serial1.read();
    if (c == '$') { state = 1; sum = 0; continue; }
    if (state == 1) { if (c == '*') state = 2; else if (c < 0x20 || c > 0x7E) state = 0; else sum ^= c; }
    else if (state == 2) { hi = hexVal(c); state = hi < 0 ? 0 : 3; }
    else if (state == 3) { int lo = hexVal(c); if (lo >= 0 && ((hi << 4) | lo) == sum) valid++; state = 0; }
  }
  return valid;
}

void configureGps() {
  Serial.println(F("Looking for the GPS..."));
  unsigned long baud = 0;
  if (countValidNmea(BAUD_FAST, 1500) > 0) baud = BAUD_FAST;
  else if (countValidNmea(BAUD_DEFAULT, 2500) > 0) baud = BAUD_DEFAULT;

  if (baud == 0) {
    Serial.println(F("No GPS found at 38400 or 9600. Check wire 7 and power. Staying at 38400."));
    gpsBegin(BAUD_FAST);
    return;
  }
  Serial.print(F("GPS found at ")); Serial.print(baud);
  Serial.println(baud == BAUD_FAST ? F(" (settings kept from before)") : F(" (factory baud)"));

  // Trim first, at whatever baud we found: trimmed 5 Hz output (~725 B/s) still fits in 9600.
  setNmeaRate("GLL", 0x01, 0);
  setNmeaRate("GSA", 0x02, 0);
  setNmeaRate("VTG", 0x05, 0);
  setNmeaRate("GGA", 0x00, 1);
  setNmeaRate("RMC", 0x04, 1);
  setNmeaRate("GSV", 0x03, 5);

  uint8_t rate[6] = {200, 0, 1, 0, 1, 0};               // 200 ms, 1 cycle, GPS time
  sendAndAck("measurement rate 200 ms (5 Hz)", 0x06, 0x08, rate, 6);

  if (baud != BAUD_FAST) {
    // Method 1: UBX CFG-PRT. UART1, 8N1, 38400, in UBX+NMEA, out UBX+NMEA.
    uint8_t prt[20] = {0x01, 0x00, 0x00, 0x00,              // port 1, reserved, txReady
                       0xD0, 0x08, 0x00, 0x00,              // mode 8N1
                       (uint8_t)(BAUD_FAST), (uint8_t)(BAUD_FAST >> 8), (uint8_t)(BAUD_FAST >> 16), 0x00,
                       0x03, 0x00, 0x03, 0x00,              // inProto UBX+NMEA, outProto UBX+NMEA
                       0x00, 0x00, 0x00, 0x00};
    sendUbx(0x06, 0x00, prt, sizeof(prt));
    int r = waitAck(0x06, 0x00, 400);                       // ACK, if any, comes at the old baud
    Serial.print(F("  CFG-PRT reply at 9600: "));
    Serial.println(r == 1 ? F("ACK") : r == 0 ? F("NAK") : F("none"));
    // The GPS switches only once its output queue is empty, which can take a moment.
    delay(1000);

    if (countValidNmea(BAUD_FAST, 2500) == 0) {
      // Method 2: NMEA $PUBX,41 (port 1, in UBX+NMEA+RTCM, out UBX+NMEA, 38400).
      Serial.println(F("  not at 38400 yet; trying $PUBX,41"));
      gpsBegin(BAUD_DEFAULT);
      delay(50);
      const char *body = "PUBX,41,1,0007,0003,38400,0";
      uint8_t cs = 0;
      for (const char *p = body; *p; p++) cs ^= (uint8_t)*p;
      char msg[48];
      snprintf(msg, sizeof(msg), "$%s*%02X\r\n", body, cs);
      Serial1.print(msg);
      delay(150);
    }

    delay(1000);
    int v = countValidNmea(BAUD_FAST, 2500);
    if (v > 0) {
      Serial.print(F("  OK   GPS now talking at 38400 (")); Serial.print(v); Serial.println(F(" sentences in 1.5 s)"));
    } else {
      Serial.println(F("  FAIL baud change did not take; staying at 9600 (5 Hz trimmed output still fits)."));
      gpsBegin(BAUD_DEFAULT);
    }
  }

  // CFG-CFG: save all to BBR / flash / EEPROM, whatever the module has.
  uint8_t save[13] = {0, 0, 0, 0,  0x1F, 0x06, 0, 0,  0, 0, 0, 0,  0x17};
  sendAndAck("save settings (survives power-off only with backup supply)", 0x06, 0x09, save, 13);
}

// ---------------- NMEA parsing (as in gps_fix) ----------------
struct GpsState {
  int fixQuality = 0, satsUsed = 0, satsInView = 0;
  float hdop = 0, altM = 0, speedKmh = 0;
  double lat = 0, lon = 0;
  char utcTime[11] = "";
  unsigned long ok = 0, bad = 0, ggaCount = 0;
} gps;

double nmeaToDegrees(const char *f, const char *h) {
  if (!f[0]) return 0;
  double v = atof(f);
  int deg = (int)(v / 100);
  double d = deg + (v - deg * 100) / 60.0;
  return (h[0] == 'S' || h[0] == 'W') ? -d : d;
}

void handleSentence(char *s) {
  char *star = strchr(s, '*');
  if (s[0] != '$' || !star || strlen(star) < 3) { gps.bad++; return; }
  uint8_t sum = 0;
  for (char *p = s + 1; p < star; p++) sum ^= (uint8_t)*p;
  int hi = hexVal(star[1]), lo = hexVal(star[2]);
  if (hi < 0 || lo < 0 || ((hi << 4) | lo) != sum) { gps.bad++; return; }
  gps.ok++;
  *star = '\0';
  char *f[24]; int n = 0;
  f[n++] = s + 1;
  for (char *p = s + 1; *p && n < 24; p++) if (*p == ',') { *p = '\0'; f[n++] = p + 1; }
  if (strlen(f[0]) != 5) return;
  const char *type = f[0] + 2;
  if (!strcmp(type, "GGA") && n >= 10) {
    gps.ggaCount++;
    strncpy(gps.utcTime, f[1], sizeof(gps.utcTime) - 1);
    gps.fixQuality = atoi(f[6]); gps.satsUsed = atoi(f[7]); gps.hdop = atof(f[8]);
    if (gps.fixQuality > 0) { gps.lat = nmeaToDegrees(f[2], f[3]); gps.lon = nmeaToDegrees(f[4], f[5]); gps.altM = atof(f[9]); }
  } else if (!strcmp(type, "RMC") && n >= 8) {
    gps.speedKmh = atof(f[7]) * 1.852f;
  } else if (!strcmp(type, "GSV") && n >= 4) {
    gps.satsInView = atoi(f[3]);
  }
}

char lineBuf[100];
int lineLen = 0;

void setup() {
  Serial.begin(115200);
  delay(4000);   // time to open the Serial Monitor and see the setup log
  Serial.println(F("HM01 GPS 5 Hz setup"));
  configureGps();
  Serial.println(F("Running. One summary per second; 'rate' should read 5 Hz."));
}

void loop() {
  while (Serial1.available()) {
    char c = Serial1.read();
    if (c == '$') lineLen = 0;
    if (c == '\r' || c == '\n') {
      if (lineLen > 0) { lineBuf[lineLen] = '\0'; handleSentence(lineBuf); lineLen = 0; }
    } else if (lineLen < (int)sizeof(lineBuf) - 1) lineBuf[lineLen++] = c;
    else lineLen = 0;
  }

  static unsigned long last = 0, lastGga = 0;
  if (millis() - last < 1000) return;
  last = millis();
  unsigned long hz = gps.ggaCount - lastGga;
  lastGga = gps.ggaCount;

  char out[170];
  if (gps.fixQuality == 0) {
    snprintf(out, sizeof(out), "rate %lu Hz  UTC %s  NO FIX  sats in view %d, used %d  (ok %lu, bad %lu)",
             hz, gps.utcTime[0] ? gps.utcTime : "--", gps.satsInView, gps.satsUsed, gps.ok, gps.bad);
  } else {
    char la[16], lo[16];
    dtostrf(gps.lat, 0, 6, la); dtostrf(gps.lon, 0, 6, lo);
    snprintf(out, sizeof(out), "rate %lu Hz  UTC %s  FIX  %s, %s  alt %d m  sats %d/%d  hdop %d.%d  %d km/h  (bad %lu)",
             hz, gps.utcTime, la, lo, (int)gps.altM, gps.satsUsed, gps.satsInView,
             (int)gps.hdop, (int)(gps.hdop * 10) % 10, (int)gps.speedKmh, gps.bad);
  }
  Serial.println(out);
}
