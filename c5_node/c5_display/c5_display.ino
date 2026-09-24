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
// 0.5: the line may end in ";EXT,<unix>,<utc offset s>,<watch bpm|->,<watch age s>,<cam breaths|->,<conf%>,<cam bpm|->,<conf%>,
// <cam age s>,<room people|->" (vitals_feed.py): the watch's heart rate and the camera's estimates are shown under the waveform, and
// every 10 s one CSV row goes to the microSD card (/deck/vitals_YYYYMMDD.csv, local date and time from deckhub's clock - no NTP
// needed). The logs can be listed and downloaded over WiFi: http://deck-c5d.local/logs with the deck token (header X-Deck-Token or
// ?token=). A card put in later is picked up within 30 s.
// 0.6: 0.5's /log (WebServer::streamFile) froze the board for good on the first download - no crash, no reboot. The file now goes
// out in 1 KB pieces with a time limit per piece, and a 20 s task watchdog restarts the board if the loop ever hangs again.
// 0.7: the pieces go through WebServer's own chunked sendContent (0.6's raw client writes never reached curl); an update over WiFi
// feeds the watchdog from its progress callback (the upload blocks loop() for longer than 20 s) and reports why it failed - on USB
// serial and on the screen.
// 0.8: WiFi power save off. With the default modem sleep the display answered small packets but lost every frame of ~1000 bytes
// and up (ping -s 1000: 100 % loss; the dev board and UNO Q on the same WiFi: fine), which is why /log downloads and WiFi updates
// stalled. "/" now also reports the WiFi link (AP, channel, signal).
// 0.9: that link report showed the real cause - joined at -94 dBm on a 2.4 GHz AP (ch 1) while far stronger ones were in range
// (the Pi sees -45 dBm on 5 GHz): by default the ESP32 takes the FIRST AP it finds with the SSID. Now it scans every channel and
// joins the strongest (now -40 dBm on 5 GHz). But large frames were still lost at full signal: with only ~17 KB of internal RAM
// free, WiFi could not get buffers for them (0.4 had no web server/SD and worked). PSRAM was tried and broke networking outright
// (the WiFi/lwIP buffers moved there), so instead the frame buffer is 8-bit: a palette index per pixel (55 KB instead of 110 KB),
// turned into RGB565 one line at a time on the way to the panel.
// BOOT button: brightness (4 steps, kept in NVS). RGB LED: dim green while someone is present.
// Build/flash: tools/build_c5d.sh [COMx]   (WiFi list from the deck's shared arduino_secrets.h)
// Over WiFi (0.2+): tools/build_c5d.sh ota   - ArduinoOTA on deck-c5d.local, password = the deck token (DECK_TOKEN)
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <ArduinoOTA.h>
#include <SD.h>
#include <WebServer.h>
#include "esp_task_wdt.h"
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7789.h>
#include "arduino_secrets.h"

#define DISP_VERSION "0.9"
#define ROTATION  1            // landscape; confirmed on the mounted board 2026-09-24 (3 = upside down)
#define PIN_CS    23
#define PIN_DC    24
#define PIN_RST   26
#define PIN_SCK   7
#define PIN_MOSI  6
#define PIN_MISO  5          // (the SD card's; the LCD does not read)
#define PIN_BL    10
#define PIN_LED   8
#define PIN_BOOT  28
#define PIN_SD_CS 4            // the TF slot shares CLK/MOSI/MISO with the LCD
#define VITALS_PORT 5567
#define W 320
#define H 172

static const char *const wifiList[][2] = { WIFI_NETWORKS };
static const int WIFI_COUNT = sizeof wifiList / sizeof wifiList[0];

static Adafruit_ST7789 tft(&SPI, PIN_CS, PIN_DC, PIN_RST);
static GFXcanvas8 *fb;                                           // palette indices; see pal[] and push()
static WiFiUDP udp;
static Preferences prefs;

// ---------------------------------------------------------------- colours (RGB565)
// Colours are palette indices (col_t) into pal[] (RGB565); the page uses a dozen or two.
typedef uint8_t col_t;
static uint16_t pal[64]; static uint8_t npal = 0;
static col_t rgb(uint8_t r, uint8_t g, uint8_t b) { pal[npal] = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3); return npal++; }
static const col_t BG = rgb(10, 14, 20), PANEL = rgb(21, 28, 38), LINE = rgb(42, 52, 66);
static const col_t TEXT = rgb(232, 238, 244), DIM = rgb(122, 138, 154), FAINT = rgb(70, 82, 96);
static const col_t TEAL = rgb(60, 200, 190), CORAL = rgb(240, 120, 90), GREEN = rgb(70, 210, 110), AMBER = rgb(240, 180, 50);
static col_t dimmed(col_t c) {                                     // the half-bright version, added to the palette the first time
  uint16_t d = (pal[c] >> 1) & 0x7BEF;
  for (int i = 0; i < npal; i++) if (pal[i] == d) return i;
  if (npal >= sizeof pal / sizeof pal[0]) return c;
  pal[npal] = d; return npal++;
}

// ---------------------------------------------------------------- the latest line from deckhub
struct Vitals {
  bool have = false, live = false, occupied = false;
  char reason[20] = "";
  float ratio = 0, pktRate = 0;
  int rr = -1, rrConf = 0, hr = -1, hrConf = 0, windowS = 0;
  uint8_t wave[120]; int waveN = 0;
  uint32_t at = 0;
} vit;

struct Ext {                    // ";EXT" part: other references and deckhub's time
  bool have = false; uint32_t unix = 0, at = 0; int32_t tzoff = 0;
  int watch = -1, watchAge = 0, camHr = -1, camHrConf = 0, camAge = 0, room = -1; float camRr = -1; int camRrConf = 0;
} ext;
static bool sdOk = false; static uint32_t sdRows = 0, sdLastTry = 0; static char sdFile[40] = "";
static WebServer web(80);

static void parseExt(char *p) {  // p points after ";EXT,"
  Ext e; char *save, *tok = strtok_r(p, ",", &save); int f = 0;
  while (tok) {
    bool dash = *tok == '-' && tok[1] == 0;
    switch (f++) {
      case 0: e.unix = strtoul(tok, 0, 10); break;
      case 1: e.tzoff = atol(tok); break;
      case 2: e.watch = dash ? -1 : atoi(tok); break;
      case 3: e.watchAge = atoi(tok); break;
      case 4: e.camRr = dash ? -1 : atof(tok); break;
      case 5: e.camRrConf = atoi(tok); break;
      case 6: e.camHr = dash ? -1 : atoi(tok); break;
      case 7: e.camHrConf = atoi(tok); break;
      case 8: e.camAge = atoi(tok); break;
      case 9: e.room = dash ? -1 : atoi(tok); break;
    }
    tok = strtok_r(NULL, ",", &save);
  }
  if (f >= 10 && e.unix > 1600000000) { e.have = true; e.at = millis(); ext = e; }
}

static bool parseLine(char *s) {
  if (strncmp(s, "VIT1,", 5)) return false;
  char *semi = strchr(s, ';'); if (semi) *semi = 0;
  char *ex = semi ? strstr(semi + 1, ";EXT,") : NULL;                 // split the EXT part off before reading the waveform
  if (ex) { *ex = 0; parseExt(ex + 5); }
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
static void confBar(int x, int y, int w, int conf, col_t c) {
  fb->fillRoundRect(x, y, w, 5, 2, LINE);
  if (conf > 0) fb->fillRoundRect(x, y, max(5, w * min(conf, 100) / 100), 5, 2, c);
}

static void vitalCard(int x, int y, int w, int h, const char *title, const char *unit, int rate, int conf, col_t c, bool moving) {
  fb->fillRoundRect(x, y, w, h, 8, PANEL);
  fb->fillRect(x, y + 8, 3, h - 16, c);
  fb->setTextSize(1); fb->setTextColor(DIM); fb->setCursor(x + 10, y + 7); fb->print(title);
  char buf[12]; const char *note = ""; col_t vc = c;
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

static void centered(const char *s, int y, int size, col_t c) {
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

// The 8-bit frame buffer to the panel: one line of RGB565 at a time through the palette (640 bytes of RAM instead of 110 KB).
static void push() {
  static uint16_t line[W];
  const uint8_t *b = fb->getBuffer();
  tft.startWrite(); tft.setAddrWindow(0, 0, W, H);
  for (int y = 0; y < H; y++) {
    const uint8_t *r = b + y * W;
    for (int x = 0; x < W; x++) line[x] = pal[r[x]];
    tft.writePixels(line, W);
  }
  tft.endWrite();
}

static void draw() {
  fb->fillScreen(BG);
  bool fresh = vit.have && millis() - vit.at < 5000;
  bool live = fresh && vit.live;

  // header: presence
  col_t pc = (live && vit.occupied) ? GREEN : FAINT;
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
    if (ext.have && millis() - ext.at < 30000) {                  // the other references, right-aligned on the same row
      char r[48] = "", w[20] = "", c[24] = "";
      if (ext.watch >= 0) snprintf(w, sizeof w, ext.watchAge > 600 ? "watch %d (%dm)" : "watch %d bpm", ext.watch, ext.watchAge / 60);
      if (ext.camRr >= 0) snprintf(c, sizeof c, "cam br %.0f (%d%%)", ext.camRr, ext.camRrConf);
      snprintf(r, sizeof r, "%s%s%s", w, (w[0] && c[0]) ? "  " : "", c);
      fb->setTextColor(ext.watchAge > 600 ? FAINT : CORAL); fb->setCursor(310 - strlen(r) * 6, 100); fb->print(r);
    }
    if (vit.waveN > 2) {
      col_t wc = moving ? FAINT : TEAL;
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
  if (live) { snprintf(buf, sizeof buf, "CSI %.0f/s", vit.pktRate); fb->print(buf); }
  else fb->print("deck node");
  fb->setCursor(70, 160); fb->setTextColor(sdOk ? GREEN : FAINT);
  if (sdOk) { snprintf(buf, sizeof buf, "SD %lu rows", (unsigned long)sdRows); fb->print(buf); } else fb->print("no SD card");
  fb->setTextColor(FAINT);
  const char *nm = "not medical";
  fb->setCursor(W - 4 - strlen(nm) * 6, 160); fb->print(nm);

  panelSettings();
  push();
  rgbLedWrite(PIN_LED, 0, (live && vit.occupied) ? 12 : 0, 0);
}

// ---------------------------------------------------------------- microSD log
static void sdMount() {
  sdLastTry = millis();
  SD.end();
  sdOk = SD.begin(PIN_SD_CS, SPI, 20000000, "/sd", 4);
  if (sdOk && !SD.exists("/deck")) SD.mkdir("/deck");
  Serial.printf("microSD: %s\n", sdOk ? "mounted" : "no card");
}

static void sdLog() {                                           // one row every 10 s while deckhub is talking to us
  if (!sdOk) { if (millis() - sdLastTry > 30000) sdMount(); return; }
  if (!vit.have || millis() - vit.at > 5000 || !ext.have) return;
  time_t t = (time_t)(ext.unix + (millis() - ext.at) / 1000 + ext.tzoff); struct tm lt; gmtime_r(&t, &lt);
  char name[40]; snprintf(name, sizeof name, "/deck/vitals_%04d%02d%02d.csv", lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday);
  bool fresh = !SD.exists(name);
  File f = SD.open(name, FILE_APPEND);
  if (!f) { sdOk = false; return; }                             // card pulled: stop, and look for one again every 30 s
  if (fresh) {
    f.println("local_time,unix,csi_live,occupied,reason,activity_ratio,csi_breaths_min,csi_breath_conf,csi_heart_bpm,csi_heart_conf,"
              "csi_pkt_s,watch_bpm,watch_age_s,cam_breaths_min,cam_breath_conf,cam_heart_bpm,cam_heart_conf,cam_age_s,room_people");
    sdRows = 0;
  }
  if (strcmp(name, sdFile)) { strlcpy(sdFile, name, sizeof sdFile); if (!fresh) sdRows = 0; }
  f.printf("%04d-%02d-%02d %02d:%02d:%02d,%lu,%d,%d,%s,%.1f,%d,%d,%d,%d,%.0f,%d,%d,%.1f,%d,%d,%d,%d,%d\n",
           lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday, lt.tm_hour, lt.tm_min, lt.tm_sec, (unsigned long)(t - ext.tzoff),
           vit.live, vit.occupied, vit.reason, vit.ratio, vit.rr, vit.rrConf, vit.hr, vit.hrConf, vit.pktRate,
           ext.watch, ext.watchAge, ext.camRr, ext.camRrConf, ext.camHr, ext.camHrConf, ext.camAge, ext.room);
  f.close(); sdRows++;
}

static bool webAuth() {
  if (web.header("X-Deck-Token") == DECK_TOKEN || web.arg("token") == DECK_TOKEN) return true;
  web.send(401, "text/plain", "deck token missing or wrong\n"); return false;
}
static void webLogs() {
  if (!webAuth()) return;
  if (!sdOk) { web.send(503, "text/plain", "no SD card\n"); return; }
  String out = "";
  File d = SD.open("/deck");
  for (File f = d.openNextFile(); f; f = d.openNextFile()) { out += f.name(); out += "  "; out += String((unsigned long)f.size()); out += "\n"; f.close(); }
  d.close();
  web.send(200, "text/plain", out.length() ? out : String("(no logs yet)\n"));
}
static void webLog() {                                          // /log?f=vitals_20260924.csv
  if (!webAuth()) return;
  String n = web.arg("f");
  if (!sdOk || n.indexOf('/') >= 0 || n.indexOf("..") >= 0 || !n.endsWith(".csv")) { web.send(404, "text/plain", "no such log\n"); return; }
  File f = SD.open("/deck/" + n);
  if (!f) { web.send(404, "text/plain", "no such log\n"); return; }
  web.setContentLength(CONTENT_LENGTH_UNKNOWN);                     // chunked: WebServer frames each piece itself
  web.send(200, "text/csv", "");
  static char buf[1024];
  uint32_t t0 = millis();
  while (web.client().connected() && millis() - t0 < 60000) {
    int got = f.read((uint8_t *)buf, sizeof buf);
    if (got <= 0) break;
    web.sendContent(buf, got);
    esp_task_wdt_reset();
  }
  web.sendContent("");                                              // the terminating empty chunk
  f.close();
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
      WiFi.setSleep(false);                                     // see 0.8 above: power save lost the larger frames
      Serial.printf("joined %s as %s (ch %d, %d dBm)\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.channel(), WiFi.RSSI());
      MDNS.end(); MDNS.begin("deck-c5d");
      static bool otaUp = false;
      if (!otaUp) {                                             // updates over WiFi from then on (tools/build_c5d.sh ota)
        ArduinoOTA.setHostname("deck-c5d"); ArduinoOTA.setPassword(DECK_TOKEN); ArduinoOTA.setMdnsEnabled(false);
        ArduinoOTA.onStart([]() {
          Serial.printf("OTA start, free heap %u, largest block %u\n", (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getMaxAllocHeap());
          fb->fillScreen(BG); centered("updating...", 70, 2, AMBER); push();
        });
        ArduinoOTA.onProgress([](unsigned int done, unsigned int total) {
          esp_task_wdt_reset();                                   // the upload holds loop() for well over the 20 s watchdog
          static unsigned last = 0; unsigned pct = total ? done * 100 / total : 0;
          if (pct / 10 != last / 10) { last = pct; Serial.printf("OTA %u%%\n", pct); }
        });
        ArduinoOTA.onError([](ota_error_t e) {
          static const char *const why[] = { "auth failed", "begin failed", "connect failed", "receive failed", "end failed" };
          const char *w = (int)e < 5 ? why[(int)e] : "?";
          Serial.printf("OTA error %d: %s (Update: %s), free heap %u\n", (int)e, w, Update.errorString(), (unsigned)ESP.getFreeHeap());
          char msg[48]; snprintf(msg, sizeof msg, "update failed: %s", w);
          fb->fillScreen(BG); centered(msg, 70, 1, CORAL); push();
        });
        ArduinoOTA.onEnd([]() { Serial.println("OTA done, restarting"); });
        ArduinoOTA.begin(); web.begin(); otaUp = true;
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
  fb = new GFXcanvas8(W, H);
  sdMount();
  const char *hdrs[] = { "X-Deck-Token" }; web.collectHeaders(hdrs, 1);
  web.on("/logs", webLogs); web.on("/log", webLog);
  web.on("/", []() {
    char b[200];
    snprintf(b, sizeof b, "c5_display " DISP_VERSION "  /logs  /log?f=<name>  (deck token)\nwifi %s ch %d %d dBm ap %s, internal heap %u, psram %u\n",
             WiFi.SSID().c_str(), WiFi.channel(), WiFi.RSSI(), WiFi.BSSIDstr().c_str(),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL), (unsigned)ESP.getFreePsram());
    web.send(200, "text/plain", b);
  });
  Serial.println("c5_display " DISP_VERSION " (mobile node screen: presence, vitals, waveform)");
  Serial.printf("PSRAM %s, %u bytes; free internal heap %u\n", psramFound() ? "found" : "none", (unsigned)ESP.getPsramSize(),
                (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
  WiFi.mode(WIFI_STA);
  WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);                      // look at every AP with our SSID, both bands...
  WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);                  // ...and join the strongest, not the first found
  WiFi.setHostname("deck-c5d");
  xTaskCreate(wifiTask, "wifi", 4096, NULL, 2, NULL);
  draw();
  esp_task_wdt_config_t wdt = { .timeout_ms = 20000, .idle_core_mask = 0, .trigger_panic = true };   // a hung loop restarts the board
  if (esp_task_wdt_reconfigure(&wdt) != ESP_OK) esp_task_wdt_init(&wdt);
  esp_task_wdt_add(NULL);
}

void loop() {
  esp_task_wdt_reset();
  static char line[1100];
  static uint32_t lastDraw = 0, lastBtn = 0, lastLog = 0; static bool btnWas = true;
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
  if (millis() - lastLog > 10000) { lastLog = millis(); sdLog(); }
  ArduinoOTA.handle(); web.handleClient();
  delay(5);
}
