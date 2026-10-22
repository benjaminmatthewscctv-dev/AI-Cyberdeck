// WiFi transport. A background thread joins one of the networks in arduino_secrets.h, finds deckd on the UNO Q, and keeps two TCP
// connections open. Finding deckd works on any network the GIGA can join - home WiFi, the phone's hotspot, a hotel network - in
// this order, so a changed address never needs a reflash (2026-10-15):
//   1. DECK_HOST when set (a fixed address)          2. deckd's UDP beacon on 47800 (one a second, broadcast)
//   3. the GIGA's own "DECK?" probe, broadcast every 2 s - deckd answers it unicast, which gets through access points that
//      swallow broadcasts            4. the address that worked last time          5. the DECK_HOSTS list from arduino_secrets.h
//   6. a sweep of the GIGA's own /24 on the control port (a few hosts per pass, ~40 s for the whole subnet) when nothing else has
//      answered for 20 s. The INFO page's WiFi line says which step it is on.
//   control  - the same line protocol as on USB serial, plus "I,..." input events that deckd injects into Linux through uinput
//   service  - deckd sends "F<len>\n" + a JPEG; the thread forwards it to the DiaGauge on the USB-A host port and answers ".\n"
//              "T\n" turns the connection into a transparent tunnel to the gauge's serial port (remote deck.py, gauge firmware update)
//              "O<len>,<crc32 hex>\n" + a sketch .bin = over-the-air update of this GIGA (UPDATE.BIN in QSPI, applied by the bootloader)
// The main loop owns the control socket once netCtrlUp is set; the thread owns everything else.
#pragma once
#include <WiFi.h>
#include <WiFiUdp.h>
#include <mbed.h>
#include <Arduino_Portenta_OTA.h>
#include "WhdSTAInterface.h"
#include "arduino_secrets.h"
#include "gauge_host.h"

#define BEACON_PORT   47800
#define FRAME_MAX     (96 * 1024)

struct NetInfo { volatile bool wifi, display, gauge; volatile uint32_t frames, lastFrameMs, lastFrameBytes; char ssid[33]; char ip[20]; char host[20]; char note[64]; };
static NetInfo netInfo;
static volatile bool netCtrlUp = false;
// The service link moves whole frames and firmware images, so it uses a raw mbed socket: Arduino's WiFiClient passes everything
// through a 256-byte ring buffer filled by a polling thread, which limits it to a few KB/s.
class SvcSock {
  TCPSocket *s = NULL; bool up = false;
public:
  bool connect(IPAddress ip, uint16_t port) {
    stop();
    char a[20]; snprintf(a, sizeof a, "%d.%d.%d.%d", ip[0], ip[1], ip[2], ip[3]);
    s = new TCPSocket();
    if (!s || s->open(WiFi.getNetwork()) != NSAPI_ERROR_OK) { stop(); return false; }
    s->set_timeout(4000);
    if (s->connect(SocketAddress(a, port)) != NSAPI_ERROR_OK) { stop(); return false; }
    s->set_timeout(20); up = true; return true;
  }
  void setTimeout(int ms) { if (s) s->set_timeout(ms); }
  bool connected() { return up; }
  int read(uint8_t *dst, uint32_t len) {                            // > 0 bytes, -1 nothing yet (or link lost: see connected())
    if (!up) return -1;
    nsapi_size_or_error_t r = s->recv(dst, len);
    if (r > 0) return r;
    if (r != NSAPI_ERROR_WOULD_BLOCK) up = false;
    return -1;
  }
  int read() { uint8_t c; return read(&c, 1) == 1 ? c : -1; }
  size_t write(const uint8_t *d, size_t len) {
    size_t sent = 0; uint32_t t0 = millis();
    while (up && sent < len && millis() - t0 < 5000) {
      nsapi_size_or_error_t r = s->send(d + sent, len - sent);
      if (r > 0) { sent += r; t0 = millis(); } else if (r != NSAPI_ERROR_WOULD_BLOCK) up = false;
    }
    return sent;
  }
  void print(const char *t) { write((const uint8_t *)t, strlen(t)); }
  void flush() {}
  void stop() { up = false; if (s) { s->close(); delete s; s = NULL; } }
};
static WiFiClient ctrlClient; static SvcSock dispClient;
static WiFiUDP beacon;
static GaugeHost gaugeHost;
static IPAddress deckAddr; static uint16_t deckCtrlPort = 0, deckDispPort = 0; static bool deckKnown = false;
static IPAddress lastGood; static bool lastGoodValid = false;        // the deckd address that answered last (survives a dropped link)
static IPAddress badAddr; static uint32_t badUntil = 0;              // an address whose beacon arrives but whose port never answers (a bridged
                                                                     // broadcast from another subnet) is ignored for 30 s, so the next answer wins
static bool shunned(IPAddress ip) { return badUntil && millis() < badUntil && ip == badAddr; }
static uint32_t unlinkedSince = 0, lastProbe = 0, lastCand = 0; static int candIdx = 0, sweepIdx = 0;
#ifndef DECK_HOSTS
#define DECK_HOSTS
#endif
static const char *const deckHosts[] = { DECK_HOSTS "" };            // optional addresses to try, from arduino_secrets.h (trailing "" ends the list)
static uint8_t frameBuf[FRAME_MAX];                                // internal RAM on purpose: the external SDRAM is shared with the display and corrupted transfers
static rtos::Thread netThread(osPriorityNormal, 32 * 1024, NULL, "net");

static const char *const wifiList[][2] = { WIFI_NETWORKS };
#define WIFI_COUNT (sizeof wifiList / sizeof wifiList[0])
static inline void napMs(int ms) { rtos::ThisThread::sleep_for(std::chrono::milliseconds(ms)); }

static bool netJoin() {
  if (WiFi.status() == WL_CONNECTED) return true;
  netInfo.wifi = false; netCtrlUp = false; deckKnown = false;
  for (unsigned i = 0; i < WIFI_COUNT; i++) {
    if (!wifiList[i][0][0]) continue;
    snprintf(netInfo.note, sizeof netInfo.note, "joining %s", wifiList[i][0]);
    if (WiFi.begin(wifiList[i][0], wifiList[i][1]) == WL_CONNECTED) {
      strncpy(netInfo.ssid, wifiList[i][0], 32); IPAddress ip = WiFi.localIP(); snprintf(netInfo.ip, sizeof netInfo.ip, "%d.%d.%d.%d", ip[0], ip[1], ip[2], ip[3]);
      { whd_interface_t ifp; WiFiInterface *wi = WiFi.getNetwork()->wifiInterface(); WhdSTAInterface *sta = wi ? static_cast<WhdSTAInterface *>(wi) : NULL; if (sta && sta->wifi_get_ifp(&ifp) == 0) whd_wifi_disable_powersave(ifp); }   // power save costs ~100 ms per burst
      netInfo.wifi = true; beacon.begin(BEACON_PORT); strcpy(netInfo.note, "looking for deckd");
      return true;
    }
  }
  bool any = false; for (unsigned i = 0; i < WIFI_COUNT; i++) if (wifiList[i][0][0]) any = true;
  strcpy(netInfo.note, any ? "no known WiFi in range" : "no WiFi set in arduino_secrets.h");
  return false;
}

static bool deckAnswers(IPAddress ip, int timeoutMs) {                // a quick TCP knock on deckd's control port
  char a[20]; snprintf(a, sizeof a, "%d.%d.%d.%d", ip[0], ip[1], ip[2], ip[3]);
  TCPSocket s; if (s.open(WiFi.getNetwork()) != NSAPI_ERROR_OK) return false;
  s.set_timeout(timeoutMs); bool ok = s.connect(SocketAddress(a, DECK_CTRL_PORT)) == NSAPI_ERROR_OK; s.close();
  return ok;
}
static void deckFound(IPAddress ip, int cp, int dp) {
  deckAddr = ip; deckCtrlPort = cp; deckDispPort = dp; deckKnown = true; lastGood = ip; lastGoodValid = true; sweepIdx = 0;
  snprintf(netInfo.host, sizeof netInfo.host, "%d.%d.%d.%d", ip[0], ip[1], ip[2], ip[3]);
}
static void netProbe() {                                              // "DECK?" to the whole network: deckd replies to the sender
  IPAddress ip = WiFi.localIP(), mask = WiFi.subnetMask(); IPAddress bcast(ip[0] | ~mask[0], ip[1] | ~mask[1], ip[2] | ~mask[2], ip[3] | ~mask[3]);
  const char *q = "DECK?";
  beacon.beginPacket(IPAddress(255, 255, 255, 255), BEACON_PORT); beacon.write((const uint8_t *)q, 5); beacon.endPacket();
  beacon.beginPacket(bcast, BEACON_PORT); beacon.write((const uint8_t *)q, 5); beacon.endPacket();
}
static void netFindDeck() {
  static const char fixed[] = DECK_HOST;
  if (fixed[0] && deckAddr.fromString(fixed)) { deckCtrlPort = DECK_CTRL_PORT; deckDispPort = DECK_CTRL_PORT + 1; deckKnown = true; snprintf(netInfo.host, sizeof netInfo.host, "%s", fixed); return; }
  if (!unlinkedSince) unlinkedSince = millis();
  // 2. the beacon, or deckd's answer to our probe
  if (beacon.parsePacket() > 0) {
    char b[64]; int n = beacon.read(b, sizeof b - 1); if (n > 0) { b[n] = 0; int cp = 0, dp = 0;
      if (sscanf(b, "DECKD,%d,%d", &cp, &dp) == 2 && !shunned(beacon.remoteIP())) { deckFound(beacon.remoteIP(), cp, dp); return; } }
  }
  uint32_t now = millis();
  if (now - lastProbe > 2000) { lastProbe = now; netProbe(); strcpy(netInfo.note, "looking for deckd (beacon + probe)"); }
  if (now - lastCand < 1500) return;                                   // one knock per pass, so the thread stays responsive
  lastCand = now;
  // 4. the address that worked last time
  if (lastGoodValid && (candIdx % 3) == 0 && deckAnswers(lastGood, 400)) { deckFound(lastGood, DECK_CTRL_PORT, DECK_CTRL_PORT + 1); return; }
  // 5. the configured list
  int nHosts = 0; while (deckHosts[nHosts][0]) nHosts++;
  if (nHosts) {
    IPAddress h; const char *name = deckHosts[candIdx % nHosts];
    if (h.fromString(name) && deckAnswers(h, 400)) { deckFound(h, DECK_CTRL_PORT, DECK_CTRL_PORT + 1); return; }
  }
  candIdx++;
  // 6. the subnet sweep, after 20 s with no answer
  if (now - unlinkedSince > 20000) {
    IPAddress me = WiFi.localIP();
    for (int k = 0; k < 6; k++) {
      sweepIdx = sweepIdx % 254 + 1; IPAddress h(me[0], me[1], me[2], sweepIdx);
      if (h == me) continue;
      snprintf(netInfo.note, sizeof netInfo.note, "searching the network for deckd %d/254", sweepIdx);
      if (deckAnswers(h, 150)) { deckFound(h, DECK_CTRL_PORT, DECK_CTRL_PORT + 1); return; }
    }
  }
}

static bool readExact(SvcSock &c, uint8_t *dst, uint32_t len, uint32_t timeoutMs) {
  uint32_t got = 0, t0 = millis();
  while (got < len) {
    int n = c.read(dst + got, len - got);
    if (n > 0) { got += n; t0 = millis(); }
    else { if (!c.connected() || millis() - t0 > timeoutMs) return false; napMs(1); }
  }
  return true;
}

static uint32_t crc32step(uint32_t crc, const uint8_t *d, uint32_t n) {
  while (n--) { crc ^= *d++; for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1))); }
  return crc;
}

static void netOta(uint32_t len, uint32_t want) {
  // stream to UPDATE.BIN through the internal-RAM buffer with a running CRC, then read the file back and check it again
  if (len < 65536 || len > 1800u * 1024u) { dispClient.print("!image size out of range\n"); return; }
  Arduino_Portenta_OTA_QSPI ota(QSPI_FLASH_FATFS_MBR, 2);
  if (!ota.isOtaCapable()) { dispClient.print("!bootloader too old for OTA\n"); return; }
  if (ota.begin() != Arduino_Portenta_OTA::Error::None) { dispClient.print("!QSPI OTA partition not available (run the QSPIFormat example once)\n"); return; }
  remove("/fs/UPDATE.BIN"); remove("/fs/UPDATE.BIN.LZSS");
  FILE *f = fopen("/fs/UPDATE.BIN", "wb");
  if (!f) { dispClient.print("!cannot create UPDATE.BIN\n"); return; }
  uint32_t got = 0, crc = 0xFFFFFFFFu; bool ok = true; char m[96];
  while (got < len && ok) {
    uint32_t n = len - got > 4096 ? 4096 : len - got;
    ok = readExact(dispClient, frameBuf, n, 10000); if (!ok) break;
    crc = crc32step(crc, frameBuf, n); ok = fwrite(frameBuf, 1, n, f) == n; got += n;
    if ((got & 0xFFFF) < 4096) snprintf(netInfo.note, sizeof netInfo.note, "OTA: %lu / %lu KB", (unsigned long)(got >> 10), (unsigned long)(len >> 10));
  }
  fclose(f); crc ^= 0xFFFFFFFFu;
  if (!ok || crc != want) { remove("/fs/UPDATE.BIN"); snprintf(m, sizeof m, ok ? "!crc mismatch on receive (got %08lx), update discarded\n" : "!transfer failed at %lu bytes\n", (unsigned long)(ok ? crc : got)); dispClient.print(m); strcpy(netInfo.note, "OTA failed"); return; }
  dispClient.print("received, verifying flash\n");
  uint32_t back = 0xFFFFFFFFu, total = 0; size_t n;
  if ((f = fopen("/fs/UPDATE.BIN", "rb"))) { while ((n = fread(frameBuf, 1, 4096, f)) > 0) { back = crc32step(back, frameBuf, n); total += n; } fclose(f); }
  if (total != len || (back ^ 0xFFFFFFFFu) != want) { remove("/fs/UPDATE.BIN"); snprintf(m, sizeof m, "!flash verify failed (%lu bytes, crc %08lx), update discarded\n", (unsigned long)total, (unsigned long)(back ^ 0xFFFFFFFFu)); dispClient.print(m); strcpy(netInfo.note, "OTA failed"); return; }
  // The library passes the request to the bootloader in RTC backup registers but never unlocks them: without backup-domain access and the
  // RTC bus clock the writes are dropped silently and the bootloader starts the old sketch.
  HAL_PWR_EnableBkUpAccess(); __HAL_RCC_RTC_CLK_ENABLE(); __HAL_RCC_RTC_ENABLE();
  if (ota.update() != Arduino_Portenta_OTA::Error::None) { dispClient.print("!update() failed\n"); return; }
  snprintf(m, sizeof m, "bootloader request: %08lx %lx %lx %lu\n", (unsigned long)RTC->BKP0R, (unsigned long)RTC->BKP1R, (unsigned long)RTC->BKP2R, (unsigned long)RTC->BKP3R); dispClient.print(m);
  if (RTC->BKP0R != 0x07AA) { dispClient.print("!backup registers did not take the request\n"); return; }
  dispClient.print("OK verified, rebooting into the new firmware\n");
  napMs(800); dispClient.stop();
  ota.reset();
}

static void netTunnel() {                                             // raw bytes both ways until the client disconnects
  strcpy(netInfo.note, "gauge tunnel open"); gaugeHost.flushInput(); dispClient.setTimeout(2);
  uint32_t lastTraffic = millis();
  while (dispClient.connected() && gaugeHost.connected()) {
    // a peer that vanished without closing (UNO Q crash, WiFi drop) never ends recv(): give up after a minute of silence both ways
    if (millis() - lastTraffic > 60000) { strcpy(netInfo.note, "gauge tunnel idle, closed"); break; }
    int n = dispClient.read(frameBuf, 4096);
    if (n > 0 && !gaugeHost.write(frameBuf, n)) break;
    uint8_t back[256]; int m = 0, c; gaugeHost.armRead();
    while (m < (int)sizeof back && (c = gaugeHost.read()) >= 0) back[m++] = c;
    if (m) dispClient.write(back, m);
    if (n > 0 || m) lastTraffic = millis(); else napMs(1);
  }
  dispClient.stop(); strcpy(netInfo.note, "linked over WiFi");
}

static void netServicePump() {
  int first = dispClient.read();                                      // waits up to 20 ms: this is the thread's idle sleep
  if (first < 0) return;
  char hdr[32]; int h = 0; uint32_t t0 = millis(); hdr[h++] = first;
  while (h < 31 && millis() - t0 < 1000 && dispClient.connected()) { int c = dispClient.read(); if (c < 0) continue; if (c == '\n') break; hdr[h++] = c; }
  hdr[h] = 0;
  if (hdr[0] == 'T') { if (gaugeHost.connected()) netTunnel(); else { dispClient.print("!no gauge on the USB-A port\n"); } return; }
  if (hdr[0] == 'O') { char *c = strchr(hdr, ','); if (c) netOta(strtoul(hdr + 1, 0, 10), strtoul(c + 1, 0, 16)); return; }
  uint32_t len = hdr[0] == 'F' ? strtoul(hdr + 1, 0, 10) : 0;
  if (!len || len > FRAME_MAX) { dispClient.stop(); return; }
  uint32_t t1 = millis();
  if (!readExact(dispClient, frameBuf, len, 3000)) { dispClient.stop(); return; }
  if (!gaugeHost.connected()) { dispClient.print("!no gauge on the USB-A port\n"); return; }
  char apc[24]; int a = snprintf(apc, sizeof apc, "\x1b_J%lu\x1b\\", (unsigned long)len);
  gaugeHost.flushInput();
  bool ok = gaugeHost.write((const uint8_t *)apc, a) && gaugeHost.write(frameBuf, len);
  int ack = -1; t0 = millis();
  while (ok && millis() - t0 < 3000) { gaugeHost.armRead(); ack = gaugeHost.read(); if (ack == '.' || ack == '!') break; napMs(2); }
  if (ok && ack == '.') { netInfo.frames++; netInfo.lastFrameMs = millis() - t1; netInfo.lastFrameBytes = len; dispClient.print(".\n"); }
  else dispClient.print(ok ? "!gauge rejected the frame\n" : "!gauge write failed\n");
}

static void netTask() {
  pinMode(PA_15, OUTPUT); digitalWrite(PA_15, HIGH);               // power the USB-A host port
  uint32_t lastGauge = 0, lastTry = 0;
  for (;;) {
    if (millis() - lastGauge > 1000) { lastGauge = millis(); netInfo.gauge = gaugeHost.connect(); }
    if (!netJoin()) { napMs(3000); continue; }
    // 0.34: slot 0 (TechUP Huntsville) is preferred. netJoin keeps whatever it joined, so on a fallback (DeckNet) look for slot 0
    // every 2 min and move back when it is in range - DeckNet is only for when there is no other WiFi.
    static uint32_t lastPrefer = 0;
    if (WIFI_COUNT > 1 && wifiList[0][0][0] && strcmp(netInfo.ssid, wifiList[0][0]) != 0 && millis() - lastPrefer > 120000) {
      lastPrefer = millis(); bool seen = false;
      int n = WiFi.scanNetworks();
      for (int i = 0; i < n && !seen; i++) { const char *s = WiFi.SSID(i); if (s && !strcmp(s, wifiList[0][0])) seen = true; }
      if (seen) {
        snprintf(netInfo.note, sizeof netInfo.note, "%s in range: moving back", wifiList[0][0]);
        ctrlClient.stop(); dispClient.stop(); netCtrlUp = false; deckKnown = false;
        WiFi.disconnect(); netInfo.wifi = false; napMs(500); continue;   // the next netJoin tries slot 0 first
      }
    }
    if (!deckKnown) netFindDeck();
    bool usbHost = serialHostUp();                                      // the Pi's app on USB-C owns the control link; WiFi keeps only the service link
    if (usbHost && netCtrlUp) { ctrlClient.stop(); netCtrlUp = false; strcpy(netInfo.note, "USB host: control over USB, WiFi for frames/OTA"); }
    // The service link lives and dies with the control link. A deckd that crashed never sends FIN, so the only sign is the control
    // link going quiet (serialPoll drops it); without this the GIGA would sit on a dead service socket and never reconnect.
    if (!usbHost && !netCtrlUp && dispClient.connected()) dispClient.stop();
    if (deckKnown && millis() - lastTry > 2000) {
      lastTry = millis();
      if (!netCtrlUp && !usbHost) {
        ctrlClient.stop();
        if (ctrlClient.connect(deckAddr, deckCtrlPort)) { ctrlClient.print("HELLO," DECK_TOKEN ",ctrl\n"); netCtrlUp = true; unlinkedSince = 0; strcpy(netInfo.note, "linked over WiFi"); }
        else { deckKnown = false; unlinkedSince = millis(); badAddr = deckAddr; badUntil = millis() + 30000; snprintf(netInfo.note, sizeof netInfo.note, "%d.%d.%d.%d not answering, looking on", deckAddr[0], deckAddr[1], deckAddr[2], deckAddr[3]); }
      }
      if (deckKnown && !dispClient.connected()) {
        dispClient.stop();
        if (dispClient.connect(deckAddr, deckDispPort)) dispClient.print("HELLO," DECK_TOKEN ",service\n");
      }
    }
    netInfo.display = dispClient.connected();
    if (netInfo.display) netServicePump(); else napMs(10);
  }
}

// 0.41: the control-link writes leave the main loop. WiFiClient::write blocks for the socket timeout whenever the link
// stalls (a flapping hotspot), and it ran once per loop pass: the screen and touch froze with it. netFlush now hands the
// pass's packet to a small sender thread and returns at once; a write that does not complete within TX_STALL_MS drops the
// control link (the net thread reconnects) instead of holding anything up.
#define TX_STALL_MS 1500
static char txBuf[900]; static size_t txLen = 0;                    // filled by the main loop (netSend)
static char txPend[900]; static size_t txPendLen = 0;               // handed to the sender thread (under txMx)
static rtos::Mutex txMx; static rtos::Semaphore txSem(0, 1);
static rtos::Thread txThread(osPriorityNormal, 6 * 1024, NULL, "nettx");
static volatile uint32_t txStalls = 0;
static void txTask() {
  static char out[900];
  for (;;) {
    txSem.acquire();
    size_t n;
    txMx.lock(); n = txPendLen; if (n) memcpy(out, txPend, n); txPendLen = 0; txMx.unlock();
    if (!n || !netCtrlUp) continue;
    ctrlClient.setTimeout(TX_STALL_MS);
    uint32_t t0 = millis();
    size_t w = ctrlClient.write((const uint8_t *)out, n);
    if (w != n || millis() - t0 >= TX_STALL_MS) { netCtrlUp = false; txStalls++; }
  }
}
static void netFlush() {                                            // everything queued this pass goes out as one TCP segment, sent by txTask
  if (!txLen) return;
  size_t n = txLen; txLen = 0;
  if (!netCtrlUp) return;
  txMx.lock();
  if (txPendLen + n <= sizeof txPend) { memcpy(txPend + txPendLen, txBuf, n); txPendLen += n; }   // the previous packet is still going: append
  else { memcpy(txPend, txBuf, n); txPendLen = n; }                                                // or replace it (the link is stalling anyway)
  txMx.unlock();
  txSem.release();
}
static void netBegin() { txThread.start(txTask); netThread.start(netTask); }
static void netSend(const char *line) {
  if (!netCtrlUp) return;
  size_t n = strlen(line);
  if (n + 1 > sizeof txBuf) return;
  if (txLen + n + 1 > sizeof txBuf) netFlush();
  memcpy(txBuf + txLen, line, n); txLen += n; txBuf[txLen++] = '\n';
}
