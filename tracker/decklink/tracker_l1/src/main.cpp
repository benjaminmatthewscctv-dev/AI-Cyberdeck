// DeckLink - the cyberdeck's LoRa link, on two Seeed Wio Tracker L1s: DECK (inside the deck, USB to the Pi) and MOBILE (in a pocket).
//
// USB serial (115200, any baud): the host sends one command per line, the node answers and reports with one JSON object per line.
//   MSG <text>        send a message to the other node (acknowledged, retried) -> {"ev":"ok","seq":n} then {"ev":"ack"} or {"ev":"fail"}
//   CMD <text>        same, as a command (FIND, FIND STOP and BEACON are understood by the other node; anything else is reported to its host)
//   DATA <hex>        same, raw bytes (up to 237)
//   PING              {"ev":"pong"} with signal both ways and the round trip
//   FIND              the other node beeps and flashes for a minute (any key there stops it)
//   BEACON            send my position now        WHERE    my own GPS
//   PEERS             nodes heard                 INBOX    the message list
//   SHOW <text>       a line on my own screen (LINK page); SHOW alone clears it
//   INFO              settings and state          SET <key> <value>   change one (SAVE keeps it)
//   SAVE  DEFAULTS  REBOOT  DFU (UF2 drive for a firmware update)  HELP
// Events: msg cmd data pos ping pong ack fail tx bad err boot info ok
#include <Arduino.h>
#include <SPI.h>
#include <Wire.h>
#include "out.h"
#include "config.h"
#include "crypto.h"
#include "app.h"
#include "link.h"
#include "ui.h"

#ifndef LINK_FW_VERSION
#define LINK_FW_VERSION "dev"
#endif

static void info(const char *ev)
{
    Out o(ev);
    o.s("fw", LINK_FW_VERSION).hex("id", myId).s("name", cfg.name).s("role", cfg.role == ROLE_DECK ? "deck" : "mobile")
        .hex("net", cfg.net).hex("key_id", keyId[0] << 8 | keyId[1])
        .f("freq", cfg.freq, 3).f("bw", cfg.bw, 1).n("sf", cfg.sf).n("cr", cfg.cr).n("power", cfg.power)
        .n("beacon", cfg.beacon_s).n("screen", cfg.screen_s).n("buzzer", cfg.buzzer)
        .s("oled", !oledFound ? "none" : oledKind == OLED_SSD1306 ? "ssd1306" : "sh1106").n("oled_addr", oledAddr).s("oled_set", cfg.oled == OLED_AUTO ? "auto" : cfg.oled == OLED_SH1106 ? "sh1106" : "ssd1306")
        .b("radio", radioOk).b("fix", gpsFix()).n("sats", gps.satellites.isValid() ? gps.satellites.value() : 0)
        .n("batt_mv", battMv).b("usb", usbPower).n("uptime_s", millis() / 1000)
        .n("tx", stats.tx).n("rx", stats.rx).n("bad", stats.bad).n("crc", stats.crc).n("fail", stats.fail);
    for (int i = 0; i < CANNED_N; i++) { char k[8] = "canned1"; k[6] = '1' + i; o.s(k, cfg.canned[i]); }
}

static void where()
{
    Out o("where");
    o.b("fix", gpsFix()).n("sats", gps.satellites.isValid() ? gps.satellites.value() : 0);
    if (gpsFix()) o.f("lat", gps.location.lat(), 7).f("lon", gps.location.lng(), 7).f("alt", gps.altitude.meters(), 1).f("kmh", gps.speed.kmph(), 1).f("hdop", gps.hdop.hdop(), 1);
    if (gps.date.isValid() && gps.time.isValid()) {
        char t[24];
        snprintf(t, sizeof t, "%04d-%02d-%02dT%02d:%02d:%02dZ", gps.date.year(), gps.date.month(), gps.date.day(), gps.time.hour(), gps.time.minute(), gps.time.second());
        o.s("utc", t);
    }
}

static void sentReply(const char *cmd, int seq)
{
    static const char *why[] = {"", "too long", "4 messages already waiting for an ACK", "send queue full", "empty", "radio down"};
    if (seq > 0) Out("ok").s("cmd", cmd).n("seq", seq);
    else Out("err").s("cmd", cmd).s("msg", why[-seq < 6 ? -seq : 0]);
}

static void command(char *s)
{
    while (*s == ' ' || *s == '\t') s++;
    size_t n = strlen(s);
    while (n && (s[n - 1] == ' ' || s[n - 1] == '\r')) s[--n] = 0;
    if (!n) return;
    char *arg = strchr(s, ' ');
    if (arg) { *arg++ = 0; while (*arg == ' ') arg++; } else arg = s + n;
    for (char *c = s; *c; c++) *c = toupper(*c);

    if (!strcmp(s, "MSG") || !strcmp(s, "CMD")) {
        int seq = sendText(s[0] == 'M' ? F_MSG : F_CMD, arg);
        sentReply(s, seq);
        if (seq > 0 && s[0] == 'M') uiToast("sending...");
    }
    else if (!strcmp(s, "DATA")) {
        static uint8_t b[MAX_PAYLOAD];
        int k = parseHex(arg, b, MAX_PAYLOAD);
        if (k <= 0) Out("err").s("cmd", s).s("msg", "DATA <hex>, up to 237 bytes");
        else sentReply(s, linkSend(F_DATA, b, k, true));
    }
    else if (!strcmp(s, "PING")) sentReply(s, sendPing());
    else if (!strcmp(s, "FIND")) sentReply(s, sendText(F_CMD, *arg && !strcasecmp(arg, "stop") ? "FIND STOP" : "FIND"));
    else if (!strcmp(s, "BEACON")) { sendPos(); Out("ok").s("cmd", s); }
    else if (!strcmp(s, "WHERE")) where();
    else if (!strcmp(s, "PEERS")) {
        for (Peer &p : peers) {
            if (!p.id) continue;
            Out o("peer");
            o.hex("id", p.id).s("name", p.name).s("role", p.deck ? "deck" : "mobile").n("ago_s", (millis() - p.heard) / 1000).b("up", peerUp(&p))
                .f("rssi", p.rssi, 0).f("snr", p.snr, 1);
            if (p.thereAt) o.f("rssi_there", p.rssiThere, 0).f("snr_there", p.snrThere, 1);
            if (p.posAt) o.f("lat", p.lat, 7).f("lon", p.lon, 7).n("pos_ago_s", (millis() - p.posAt) / 1000);
        }
        Out("ok").s("cmd", s);
    }
    else if (!strcmp(s, "INBOX")) {
        static const char *st[] = {"in", "sending", "delivered", "failed"};
        for (int i = inboxCount - 1; i >= 0; i--) { Note *m = inboxAt(i); Out("note").s("who", m->who).s("st", st[m->st]).n("ago_s", (millis() - m->t) / 1000).s("text", m->text); }
        Out("ok").s("cmd", s);
    }
    else if (!strcmp(s, "SHOW")) { strlcpy(hostNote, arg, sizeof hostNote); drawAt = 0; Out("ok").s("cmd", s); }
    else if (!strcmp(s, "INFO") || !strcmp(s, "GET")) info("info");
    else if (!strcmp(s, "SET")) {
        char *v = strchr(arg, ' ');
        if (!v) { Out("err").s("cmd", s).s("msg", "SET <key> <value>"); return; }
        *v++ = 0;
        while (*v == ' ') v++;
        bool radio = false, keys = false;
        const char *why = cfgSet(arg, v, &radio, &keys);
        if (why) { Out("err").s("cmd", s).s("msg", why); return; }
        if (keys) cryptoInit(cfg.key);
        if (radio) radioInit();
        Out("ok").s("cmd", s).s("key", arg).s("note", "SAVE to keep it");
    }
    else if (!strcmp(s, "SAVE")) { bool ok = cfgSave(); if (ok) Out("ok").s("cmd", s); else Out("err").s("cmd", s).s("msg", "flash write failed"); }
    else if (!strcmp(s, "DEFAULTS")) { cfgDefaults(); cfgSave(); cryptoInit(cfg.key); radioInit(); info("info"); }
    else if (!strcmp(s, "AESTEST")) {                   // FIPS-197 C.1 vector + a CTR round trip: compare between the two nodes
        static const uint8_t k[16] = {0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15};
        static const uint8_t pt[16] = {0x00,0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,0x99,0xAA,0xBB,0xCC,0xDD,0xEE,0xFF};
        static const uint8_t want[16] = {0x69,0xC4,0xE0,0xD8,0x6A,0x7B,0x04,0x30,0xD8,0xCD,0xB7,0x80,0x70,0xB4,0xC5,0x5A};
        uint8_t c[16]; bool ok = true;
        for (int i = 0; i < 200 && ok; i++) { uint8_t z[16] = {0}; aes128(kMac, z, z); aes128(k, pt, c); ok = !memcmp(c, want, 16); }
        uint8_t nonce[14] = {0}, ks[32] = {0}; ctrXor(nonce, ks, sizeof ks);
        uint8_t m[4]; mac4((const uint8_t *)"decklink", 8, m);
        Out("aestest").b("fips197", ok).bytes("got", c, 16).bytes("ks0", ks, 32).bytes("mac", m, 4).n("ecb_errors", (long)ecbErrors);
    }
    else if (!strcmp(s, "REBOOT")) { Out("ok").s("cmd", s); Serial.flush(); delay(100); NVIC_SystemReset(); }
    else if (!strcmp(s, "DFU")) { Out("ok").s("cmd", s).s("note", "UF2 drive next; copy a decklink-*.uf2 onto it"); Serial.flush(); delay(100); enterUf2Dfu(); }
    else if (!strcmp(s, "HELP")) Out("help").s("cmds", "MSG CMD DATA PING FIND BEACON WHERE PEERS INBOX SHOW INFO SET SAVE DEFAULTS REBOOT DFU")
                                     .s("set", "name role net key freq bw sf cr power beacon screen buzzer oled canned1-6");
    else Out("err").s("cmd", s).s("msg", "unknown command (HELP)");
}

static void serialPoll()
{
    static char line[300];
    static size_t n;
    static bool over;
    while (Serial.available()) {
        char c = Serial.read();
        if (c == '\n' || c == '\r') {
            if (n && !over) { line[n] = 0; command(line); }
            else if (over) Out("err").s("msg", "line too long (299 max)");
            n = 0; over = false;
        } else if (n < sizeof line - 1) line[n++] = c;
        else over = true;
    }
}

void setup()
{
    Serial.begin(115200);
    pinMode(PIN_GPS_WAKE, OUTPUT);
    digitalWrite(PIN_GPS_WAKE, HIGH);
    Serial1.begin(9600);
    analogReadResolution(12);
    inputInit();

    myId = NRF_FICR->DEVICEID[0] & 0xFFFF;
    if (!myId || myId == BROADCAST) myId = 0x0101;
    myBoot = hwRandom();
    randomSeed(hwRandom());

    cfgLoad();
    cryptoInit(cfg.key);
    sensorsPoll();
    uiInit();
    radioInit();
    nextBeacon = millis() + 4000 + random(0, 3000);
    info("boot");
}

void loop()
{
    serialPoll();
    sensorsPoll();
    linkPoll();
    inputPoll();
    alertsPoll();
    uiPoll();
    delay(2);
}
