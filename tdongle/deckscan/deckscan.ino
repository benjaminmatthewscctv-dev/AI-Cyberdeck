// deckscan - a neutral WiFi + BLE survey scanner for the LilyGo T-Dongle S3, driven by the cyberdeck over USB.
//
// It lists what is on the air with signal strength, nothing more: WiFi access points (SSID, BSSID, channel, RSSI,
// encryption) and Bluetooth LE devices (address, name, RSSI, and the advertised manufacturer id / services as the
// device itself broadcasts them). It does not classify devices, does not target anyone, and stays idle until the
// host sends a command. One JSON object per line out; one command per line in.
//
// Commands (one per line): wifi | ble on | ble off | both on | both off | stop | status | help
//   wifi            run one WiFi access-point scan now, print each AP
//   ble on / off    start / stop the continuous BLE scan
//   both on / off   WiFi sweep every few seconds + BLE at the same time
//   stop            stop everything, go idle
#include <WiFi.h>
#include <BLEDevice.h>
#include <BLEScan.h>
#include <BLEAdvertisedDevice.h>

#define FW "deckscan 1.0.0"
static bool wifiOn = false, bleOn = false;
static uint32_t lastWifi = 0;
static const uint32_t WIFI_EVERY = 5000;
static BLEScan *bleScan = nullptr;

static void jesc(const char *s) {
  Serial.print('"');
  for (; s && *s; s++) {
    uint8_t c = *s;
    if (c == '"' || c == '\\') { Serial.print('\\'); Serial.print((char)c); }
    else if (c < 0x20) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); Serial.print(b); }
    else Serial.print((char)c);
  }
  Serial.print('"');
}

static const char *encName(wifi_auth_mode_t a) {
  switch (a) {
    case WIFI_AUTH_OPEN: return "open";
    case WIFI_AUTH_WEP: return "wep";
    case WIFI_AUTH_WPA_PSK: return "wpa";
    case WIFI_AUTH_WPA2_PSK: return "wpa2";
    case WIFI_AUTH_WPA_WPA2_PSK: return "wpa/wpa2";
    case WIFI_AUTH_WPA3_PSK: return "wpa3";
    case WIFI_AUTH_WPA2_WPA3_PSK: return "wpa2/wpa3";
    case WIFI_AUTH_WPA2_ENTERPRISE: return "wpa2-ent";
    default: return "other";
  }
}

static void wifiScan() {
  int n = WiFi.scanNetworks(false, true);  // blocking, include hidden
  Serial.printf("{\"ev\":\"wifi_begin\",\"count\":%d}\n", n < 0 ? 0 : n);
  for (int i = 0; i < n; i++) {
    uint8_t *b = WiFi.BSSID(i);
    Serial.print("{\"ev\":\"ap\",\"ssid\":");
    String s = WiFi.SSID(i);
    jesc(s.length() ? s.c_str() : "");
    Serial.printf(",\"hidden\":%s", s.length() ? "false" : "true");
    Serial.printf(",\"bssid\":\"%02X:%02X:%02X:%02X:%02X:%02X\"", b[0], b[1], b[2], b[3], b[4], b[5]);
    Serial.printf(",\"chan\":%d,\"rssi\":%d,\"enc\":", WiFi.channel(i), WiFi.RSSI(i));
    jesc(encName(WiFi.encryptionType(i)));
    Serial.println("}");
  }
  WiFi.scanDelete();
  Serial.println("{\"ev\":\"wifi_end\"}");
}

class BleCB : public BLEAdvertisedDeviceCallbacks {
  void onResult(BLEAdvertisedDevice d) override {
    Serial.print("{\"ev\":\"ble\",\"addr\":");
    jesc(d.getAddress().toString().c_str());
    Serial.print(",\"name\":");
    jesc(d.haveName() ? d.getName().c_str() : "");
    Serial.printf(",\"rssi\":%d", d.haveRSSI() ? d.getRSSI() : 0);
    if (d.haveManufacturerData()) {
      String m = d.getManufacturerData();
      if (m.length() >= 2) Serial.printf(",\"mfr\":\"%04X\"", (uint8_t)m[0] | ((uint8_t)m[1] << 8));
    }
    if (d.haveServiceUUID()) { Serial.print(",\"svc\":"); jesc(d.getServiceUUID().toString().c_str()); }
    Serial.println("}");
  }
};

static void bleStart() {
  if (bleOn) return;
  if (!bleScan) {
    BLEDevice::init("");
    bleScan = BLEDevice::getScan();
    bleScan->setAdvertisedDeviceCallbacks(new BleCB(), true);
    bleScan->setActiveScan(true);
    bleScan->setInterval(100);
    bleScan->setWindow(99);
  }
  bleScan->start(0, nullptr, false);  // 0 = run until stopped
  bleOn = true;
  Serial.println("{\"ev\":\"ok\",\"cmd\":\"ble on\"}");
}

static void bleStop() {
  if (bleOn && bleScan) { bleScan->stop(); bleScan->clearResults(); }
  bleOn = false;
}

static void status() {
  Serial.printf("{\"ev\":\"status\",\"fw\":\"%s\",\"wifi\":%s,\"ble\":%s,\"heap\":%u,\"mac\":\"%s\"}\n",
                FW, wifiOn ? "true" : "false", bleOn ? "true" : "false",
                (unsigned)ESP.getFreeHeap(), WiFi.macAddress().c_str());
}

static void handle(char *line) {
  for (char *p = line; *p; p++) *p = tolower(*p);
  if (!strcmp(line, "help"))
    Serial.println("{\"ev\":\"help\",\"cmds\":\"wifi | ble on|off | both on|off | stop | status | help\"}");
  else if (!strcmp(line, "wifi")) { Serial.println("{\"ev\":\"ok\",\"cmd\":\"wifi\"}"); wifiScan(); }
  else if (!strcmp(line, "ble on")) bleStart();
  else if (!strcmp(line, "ble off")) { bleStop(); Serial.println("{\"ev\":\"ok\",\"cmd\":\"ble off\"}"); }
  else if (!strcmp(line, "both on")) { wifiOn = true; lastWifi = 0; bleStart(); Serial.println("{\"ev\":\"ok\",\"cmd\":\"both on\"}"); }
  else if (!strcmp(line, "both off") || !strcmp(line, "stop")) { wifiOn = false; bleStop(); Serial.println("{\"ev\":\"ok\",\"cmd\":\"stop\"}"); }
  else if (!strcmp(line, "status")) status();
  else Serial.println("{\"ev\":\"err\",\"msg\":\"unknown (help)\"}");
}

void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 1500) delay(10);
  Serial.printf("{\"ev\":\"boot\",\"fw\":\"%s\",\"chip\":\"esp32s3\",\"mac\":\"%s\"}\n", FW, WiFi.macAddress().c_str());
}

void loop() {
  static char buf[64];
  static uint8_t n = 0;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') { buf[n] = 0; if (n) handle(buf); n = 0; }
    else if (n < sizeof buf - 1) buf[n++] = c;
  }
  if (wifiOn && millis() - lastWifi > WIFI_EVERY) { lastWifi = millis(); wifiScan(); }
  delay(5);
}
