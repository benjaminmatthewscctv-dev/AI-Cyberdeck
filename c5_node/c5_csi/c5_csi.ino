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
// Serial (USB) prints a status line every 2 s: network, deckhub address, CSI rate, drops.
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
#include "arduino_secrets.h"

#define NODE_VERSION  "0.3"
#define HUB_NAME      "deckhub"
#define CSI_PORT      5566
#define CSI_PING_MS   10
#define CSI_MAX_LEN   640                     // int8 values per packet (HE20 on the C5 is below this)

static const char *const wifiList[][2] = { WIFI_NETWORKS };
static const int WIFI_COUNT = sizeof wifiList / sizeof wifiList[0];

struct CsiItem { uint8_t mac[6]; wifi_pkt_rx_ctrl_t rx; uint16_t len; bool firstInvalid; int8_t buf[CSI_MAX_LEN]; };
static QueueHandle_t csiQueue;
static IPAddress hub;
static volatile uint32_t captured = 0, sent = 0, dropped = 0;
static esp_ping_handle_t pinger = NULL;
static int netIdx = -1;
static Preferences prefs;                               // remembers deckhub's address per network

// ---------------------------------------------------------------- capture (WiFi task: copy and hand over, never block)
static void onCsi(void *, wifi_csi_info_t *info) {
  if (!info || !info->buf || info->len <= 0) return;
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

// ---------------------------------------------------------------- WiFi and deckhub
static bool joinNext() {
  for (int k = 0; k < WIFI_COUNT; k++) {
    netIdx = (netIdx + 1) % WIFI_COUNT;
    if (!wifiList[netIdx][0][0]) continue;
    Serial.printf("joining %s\n", wifiList[netIdx][0]);
    WiFi.disconnect(true); delay(200);
    WiFi.begin(wifiList[netIdx][0], wifiList[netIdx][1]);
    for (int t = 0; t < 60 && WiFi.status() != WL_CONNECTED; t++) delay(250);
    if (WiFi.status() == WL_CONNECTED) {
      WiFi.setSleep(false);                                 // power save would make the CSI rate bursty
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
  WiFi.mode(WIFI_STA);
  WiFi.setHostname("deck-c5");
  MDNS.begin("deck-c5");
}

void loop() {
  static uint32_t joinedAt = 0, lastFind = 0, lastStatus = 0, lastSent = 0, lastCaptured = 0;
  if (WiFi.status() != WL_CONNECTED) {
    pingerStop(); hub = IPAddress();
    if (!joinNext()) { delay(2000); return; }
    joinedAt = millis(); lastFind = 0;
    rememberedHub();
    csiStart(); pingerStart();
  }
  if (!hub && millis() - lastFind > 3000) {
    lastFind = millis();
    if (!findHub() && millis() - joinedAt > 20000) {
      Serial.printf("deckhub not found on %s - trying the next network\n", WiFi.SSID().c_str());
      WiFi.disconnect(true); return;
    }
  } else if (hub && millis() - lastFind > 60000) { lastFind = millis(); findHub(); }   // it may have moved
  if (millis() - lastStatus >= 2000) {
    float dt = (millis() - lastStatus) / 1000.0f; lastStatus = millis();
    Serial.printf("%s %s -> %s  csi %.0f/s  sent %.0f/s  dropped %lu  rssi %d\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(),
                  hub ? hub.toString().c_str() : "(looking for deckhub)", (captured - lastCaptured) / dt, (sent - lastSent) / dt,
                  (unsigned long)dropped, WiFi.RSSI());
    lastCaptured = captured; lastSent = sent;
  }
  delay(20);
}
