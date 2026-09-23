// c5_probe - find out what is wired to the C5 dev board.
//
// Findings 2026-09-23:
//   - The "SkyViper camera" is the SkyViper drone's Sonix camera/WiFi board. It talks MAVLink v2 at 115200 8N1 and transmits on
//     GPIO11 (the C5's TX label), so the C5 receives on 11 and sends on 12. It keeps sending REMOTE_LOG_BLOCK_STATUS (msg 185) from
//     sys 67 / comp 72, asking a flight controller for its flight log.
//   - Its own WiFi network SKYVIPER_3AFC80 (channel 9) came up once the C5 sent flight-controller heartbeats.
//   - GPIO23/24: no I2C device either way round.
//
// This version: flight-controller heartbeats as before, then joins the camera board's network and looks at what it serves:
// the web pages (status.html), and the RTSP video (DESCRIBE rtsp://192.168.99.1/media/stream2 and :5600/video1).
#include <WiFi.h>
#include "driver/gpio.h"

#define CAM_RX 11
#define CAM_TX 12

static uint16_t crcX25(const uint8_t *b, int n, uint16_t crc = 0xFFFF) {
  for (int i = 0; i < n; i++) { uint8_t t = b[i] ^ (uint8_t)crc; t ^= t << 4; crc = (crc >> 8) ^ ((uint16_t)t << 8) ^ ((uint16_t)t << 3) ^ (t >> 4); }
  return crc;
}
static void sendHeartbeat() {
  static uint8_t seq = 0;
  uint8_t f[21] = { 0xFD, 9, 0, 0, seq++, 1, 1, 0, 0, 0,  0, 0, 0, 0, 2, 3, 0x51, 3, 3 };
  uint16_t c = crcX25(f + 1, 18); uint8_t extra = 50; c = crcX25(&extra, 1, c);
  f[19] = c & 0xFF; f[20] = c >> 8;
  Serial1.write(f, sizeof f);
}

static void talk(const char *host, uint16_t port, const String &req, int maxShow) {
  WiFiClient c;
  Serial.printf("---- %s:%u\n", host, port);
  if (!c.connect(host, port, 3000)) { Serial.println("  (no connection)"); return; }
  c.print(req);
  uint32_t t0 = millis(); int shown = 0, total = 0;
  while (millis() - t0 < 3000 && (c.connected() || c.available())) {
    while (c.available()) { char ch = c.read(); total++; if (shown < maxShow) { Serial.print(ch >= 32 || ch == '\n' ? ch : ' '); shown++; } }
    delay(5);
  }
  Serial.printf("\n  (%d bytes)\n", total);
  c.stop();
}

void setup() {
  Serial.begin(115200);
  delay(2500);
  Serial.println("c5_probe v5: heartbeat the camera board, join its WiFi, look at its web pages and RTSP video");
  Serial1.begin(115200, SERIAL_8N1, CAM_RX, CAM_TX);
  gpio_set_direction((gpio_num_t)CAM_TX, GPIO_MODE_INPUT_OUTPUT_OD);
  gpio_pullup_en((gpio_num_t)CAM_TX);
  WiFi.mode(WIFI_STA);
}

void loop() {
  static uint32_t lastHb = 0; static bool done = false;
  if (millis() - lastHb >= 1000) { lastHb = millis(); sendHeartbeat(); }
  while (Serial1.available()) Serial1.read();
  if (done) { delay(10); return; }

  int n = WiFi.scanNetworks();
  String ssid; wifi_auth_mode_t auth = WIFI_AUTH_OPEN;
  for (int i = 0; i < n; i++) if (WiFi.SSID(i).startsWith("SKYVIPER")) { ssid = WiFi.SSID(i); auth = WiFi.encryptionType(i); }
  WiFi.scanDelete();
  if (!ssid.length()) { Serial.println("no SKYVIPER network yet"); delay(3000); return; }
  Serial.printf("found %s, security %d (0 = open)\n", ssid.c_str(), (int)auth);
  if (auth != WIFI_AUTH_OPEN) { Serial.println("it has a password - stopping here"); done = true; return; }
  WiFi.begin(ssid.c_str());
  for (int t = 0; t < 60 && WiFi.status() != WL_CONNECTED; t++) { delay(250); if (millis() - lastHb >= 1000) { lastHb = millis(); sendHeartbeat(); } }
  if (WiFi.status() != WL_CONNECTED) { Serial.println("could not join"); delay(3000); return; }
  Serial.printf("joined as %s, gateway %s\n", WiFi.localIP().toString().c_str(), WiFi.gatewayIP().toString().c_str());
  talk("192.168.99.1", 80, "GET /status.html HTTP/1.0\r\nHost: 192.168.99.1\r\n\r\n", 900);
  talk("192.168.99.1", 554, "DESCRIBE rtsp://192.168.99.1/media/stream2 RTSP/1.0\r\nCSeq: 1\r\nAccept: application/sdp\r\n\r\n", 1200);
  talk("192.168.99.1", 5600, "DESCRIBE rtsp://192.168.99.1:5600/video1 RTSP/1.0\r\nCSeq: 1\r\nAccept: application/sdp\r\n\r\n", 600);
  talk("192.168.99.1", 80, "GET /system.html HTTP/1.0\r\nHost: 192.168.99.1\r\n\r\n", 1500);
  Serial.println("==== done");
  done = true;
}
