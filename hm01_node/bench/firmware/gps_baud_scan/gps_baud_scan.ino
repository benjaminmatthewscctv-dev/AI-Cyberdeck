// HM01-GPS test 2: find the GPS baud rate.
//
// Use this if gps_passthrough shows garbage instead of $GP... lines.
// It listens on D0 at each common rate for 3 seconds and counts NMEA
// sentences whose checksum is valid. The rate with valid sentences wins.
//
// Same wiring as gps_passthrough. Serial Monitor at 115200.

const unsigned long RATES[] = {4800, 9600, 19200, 38400, 57600, 115200};
const int NUM_RATES = sizeof(RATES) / sizeof(RATES[0]);
const unsigned long LISTEN_MS = 3000;

int hexVal(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  return -1;
}

// Listen at one rate; report bytes, '$' count, and checksum-valid sentences.
void listenAt(unsigned long baud, unsigned long &bytes, unsigned long &dollars, unsigned long &valid) {
  static bool open = false;           // never end() a port that was not opened (UNO R4 core)
  if (open) Serial1.end();
  Serial1.begin(baud);
  open = true;
  pinMode(1, INPUT);   // safety: release D1 (UART TX idles at 5 V). We never transmit to the GPS.
  delay(20);
  while (Serial1.available()) Serial1.read();   // drop anything left from the last rate

  bytes = dollars = valid = 0;
  enum { IDLE, BODY, HEX1, HEX2 } state = IDLE;
  uint8_t sum = 0;
  int hi = 0;

  unsigned long start = millis();
  while (millis() - start < LISTEN_MS) {
    if (!Serial1.available()) continue;
    char c = Serial1.read();
    bytes++;
    if (c == '$') { dollars++; state = BODY; sum = 0; continue; }
    switch (state) {
      case BODY:
        if (c == '*') state = HEX1;
        else if (c == '\r' || c == '\n' || (uint8_t)c > 0x7E) state = IDLE;
        else sum ^= (uint8_t)c;
        break;
      case HEX1:
        hi = hexVal(c);
        state = (hi < 0) ? IDLE : HEX2;
        break;
      case HEX2: {
        int lo = hexVal(c);
        if (lo >= 0 && ((hi << 4) | lo) == sum) valid++;
        state = IDLE;
        break;
      }
      default: break;
    }
  }
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}
  Serial.println(F("HM01 GPS baud scan (3 s per rate)"));
}

void loop() {
  Serial.println(F("\n  baud     bytes  '$'  valid sentences"));
  unsigned long bestBaud = 0, bestValid = 0;
  for (int i = 0; i < NUM_RATES; i++) {
    unsigned long bytes, dollars, valid;
    listenAt(RATES[i], bytes, dollars, valid);
    char line[64];
    snprintf(line, sizeof(line), "%6lu  %8lu %4lu  %5lu", RATES[i], bytes, dollars, valid);
    Serial.println(line);
    if (valid > bestValid) { bestValid = valid; bestBaud = RATES[i]; }
  }
  if (bestValid > 0) {
    Serial.print(F("=> GPS is talking at "));
    Serial.print(bestBaud);
    Serial.println(F(" baud. Put that in GPS_BAUD in the other sketches."));
  } else {
    Serial.println(F("=> No valid NMEA at any rate."));
    Serial.println(F("   bytes = 0 everywhere: no signal on D0 (power, wire 7, ground, or 3.3 V too weak for the Uno input)."));
    Serial.println(F("   bytes > 0 but no valid sentences: noise or level problem; try the level shifter on wire 7."));
  }
}
