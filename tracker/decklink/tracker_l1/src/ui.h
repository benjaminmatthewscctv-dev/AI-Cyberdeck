// ui - the 1.3" OLED and the 5-way joystick. Left / right walk the pages; up / down scroll; press acts; the side button pings.
//   LINK   the other node: heard how long ago, how loud both ways, my GPS and battery
//   INBOX  messages both ways, one per screen (> = sent by me, with delivered / no ack)
//   SEND   the canned messages; press sends the highlighted one
//   PEER   where the other node is: distance and direction from here, its speed and battery
//   RADIO  frequency, SF / BW / power, ids, counters
// Long press (joystick or side button) sends my position now. Any key silences a FIND.
#pragma once
#include <U8g2lib.h>

static U8G2_SH1106_128X64_NONAME_F_HW_I2C oledSh(U8G2_R0, U8X8_PIN_NONE);
static U8G2_SSD1306_128X64_NONAME_F_HW_I2C oledSs(U8G2_R0, U8X8_PIN_NONE);
static U8G2 *oled;
static bool oledFound, oledOn;
static uint8_t oledKind, oledAddr; // what is driving it (OLED_SH1106 / OLED_SSD1306) and where

enum Page : uint8_t { PG_LINK, PG_INBOX, PG_SEND, PG_PEER, PG_RADIO, PG_N };
static const char *PAGE_NAMES[PG_N] = {"LINK", "INBOX", "SEND", "PEER", "RADIO"};
static uint8_t page, inboxSel, sendSel;
static uint32_t lastInput, drawAt, toastUntil;
static char toast[22], hostNote[22];

static void uiToast(const char *s) { strlcpy(toast, s, sizeof toast); toastUntil = millis() + 2500; drawAt = 0; }

static void screenOn()
{
    lastInput = millis();
    if (oled && !oledOn) { oled->setPowerSave(0); oledOn = true; }
    drawAt = 0;
}

static void uiOnMessage()
{
    page = PG_INBOX; inboxSel = 0;
    screenOn();
}

static void uiInit()
{
    Wire.begin();
    static const uint8_t addrs[] = {0x3D, 0x3C}; // the L1's SH1106 answers at 0x3D
    for (uint8_t a : addrs) {
        Wire.beginTransmission(a);
        if (Wire.endTransmission() == 0) { oledAddr = a; break; }
    }
    oledFound = oledAddr != 0;
    if (!oledFound) return;
    oledKind = cfg.oled == OLED_SSD1306 ? OLED_SSD1306 : OLED_SH1106; // the L1 ships an SH1106; SET oled ssd1306 for a swapped panel
    oled = oledKind == OLED_SSD1306 ? (U8G2 *)&oledSs : (U8G2 *)&oledSh;
    oled->setI2CAddress(oledAddr << 1);
    oled->setBusClock(400000);
    oled->begin();
    oled->setFont(u8g2_font_6x10_tf);
    oledOn = true;
    lastInput = millis();
}

// ---------------------------------------------------------------- drawing
static void ago(char *out, size_t n, uint32_t ms)
{
    uint32_t s = ms / 1000;
    if (s < 60) snprintf(out, n, "%lus", (unsigned long)s);
    else if (s < 3600) snprintf(out, n, "%lum", (unsigned long)(s / 60));
    else snprintf(out, n, "%luh", (unsigned long)(s / 3600));
}

static void line(int row, const char *s) { oled->drawStr(0, 22 + row * 10, s); } // rows 0-4 under the header

// word-wrapped text from row `row` down, at most `rows` rows
static void wrapped(int row, int rows, const char *s)
{
    const int W = 21;
    char buf[W + 1];
    while (*s && rows-- > 0) {
        int n = strlen(s);
        int take = n <= W ? n : W;
        if (n > W) for (int i = W; i > W / 2; i--) if (s[i] == ' ') { take = i; break; }
        memcpy(buf, s, take); buf[take] = 0;
        line(row++, buf);
        s += take;
        while (*s == ' ') s++;
    }
}

static const char *cardinal(double deg)
{
    static const char *d[] = {"N", "NE", "E", "SE", "S", "SW", "W", "NW"};
    return d[(int)((deg + 22.5) / 45.0) & 7];
}

static void distStr(char *out, size_t n, double m) // the deck lives in mph country
{
    double mi = m / 1609.344;
    if (mi < 0.1) snprintf(out, n, "%.0f ft", m * 3.28084);
    else if (mi < 10) snprintf(out, n, "%.2f mi", mi);
    else snprintf(out, n, "%.0f mi", mi);
}

static void drawPage()
{
    char b[40], t[12];
    uint32_t now = millis();
    Peer *pe = peerMain();
    switch (page) {
    case PG_LINK:
        if (!pe) { line(0, "no peer heard yet"); line(1, cfg.role == ROLE_DECK ? "waiting for MOBILE" : "waiting for DECK"); }
        else {
            ago(t, sizeof t, now - pe->heard);
            snprintf(b, sizeof b, "%s %s ago", pe->name, t); line(0, b);
            snprintf(b, sizeof b, "rx %.0fdBm %.1fdB", pe->rssi, pe->snr); line(1, b);
            if (pe->thereAt) snprintf(b, sizeof b, "tx %.0fdBm %.1fdB", pe->rssiThere, pe->snrThere);
            else strlcpy(b, "tx --- (press: ping)", sizeof b);
            line(2, b);
        }
        if (gpsFix()) snprintf(b, sizeof b, "GPS fix %lu sat", (unsigned long)gps.satellites.value());
        else snprintf(b, sizeof b, "GPS search %lu sat", (unsigned long)(gps.satellites.isValid() ? gps.satellites.value() : 0));
        line(3, b);
        if (hostNote[0]) line(4, hostNote);
        else {
            if (battPct() >= 0) snprintf(b, sizeof b, "bat %.2fV %d%%%s", battMv / 1000.0, battPct(), usbPower ? " usb" : "");
            else strlcpy(b, usbPower ? "USB power" : "bat ?", sizeof b);
            line(4, b);
        }
        break;
    case PG_INBOX: {
        Note *n = inboxAt(inboxSel);
        if (!n) { line(0, "no messages"); line(2, "SEND page: canned"); line(3, "msgs to the other"); line(4, "node"); break; }
        ago(t, sizeof t, now - n->t);
        const char *st = n->st == ST_SENDING ? " ..." : n->st == ST_OK ? " ok" : n->st == ST_FAIL ? " no ack" : "";
        snprintf(b, sizeof b, "%d/%d %s %s%s", inboxSel + 1, inboxCount, n->who, t, st);
        line(0, b);
        oled->drawHLine(0, 24, 128);
        wrapped(1, 4, n->text);
        break;
    }
    case PG_SEND:
        for (int r = 0; r < 5; r++) {
            int i = (sendSel / 5) * 5 + r;
            if (i >= CANNED_N) break;
            if (i == sendSel) { oled->drawBox(0, 13 + r * 10, 128, 10); oled->setDrawColor(0); }
            line(r, cfg.canned[i][0] ? cfg.canned[i] : "(empty)");
            oled->setDrawColor(1);
        }
        break;
    case PG_PEER:
        if (!pe || !pe->posAt) { line(0, pe ? pe->name : "no peer yet"); line(1, "no position yet"); }
        else {
            ago(t, sizeof t, now - pe->posAt);
            snprintf(b, sizeof b, "%s fix %s ago", pe->name, t); line(0, b);
            if (gpsFix()) {
                double m = TinyGPSPlus::distanceBetween(gps.location.lat(), gps.location.lng(), pe->lat, pe->lon);
                double c = TinyGPSPlus::courseTo(gps.location.lat(), gps.location.lng(), pe->lat, pe->lon);
                char d[16]; distStr(d, sizeof d, m);
                snprintf(b, sizeof b, "%s %s %.0f", d, cardinal(c), c); line(1, b);
            } else line(1, "(no fix here)");
            snprintf(b, sizeof b, "%.0f mph  %.0f ft", pe->kmh * 0.621371, pe->alt * 3.28084); line(2, b);
            snprintf(b, sizeof b, "%.5f %.5f", pe->lat, pe->lon); line(3, b);
        }
        if (pe) {
            if (pe->usb) strlcpy(b, "on USB power", sizeof b);
            else if (pe->batt) snprintf(b, sizeof b, "bat %.2fV", pe->batt / 1000.0);
            else b[0] = 0;
            line(4, b);
        }
        break;
    case PG_RADIO:
        snprintf(b, sizeof b, "%.3f MHz SF%d", cfg.freq, cfg.sf); line(0, b);
        snprintf(b, sizeof b, "BW%g CR4/%d %ddBm", cfg.bw, cfg.cr, cfg.power); line(1, b);
        snprintf(b, sizeof b, "id %04X net %04X", myId, cfg.net); line(2, b);
        snprintf(b, sizeof b, "tx%lu rx%lu bad%lu", (unsigned long)stats.tx, (unsigned long)stats.rx, (unsigned long)(stats.bad + stats.crc)); line(3, b);
        snprintf(b, sizeof b, "%s fw %s%s", cfg.name, LINK_FW_VERSION, radioOk ? "" : " RADIO!"); line(4, b);
        break;
    }
}

static void uiDraw()
{
    char b[24];
    oled->clearBuffer();
    oled->setFont(u8g2_font_6x10_tf);
    oled->drawStr(0, 9, PAGE_NAMES[page]);
    Peer *pe = peerMain();
    int pct = battPct();
    if (unread) snprintf(b, sizeof b, "[%d] ", unread); else b[0] = 0;
    strlcat(b, peerUp(pe) ? "LINK " : "---- ", sizeof b);
    char p[6];
    if (usbPower && pct < 0) strlcpy(p, "USB", sizeof p); else snprintf(p, sizeof p, "%d%%", pct < 0 ? 0 : pct);
    strlcat(b, p, sizeof b);
    oled->drawStr(128 - oled->getStrWidth(b), 9, b);
    oled->drawHLine(0, 11, 128);
    drawPage();
    if ((int32_t)(millis() - toastUntil) < 0) {
        oled->setDrawColor(0); oled->drawBox(0, 53, 128, 11); oled->setDrawColor(1);
        oled->drawFrame(0, 53, 128, 11);
        oled->drawStr(64 - oled->getStrWidth(toast) / 2, 62, toast);
    }
    oled->sendBuffer();
}

// ---------------------------------------------------------------- input
enum Key : uint8_t { K_UP, K_DOWN, K_LEFT, K_RIGHT, K_PRESS, K_USER, K_PRESS_LONG, K_USER_LONG };
struct Btn { uint8_t pin; bool raw, down, longDone; uint32_t rawAt, downAt; };
static Btn btns[6] = {{PIN_JOY_UP}, {PIN_JOY_DOWN}, {PIN_JOY_LEFT}, {PIN_JOY_RIGHT}, {PIN_JOY_PRESS}, {PIN_BUTTON1}};

static void onKey(uint8_t k)
{
    lastInput = millis();
    drawAt = 0;
    if (findActive()) { findStop(); uiToast("found"); return; }
    if (oled && !oledOn) { screenOn(); return; }
    switch (k) {
    case K_LEFT: page = (page + PG_N - 1) % PG_N; break;
    case K_RIGHT: page = (page + 1) % PG_N; break;
    case K_UP:
        if (page == PG_INBOX && inboxSel > 0) inboxSel--;
        if (page == PG_SEND) sendSel = (sendSel + CANNED_N - 1) % CANNED_N;
        break;
    case K_DOWN:
        if (page == PG_INBOX && inboxSel + 1 < inboxCount) inboxSel++;
        if (page == PG_SEND) sendSel = (sendSel + 1) % CANNED_N;
        break;
    case K_PRESS:
        if (page == PG_SEND) {
            if (!cfg.canned[sendSel][0]) break;
            int seq = sendText(F_MSG, cfg.canned[sendSel]);
            if (seq > 0) Out("tx").s("type", "msg").n("seq", seq).s("text", cfg.canned[sendSel]).s("from", "keys");
            uiToast(seq > 0 ? "sending..." : "busy, try again");
        } else if (page == PG_INBOX) unread = 0;
        else { uiToast(sendPing() > 0 ? "ping..." : "busy"); }
        break;
    case K_USER: uiToast(sendPing() > 0 ? "ping..." : "busy"); break;
    case K_PRESS_LONG:
    case K_USER_LONG: sendPos(); uiToast("position sent"); break;
    }
    if (page == PG_INBOX) unread = 0;
}

static void inputInit()
{
    for (Btn &b : btns) pinMode(b.pin, INPUT_PULLUP);
}

static void inputPoll()
{
    uint32_t now = millis();
    for (int i = 0; i < 6; i++) {
        Btn &b = btns[i];
        bool r = digitalRead(b.pin) == LOW;
        if (r != b.raw) { b.raw = r; b.rawAt = now; continue; }
        bool holdable = i == K_PRESS || i == K_USER;
        if (now - b.rawAt >= 25 && r != b.down) {
            b.down = r;
            if (r) { b.downAt = now; b.longDone = false; if (!holdable) onKey(i); }
            else if (holdable && !b.longDone) onKey(i);
        }
        if (holdable && b.down && !b.longDone && now - b.downAt > 1500) { b.longDone = true; onKey(i == K_PRESS ? K_PRESS_LONG : K_USER_LONG); }
    }
}

static void uiPoll()
{
    if (!oled) return;
    uint32_t now = millis();
    if (oledOn && cfg.screen_s && !findActive() && now - lastInput > cfg.screen_s * 1000UL) { oled->setPowerSave(1); oledOn = false; }
    if (oledOn && (int32_t)(now - drawAt) >= 0) { uiDraw(); drawAt = now + 250; }
}
