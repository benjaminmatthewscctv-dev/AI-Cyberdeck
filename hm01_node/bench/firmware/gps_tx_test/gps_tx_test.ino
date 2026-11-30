// HM01-GPS test 5: prove the Uno -> GPS direction (D1 -> wire 8) works.
//
// REQUIRES the resistor divider on D1 (see TESTING.md, "D1 divider"):
//   D1 --[2.2k]--+-- wire 8 (GPS RX)
//                |
//              [3.3k]
//                |
//               GND        -> ~3.0 V at the junction when D1 is high
//
// Every 5 s this asks the GPS for its version (UBX-MON-VER poll). It is a
// read-only request: nothing in the GPS configuration changes. A reply means
// the GPS received our bytes, so the divider and wire 8 are good.
//
// D1 idles HIGH while this sketch runs. Before connecting wire 8, measure
// the divider junction to GND: it should read about 3.0 V (never above 3.6 V).
//
// Serial Monitor at 115200.

const unsigned long GPS_BAUD = 9600;
const uint8_t MON_VER_POLL[] = {0xB5, 0x62, 0x0A, 0x04, 0x00, 0x00, 0x0E, 0x34};

// Wait up to timeoutMs for a UBX frame of the given class/id. Skips NMEA in between.
// Returns payload length, or -1 on timeout / -2 on bad checksum.
int readUbx(uint8_t cls, uint8_t id, uint8_t *payload, int maxLen, unsigned long timeoutMs) {
  enum { SYNC1, SYNC2, CLS, ID, LEN1, LEN2, PAYLOAD, CKA, CKB } st = SYNC1;
  uint8_t c_cls = 0, c_id = 0, ckA = 0, ckB = 0, rxA = 0;
  int len = 0, pos = 0;
  unsigned long start = millis();
  while (millis() - start < timeoutMs) {
    if (!Serial1.available()) continue;
    uint8_t b = Serial1.read();
    switch (st) {
      case SYNC1: if (b == 0xB5) st = SYNC2; break;
      case SYNC2: st = (b == 0x62) ? CLS : SYNC1; break;
      case CLS:   c_cls = b; ckA = b; ckB = ckA; st = ID; break;
      case ID:    c_id = b; ckA += b; ckB += ckA; st = LEN1; break;
      case LEN1:  len = b; ckA += b; ckB += ckA; st = LEN2; break;
      case LEN2:  len |= b << 8; ckA += b; ckB += ckA; pos = 0;
                  st = (len > 0) ? PAYLOAD : CKA; break;
      case PAYLOAD:
        if (pos < maxLen) payload[pos] = b;
        pos++; ckA += b; ckB += ckA;
        if (pos >= len) st = CKA;
        break;
      case CKA: rxA = b; st = CKB; break;
      case CKB:
        if (c_cls == cls && c_id == id) {
          if (rxA != ckA || b != ckB) return -2;
          return len;
        }
        st = SYNC1;   // some other UBX frame; keep looking
        break;
    }
  }
  return -1;
}

void printField(const uint8_t *p, int n) {
  for (int i = 0; i < n && p[i]; i++) Serial.write(p[i]);
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}
  Serial1.begin(GPS_BAUD);   // D1 now driven: idles high
  Serial.println(F("HM01 GPS transmit test (UBX-MON-VER every 5 s)."));
  Serial.println(F("D1 is now high. Junction of the divider should read ~3.0 V."));
}

void loop() {
  static unsigned long last = 0;
  if (millis() - last < 5000) return;
  last = millis();

  while (Serial1.available()) Serial1.read();
  Serial1.write(MON_VER_POLL, sizeof(MON_VER_POLL));

  uint8_t p[220];
  int n = readUbx(0x0A, 0x04, p, sizeof(p), 1500);
  if (n == -1) {
    Serial.println(F("No reply. GPS is not receiving: check divider, wire 8, ground, baud."));
  } else if (n == -2) {
    Serial.println(F("Reply with bad checksum (link noisy?)."));
  } else if (n < 40) {
    Serial.println(F("Reply too short."));
  } else {
    Serial.print(F("GPS answered. Software: "));
    printField(p, 30);
    Serial.print(F("  Hardware: "));
    printField(p + 30, 10);
    Serial.println();
    for (int off = 40; off + 30 <= n && off + 30 <= (int)sizeof(p); off += 30) {
      Serial.print(F("  ext: "));
      printField(p + off, 30);
      Serial.println();
    }
  }
}
