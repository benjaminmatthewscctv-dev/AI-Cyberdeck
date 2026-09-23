// c5_csi - the ESP32-C5 mobile node's WiFi sensing: CSI to deckhub for presence and vitals.
//
// A port of Dev-tech/firmware/esp32c5-csi (ESP-IDF) to the Arduino core (3.3.x = ESP-IDF 5.5), so it builds with the rest of the
// deck and shares its WiFi list. Same behaviour and the same wire format, so the Dev-tech host (csi-dash, running on deckhub)
// needs no changes:
//   - joins WiFi as a station and pings the gateway every CSI_PING_MS to get a steady stream of received packets,
//   - captures CSI on each one and sends one esp-csi compatible line per packet to deckhub, UDP 5566:
//       CSI_DATA,STA,<mac>,<rssi>,<rate>,<sig_mode>,...,<len>,<first_word>,"[i0,q0,i1,q1,...]"
//     (the C5 does not report the legacy 802.11n fields; they are 0, exactly as the Dev-tech firmware does it).
//
// deckhub is found by name (mDNS, deckhub.local). A network on which it cannot be found in 20 s is left for the next one in the
// list: one access point of "TechUP Huntsville" hands out a separate 10.81.x subnet that cannot reach the Pi.
// Serial (USB) prints a status line every 2 s: network, deckhub address, CSI rate, drops, camera.
//
// The camera (0.4): the SkyViper drone's Sonix camera/WiFi board, wired to the C5's TX/RX pins. Found 2026-09-23:
//   - it talks MAVLink v2 at 115200 8N1 and transmits on GPIO11 (the TX label), so the C5 receives on 11 and sends on 12;
//   - it brings its WiFi up only once it hears a flight controller, so the C5 sends it a MAVLink HEARTBEAT (sys 1, quadrotor,
//     ArduPilot) every second - open-drain, the C5 only ever pulls the line low;
//   - its video is RTSP (rtsp://<camera>/media/stream2), served over WiFi, not over the wires.
// The camera runs in station mode (WIFI.TXT on its microSD, c5_node/camera_sd/) and joins "deck-cam", a small network this C5
// hosts on 192.168.77.0/24 next to its own WiFi link (same radio, same channel). The C5 routes between the two (lwIP IP
// forwarding, no NAT), so deckhub reaches the camera at 192.168.77.2 with one route: 192.168.77.0/24 via the C5 (pi/c5-camera
// sets it up and pulls the video). CSI is taken only from packets sent by the access point the C5 pings, so the camera's
// video traffic does not end up in the breathing/heart-rate data.
//
// Build/flash: tools/build_c5.sh [COMx]   (WiFi list from the deck's shared arduino_secrets.h)
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include "esp_wifi.h"
#include "ping/ping_sock.h"
#include "lwip/ip_addr.h"
#include "lwip/sockets.h"
#include "driver/gpio.h"
#include "arduino_secrets.h"

#define NODE_VERSION  "0.4"
#define HUB_NAME      "deckhub"
#define CSI_PORT      5566
#define CSI_PING_MS   10
#define CSI_MAX_LEN   640                     // int8 values per packet (HE20 on the C5 is below this)
#define CAM_RX        11                      // the camera board transmits on the pin labelled TX
#define CAM_TX        12
#define CAM_NET       192, 168, 77            // deck-cam; the camera gets .2 (first DHCP lease)
// The wire relay to the display is OFF (DISP_RELAY 0): the display board (Waveshare ESP32-C5-LCD-1.47, c5_node/c5_display) gets
// its vitals from deckhub over WiFi, and its GPIO23/24 are its LCD's CS/DC - wiring them to this board fought the screen (the
// wires were removed 2026-09-23). UART0 is still parked on 23/24 only to get it off the camera's GPIO11/12 (see camStart).
// With DISP_RELAY 1, "VIT1,..." lines received on UDP 5567 go out on DISP_TX (open-drain, 115200 8N1) to a display on free pins.
#define DISP_RELAY    0
#define DISP_TX       23
#define DISP_RX       24
#define VITALS_PORT   5567

static const char *const wifiList[][2] = { WIFI_NETWORKS };
static const int WIFI_COUNT = sizeof wifiList / sizeof wifiList[0];

struct CsiItem { uint8_t mac[6]; wifi_pkt_rx_ctrl_t rx; uint16_t len; bool firstInvalid; int8_t buf[CSI_MAX_LEN]; };
static QueueHandle_t csiQueue;
static IPAddress hub;
static volatile uint32_t captured = 0, sent = 0, dropped = 0;
static esp_ping_handle_t pinger = NULL;
static int netIdx = -1;
static Preferences prefs;                               // remembers deckhub's address per network
static uint8_t apBssid[6];                              // CSI only from this transmitter (the access point being pinged)
static volatile bool haveBssid = false;
static uint32_t camBytes = 0, camFrames = 0;
static uint8_t camSample[16]; static int camSampleN = 0;       // the latest bytes, for the status line

// ---------------------------------------------------------------- capture (WiFi task: copy and hand over, never block)
static void onCsi(void *, wifi_csi_info_t *info) {
  if (!info || !info->buf || info->len <= 0) return;
  if (!haveBssid || memcmp(info->mac, apBssid, 6) != 0) return;   // not our access point (e.g. the camera on deck-cam)
  static CsiItem it;                                    // the WiFi task is the only caller
  uint16_t len = info->len > CSI_MAX_LEN ? CSI_MAX_LEN : info->len;
  memcpy(it.mac, info->mac, 6); it.rx = info->rx_ctrl; it.len = len; it.firstInvalid = info->first_word_invalid;
  memcpy(it.buf, info->buf, len);
  captured++;
  if (xQueueSend(csiQueue, &it, 0) != pdTRUE) dropped++;
}

// ---------------------------------------------------------------- formatting and sending (own task)
static size_t formatLine(const CsiItem &it, char *out, size_t sz) {
  const wifi_pkt_rx_ctrl_t &rc = it.rx;
#if CONFIG_SOC_WIFI_HE_SUPPORT
  unsigned sigMode = 0, mcs = 0, bw = 0, smoothing = 0, notSounding = 0, aggregation = 0, stbc = 0, fec = 0, sgi = 0, ampdu = 0, ant = 0;
  unsigned secondary = rc.second;
#else
  unsigned sigMode = rc.sig_mode, mcs = rc.mcs, bw = rc.cwb, smoothing = rc.smoothing, notSounding = rc.not_sounding,
           aggregation = rc.aggregation, stbc = rc.stbc, fec = rc.fec_coding, sgi = rc.sgi, ampdu = rc.ampdu_cnt, ant = rc.ant;
  unsigned secondary = rc.secondary_channel;
#endif
  int n = snprintf(out, sz, "CSI_DATA,STA,%02x:%02x:%02x:%02x:%02x:%02x,%d,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%d,%u,%u,%u,%lu,%u,%u,%u,%u,%u,\"[",
                   it.mac[0], it.mac[1], it.mac[2], it.mac[3], it.mac[4], it.mac[5],
                   (int)rc.rssi, (unsigned)rc.rate, sigMode, mcs, bw, smoothing, notSounding, aggregation, stbc, fec, sgi,
                   (int)rc.noise_floor, ampdu, (unsigned)rc.channel, secondary, (unsigned long)rc.timestamp, ant,
                   (unsigned)rc.sig_len, (unsigned)rc.rx_state, (unsigned)it.len, it.firstInvalid ? 1u : 0u);
  if (n < 0 || (size_t)n >= sz) return 0;
  size_t pos = n;
  for (uint16_t i = 0; i < it.len; i++) {
    int m = snprintf(out + pos, sz - pos, (i + 1 < it.len) ? "%d," : "%d", it.buf[i]);
    if (m < 0 || (size_t)m >= sz - pos) return 0;         // would be truncated: drop rather than send a malformed line
    pos += m;
  }
  int t = snprintf(out + pos, sz - pos, "]\"");
  if (t < 0 || (size_t)t >= sz - pos) return 0;
  return pos + t;
}

// A plain lwIP socket, not WiFiUDP: WiFiUDP buffers at most 1460 bytes and silently cuts longer datagrams, and an HE20 CSI line is
// about 2 KB - the host then (rightly) rejects the truncated line. sendto() lets IP fragment it.
static void senderTask(void *) {
  static CsiItem it; static char line[4096];
  int sock = -1;
  for (;;) {
    if (xQueueReceive(csiQueue, &it, portMAX_DELAY) != pdTRUE) continue;
    if (!hub || WiFi.status() != WL_CONNECTED) continue;
    if (sock < 0) sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    size_t n = formatLine(it, line, sizeof line);
    if (!n || sock < 0) { dropped++; continue; }
    struct sockaddr_in to = {}; to.sin_family = AF_INET; to.sin_port = htons(CSI_PORT); to.sin_addr.s_addr = (uint32_t)hub;
    if (sendto(sock, line, n, 0, (struct sockaddr *)&to, sizeof to) == (int)n) sent++;
    else { dropped++; close(sock); sock = -1; }
  }
}

// ---------------------------------------------------------------- steady packets: ping the gateway
static void pingerStop() { if (pinger) { esp_ping_stop(pinger); esp_ping_delete_session(pinger); pinger = NULL; } }
static void pingerStart() {
  pingerStop();
  IPAddress gw = WiFi.gatewayIP();
  esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
  IP_ADDR4(&cfg.target_addr, gw[0], gw[1], gw[2], gw[3]);
  cfg.count = ESP_PING_COUNT_INFINITE; cfg.interval_ms = CSI_PING_MS; cfg.timeout_ms = 1000; cfg.data_size = 1; cfg.task_stack_size = 4096;
  esp_ping_callbacks_t cbs = {};
  if (esp_ping_new_session(&cfg, &cbs, &pinger) == ESP_OK) esp_ping_start(pinger);
}

static void csiStart() {
  wifi_csi_config_t c; memset(&c, 0, sizeof c);
#if CONFIG_SOC_WIFI_HE_SUPPORT
  c.enable = 1; c.acquire_csi_legacy = 1; c.acquire_csi_ht20 = 1; c.acquire_csi_ht40 = 1; c.acquire_csi_su = 1; c.acquire_csi_mu = 1;
#else
  c.lltf_en = true; c.htltf_en = true; c.stbc_htltf2_en = true; c.ltf_merge_en = true; c.channel_filter_en = false; c.manu_scale = false; c.shift = 0;
#endif
  esp_wifi_set_csi_config(&c);
  esp_wifi_set_csi_rx_cb(onCsi, NULL);
  esp_wifi_set_csi(true);
}

// ---------------------------------------------------------------- the camera board: be its flight controller
static uint16_t crcX25(const uint8_t *b, int n, uint16_t crc = 0xFFFF) {
  for (int i = 0; i < n; i++) { uint8_t t = b[i] ^ (uint8_t)crc; t ^= t << 4; crc = (crc >> 8) ^ ((uint16_t)t << 8) ^ ((uint16_t)t << 3) ^ (t >> 4); }
  return crc;
}
static void camHeartbeat() {                            // MAVLink v2 HEARTBEAT from sys 1 / comp 1: quadrotor, ArduPilot, standby
  static uint8_t seq = 0;
  uint8_t f[21] = { 0xFD, 9, 0, 0, seq++, 1, 1, 0, 0, 0,  0, 0, 0, 0, 2, 3, 0x51, 3, 3 };
  uint16_t c = crcX25(f + 1, 18); uint8_t extra = 50; c = crcX25(&extra, 1, c);
  f[19] = c & 0xFF; f[20] = c >> 8;
  Serial1.write(f, sizeof f);
}
// UART0 comes out of reset on GPIO11/12 - the camera's pins - and keeps DRIVING GPIO11 as its TX unless moved: that held the line
// high against the camera's own TX (the camera then looked silent) and echoed UART0's output into the camera input. So UART0 is
// moved to the display's pins first, the camera pins are made plain inputs, and only then is UART1 attached to them.
static void camStart() {
  Serial0.begin(115200, SERIAL_8N1, DISP_RX, DISP_TX);     // the display link (see dispPoll), and off GPIO11/12
  gpio_set_direction((gpio_num_t)DISP_TX, GPIO_MODE_INPUT_OUTPUT_OD);
  gpio_pullup_en((gpio_num_t)DISP_TX);
  pinMode(CAM_RX, INPUT); pinMode(CAM_TX, INPUT);
  Serial1.begin(115200, SERIAL_8N1, CAM_RX, CAM_TX);
  gpio_set_direction((gpio_num_t)CAM_TX, GPIO_MODE_INPUT_OUTPUT_OD);   // only ever pull low: safe whichever way it is wired
  gpio_pullup_en((gpio_num_t)CAM_TX);
}
static void camPoll() {
  static uint32_t lastHb = 0;
  while (Serial1.available()) {
    int c = Serial1.read(); camBytes++;
    if (c == 0xFD || c == 0xFE) camFrames++;               // MAVLink v2 / v1 frame starts (a rough count)
    if (camSampleN < (int)sizeof camSample) camSample[camSampleN++] = c;
  }
  if (millis() - lastHb >= 1000) { lastHb = millis(); camHeartbeat(); }
}
static int camClients() { wifi_sta_list_t l; return esp_wifi_ap_get_sta_list(&l) == ESP_OK ? l.num : 0; }

// ---------------------------------------------------------------- the display board: vitals from deckhub, passed on
static WiFiUDP vitalsUdp;
static uint32_t vitalsLines = 0, vitalsAt = 0;
static void dispStart() {                                 // (Serial0 itself is set up in camStart)
  vitalsUdp.begin(VITALS_PORT);
}
static void dispPoll() {
  static char line[1024];
  int n = vitalsUdp.parsePacket();
  if (n > 0) {
    n = vitalsUdp.read((uint8_t *)line, sizeof line - 2);
    if (n > 5 && !memcmp(line, "VIT1,", 5)) { line[n++] = '\n'; if (DISP_RELAY) Serial0.write((uint8_t *)line, n); vitalsLines++; vitalsAt = millis(); }
  }
  static uint32_t lastNoLink = 0;                        // nothing from deckhub for 5 s: say so, the display shows it
  if (DISP_RELAY && millis() - vitalsAt > 5000 && millis() - lastNoLink > 2000) {
    lastNoLink = millis();
    Serial0.print(WiFi.status() == WL_CONNECTED ? "VIT1,0,0,no deckhub,0,-,0,-,0,0,0;\n" : "VIT1,0,0,no wifi,0,-,0,-,0,0,0;\n");
  }
  while (Serial0.available()) Serial0.read();            // (nothing expected back yet)
}

// ---------------------------------------------------------------- WiFi and deckhub
static bool joinNext() {
  for (int k = 0; k < WIFI_COUNT; k++) {
    netIdx = (netIdx + 1) % WIFI_COUNT;
    if (!wifiList[netIdx][0][0]) continue;
    Serial.printf("joining %s\n", wifiList[netIdx][0]);
    WiFi.disconnect(false); delay(200);                    // (false: keep deck-cam up for the camera)
    WiFi.begin(wifiList[netIdx][0], wifiList[netIdx][1]);
    for (int t = 0; t < 60 && WiFi.status() != WL_CONNECTED; t++) delay(250);
    if (WiFi.status() == WL_CONNECTED) {
      WiFi.setSleep(false);                                 // power save would make the CSI rate bursty
      memcpy(apBssid, WiFi.BSSID(), 6); haveBssid = true;
      Serial.printf("joined %s as %s (channel %d, %d dBm)\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.channel(), WiFi.RSSI());
      return true;
    }
  }
  return false;
}

// mDNS over WiFi multicast is unreliable on some access points, so an address found once is kept per network (NVS) and used at
// once after a restart; a failed lookup then no longer sends the node to another network.
static String hubKey() { String k = "hub_" + WiFi.SSID(); k.replace(" ", "_"); return k.substring(0, 15); }
static bool rememberedHub() {
  String ip = prefs.getString(hubKey().c_str(), "");
  IPAddress a;
  if (ip.length() && a.fromString(ip)) { hub = a; Serial.printf("deckhub (remembered) is %s\n", ip.c_str()); return true; }
  return false;
}
static bool findHub() {
  IPAddress ip = MDNS.queryHost(HUB_NAME, 2000);
  if (ip == IPAddress()) return false;
  if (ip != hub) {
    Serial.printf("deckhub is %s\n", ip.toString().c_str());
    prefs.putString(hubKey().c_str(), ip.toString());
  }
  hub = ip; return true;
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("c5_csi " NODE_VERSION " (deck mobile node, CSI to deckhub:5566)");
  csiQueue = xQueueCreate(32, sizeof(CsiItem));
  xTaskCreate(senderTask, "csi_send", 6144, NULL, 4, NULL);
  prefs.begin("c5node", false);
  camStart();
  WiFi.mode(WIFI_AP_STA);
  WiFi.softAPConfig(IPAddress(CAM_NET, 1), IPAddress(CAM_NET, 1), IPAddress(255, 255, 255, 0), IPAddress(CAM_NET, 2));
  WiFi.softAP(CAM_AP_SSID, CAM_AP_PASS, 1, 0, 2);          // the channel follows the station link once it is joined
  dispStart();                                             // (after WiFi is up: its UDP socket needs the network stack)
  WiFi.setHostname("deck-c5");
  MDNS.begin("deck-c5");
}

void loop() {
  static uint32_t joinedAt = 0, lastFind = 0, lastStatus = 0, lastSent = 0, lastCaptured = 0;
  camPoll();
  dispPoll();
  if (WiFi.status() != WL_CONNECTED) {
    pingerStop(); hub = IPAddress(); haveBssid = false;
    if (!joinNext()) { delay(2000); return; }
    joinedAt = millis(); lastFind = 0;
    rememberedHub();
    csiStart(); pingerStart();
  }
  if (!hub && millis() - lastFind > 3000) {
    lastFind = millis();
    if (!findHub() && millis() - joinedAt > 20000) {
      Serial.printf("deckhub not found on %s - trying the next network\n", WiFi.SSID().c_str());
      WiFi.disconnect(false); return;
    }
  } else if (hub && millis() - lastFind > 60000) { lastFind = millis(); findHub(); }   // it may have moved
  if (millis() - lastStatus >= 2000) {
    float dt = (millis() - lastStatus) / 1000.0f; lastStatus = millis();
    Serial.printf("%s %s -> %s  csi %.0f/s  sent %.0f/s  dropped %lu  rssi %d\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(),
                  hub ? hub.toString().c_str() : "(looking for deckhub)", (captured - lastCaptured) / dt, (sent - lastSent) / dt,
                  (unsigned long)dropped, WiFi.RSSI());
    Serial.printf("  camera: %lu MAVLink frame starts (%lu bytes) from the SkyViper board, latest:", (unsigned long)camFrames, (unsigned long)camBytes);
    for (int i = 0; i < camSampleN; i++) Serial.printf(" %02X", camSample[i]);
    camSampleN = 0;
    Serial.printf("; deck-cam clients %d | display: %lu vitals lines\n", camClients(), (unsigned long)vitalsLines);
    lastCaptured = captured; lastSent = sent;
  }
  delay(5);                                               // (camPoll: the camera's UART and its heartbeat)
}
