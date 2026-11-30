// HM01-GPS test 1: print raw GPS output to the USB serial monitor.
//
// Board: Arduino Uno R4 WiFi
//   Serial  = USB (Serial Monitor at 115200)
//   Serial1 = pins D0 (RX) and D1 (TX)
//
// Wiring (connector positions counted left to right, see CLAUDE.md):
//   wire 9  (ground)  -> GND
//   wire 10 (power)   -> 3.3V first; 5V only if module pad 8 reads under 2.7 V
//   wire 7  (GPS TX)  -> D0 (better: through a level-shifter channel, see TESTING.md)
//   wire 8  (GPS RX)  -> leave unconnected (5 V from the Uno can damage it)
//
// What you should see: lines starting with $GP (e.g. $GPRMC, $GPGGA, $GPGSV)
// about once per second. If the line stays silent, the sketch prints a
// "[no bytes ...]" note every 3 seconds so you can tell "nothing arriving"
// apart from "garbage arriving" (garbage = wrong baud rate; run gps_baud_scan).

const unsigned long GPS_BAUD = 9600;  // u-blox factory default

unsigned long bytesTotal = 0;
unsigned long bytesAtLastReport = 0;
unsigned long lastReport = 0;

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}   // give the Serial Monitor a moment to attach
  Serial1.begin(GPS_BAUD);
  pinMode(1, INPUT);   // safety: release D1 (UART TX idles at 5 V). We never transmit to the GPS.
  Serial.print(F("HM01 GPS passthrough at "));
  Serial.print(GPS_BAUD);
  Serial.println(F(" baud. Waiting for data on D0..."));
}

void loop() {
  while (Serial1.available()) {
    Serial.write(Serial1.read());
    bytesTotal++;
  }

  // Only speak up when the line is silent, so the NMEA output stays clean.
  if (millis() - lastReport >= 3000) {
    lastReport = millis();
    if (bytesTotal == bytesAtLastReport) {
      Serial.print(F("[no bytes in the last 3 s; total so far "));
      Serial.print(bytesTotal);
      Serial.println(F("]"));
    }
    bytesAtLastReport = bytesTotal;
  }
}
