// AI Cyberdeck - UNO Q microcontroller side. Reads the Modulino Thermo and Modulino Movement on the Qwiic connector, and (0.4) a
// GPS module on the header, and serves them to Linux over the Arduino Bridge:
//   read_sensors() -> "temperature,humidity,ax,ay,az,gx,gy,gz,flags"   flags: bit0 = thermo present, bit1 = movement present
//   read_gps()     -> "fix,lat,lon,alt_m,sats,knots,course,hhmmss,ddmmyy,baud,proto,frames,raw,compass,heading,mx,my,mz,i2c,
//                       visible,best_cno,msgs"   (0.5: satellites heard with a signal, the strongest C/N0 in dB-Hz, NAV ids seen)
// deckworker (unoq/worker) polls both a few times per second and serves them over HTTP to deckd.
//
// GPS module wiring (2026-09-24):  GPS TX -> D0 (RX)   GPS RX -> D1 (TX)      = Serial1 (STM32 USART1, PB7/PB6), 3.3 V logic
//                                  GPS SDA -> SDA       GPS SCL -> SCL        = Wire (I2C2, PB11/PB10, the header pins by AREF)
// The baud rate is found by trying the usual ones until frames arrive; NMEA text and u-blox UBX binary are both decoded (the decoder
// is the GIGA console's, where this module used to sit). SDA/SCL on a GPS module is its compass: QMC5883L (0x0D), HMC5883L (0x1E) or
// IST8310 (0x0E/0x0C) are recognised; the heading is magnetic and uncalibrated. "i2c" lists every address that answered on Wire.
// Serial1 is also Zephyr's boot console: the GPS sees a few boot messages at power-up, which it ignores.
#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>
#include <Wire.h>

#define FW_VERSION "0.6"

ModulinoThermo thermo;
ModulinoMovement movement;
static bool haveThermo = false, haveMove = false;
static float t = 0, rh = 0, ax = 0, ay = 0, az = 0, gx = 0, gy = 0, gz = 0;

// ---------------------------------------------------------------- GPS (Serial1)
static struct { int fix; double lat, lon; float alt, knots, course; int sats; char hms[8], dmy[8]; uint32_t frames, lastMs; } gps;
// 0.5: "sats" is satellites USED in a fix - 0 until the first fix, so it cannot tell "no sky" from "still acquiring". The per-
// satellite reports (NAV-SAT on M8 and later, NAV-SVINFO on M7/M8) give how many are heard at all and how strongly (C/N0).
// Modules often ship with those off, so read_gps asks for them once a second (UBX-CFG-MSG, RAM only - nothing saved on the GPS).
static int svVisible = -1, svBestCno = 0; static uint32_t svMs = 0; static uint8_t navSeen[32];      // NAV ids seen (bitmap)
static const uint32_t gpsBauds[] = { 115200, 9600, 38400, 57600, 230400 };
static const int NB = sizeof gpsBauds / sizeof gpsBauds[0];
static int gpsB = 0; static uint32_t gpsBMs = 0, gpsRaw = 0; static char gpsProto[6] = "-";
static bool gpsRateSet = false; static uint32_t gpsRateAt = 0; static uint32_t gpsFixesPerSec = 0, gpsFixCount = 0, gpsFixCountMs = 0;   // 0.6: 5 Hz request state, fixes per second

static double nmeaDeg(const char *v, const char *hemi) {
  if (!*v) return 0; double d = atof(v); int deg = (int)(d / 100); double r = deg + (d - deg * 100) / 60.0;
  return (*hemi == 'S' || *hemi == 'W') ? -r : r;
}
static void gpsSentence(char *s) {
  char *star = strchr(s, '*'); if (!star) return;
  uint8_t cs = 0; for (char *p = s + 1; p < star; p++) cs ^= (uint8_t)*p;
  if (cs != (uint8_t)strtoul(star + 1, 0, 16)) return;
  *star = 0;
  char *f[20]; int n = 0; f[n++] = s;
  for (char *p = s; *p && n < 20; p++) if (*p == ',') { *p = 0; f[n++] = p + 1; }
  gps.frames++; gps.lastMs = millis(); strcpy(gpsProto, "NMEA"); if (strlen(s) >= 6 && !strncmp(s + 3, "GGA", 3)) gpsFixCount++;
  if (strlen(f[0]) < 6) return;
  const char *type = f[0] + 3;
  if (!strcmp(type, "GGA") && n >= 10) {
    gps.fix = atoi(f[6]); gps.sats = atoi(f[7]); gps.alt = atof(f[9]);
    if (gps.fix) { gps.lat = nmeaDeg(f[2], f[3]); gps.lon = nmeaDeg(f[4], f[5]); }
    strncpy(gps.hms, f[1], 6); gps.hms[6] = 0;
  } else if (!strcmp(type, "RMC") && n >= 10) {
    if (*f[2] == 'A') { gps.lat = nmeaDeg(f[3], f[4]); gps.lon = nmeaDeg(f[5], f[6]); gps.knots = atof(f[7]); gps.course = atof(f[8]); if (!gps.fix) gps.fix = 1; }
    else gps.fix = 0;
    strncpy(gps.hms, f[1], 6); gps.hms[6] = 0; strncpy(gps.dmy, f[9], 6); gps.dmy[6] = 0;
  }
}
static int32_t ubxI4(const uint8_t *p) { return (int32_t)((uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24)); }
static void ubxFrame(uint8_t cls, uint8_t id, const uint8_t *p, uint16_t len) {
  gps.frames++; gps.lastMs = millis(); strcpy(gpsProto, "UBX"); if (cls == 0x01 && (id == 0x02 || id == 0x07)) gpsFixCount++;
  if (cls != 0x01) return;
  navSeen[id >> 3] |= 1 << (id & 7);
  if (id == 0x35 && len >= 8) {                                   // NAV-SAT: numSvs at 5, 12-byte blocks from 8, cno at +2
    int n = p[5], vis = 0, best = 0;
    for (int i = 0; i < n && 8 + i * 12 + 2 < len; i++) { int c = p[8 + i * 12 + 2]; if (c > 0) vis++; if (c > best) best = c; }
    svVisible = vis; svBestCno = best; svMs = millis(); return;
  }
  if (id == 0x30 && len >= 8) {                                   // NAV-SVINFO: numCh at 4, 12-byte blocks from 8, cno at +4
    int n = p[4], vis = 0, best = 0;
    for (int i = 0; i < n && 8 + i * 12 + 4 < len; i++) { int c = p[8 + i * 12 + 4]; if (c > 0) vis++; if (c > best) best = c; }
    svVisible = vis; svBestCno = best; svMs = millis(); return;
  }
  if (id == 0x02 && len >= 28) { gps.lon = ubxI4(p + 4) * 1e-7; gps.lat = ubxI4(p + 8) * 1e-7; gps.alt = ubxI4(p + 16) / 1000.0f; }
  else if (id == 0x06 && len >= 52) { gps.fix = (p[10] == 2 || p[10] == 3) && (p[11] & 1) ? 1 : 0; gps.sats = p[47]; }
  else if (id == 0x03 && len >= 16) { gps.fix = (p[4] == 2 || p[4] == 3) && (p[5] & 1) ? 1 : 0; }
  else if (id == 0x12 && len >= 36) { gps.knots = (uint32_t)ubxI4(p + 20) * 0.0194384f; gps.course = ubxI4(p + 24) * 1e-5f; }
  else if (id == 0x21 && len >= 20 && (p[19] & 0x04)) { snprintf(gps.hms, sizeof gps.hms, "%02d%02d%02d", p[16], p[17], p[18]); snprintf(gps.dmy, sizeof gps.dmy, "%02d%02d%02d", p[15], p[14], (p[12] | (p[13] << 8)) % 100); }
  else if (id == 0x07 && len >= 92) {
    gps.fix = (p[20] == 2 || p[20] == 3) && (p[21] & 1) ? 1 : 0; gps.sats = p[23];
    gps.lon = ubxI4(p + 24) * 1e-7; gps.lat = ubxI4(p + 28) * 1e-7; gps.alt = ubxI4(p + 36) / 1000.0f;
    gps.knots = ubxI4(p + 60) * 0.00194384f; gps.course = ubxI4(p + 64) * 1e-5f;
    snprintf(gps.hms, sizeof gps.hms, "%02d%02d%02d", p[8], p[9], p[10]); snprintf(gps.dmy, sizeof gps.dmy, "%02d%02d%02d", p[7], p[6], (p[4] | (p[5] << 8)) % 100);
  }
}
static void ubxByte(uint8_t c) {
  static uint8_t st = 0, cls, id, ckA, ckB, buf[500]; static uint16_t len, n;       // NAV-SAT: 8 + 12 per satellite
  switch (st) {
    case 0: if (c == 0xB5) st = 1; break;
    case 1: st = c == 0x62 ? 2 : (c == 0xB5 ? 1 : 0); break;
    case 2: cls = c; ckA = c; ckB = ckA; st = 3; break;
    case 3: id = c; ckA += c; ckB += ckA; st = 4; break;
    case 4: len = c; ckA += c; ckB += ckA; st = 5; break;
    case 5: len |= (uint16_t)c << 8; ckA += c; ckB += ckA; n = 0; st = len ? 6 : 7; if (len > 512) st = 0; break;
    case 6: if (n < sizeof buf) buf[n] = c; n++; ckA += c; ckB += ckA; if (n >= len) st = 7; break;
    case 7: st = c == ckA ? 8 : 0; break;
    case 8: if (c == ckB) ubxFrame(cls, id, buf, len < sizeof buf ? len : sizeof buf); st = 0; break;
  }
}
static void ubxSend(uint8_t cls, uint8_t id, const uint8_t *p, uint16_t n) {
  uint8_t ckA = 0, ckB = 0, h[4] = { cls, id, (uint8_t)(n & 0xFF), (uint8_t)(n >> 8) };
  for (int i = 0; i < 4; i++) { ckA += h[i]; ckB += ckA; }
  for (int i = 0; i < n; i++) { ckA += p[i]; ckB += ckA; }
  Serial1.write(0xB5); Serial1.write(0x62); Serial1.write(h, 4); if (n) Serial1.write(p, n); Serial1.write(ckA); Serial1.write(ckB);
}
static void askForSatellites() {                                  // CFG-MSG (class, id, rate on this port): once per navigation solution
  static const uint8_t sat[] = { 0x01, 0x35, 0x05 }, svinfo[] = { 0x01, 0x30, 0x05 };   // 0.6: every 5th solution (= once a second at 5 Hz)
  ubxSend(0x06, 0x01, sat, 3); ubxSend(0x06, 0x01, svinfo, 3);
}
// 0.6 (2026-10-16): 5 fixes a second for the deck's map follow. RAM only (nothing saved on the module): after a power cycle the
// module is back at its defaults, the baud hunt finds it again and this is re-applied. Order matters: thin the NMEA chatter
// first (GSV/GSA every 5th fix, GLL/VTG off: GGA+RMC alone are ~160 bytes a fix), move the port to 38400 if it is at 9600 (5 Hz
// with the satellite reports is ~1.3 kB/s, too much for 9600), then CFG-RATE 200 ms.
static void gpsSetRate() {
  static const uint8_t gsv[] = { 0xF0, 0x03, 0x05 }, gsa[] = { 0xF0, 0x02, 0x05 }, gll[] = { 0xF0, 0x01, 0x00 }, vtg[] = { 0xF0, 0x05, 0x00 };
  ubxSend(0x06, 0x01, gsv, 3); ubxSend(0x06, 0x01, gsa, 3); ubxSend(0x06, 0x01, gll, 3); ubxSend(0x06, 0x01, vtg, 3);
  if (gpsBauds[gpsB] < 38400) {                                   // CFG-PRT: UART1, 8N1, 38400, in UBX+NMEA+RTCM, out UBX+NMEA
    uint8_t prt[20] = { 0x01, 0x00, 0x00, 0x00, 0xD0, 0x08, 0x00, 0x00, 0x00, 0x96, 0x00, 0x00, 0x07, 0x00, 0x03, 0x00, 0x00, 0x00, 0x00, 0x00 };
    ubxSend(0x06, 0x00, prt, 20); Serial1.flush(); delay(120);
    Serial1.end(); for (int i = 0; i < NB; i++) if (gpsBauds[i] == 38400) gpsB = i; Serial1.begin(38400); gpsBMs = millis(); delay(50);
  }
  static const uint8_t rate[] = { 0xC8, 0x00, 0x01, 0x00, 0x01, 0x00 };   // measRate 200 ms, navRate 1, timeRef GPS
  ubxSend(0x06, 0x08, rate, 6);
  gpsRateSet = true; gpsRateAt = millis();
}
static void gpsPoll() {
  static uint32_t lastAsk = 0;                                    // until per-satellite reports arrive, ask every 20 s
  if (gps.lastMs && millis() - gps.lastMs < 5000 && (!svMs || millis() - svMs > 30000) && millis() - lastAsk > 20000) {
    lastAsk = millis(); askForSatellites();
  }
  bool alive = gps.lastMs && millis() - gps.lastMs < 5000;
  if (alive && !gpsRateSet && gps.frames > 5) gpsSetRate();        // the module is talking at a known rate: ask for 5 Hz
  if (!alive) gpsRateSet = false;                                  // it went quiet (power cycle?): re-apply once it is back
  if (gpsFixCountMs == 0) gpsFixCountMs = millis();
  if (millis() - gpsFixCountMs >= 1000) { gpsFixesPerSec = gpsFixCount; gpsFixCount = 0; gpsFixCountMs = millis(); }
  // no valid frames at this rate: try the next one (a rate that has worked before gets 30 s of patience)
  if (!alive && millis() - gpsBMs > (gps.frames ? 30000u : 3000u)) {
    Serial1.end(); gpsB = (gpsB + 1) % NB; Serial1.begin(gpsBauds[gpsB]); gpsBMs = millis();
  }
  static char line[100]; static int len = 0;
  while (Serial1.available()) {
    char c = Serial1.read(); gpsRaw++; ubxByte((uint8_t)c);
    if (c == '$') len = 0;
    if (c == '\r' || c == '\n') { if (len > 6) { line[len] = 0; gpsSentence(line); } len = 0; }
    else if (len < (int)sizeof line - 1) line[len++] = c;
  }
}

// ---------------------------------------------------------------- compass (Wire, the GPS module's SDA/SCL)
static uint8_t magAddr = 0; static char magName[12] = "none"; static float mx = 0, my = 0, mz = 0, heading = -1;
static char i2cSeen[64] = "";
static bool wr(uint8_t a, uint8_t r, uint8_t v) { Wire.beginTransmission(a); Wire.write(r); Wire.write(v); return Wire.endTransmission() == 0; }
static bool rd(uint8_t a, uint8_t r, uint8_t *b, int n) {
  Wire.beginTransmission(a); Wire.write(r); if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(a, (uint8_t)n) != n) return false;
  for (int i = 0; i < n; i++) b[i] = Wire.read();
  return true;
}
static void magFind() {
  int o = 0; i2cSeen[0] = 0;
  for (uint8_t a = 0x08; a < 0x78; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0 && o < (int)sizeof i2cSeen - 6) o += snprintf(i2cSeen + o, sizeof i2cSeen - o, "%s%02X", o ? " " : "", a);
  }
  magAddr = 0; strcpy(magName, "none");
  if (strstr(i2cSeen, "0D")) { magAddr = 0x0D; strcpy(magName, "QMC5883L"); wr(0x0D, 0x0B, 0x01); wr(0x0D, 0x09, 0x1D); }   // continuous, 200 Hz, 8 G, OSR 512
  else if (strstr(i2cSeen, "1E")) { magAddr = 0x1E; strcpy(magName, "HMC5883L"); wr(0x1E, 0x00, 0x70); wr(0x1E, 0x01, 0xA0); wr(0x1E, 0x02, 0x00); }
  else if (strstr(i2cSeen, "0E")) { magAddr = 0x0E; strcpy(magName, "IST8310"); }
  else if (strstr(i2cSeen, "0C")) { magAddr = 0x0C; strcpy(magName, "IST8310"); }
}
static void magRead() {
  uint8_t b[6]; int16_t x, y, z;
  if (magAddr == 0x0D) { if (!rd(0x0D, 0x00, b, 6)) return; x = b[0] | (b[1] << 8); y = b[2] | (b[3] << 8); z = b[4] | (b[5] << 8); }
  else if (magAddr == 0x1E) { if (!rd(0x1E, 0x03, b, 6)) return; x = (b[0] << 8) | b[1]; z = (b[2] << 8) | b[3]; y = (b[4] << 8) | b[5]; }
  else if (magAddr == 0x0E || magAddr == 0x0C) {
    static uint32_t asked = 0;                                   // single-shot: start one, read it next time round
    if (!asked) { wr(magAddr, 0x0A, 0x01); asked = millis(); return; }
    if (millis() - asked < 10) return;
    asked = 0; if (!rd(magAddr, 0x03, b, 6)) return; x = b[0] | (b[1] << 8); y = b[2] | (b[3] << 8); z = b[4] | (b[5] << 8);
  } else return;
  mx = x; my = y; mz = z;
  float h = atan2f((float)y, (float)x) * 57.29578f; heading = h < 0 ? h + 360 : h;
}

// ---------------------------------------------------------------- Bridge
String read_sensors() {
  char b[128];
  snprintf(b, sizeof b, "%.2f,%.1f,%.3f,%.3f,%.3f,%.1f,%.1f,%.1f,%d", t, rh, ax, ay, az, gx, gy, gz, (haveThermo ? 1 : 0) | (haveMove ? 2 : 0));
  return String(b);
}
String read_gps() {
  char b[360], ids[80] = ""; int o = 0;
  bool alive = gps.lastMs && millis() - gps.lastMs < 5000;
  for (int i = 0; i < 256 && o < (int)sizeof ids - 4; i++) if (navSeen[i >> 3] & (1 << (i & 7))) o += snprintf(ids + o, sizeof ids - o, "%s%02X", o ? " " : "", i);
  bool svFresh = svMs && millis() - svMs < 10000;
  snprintf(b, sizeof b, "%d,%.7f,%.7f,%.1f,%d,%.2f,%.1f,%s,%s,%lu,%s,%lu,%lu,%s,%.1f,%.0f,%.0f,%.0f,%s,%d,%d,%s,%lu,%d",
           alive ? gps.fix : -1, gps.lat, gps.lon, gps.alt, gps.sats, gps.knots, gps.course, gps.hms, gps.dmy,
           (unsigned long)gpsBauds[gpsB], alive ? gpsProto : "-", (unsigned long)gps.frames, (unsigned long)gpsRaw,
           magName, heading, mx, my, mz, i2cSeen[0] ? i2cSeen : "none", svFresh ? svVisible : -1, svFresh ? svBestCno : 0, ids[0] ? ids : "none",
           (unsigned long)gpsFixesPerSec, gpsRateSet ? 1 : 0);
  return String(b);
}
String mcu_version() { return String("mcu_sensors " FW_VERSION); }
bool set_led(bool on) { if (on) { pinMode(LED_BUILTIN, OUTPUT); digitalWrite(LED_BUILTIN, HIGH); } else pinMode(LED_BUILTIN, INPUT); return on; }   // the pin is left floating (LED dark) unless asked

static void registerMethods();

void setup() {
  Bridge.begin();
  Modulino.begin();
  haveThermo = thermo.begin();
  haveMove = movement.begin();
  Serial1.begin(gpsBauds[0]); gpsBMs = millis();
  Wire.begin(); magFind();
  registerMethods();
}

// The microcontroller is running long before Linux and its router are up: each method is offered every 3 s until the router accepts it,
// and never again after that (binding a name twice makes the router drop it).
static bool regSensors = false, regVersion = false, regLed = false, regGps = false;
static void registerMethods() {
  if (!regSensors) regSensors = Bridge.provide("read_sensors", read_sensors);
  if (!regVersion) regVersion = Bridge.provide("mcu_version", mcu_version);
  if (!regLed) regLed = Bridge.provide("set_led", set_led);
  if (!regGps) regGps = Bridge.provide("read_gps", read_gps);
}

void loop() {
  static uint32_t lastThermo = 0, lastProbe = 0, lastReg = 0, lastMag = 0;
  if (!(regSensors && regVersion && regLed && regGps) && millis() - lastReg > 3000) { lastReg = millis(); registerMethods(); }
  gpsPoll();
  if (haveMove && movement.update()) {
    ax = movement.getX(); ay = movement.getY(); az = movement.getZ();
    gx = movement.getRoll(); gy = movement.getPitch(); gz = movement.getYaw();          // gyro rates, deg/s
  }
  if (haveThermo && millis() - lastThermo > 1000) { lastThermo = millis(); t = thermo.getTemperature(); rh = thermo.getHumidity(); }
  if (millis() - lastMag > 100) { lastMag = millis(); magRead(); }
  if (millis() - lastProbe > 5000) {                                                      // hot-plug: retry missing modules
    lastProbe = millis();
    if (!haveThermo) haveThermo = thermo.begin();
    if (!haveMove) haveMove = movement.begin();
    if (!magAddr) magFind();
  }
  delay(2);
}
