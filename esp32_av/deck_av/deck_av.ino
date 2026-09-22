// AI Cyberdeck - audio/video satellite for the LAFVIN ESP32-S3 1.69" LCD + CAM board (OV3660 camera, MAX98357 speaker amp, ST7789 LCD).
//
//   speaker   deckd streams PCM (text-to-speech, sounds) over TCP and it plays as it arrives
//   microphone  hold BOOT to talk: the recording is buffered in PSRAM and deckd fetches it, transcribes it and answers through the speaker
//   camera    deckd fetches JPEG frames (vision model snapshots, camera page on the display and the web dashboard)
//   BOOT      hold = push to talk, short tap = "look at this" (snapshot + vision model), double tap = stop speaking
//   LCD       status: network, deck link, what it is doing
//
// It joins the same WiFi as the GIGA (arduino_secrets.h of giga/deck_input is reused at build time - see tools/build_av.sh), finds deckd by
// its UDP beacon (port 47800) and announces itself to it on UDP 47803. deckd then talks to the TCP service below (port 47810).
// One request per connection, first line is the command, DECK_TOKEN must match:
//   JPG <token>\n                      ->  <len>\n + JPEG
//   PLAY <token> <rate> <bytes>\n + s16le mono PCM   ->  OK\n when played      (a new PLAY or STOP interrupts the current one)
//   STOP <token>\n                     ->  OK\n
//   VOL <token> <0..100>\n             ->  OK\n      GAIN <token> <quarters>\n  microphone gain, 4 = unity
//   MIC <token>\n                      ->  <bytes> <rate>\n + s16le mono PCM of the last push-to-talk recording
//   REC <token> <ms>\n                 ->  records for <ms> (max 20000) and answers like MIC
//   UPDATE <token> <bytes>\n + firmware .bin  ->  OK\n, then reboot into it    (WiFi firmware update)
//   INFO <token>\n                     ->  one line of JSON
#include <WiFi.h>
#include <WiFiUdp.h>
#include <Update.h>
#include <ESP_I2S.h>
#include <esp_camera.h>
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7789.h>
#include "arduino_secrets.h"

#define FW_VERSION "0.9"
#define SVC_PORT 47810
#define BEACON_PORT 47800
#define ANNOUNCE_PORT 47803

// ---- pins (vendor examples, see Lafvin/pal-firmware/docs/HARDWARE.md)
#define LCD_MOSI 39
#define LCD_SCK 38
#define LCD_CS 14
#define LCD_DC 10
#define LCD_RST 3
#define LCD_BL 13
#define MIC_WS 40
#define MIC_SCK 41
#define MIC_SD 42
#define SPK_DIN 45
#define SPK_BCLK 46
#define SPK_LRCLK 47
#define BOOT_BTN 0

static const char *const wifiList[][2] = { WIFI_NETWORKS };
static Adafruit_ST7789 lcd(&SPI, LCD_CS, LCD_DC, LCD_RST);
static I2SClass i2s, mic;
static WiFiServer server(SVC_PORT);
static WiFiUDP udp;
static IPAddress deckAddr; static bool deckKnown = false, camOk = false;
static volatile bool stopPlay = false; static int volumePct = 70; static uint32_t i2sRate = 0;
static char activity[24] = "starting"; static uint32_t frames = 0, plays = 0, records = 0;
#define MIC_RATE 16000
#define MIC_MAX_SECONDS 20
static int micGain = 8; static int32_t dcState = 0; static bool dcReady = false; static uint32_t warmup = 0;                                            // in quarters: 4 = unity, 8 = 2x
static int16_t *recBuf = NULL; static volatile uint32_t recLen = 0; static volatile bool recording = false;

// ---------------------------------------------------------------- LCD
static void drawStatus() {
  lcd.fillScreen(ST77XX_BLACK);
  lcd.setTextSize(2); lcd.setTextColor(0x3E57); lcd.setCursor(10, 24); lcd.print("DECK AV " FW_VERSION);
  lcd.setTextSize(1); lcd.setTextColor(ST77XX_WHITE);
  lcd.setCursor(10, 60); lcd.print("wifi  "); lcd.print(WiFi.status() == WL_CONNECTED ? WiFi.SSID() : String("not connected"));
  lcd.setCursor(10, 76); lcd.print("ip    "); lcd.print(WiFi.localIP());
  lcd.setCursor(10, 92); lcd.print("deck  "); if (deckKnown) lcd.print(deckAddr); else lcd.print("searching...");
  lcd.setCursor(10, 108); lcd.print("cam   "); lcd.print(camOk ? "OV3660 ok" : "FAILED");
  lcd.setCursor(10, 124); lcd.printf("vol   %d%%  cam %lu  say %lu  mic %lu", volumePct, (unsigned long)frames, (unsigned long)plays, (unsigned long)records);
  bool busy = strcmp(activity, "idle") != 0;
  lcd.fillRoundRect(10, 160, 220, 70, 12, busy ? 0x3E57 : 0x2124);
  lcd.setTextSize(3); lcd.setTextColor(busy ? ST77XX_BLACK : 0x8410);
  int16_t bx, by; uint16_t bw, bh; lcd.getTextBounds(activity, 0, 0, &bx, &by, &bw, &bh); lcd.setCursor(120 - bw / 2, 195 - bh / 2); lcd.print(activity);
}
static void setActivity(const char *a) { if (strcmp(a, activity)) { strncpy(activity, a, sizeof activity - 1); drawStatus(); } }

// ---------------------------------------------------------------- camera
static bool cameraBegin() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = 7; c.pin_d1 = 5; c.pin_d2 = 4; c.pin_d3 = 6; c.pin_d4 = 8; c.pin_d5 = 9; c.pin_d6 = 11; c.pin_d7 = 15;
  c.pin_xclk = 17; c.pin_pclk = 16; c.pin_vsync = 21; c.pin_href = 18; c.pin_sccb_sda = 1; c.pin_sccb_scl = 2; c.pin_pwdn = -1; c.pin_reset = -1;
  c.xclk_freq_hz = 20000000; c.pixel_format = PIXFORMAT_JPEG; c.frame_size = FRAMESIZE_VGA; c.jpeg_quality = 12;
  c.fb_count = 2; c.fb_location = CAMERA_FB_IN_PSRAM; c.grab_mode = CAMERA_GRAB_LATEST;
  if (esp_camera_init(&c) != ESP_OK) return false;
  sensor_t *s = esp_camera_sensor_get();
  if (s && s->id.PID == OV3660_PID) { s->set_vflip(s, 1); s->set_brightness(s, 1); s->set_saturation(s, -2); }
  return true;
}

// ---------------------------------------------------------------- speaker
static void speakerRate(uint32_t rate) {
  if (rate == i2sRate) return;
  if (i2sRate) i2s.end();
  i2s.setPins(SPK_BCLK, SPK_LRCLK, SPK_DIN);
  i2s.begin(I2S_MODE_STD, rate, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO);     // the MAX98357 mixes (L+R)/2: send the same sample twice
  i2sRate = rate;
  static int16_t hush[512] = {0};
  for (int k = 0; k < 6; k++) i2s.write((uint8_t *)hush, sizeof hush);             // flush the DMA buffers: they start full of noise
}
// While a sound plays the main loop is not running, so the play loop itself watches for the next request and the button:
// STOP is answered at once, anything else waits (PLAY also ends the current sound, so the new one starts right away).
static WiFiClient queued; static String queuedLine; static bool swallowPress = false;
static String readLine(WiFiClient &c);
static void pollDuringPlay() {
  if (digitalRead(BOOT_BTN) == LOW) { stopPlay = true; swallowPress = true; }   // a press while speaking: be quiet (and nothing more)
  if (queued) return;
  WiFiClient s = server.accept(); if (!s) return;
  s.setNoDelay(true);
  String line = readLine(s);
  if (line.startsWith("STOP ") && line.substring(5) == DECK_TOKEN) { stopPlay = true; s.print("OK\n"); s.stop(); return; }
  if (line.startsWith("PLAY ")) stopPlay = true;
  queued = s; queuedLine = line;
}
static void playStream(WiFiClient &c, uint32_t rate, uint32_t bytes) {
  static int16_t in[1024], out[2048];
  speakerRate(rate); stopPlay = false; plays++; setActivity("SPEAKING");
  uint32_t got = 0, idle = millis(); int gain = volumePct * 256 / 100; uint8_t odd = 0; bool haveOdd = false;
  const long FADE_SAMPLES = rate / 100; long fade = 0;
  uint32_t lastPoll = 0;
  while (got < bytes && !stopPlay && c.connected() && millis() - idle < 5000) {
    if (millis() - lastPoll > 30) { lastPoll = millis(); pollDuringPlay(); if (stopPlay) break; }
    int avail = c.available(); if (avail <= 0) { delay(2); continue; }
    uint8_t *p = (uint8_t *)in; int room = sizeof in - 1; if (haveOdd) { p[0] = odd; }
    int n = c.read(p + (haveOdd ? 1 : 0), min(min(avail, room), (int)(bytes - got)));
    if (n <= 0) continue;
    got += n; idle = millis(); n += haveOdd ? 1 : 0; haveOdd = n & 1; if (haveOdd) odd = p[n - 1];
    int samples = n / 2;
    for (int i = 0; i < samples; i++) {
      int v = (in[i] * gain) >> 8;
      if (fade < FADE_SAMPLES) v = (int)((long)v * fade++ / FADE_SAMPLES);          // ~10 ms fade-in: no click as the amp comes up
      v = v > 32767 ? 32767 : v < -32768 ? -32768 : v; out[2 * i] = out[2 * i + 1] = v;
    }
    i2s.write((uint8_t *)out, samples * 4);
  }
  memset(out, 0, sizeof out); for (int k = 0; k < 4; k++) i2s.write((uint8_t *)out, sizeof out);   // fade into silence, then stop the clocks:
  i2s.end(); i2sRate = 0;                                                            // an idle I2S bus keeps replaying its last DMA buffer (crackle / whine); without BCLK the MAX98357 mutes itself
  setActivity("idle");
}

// ---------------------------------------------------------------- microphone (ICS-43434, I2S on its own port)
// The mic sends 24-bit samples inside 32-bit frames; only the top bits carry signal, so each sample is shifted down to 16 bit.
static void recordStop();
static void recordPump();
static void recordStart() {
  if (recording || !recBuf) return;
  mic.setPins(MIC_SCK, MIC_WS, -1, MIC_SD);
  if (!mic.begin(I2S_MODE_STD, MIC_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT)) { setActivity("MIC FAIL"); return; }
  recLen = 0; dcState = 0; dcReady = false; warmup = MIC_RATE / 16; recording = true; setActivity("LISTENING");
}
static void recordPump() {
  if (!recording) return;
  static int32_t raw[256];
  uint32_t room = (uint32_t)MIC_RATE * MIC_MAX_SECONDS - recLen;
  if (!room) { recordStop(); return; }
  int n = mic.readBytes((char *)raw, sizeof raw);
  if (n <= 0) return;
  uint32_t got = n / 4; if (got > room) got = room;
  for (uint32_t i = 0; i < got; i++) {
    int32_t v = raw[i] >> 16;
    if (!dcReady) { dcState = v; dcReady = true; }                    // start the filter at the real offset instead of ringing down to it
    dcState += (v - dcState) >> 6;                                    // one-pole high pass at about 40 Hz: removes the offset and rumble
    v = ((v - dcState) * micGain) / 4;
    if (warmup) { warmup--; continue; }                               // the first 60 ms are the filter settling and the mic powering up
    recBuf[recLen++] = v > 32767 ? 32767 : v < -32768 ? -32768 : (int16_t)v;
  }
}
static void recordStop() {
  if (!recording) return;
  recording = false; mic.end(); records++;
  setActivity("idle");
}

// ---------------------------------------------------------------- service
static String readLine(WiFiClient &c) {
  String l; uint32_t t0 = millis();
  while (millis() - t0 < 3000 && l.length() < 120) { int ch = c.read(); if (ch < 0) { delay(1); continue; } if (ch == '\n') break; l += (char)ch; }
  l.trim(); return l;
}
static void handleLine(WiFiClient &c, String line);
static void handleClient(WiFiClient &c) { c.setNoDelay(true); handleLine(c, readLine(c)); }
static void handleLine(WiFiClient &c, String line) {
  int s1 = line.indexOf(' ');
  String cmd = s1 < 0 ? line : line.substring(0, s1), rest = s1 < 0 ? "" : line.substring(s1 + 1);
  int s2 = rest.indexOf(' '); String token = s2 < 0 ? rest : rest.substring(0, s2), args = s2 < 0 ? "" : rest.substring(s2 + 1);
  if (token != DECK_TOKEN) { c.print("!token\n"); return; }
  if (cmd == "JPG") {
    setActivity("CAMERA");
    camera_fb_t *fb = camOk ? esp_camera_fb_get() : NULL;
    if (!fb) { c.print("0\n"); } else { c.printf("%u\n", (unsigned)fb->len); c.write(fb->buf, fb->len); esp_camera_fb_return(fb); frames++; }
    setActivity("idle");
  } else if (cmd == "PLAY") {
    uint32_t rate = args.toInt(); int sp = args.indexOf(' '); uint32_t bytes = sp < 0 ? 0 : args.substring(sp + 1).toInt();
    if (rate < 8000 || rate > 48000 || !bytes) { c.print("!args\n"); return; }
    playStream(c, rate, bytes); c.print("OK\n");
  } else if (cmd == "REC") {
    uint32_t ms = args.toInt(); if (ms < 200) ms = 200; if (ms > MIC_MAX_SECONDS * 1000u) ms = MIC_MAX_SECONDS * 1000u;
    recordStart();
    if (!recording) { c.printf("0 %u\n", (unsigned)MIC_RATE); return; }   // mic did not start: an empty recording, never the previous one
    uint32_t t0 = millis();
    while (recording && millis() - t0 < ms) { recordPump(); delay(1); }
    recordStop();
    uint32_t n = recLen; c.printf("%u %u\n", (unsigned)(n * 2), (unsigned)MIC_RATE);
    for (uint32_t off = 0; off < n; off += 2048) c.write((uint8_t *)(recBuf + off), (n - off > 2048 ? 2048 : n - off) * 2);
  } else if (cmd == "MIC") {
    uint32_t n = recording ? 0 : recLen;                               // never hand out a recording that is still growing
    c.printf("%u %u\n", (unsigned)(n * 2), (unsigned)MIC_RATE);
    for (uint32_t off = 0; off < n; off += 2048) c.write((uint8_t *)(recBuf + off), (n - off > 2048 ? 2048 : n - off) * 2);
  } else if (cmd == "STOP") { stopPlay = true; c.print("OK\n"); }
  else if (cmd == "VOL") { volumePct = constrain(args.toInt(), 0, 100); c.print("OK\n"); drawStatus(); }
  else if (cmd == "GAIN") { micGain = constrain(args.toInt(), 1, 64); c.print("OK\n"); }
  else if (cmd == "INFO") { c.printf("{\"fw\":\"%s\",\"cam\":%s,\"mic\":%s,\"vol\":%d,\"frames\":%lu,\"plays\":%lu,\"records\":%lu,\"gain\":%d,\"rssi\":%d,\"heap\":%u,\"psram\":%u}\n", FW_VERSION, camOk ? "true" : "false", recBuf ? "true" : "false", volumePct, (unsigned long)frames, (unsigned long)plays, (unsigned long)records, micGain, WiFi.RSSI(), (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getFreePsram()); }
  else if (cmd == "UPDATE") {
    uint32_t bytes = args.toInt(); setActivity("UPDATING");
    if (!bytes || !Update.begin(bytes)) { c.print("!cannot start update\n"); setActivity("idle"); return; }
    static uint8_t buf[4096]; uint32_t got = 0, idle = millis();
    while (got < bytes && c.connected() && millis() - idle < 8000) { int n = c.read(buf, min((uint32_t)sizeof buf, bytes - got)); if (n <= 0) { delay(2); continue; } if (Update.write(buf, n) != (size_t)n) break; got += n; idle = millis(); }
    if (got == bytes && Update.end(true)) { c.print("OK\n"); c.flush(); delay(500); ESP.restart(); }
    Update.abort(); c.printf("!update failed at %u\n", (unsigned)got); setActivity("idle");
  } else c.print("!unknown\n");
}

// ---------------------------------------------------------------- network
static bool joinWifi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  deckKnown = false;
  for (unsigned i = 0; i < sizeof wifiList / sizeof wifiList[0]; i++) {
    if (!wifiList[i][0][0]) continue;
    WiFi.begin(wifiList[i][0], wifiList[i][1]);
    for (int t = 0; t < 40 && WiFi.status() != WL_CONNECTED; t++) delay(250);
    if (WiFi.status() == WL_CONNECTED) { WiFi.setSleep(false); udp.begin(BEACON_PORT); server.begin(); drawStatus(); return true; }
    WiFi.disconnect();
  }
  return false;
}
static void announce(const char *what) {
  if (!deckKnown) return;
  udp.beginPacket(deckAddr, ANNOUNCE_PORT); udp.printf("%s,%s,%d,%s", what, DECK_TOKEN, SVC_PORT, FW_VERSION); udp.endPacket();
}

void setup() {
  Serial.begin(115200);
  pinMode(BOOT_BTN, INPUT_PULLUP); pinMode(LCD_BL, OUTPUT); digitalWrite(LCD_BL, HIGH);
  SPI.begin(LCD_SCK, -1, LCD_MOSI, LCD_CS); lcd.init(240, 280); lcd.setRotation(0); lcd.setSPISpeed(40000000);
  camOk = cameraBegin();
  recBuf = (int16_t *)ps_malloc((size_t)MIC_RATE * MIC_MAX_SECONDS * sizeof(int16_t));    // 640 KB of PSRAM: 20 s of speech
  pinMode(SPK_DIN, OUTPUT); digitalWrite(SPK_DIN, LOW);                               // I2S starts only while something plays
  WiFi.mode(WIFI_STA); WiFi.setHostname("deck-av");
  drawStatus();
}

void loop() {
  static uint32_t lastAnnounce = 0, btnDown = 0; static bool wasDown = false;
  if (!joinWifi()) { setActivity("NO WIFI"); delay(2000); return; }
  if (!strcmp(activity, "starting") || !strcmp(activity, "NO WIFI")) setActivity("idle");
  int n = udp.parsePacket();
  if (n > 0) { char b[48]; n = udp.read(b, sizeof b - 1); b[max(n, 0)] = 0; if (!strncmp(b, "DECKD,", 6) && (!deckKnown || deckAddr != udp.remoteIP())) { deckAddr = udp.remoteIP(); deckKnown = true; lastAnnounce = 0; drawStatus(); } }
  if (deckKnown && millis() - lastAnnounce > 5000) { lastAnnounce = millis(); announce("DECKAV"); }
  if (queued) { WiFiClient q = queued; String l = queuedLine; queued = WiFiClient(); handleLine(q, l); q.stop(); }   // arrived while speaking
  WiFiClient c = server.accept();
  if (c) { handleClient(c); c.stop(); }
  bool down = digitalRead(BOOT_BTN) == LOW;
  if (swallowPress) { if (!down) swallowPress = false; wasDown = false; delay(2); return; }   // that press stopped speech: not a tap
  static uint32_t lastTapMs = 0;
  if (down && !wasDown) btnDown = millis();
  if (down && !recording && millis() - btnDown > 400) recordStart();     // held: push to talk
  recordPump();
  if (!down && wasDown) {
    uint32_t held = millis() - btnDown;
    if (recording) { recordStop(); announce(recLen > MIC_RATE / 4 ? "DECKAV_VOICE" : "DECKAV_SHORT"); }
    else if (held > 30) {
      if (millis() - lastTapMs < 600) announce("DECKAV_LONG");           // double tap: stop speaking
      else announce("DECKAV_BTN");                                       // single tap: look at this
      lastTapMs = millis();
    }
  }
  wasDown = down;
  delay(2);
}
