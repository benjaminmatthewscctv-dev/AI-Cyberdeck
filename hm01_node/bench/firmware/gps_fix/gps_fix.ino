// HM01-GPS test 3: decode position from the GPS. No libraries needed.
//
// Parses $--GGA (fix, satellites, altitude), $--RMC (date, speed, valid flag)
// and $--GSV (satellites in view) and prints one summary line per second.
// Same wiring as gps_passthrough. Serial Monitor at 115200.
//
// First fix after the board has been unpowered for a long time is a cold
// start: give it 1 to 5 minutes outdoors or at a window, antenna (the white
// patch on the other side of the board) facing the sky.

const unsigned long GPS_BAUD = 9600;   // change if gps_baud_scan found another rate

struct GpsState {
  bool   haveGGA = false, haveRMC = false;
  int    fixQuality = 0;        // GGA: 0 none, 1 GPS, 2 DGPS/SBAS
  int    satsUsed = 0;          // GGA
  int    satsInView = 0;        // GSV
  float  hdop = 0;
  double lat = 0, lon = 0;      // decimal degrees, + = N / E
  float  altM = 0;              // metres above mean sea level
  bool   rmcValid = false;      // RMC status 'A'
  float  speedKmh = 0;
  char   utcTime[11] = "";      // hhmmss.ss
  char   utcDate[7]  = "";      // ddmmyy
  unsigned long sentencesOk = 0, sentencesBad = 0;
} gps;

char lineBuf[100];
int  lineLen = 0;

int hexVal(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// "ddmm.mmmm" + hemisphere -> signed decimal degrees.
double nmeaToDegrees(const char *field, const char *hemi) {
  if (!field[0]) return 0;
  double v = atof(field);
  int deg = (int)(v / 100);
  double d = deg + (v - deg * 100) / 60.0;
  if (hemi[0] == 'S' || hemi[0] == 'W') d = -d;
  return d;
}

// Split a sentence body in place on commas. Keeps empty fields (strtok would not).
int splitFields(char *s, char *fields[], int maxFields) {
  int n = 0;
  fields[n++] = s;
  for (char *p = s; *p && n < maxFields; p++) {
    if (*p == ',') { *p = '\0'; fields[n++] = p + 1; }
  }
  return n;
}

void handleSentence(char *s) {
  // s = "$GPGGA,....*hh" without CR/LF. Verify checksum first.
  if (s[0] != '$') return;
  char *star = strchr(s, '*');
  if (!star || strlen(star) < 3) { gps.sentencesBad++; return; }
  uint8_t sum = 0;
  for (char *p = s + 1; p < star; p++) sum ^= (uint8_t)*p;
  int hi = hexVal(star[1]), lo = hexVal(star[2]);
  if (hi < 0 || lo < 0 || ((hi << 4) | lo) != sum) { gps.sentencesBad++; return; }
  gps.sentencesOk++;
  *star = '\0';

  char *f[24];
  int n = splitFields(s + 1, f, 24);
  const char *type = f[0] + 2;           // skip talker "GP"/"GN"/"GL"
  if (strlen(f[0]) != 5) return;

  if (!strcmp(type, "GGA") && n >= 10) {
    // 1 time, 2 lat, 3 N/S, 4 lon, 5 E/W, 6 quality, 7 sats, 8 hdop, 9 alt
    gps.haveGGA = true;
    strncpy(gps.utcTime, f[1], sizeof(gps.utcTime) - 1);
    gps.fixQuality = atoi(f[6]);
    gps.satsUsed = atoi(f[7]);
    gps.hdop = atof(f[8]);
    if (gps.fixQuality > 0) {
      gps.lat = nmeaToDegrees(f[2], f[3]);
      gps.lon = nmeaToDegrees(f[4], f[5]);
      gps.altM = atof(f[9]);
    }
  } else if (!strcmp(type, "RMC") && n >= 10) {
    // 1 time, 2 status, 3 lat, 4 N/S, 5 lon, 6 E/W, 7 knots, 8 course, 9 date
    gps.haveRMC = true;
    gps.rmcValid = (f[2][0] == 'A');
    gps.speedKmh = atof(f[7]) * 1.852f;
    strncpy(gps.utcDate, f[9], sizeof(gps.utcDate) - 1);
  } else if (!strcmp(type, "GSV") && n >= 4) {
    gps.satsInView = atoi(f[3]);
  }
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}
  Serial1.begin(GPS_BAUD);
  pinMode(1, INPUT);   // safety: release D1 (UART TX idles at 5 V). We never transmit to the GPS.
  Serial.println(F("HM01 GPS fix test. One line per second."));
}

void loop() {
  while (Serial1.available()) {
    char c = Serial1.read();
    if (c == '$') lineLen = 0;                 // start of a sentence resyncs the buffer
    if (c == '\r' || c == '\n') {
      if (lineLen > 0) { lineBuf[lineLen] = '\0'; handleSentence(lineBuf); lineLen = 0; }
    } else if (lineLen < (int)sizeof(lineBuf) - 1) {
      lineBuf[lineLen++] = c;
    } else {
      lineLen = 0;                             // overlong line: drop it
    }
  }

  static unsigned long last = 0;
  if (millis() - last < 1000) return;
  last = millis();

  char out[160];
  if (gps.sentencesOk == 0) {
    snprintf(out, sizeof(out), "No valid NMEA yet (bad checksums: %lu). Check wiring / baud.", gps.sentencesBad);
  } else if (gps.fixQuality == 0) {
    snprintf(out, sizeof(out), "UTC %s  NO FIX  sats in view %d, used %d  (ok %lu, bad %lu)",
             gps.utcTime[0] ? gps.utcTime : "--", gps.satsInView, gps.satsUsed,
             gps.sentencesOk, gps.sentencesBad);
  } else {
    char latS[16], lonS[16];
    dtostrf(gps.lat, 0, 6, latS);   // %f in snprintf is not reliable on all cores
    dtostrf(gps.lon, 0, 6, lonS);
    snprintf(out, sizeof(out), "UTC %s %s  FIX q%d  %s, %s  alt %d m  sats %d/%d  hdop %d.%d  %d km/h",
             gps.utcDate, gps.utcTime, gps.fixQuality, latS, lonS, (int)gps.altM,
             gps.satsUsed, gps.satsInView, (int)gps.hdop, (int)(gps.hdop * 10) % 10,
             (int)gps.speedKmh);
  }
  Serial.println(out);
}
