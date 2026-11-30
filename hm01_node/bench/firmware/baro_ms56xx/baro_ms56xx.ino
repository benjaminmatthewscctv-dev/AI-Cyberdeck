// HM01-GPS test 4: read the barometer (U1, MEAS MS5607 or MS5611).
//
// The lid marking on this board reads like "MS5607-02BA03" (the MS5611 is
// "-01BA03"). The two chips share commands and wiring but use different
// conversion maths, and using the wrong one gives a pressure that is off by
// roughly a factor of two. This sketch computes both and tells you which one
// gives a believable reading.
//
// ---- Wiring (SPI, default) -- ONLY through a 3.3 V <-> 5 V level shifter ----
//   Shifter HV = Uno 5V, LV = Uno 3.3V, both GNDs to Uno GND.
//   Board wire 9 -> GND, wire 10 -> power (whatever worked in the GPS test).
//   Uno pin  -> shifter HV side -> shifter LV side -> board wire
//     D10 (CS)   -> ... -> the wire that reaches baro pin 5 (CSB)
//     D13 (SCK)  -> ... -> the wire that reaches baro pin 8 (SCLK)
//     D11 (COPI) -> ... -> the wire that reaches baro pin 7 (SDI)
//     D12 (CIPO) <- ... <- the wire that reaches baro pin 6 (SDO)
//   Which wire is which depends on where pin 1 is; see TESTING.md step 5.
//     If pin 1 is the bottom-LEFT pad:  wire1=SCLK  wire2=SDI  wire3=SDO  wire4=CSB
//     If pin 1 is the bottom-RIGHT pad: wire1=CSB   wire2=SDO  wire3=SDI  wire4=SCLK
//
// ---- I2C instead (only if PS, baro pin 2, is tied to 3.3 V) ----
//   Set USE_I2C to 1. The Uno R4 WiFi's Qwiic connector (Wire1) is 3.3 V, so
//   SDA/SCL can go there with no level shifter. Address 0x77 or 0x76.

#include <SPI.h>
#include <Wire.h>

// Declared before any function so the Arduino IDE's auto-prototypes can see it.
struct Reading { int32_t tempC100; int32_t pressPa; };

#define USE_I2C 0
#define I2C_BUS Wire1        // Wire1 = Qwiic (3.3 V). Wire = A4/A5 (5 V, needs shifter)

const int PIN_CS = 10;
const SPISettings BARO_SPI(500000, MSBFIRST, SPI_MODE0);   // slow on purpose for the BSS138 shifter

const uint8_t CMD_RESET   = 0x1E;
const uint8_t CMD_CONV_D1 = 0x48;   // pressure, OSR 4096
const uint8_t CMD_CONV_D2 = 0x58;   // temperature, OSR 4096
const uint8_t CMD_ADC     = 0x00;
const uint8_t CMD_PROM    = 0xA0;   // + 2*index, index 0..7

uint8_t  i2cAddr = 0x77;
uint16_t prom[8];

// ---------------- transport ----------------
void sendCmd(uint8_t cmd) {
#if USE_I2C
  I2C_BUS.beginTransmission(i2cAddr);
  I2C_BUS.write(cmd);
  I2C_BUS.endTransmission();
#else
  SPI.beginTransaction(BARO_SPI);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(cmd);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
#endif
}

uint32_t readBytes(uint8_t cmd, int count) {
  uint32_t v = 0;
#if USE_I2C
  I2C_BUS.beginTransmission(i2cAddr);
  I2C_BUS.write(cmd);
  I2C_BUS.endTransmission();
  I2C_BUS.requestFrom((int)i2cAddr, count);
  for (int i = 0; i < count && I2C_BUS.available(); i++) v = (v << 8) | I2C_BUS.read();
#else
  SPI.beginTransaction(BARO_SPI);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(cmd);
  for (int i = 0; i < count; i++) v = (v << 8) | SPI.transfer(0x00);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
#endif
  return v;
}

uint32_t convert(uint8_t cmd) {
  sendCmd(cmd);
  delay(10);                       // OSR 4096 needs up to 9.04 ms
  return readBytes(CMD_ADC, 3);
}

// ---------------- PROM check (CRC-4 from MEAS AN520) ----------------
uint8_t crc4(const uint16_t p[8]) {
  uint16_t n[8];
  memcpy(n, p, sizeof(n));
  n[7] &= 0xFF00;                  // CRC lives in the low 4 bits of word 7
  uint16_t rem = 0;
  for (int cnt = 0; cnt < 16; cnt++) {
    if (cnt & 1) rem ^= (uint16_t)(n[cnt >> 1] & 0x00FF);
    else         rem ^= (uint16_t)(n[cnt >> 1] >> 8);
    for (int b = 8; b > 0; b--) rem = (rem & 0x8000) ? (uint16_t)((rem << 1) ^ 0x3000) : (uint16_t)(rem << 1);
  }
  return (rem >> 12) & 0x0F;
}

bool readProm() {
  sendCmd(CMD_RESET);
  delay(5);
  bool allZero = true, allOnes = true;
  for (int i = 0; i < 8; i++) {
    prom[i] = (uint16_t)readBytes(CMD_PROM + 2 * i, 2);
    if (prom[i] != 0x0000) allZero = false;
    if (prom[i] != 0xFFFF) allOnes = false;
  }
  Serial.print(F("PROM:"));
  for (int i = 0; i < 8; i++) { Serial.print(' '); Serial.print(prom[i]); }
  Serial.println();
  if (allZero) { Serial.println(F("All zeros: CIPO/SDO held low, or nothing answering.")); return false; }
  if (allOnes) { Serial.println(F("All 0xFFFF: CIPO/SDO floating high. Chip not selected or wires swapped.")); return false; }
  uint8_t want = prom[7] & 0x0F, got = crc4(prom);
  Serial.print(F("CRC stored ")); Serial.print(want); Serial.print(F(", computed ")); Serial.println(got);
  return want == got;
}

// ---------------- conversion maths (datasheet, incl. 2nd order) ----------------
Reading compute(uint32_t D1, uint32_t D2, bool ms5607) {
  const int64_t C1 = prom[1], C2 = prom[2], C3 = prom[3], C4 = prom[4], C5 = prom[5], C6 = prom[6];
  int64_t dT   = (int64_t)D2 - C5 * 256;
  int64_t TEMP = 2000 + dT * C6 / 8388608;               // 2^23
  int64_t OFF, SENS;
  if (ms5607) {
    OFF  = C2 * 131072 + (C4 * dT) / 64;                 // 2^17, 2^6
    SENS = C1 * 65536  + (C3 * dT) / 128;                // 2^16, 2^7
  } else {
    OFF  = C2 * 65536  + (C4 * dT) / 128;                // 2^16, 2^7
    SENS = C1 * 32768  + (C3 * dT) / 256;                // 2^15, 2^8
  }
  int64_t T2 = 0, OFF2 = 0, SENS2 = 0;
  if (TEMP < 2000) {
    int64_t t = TEMP - 2000;
    T2 = dT * dT / 2147483648LL;                         // 2^31
    if (ms5607) { OFF2 = 61 * t * t / 16; SENS2 = 2 * t * t; }
    else        { OFF2 = 5 * t * t / 2;   SENS2 = 5 * t * t / 4; }
    if (TEMP < -1500) {
      int64_t u = TEMP + 1500;
      if (ms5607) { OFF2 += 15 * u * u; SENS2 += 8 * u * u; }
      else        { OFF2 += 7 * u * u;  SENS2 += 11 * u * u / 2; }
    }
  }
  TEMP -= T2; OFF -= OFF2; SENS -= SENS2;
  int64_t P = ((int64_t)D1 * SENS / 2097152 - OFF) / 32768;   // 2^21, 2^15
  return { (int32_t)TEMP, (int32_t)P };
}

bool plausible(const Reading &r) {
  return r.pressPa > 30000 && r.pressPa < 110000 && r.tempC100 > -4000 && r.tempC100 < 8500;
}

void printReading(const char *name, const Reading &r) {
  char t[12], p[12], a[12];
  dtostrf(r.tempC100 / 100.0, 0, 2, t);
  dtostrf(r.pressPa / 100.0, 0, 2, p);
  float altM = 44330.0f * (1.0f - powf((r.pressPa / 100.0f) / 1013.25f, 0.1903f));
  dtostrf(altM, 0, 1, a);
  char line[96];
  snprintf(line, sizeof(line), "  as %s: %s C  %s mbar  ~%s m (std atmosphere)%s",
           name, t, p, a, plausible(r) ? "  <- plausible" : "");
  Serial.println(line);
}

bool promOk = false;

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}
#if USE_I2C
  I2C_BUS.begin();
  I2C_BUS.setClock(100000);
  for (uint8_t a : {0x77, 0x76}) {
    I2C_BUS.beginTransmission(a);
    if (I2C_BUS.endTransmission() == 0) { i2cAddr = a; break; }
  }
  Serial.print(F("HM01 baro test, I2C at 0x")); Serial.println(i2cAddr, HEX);
#else
  pinMode(PIN_CS, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  SPI.begin();
  Serial.println(F("HM01 baro test, SPI (CS D10, SCK D13, COPI D11, CIPO D12)"));
#endif
  promOk = readProm();
  Serial.println(promOk ? F("PROM CRC OK: the chip is talking.")
                        : F("PROM check FAILED. See TESTING.md step 6 troubleshooting."));
}

void loop() {
  static unsigned long last = 0;
  if (millis() - last < 2000) return;
  last = millis();
  if (!promOk) { promOk = readProm(); return; }   // keep retrying so you can fix wiring live

  uint32_t D1 = convert(CMD_CONV_D1);
  uint32_t D2 = convert(CMD_CONV_D2);
  Serial.print(F("D1=")); Serial.print(D1); Serial.print(F(" D2=")); Serial.println(D2);
  if (D1 == 0 || D2 == 0) { Serial.println(F("  ADC returned 0: conversion was cut short or not started.")); return; }
  printReading("MS5607", compute(D1, D2, true));
  printReading("MS5611", compute(D1, D2, false));
}
