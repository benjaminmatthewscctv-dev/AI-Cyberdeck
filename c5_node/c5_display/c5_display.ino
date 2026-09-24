// c5_display - the mobile node's screen: presence, breathing, heart rate and the breathing waveform.
//
// Board: Waveshare ESP32-C5-LCD-1.47 (ST7789 172x320 SPI; CS 23, DC 24, RST 26, CLK 7, MOSI 6, backlight 10, WS2812 on 8, BOOT 28).
// Its original firmware (a "CSI NODE" build: own CSI + radar + mesh + SD recording, source not on this PC) is backed up whole in
// backup/c5_display_original_4MB.bin (gitignored) - restore: esptool --port COMx write-flash 0 backup/c5_display_original_4MB.bin
//
// Data: deckhub works presence and vitals out from the C5 dev board's CSI (csi-dash) and pi/csi/vitals_feed.py sends one text line
// twice a second, to this board over WiFi (UDP 5567, found by name: deck-c5d.local) and to the dev board:
//   VIT1,<live>,<occupied>,<reason>,<ratio>,<breaths/min|->,<conf%>,<beats/min|->,<conf%>,<pkt/s>,<window s>;<w0>,...,<w119>
// Estimates are shown honestly: plain when confidence >= 30 %, dimmed and "uncertain" from 15 %, "--" below that or while moving.
// WiFi sensing, not a medical device - the screen says so.
//
// BOOT button: brightness (4 steps, kept in NVS). RGB LED: dim green while someone is present.
// Build/flash: tools/build_c5d.sh [COMx]   (WiFi list from the deck's shared arduino_secrets.h)
// Over WiFi (0.2+): tools/build_c5d.sh ota   - ArduinoOTA on deck-c5d.local, password = the deck token (DECK_TOKEN)
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <ArduinoOTA.h>
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7789.h>
#include "arduino_secrets.h"

#define DISP_VERSION "0.3"
#define ROTATION  3            // landscape; 0.1 used 1 - turned 180 degrees to suit how the board is mounted (2026-09-23)
#define PIN_CS    23
#define PIN_DC    24
#define PIN_RST   26
#define PIN_SCK   7
#define PIN_MOSI  6
#define PIN_MISO  5          // (the SD card's; the LCD does not read)
#define PIN_BL    10
#define PIN_LED   8
#define PIN_BOOT  28
#define VITALS_PORT 5567
#define W 320
#define H 172

static const char *const wifiList[][2] = { WIFI_NETWORKS };
static const int WIFI_COUNT = sizeof wifiList / sizeof wifiList[0];

static Adafruit_ST7789 tft(&SPI, PIN_CS, PIN_DC, PIN_RST);
static GFXcanvas16 *fb;
static WiFiUDP udp;
static Preferences prefs;

// ---------------------------------------------------------------- colours (RGB565)
static uint16_t rgb(uint8_t r, uint8_t g, uint8_t b) { return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3); }
static const uint16_t BG = rgb(10, 14, 20), PANEL = rgb(21, 28, 38), LINE = rgb(42, 52, 66);
static const uint16_t TEXT = rgb(232, 238, 244), DIM = rgb(122, 138, 154), FAINT = rgb(70, 82, 96);
static const uint16_t TEAL = rgb(60, 200, 190), CORAL = rgb(240, 120, 90), GREEN = rgb(70, 210, 110), AMBER = rgb(240, 180, 50);
static uint16_t dimmed(uint16_t c) { return ((c >> 1) & 0x7BEF); }

// ---------------------------------------------------------------- the latest line from deckhub
struct Vitals {
  bool have = false, live = false, occupied = false;
  char reason[20] = "";
  float ratio = 0, pktRate = 0;
  int rr = -1, rrConf = 0, hr = -1, hrConf = 0, windowS = 0;
  uint8_t wave[120]; int waveN = 0;
  uint32_t at = 0;
} vit;

static bool parseLine(char *s) {
  if (strncmp(s, "VIT1,", 5)) return false;
  char *semi = strchr(s, ';'); if (semi) *semi = 0;
  Vitals v; char *save, *tok = strtok_r(s + 5, ",", &save); int f = 0;
  while (tok) {
    switch (f++) {
      case 0: v.live = atoi(tok); break;
      case 1: v.occupied = atoi(tok); break;
      case 2: strlcpy(v.reason, tok, sizeof v.reason); break;
      case 3: v.ratio = atof(tok); break;
      case 4: v.rr = (*tok == '-') ? -1 : atoi(tok); break;
      case 5: v.rrConf = atoi(tok); break;
      case 6: v.hr = (*tok == '-') ? -1 : atoi(tok); break;
      case 7: v.hrConf = atoi(tok); break;
      case 8: v.pktRate = atof(tok); break;
      case 9: v.windowS = atoi(tok); break;
    }
    tok = strtok_r(NULL, ",", &save);
  }
  if (f < 10) return false;
  if (f == 3) v.reason[0] = 0;
  if (semi) {
    char *p = semi + 1;
    while (*p && v.waveN < 120) { v.wave[v.waveN++] = (uint8_t)constrain(atoi(p), 0, 99); p = strchr(p, ','); if (!p) break; p++; }
  }
  v.have = true; v.at = millis();
  vit = v;
  return true;
}

// ---------------------------------------------------------------- drawing
static void confBar(int x, int y, int w, int conf, uint16_t c) {
  fb->fillRoundRect(x, y, w, 5, 2, LINE);
  if (conf > 0) fb->fillRoundRect(x, y, max(5, w * min(conf, 100) / 100), 5, 2, c);
}

static void vitalCard(int x, int y, int w, int h, const char *title, const char *unit, int rate, int conf, uint16_t c, bool moving) {
  fb->fillRoundRect(x, y, w, h, 8, PANEL);
  fb->fillRect(x, y + 8, 3, h - 16, c);
  fb->setTextSize(1); fb->setTextColor(DIM); fb->setCursor(x + 10, y + 7); fb->print(title);
  char buf[12]; const char *note = ""; uint16_t vc = c;
  if (moving) { strcpy(buf, "--"); note = "moving"; vc = FAINT; }
  else if (rate < 0 || conf < 15) { strcpy(buf, "--"); note = "no signal"; vc = FAINT; }
  else { snprintf(buf, sizeof buf, "%d", rate); if (conf < 30) { note = "uncertain"; vc = dimmed(c); } }
  fb->setTextSize(4); fb->setTextColor(vc); fb->setCursor(x + 10, y + 20); fb->print(buf);
  int nx = x + 10 + strlen(buf) * 24 + 6;
  fb->setTextSize(1); fb->setTextColor(DIM); fb->setCursor(nx, y + 22); fb->print(unit);
  fb->setTextColor(!strcmp(note, "uncertain") ? AMBER : FAINT); fb->setCursor(nx, y + 36); fb->print(note);
  snprintf(buf, sizeof buf, "%d%%", conf);
  fb->setTextColor(FAINT); fb->setCursor(x + w - 8 - strlen(buf) * 6, y + 7); fb->print(buf);
  confBar(x + 10, y + h - 10, w - 20, conf, c);
}

static void centered(const char *s, int y, int size, uint16_t c) {
  fb->setTextSize(size); fb->setTextColor(c);
  fb->setCursor((W - (int)strlen(s) * 6 * size) / 2, y); fb->print(s);
}

// A dip on the supply can reset the ST7789 without resetting the ESP32 (seen 2026-09-24 after a few power cycles: the picture came
// up turned). The panel then runs on its defaults - no rotation, 18-bit colour, no inversion - while we keep drawing. So the settings
// that matter go out again with every frame; each is a few bytes, and sending them to a panel that already has them changes nothing.
static void panelSettings() {
  uint8_t colmod = 0x55;                                    // 16-bit colour
  tft.sendCommand(ST77XX_SLPOUT); tft.sendCommand(ST77XX_COLMOD, &colmod, 1);
  tft.sendCommand(ST77XX_INVON); tft.sendCommand(ST77XX_NORON); tft.sendCommand(ST77XX_DISPON);
  tft.setRotation(ROTATION);                                // MADCTL and the 172x320 panel's offsets
}

static void draw() {
  fb->fillScreen(BG);
  bool fresh = vit.have && millis() - vit.at < 5000;
  bool live = fresh && vit.live;

  // header: presence
  uint16_t pc = (live && vit.occupied) ? GREEN : FAINT;
  fb->fillCircle(12, 12, 6, pc);
  if (live && vit.occupied) fb->drawCircle(12, 12, 9, pc);
  fb->setTextSize(2); fb->setTextColor(live && vit.occupied ? TEXT : DIM); fb->setCursor(28, 5);
  fb->print(!live ? "NO DATA" : vit.occupied ? "OCCUPIED" : "EMPTY");
  fb->setTextSize(1); fb->setTextColor(DIM); fb->setCursor(28 + 6 * 12 * (live && vit.occupied ? 8 : !live ? 7 : 5) / 6 + 8, 10);
  if (live) fb->print(!strcmp(vit.reason, "motion") ? "someone moving" : !strcmp(vit.reason, "breathing") ? "still, breathing" : vit.reason);
  char buf[24];
  snprintf(buf, sizeof buf, "%.1fx", vit.ratio);
  if (live) { fb->setTextColor(FAINT); fb->setCursor(W - 8 - strlen(buf) * 6, 10); fb->print(buf); }

  if (!live) {
    const char *why = !WiFi.isConnected() ? "joining WiFi..." : !vit.have || !fresh ? "waiting for deckhub" : vit.reason[0] ? vit.reason : "no CSI from the node";
    centered(why, 70, 2, DIM);
    snprintf(buf, sizeof buf, "%s  v" DISP_VERSION, WiFi.isConnected() ? WiFi.localIP().toString().c_str() : "no WiFi");
    centered(buf, 100, 1, FAINT);
  } else {
    bool moving = vit.occupied && !strcmp(vit.reason, "motion");
    vitalCard(4, 28, 154, 64, "BREATHING", "/min", vit.rr, vit.rrConf, TEAL, moving);
    vitalCard(162, 28, 154, 64, "HEART", "bpm", vit.hr, vit.hrConf, CORAL, moving);
    // waveform
    fb->fillRoundRect(4, 96, 312, 58, 8, PANEL);
    fb->setTextSize(1); fb->setTextColor(FAINT); fb->setCursor(10, 100);
    snprintf(buf, sizeof buf, "breathing, last %d s", vit.windowS); fb->print(buf);
    if (vit.waveN > 2) {
      uint16_t wc = moving ? FAINT : TEAL;
      int x0 = 10, x1 = 310, yTop = 110, yBot = 150;
      for (int i = 1; i < vit.waveN; i++) {
        int xa = x0 + (i - 1) * (x1 - x0) / (vit.waveN - 1), xb = x0 + i * (x1 - x0) / (vit.waveN - 1);
        int ya = yBot - vit.wave[i - 1] * (yBot - yTop) / 99, yb = yBot - vit.wave[i] * (yBot - yTop) / 99;
        fb->drawLine(xa, ya, xb, yb, wc); fb->drawLine(xa, ya + 1, xb, yb + 1, wc);
      }
    }
  }
  // footer
  fb->setTextSize(1); fb->setTextColor(FAINT); fb->setCursor(4, 160);
  if (live) { snprintf(buf, sizeof buf, "CSI %.0f pkt/s", vit.pktRate); fb->print(buf); }
  else fb->print("deck mobile node");
  const char *nm = "not a medical device";
  fb->setCursor(W - 4 - strlen(nm) * 6, 160); fb->print(nm);

  panelSettings();
  tft.drawRGBBitmap(0, 0, fb->getBuffer(), W, H);
  rgbLedWrite(PIN_LED, 0, (live && vit.occupied) ? 12 : 0, 0);
}

// ---------------------------------------------------------------- brightness
static const uint8_t LEVELS[] = { 40, 90, 160, 255 };
static int level = 2;
static void setBrightness() { ledcWrite(PIN_BL, LEVELS[level]); }

// ---------------------------------------------------------------- WiFi
static void wifiTask(void *) {
  int idx = -1;
  for (;;) {
    if (WiFi.status() == WL_CONNECTED) { vTaskDelay(pdMS_TO_TICKS(1000)); continue; }
    for (int k = 0; k < WIFI_COUNT && WiFi.status() != WL_CONNECTED; k++) {
      idx = (idx + 1) % WIFI_COUNT;
      if (!wifiList[idx][0][0]) continue;
      WiFi.disconnect(); vTaskDelay(pdMS_TO_TICKS(200));
      WiFi.begin(wifiList[idx][0], wifiList[idx][1]);
      for (int t = 0; t < 60 && WiFi.status() != WL_CONNECTED; t++) vTaskDelay(pdMS_TO_TICKS(250));
    }
    if (WiFi.status() == WL_CONNECTED) {
      Serial.printf("joined %s as %s\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str());
      MDNS.end(); MDNS.begin("deck-c5d");
      static bool otaUp = false;
      if (!otaUp) {                                             // updates over WiFi from then on (tools/build_c5d.sh ota)
        ArduinoOTA.setHostname("deck-c5d"); ArduinoOTA.setPassword(DECK_TOKEN); ArduinoOTA.setMdnsEnabled(false);
        ArduinoOTA.onStart([]() { fb->fillScreen(BG); centered("updating...", 70, 2, AMBER); tft.drawRGBBitmap(0, 0, fb->getBuffer(), W, H); });
        ArduinoOTA.begin(); otaUp = true;
      }
      udp.stop(); udp.begin(VITALS_PORT);
    } else vTaskDelay(pdMS_TO_TICKS(3000));
  }
}

void setup() {
  Serial.begin(115200);
  prefs.begin("c5disp", false);
  level = constrain(prefs.getUChar("bright", 2), 0, 3);
  ledcAttach(PIN_BL, 5000, 8); setBrightness();
  pinMode(PIN_BOOT, INPUT_PULLUP);
  SPI.begin(PIN_SCK, PIN_MISO, PIN_MOSI, PIN_CS);
  tft.init(172, 320);
  tft.setSPISpeed(40000000);
  tft.setRotation(ROTATION);                                // landscape 320x172
  fb = new GFXcanvas16(W, H);
  Serial.println("c5_display " DISP_VERSION " (mobile node screen: presence, vitals, waveform)");
  WiFi.mode(WIFI_STA);
  WiFi.setHostname("deck-c5d");
  xTaskCreate(wifiTask, "wifi", 4096, NULL, 2, NULL);
  draw();
}

void loop() {
  static char line[1100];
  static uint32_t lastDraw = 0, lastBtn = 0; static bool btnWas = true;
  int n = udp.parsePacket();
  if (n > 0) {
    n = udp.read((uint8_t *)line, sizeof line - 1); line[max(n, 0)] = 0;
    if (parseLine(line)) { draw(); lastDraw = millis(); }
  }
  bool btn = digitalRead(PIN_BOOT);
  if (!btn && btnWas && millis() - lastBtn > 250) {
    lastBtn = millis(); level = (level + 1) % 4; setBrightness(); prefs.putUChar("bright", level);
  }
  btnWas = btn;
  if (millis() - lastDraw > 1000) { lastDraw = millis(); draw(); }   // status screens, and "NO DATA" when the lines stop
  ArduinoOTA.handle();
  delay(5);
}
