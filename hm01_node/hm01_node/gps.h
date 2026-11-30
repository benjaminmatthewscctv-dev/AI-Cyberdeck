// u-blox MAX-6Q on Serial1 (D0 <- GPS TX direct, D1 -> 2.2k/3.3k divider -> GPS RX).
// Setup and NMEA parsing from the bench-tested hm01 gps_5hz sketch. Lessons kept from that bench session:
//  - send each UBX frame in ONE write(const uint8_t*, n) call: header-then-bytes writes on the UNO R4 core did not reach the GPS
//  - a baud change only takes effect once the GPS output queue drains: wait about a second before checking the new rate
//  - this board keeps no settings through power-off, so setup runs at every boot
#pragma once
#include <Arduino.h>

const unsigned long GPS_BAUD_DEFAULT = 9600;
const unsigned long GPS_BAUD_FAST    = 38400;

struct GpsState {
  int fixQuality = 0, satsUsed = 0, satsInView = 0;
  float hdop = 0, altM = 0, knots = 0, course = 0;
  double lat = 0, lon = 0;
  char utc[11] = "", date[7] = "";
  unsigned long ok = 0, bad = 0, ggaCount = 0;
  unsigned long baud = 0;           // the rate Serial1 is talking to the GPS at (0 = GPS not found)
  uint8_t hzSet = 0;                // what we configured
  float hzMeasured = 0;
  unsigned long lastSentence = 0;   // millis() of the last valid sentence
  bool updated = false;             // a new GGA arrived since the last send
};
GpsState gps;
char gpsLog[320] = "";              // short setup log for the web page

static void gpsLogf(const char *fmt, ...) {
  char line[80];
  va_list ap; va_start(ap, fmt); vsnprintf(line, sizeof(line), fmt, ap); va_end(ap);
  Serial.println(line);
  size_t n = strlen(gpsLog);
  if (n + strlen(line) + 2 < sizeof(gpsLog)) { strcat(gpsLog, line); strcat(gpsLog, "\n"); }
}

// ---------------- serial port ----------------
static bool gpsPortOpen = false;
static void gpsBegin(unsigned long baud) {
  if (gpsPortOpen) { Serial1.flush(); Serial1.end(); }   // never end() a port that was not opened
  Serial1.begin(baud);
  gpsPortOpen = true;
}

static int hexVal(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// ---------------- UBX ----------------
static void sendUbx(uint8_t cls, uint8_t id, const uint8_t *payload, uint16_t len) {
  uint8_t frame[64];
  if (len > sizeof(frame) - 8) return;
  frame[0] = 0xB5; frame[1] = 0x62; frame[2] = cls; frame[3] = id;
  frame[4] = (uint8_t)(len & 0xFF); frame[5] = (uint8_t)(len >> 8);
  memcpy(frame + 6, payload, len);
  uint8_t a = 0, b = 0;
  for (uint16_t i = 2; i < 6 + len; i++) { a += frame[i]; b += a; }
  frame[6 + len] = a; frame[7 + len] = b;
  const uint8_t *p = frame;
  Serial1.write(p, 8 + len);
}

// 1 = ACK, 0 = NAK, -1 = timeout
static int waitAck(uint8_t cls, uint8_t id, unsigned long timeoutMs) {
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
        if (ra == a && c == b && fc == 0x05 && len == 2 && pl[0] == cls && pl[1] == id) return fi == 0x01 ? 1 : 0;
        st = S1;
        break;
    }
  }
  return -1;
}

static bool sendAndAck(const char *what, uint8_t cls, uint8_t id, const uint8_t *p, uint16_t len) {
  for (int attempt = 0; attempt < 3; attempt++) {
    sendUbx(cls, id, p, len);
    int r = waitAck(cls, id, 600);
    if (r == 1) { gpsLogf("OK   %s", what); return true; }
    if (r == 0) { gpsLogf("NAK  %s", what); return false; }
  }
  gpsLogf("no ACK  %s", what);
  return false;
}

static bool setNmeaRate(const char *name, uint8_t nmeaId, uint8_t rate) {
  uint8_t p[3] = {0xF0, nmeaId, rate};
  char what[40];
  snprintf(what, sizeof(what), rate ? "%s every %d fix(es)" : "%s off", name, rate);
  return sendAndAck(what, 0x06, 0x01, p, 3);
}

// CFG-RATE only (used by the web page's 1 Hz / 5 Hz switch); GSV stays at once a second.
bool gpsSetRate(uint8_t hz) {
  if (hz != 1 && hz != 5) return false;
  uint16_t ms = 1000 / hz;
  uint8_t rate[6] = {(uint8_t)(ms & 0xFF), (uint8_t)(ms >> 8), 1, 0, 1, 0};
  char what[40]; snprintf(what, sizeof(what), "measurement rate %u ms (%u Hz)", ms, hz);
  bool ok = sendAndAck(what, 0x06, 0x08, rate, 6);
  ok &= setNmeaRate("GSV", 0x03, hz);
  if (ok) gps.hzSet = hz;
  return ok;
}

static int countValidNmea(unsigned long baud, unsigned long ms) {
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

// Find the GPS, trim NMEA to RMC+GGA (+GSV once a second), set the rate, move the UART to 38400. ~5-12 s.
bool gpsSetup(uint8_t hz) {
  gpsLog[0] = '\0';
  unsigned long baud = 0;
  if (countValidNmea(GPS_BAUD_FAST, 1500) > 0) baud = GPS_BAUD_FAST;
  else if (countValidNmea(GPS_BAUD_DEFAULT, 2500) > 0) baud = GPS_BAUD_DEFAULT;
  if (!baud) {
    gpsLogf("GPS not found at 38400 or 9600 (wire 7, power?)");
    gpsBegin(GPS_BAUD_FAST); gps.baud = 0;
    return false;
  }
  gpsLogf("GPS found at %lu", baud);

  setNmeaRate("GLL", 0x01, 0);
  setNmeaRate("GSA", 0x02, 0);
  setNmeaRate("VTG", 0x05, 0);
  setNmeaRate("GGA", 0x00, 1);
  setNmeaRate("RMC", 0x04, 1);
  bool ok = gpsSetRate(hz);

  if (baud != GPS_BAUD_FAST) {
    uint8_t prt[20] = {0x01, 0x00, 0x00, 0x00, 0xD0, 0x08, 0x00, 0x00,
                       (uint8_t)(GPS_BAUD_FAST), (uint8_t)(GPS_BAUD_FAST >> 8), (uint8_t)(GPS_BAUD_FAST >> 16), 0x00,
                       0x03, 0x00, 0x03, 0x00, 0x00, 0x00, 0x00, 0x00};
    sendUbx(0x06, 0x00, prt, sizeof(prt));
    waitAck(0x06, 0x00, 400);
    delay(1000);                                    // the switch waits for the GPS output queue to drain
    if (countValidNmea(GPS_BAUD_FAST, 2500) > 0) { baud = GPS_BAUD_FAST; gpsLogf("OK   UART -> 38400"); }
    else { gpsLogf("baud switch failed; staying at 9600"); gpsBegin(GPS_BAUD_DEFAULT); }
  }
  gps.baud = baud;
  return ok;
}

// ---------------- NMEA ----------------
static double nmeaToDegrees(const char *f, const char *h) {
  if (!f[0]) return 0;
  double v = atof(f);
  int deg = (int)(v / 100);
  double d = deg + (v - deg * 100) / 60.0;
  return (h[0] == 'S' || h[0] == 'W') ? -d : d;
}

static void handleSentence(char *s) {
  char *star = strchr(s, '*');
  if (s[0] != '$' || !star || strlen(star) < 3) { gps.bad++; return; }
  uint8_t sum = 0;
  for (char *p = s + 1; p < star; p++) sum ^= (uint8_t)*p;
  int hi = hexVal(star[1]), lo = hexVal(star[2]);
  if (hi < 0 || lo < 0 || ((hi << 4) | lo) != sum) { gps.bad++; return; }
  gps.ok++; gps.lastSentence = millis();
  *star = '\0';
  char *f[24]; int n = 0;
  f[n++] = s + 1;
  for (char *p = s + 1; *p && n < 24; p++) if (*p == ',') { *p = '\0'; f[n++] = p + 1; }
  if (strlen(f[0]) != 5) return;
  const char *type = f[0] + 2;
  if (!strcmp(type, "GGA") && n >= 10) {
    gps.ggaCount++; gps.updated = true;
    strncpy(gps.utc, f[1], sizeof(gps.utc) - 1);
    gps.fixQuality = atoi(f[6]); gps.satsUsed = atoi(f[7]); gps.hdop = atof(f[8]);
    if (gps.fixQuality > 0) { gps.lat = nmeaToDegrees(f[2], f[3]); gps.lon = nmeaToDegrees(f[4], f[5]); gps.altM = atof(f[9]); }
  } else if (!strcmp(type, "RMC") && n >= 10) {
    gps.knots = atof(f[7]); gps.course = atof(f[8]);
    strncpy(gps.date, f[9], sizeof(gps.date) - 1);
  } else if (!strcmp(type, "GSV") && n >= 4) {
    gps.satsInView = atoi(f[3]);
  }
}

// Call often from loop(): drains Serial1 and updates gps.*
void gpsPoll() {
  static char line[100];
  static int len = 0;
  while (Serial1.available()) {
    char c = Serial1.read();
    if (c == '$') len = 0;
    if (c == '\r' || c == '\n') {
      if (len > 0) { line[len] = '\0'; handleSentence(line); len = 0; }
    } else if (len < (int)sizeof(line) - 1) line[len++] = c;
    else len = 0;
  }
  static unsigned long lastT = 0, lastGga = 0;
  if (millis() - lastT >= 2000) {
    gps.hzMeasured = (gps.ggaCount - lastGga) * 1000.0f / (millis() - lastT);
    lastGga = gps.ggaCount; lastT = millis();
  }
}
