// link - the LoRa link between the deck node and the mobile node (SX1262 via RadioLib).
//
// Frame on air: header (14, clear) | payload (AES-CTR) | tag (4, CBC-MAC over header + ciphertext)
//   header: magic D7, type, net, src, dst (FFFF = everyone on the net), boot id (random per power-up), seq
// MSG / CMD / DATA are acknowledged (ACK carries the seq and how loud the frame arrived) and retried up to 3 times.
// POS beacons go out every cfg.beacon_s, with or without a fix, so each side also knows the link is up.
#pragma once
#include <RadioLib.h>

enum FType : uint8_t { F_PING = 1, F_PONG, F_MSG, F_ACK, F_POS, F_CMD, F_DATA };
static const char *FNAMES[] = {"?", "ping", "pong", "msg", "ack", "pos", "cmd", "data"};

struct __attribute__((packed)) Hdr {
    uint8_t magic, type;
    uint16_t net, src, dst;
    uint32_t boot;
    uint16_t seq;
};
struct __attribute__((packed)) PosPay {
    int32_t lat, lon; // 1e-7 degrees
    int16_t alt;      // m
    uint16_t kmh10, course10;
    uint8_t sats, flags; // flags: 1 fix, 2 on USB power, 4 deck role
    uint16_t batt;       // mV, 0 = unknown
};                       // + the sender's name

#define FRAME_MAGIC 0xD7
#define SYNC_WORD 0x12 // private LoRa sync word: Meshtastic (0x2B) and LoRaWAN (0x34) traffic stays out
#define HDR_LEN ((int)sizeof(Hdr))
#define MIC_LEN 4
#define RADIO_MAX 255
#define MAX_PAYLOAD (RADIO_MAX - HDR_LEN - MIC_LEN)
#define BROADCAST 0xFFFF
#define TRIES 4

struct Frame { uint8_t len; uint16_t pendSeq; uint8_t b[RADIO_MAX]; };
struct Pending { bool used; uint16_t seq; uint8_t tries; uint32_t due; Frame f; }; // due 0 = still waiting to go out

struct Peer {
    uint16_t id;
    char name[12];
    bool any;          // seen a frame (boot / top / win valid)
    uint32_t boot;     // their boot id; with top + win it drops repeats and replays
    uint16_t top;
    uint32_t win;
    uint32_t heard;    // millis of the last good frame
    float rssi, snr;   // how we hear them
    float rssiThere, snrThere; // how they hear us (from ACK / PONG)
    uint32_t thereAt;
    bool fix, usb, deck;
    uint32_t posAt;
    double lat, lon;
    float alt, kmh, course;
    uint8_t sats;
    uint16_t batt;
};

#define PEER_N 4
#define TXQ_N 6
#define PEND_N 4

static SX1262 radio = new Module(LORA_NSS, LORA_DIO1, LORA_RESET, LORA_BUSY);
static volatile bool radioIrq;
static bool radioOk, txBusy;
static uint32_t txStartedAt, txHold, radioRetryAt, nextBeacon, pingAt;
static uint16_t curPend, curLen, pingSeq;
static uint16_t myId, txSeq;
static uint32_t myBoot;
static Peer peers[PEER_N];
static Frame txq[TXQ_N];
static uint8_t txHead, txCount;
static Pending pend[PEND_N];
static struct { uint32_t tx, rx, bad, crc, fail; } stats;

static void uiOnMessage(); // ui.h
static void uiToast(const char *s);

static void onDio1() { radioIrq = true; }

static uint32_t toaMs(size_t n) { return radio.getTimeOnAir(n) / 1000; }

static bool radioInit()
{
    SPI.begin();
    int16_t st = radio.begin(cfg.freq, cfg.bw, cfg.sf, cfg.cr, SYNC_WORD, cfg.power, 16, 1.8, false);
    if (st == RADIOLIB_ERR_NONE) st = radio.setDio2AsRfSwitch(true);
    if (st == RADIOLIB_ERR_NONE) st = radio.setCurrentLimit(140);
    if (st == RADIOLIB_ERR_NONE) st = radio.setCRC(2);
    if (st != RADIOLIB_ERR_NONE) { radioOk = false; Out("err").s("what", "radio init").n("code", st); return false; }
    radio.setRfSwitchPins(LORA_RXEN, RADIOLIB_NC);
    radio.setDio1Action(onDio1);
    txBusy = false; radioIrq = false;
    radio.startReceive();
    radioOk = true;
    return true;
}

// ---------------------------------------------------------------- peers
static Peer *peerFind(uint16_t id)
{
    for (Peer &p : peers) if (p.id == id) return &p;
    return nullptr;
}

static Peer *peerFor(uint16_t id)
{
    if (Peer *p = peerFind(id)) return p;
    Peer *slot = &peers[0];
    for (Peer &p : peers) {
        if (!p.id) { slot = &p; break; }
        if (p.heard < slot->heard) slot = &p;
    }
    memset(slot, 0, sizeof *slot);
    slot->id = id;
    snprintf(slot->name, sizeof slot->name, "%04X", id);
    return slot;
}

static Peer *peerMain() // the most recently heard: with two nodes, simply "the other one"
{
    Peer *best = nullptr;
    for (Peer &p : peers) if (p.id && (!best || (int32_t)(p.heard - best->heard) > 0)) best = &p;
    return best;
}

static bool peerUp(const Peer *p) { return p && millis() - p->heard < (cfg.beacon_s ? cfg.beacon_s : 60) * 3000UL + 10000; }

static bool peerRepeat(Peer &p, uint32_t boot, uint16_t seq)
{
    if (!p.any || boot != p.boot) { p.any = true; p.boot = boot; p.top = seq; p.win = 1; return false; }
    int16_t d = (int16_t)(seq - p.top);
    if (d > 0) { p.win = d >= 32 ? 1 : (p.win << d) | 1; p.top = seq; return false; }
    if (-d >= 32) return true;
    uint32_t bit = 1UL << -d;
    if (p.win & bit) return true;
    p.win |= bit;
    return false;
}

// ---------------------------------------------------------------- sending
static uint8_t seal(uint8_t type, uint16_t dst, uint16_t seq, const uint8_t *p, uint8_t n, uint8_t *out)
{
    Hdr h = {FRAME_MAGIC, type, cfg.net, myId, dst, myBoot, seq};
    memcpy(out, &h, HDR_LEN);
    memcpy(out + HDR_LEN, p, n);
    uint8_t nonce[14];
    memcpy(nonce, out + 2, 12);
    nonce[12] = type; nonce[13] = 0;
    ctrXor(nonce, out + HDR_LEN, n);
    mac4(out, HDR_LEN + n, out + HDR_LEN + n);
    return HDR_LEN + n + MIC_LEN;
}

static bool txPush(const Frame &f, bool front)
{
    if (txCount >= TXQ_N) return false;
    if (front) { txHead = (txHead + TXQ_N - 1) % TXQ_N; txq[txHead] = f; }
    else txq[(txHead + txCount) % TXQ_N] = f;
    txCount++;
    return true;
}

// -> seq (> 0), or -1 too long, -2 too many awaiting an ACK, -3 queue full, -5 radio down
static int linkSend(uint8_t type, const uint8_t *p, size_t n, bool reliable, uint16_t dst = BROADCAST, bool front = false)
{
    if (!radioOk) return -5;
    if (n > MAX_PAYLOAD) return -1;
    Pending *slot = nullptr;
    if (reliable) {
        for (Pending &q : pend) if (!q.used) { slot = &q; break; }
        if (!slot) return -2;
    }
    if (!++txSeq) ++txSeq;
    static Frame f; // too big for the loop task's stack
    f.len = seal(type, dst, txSeq, p, n, f.b);
    f.pendSeq = reliable ? txSeq : 0;
    if (!txPush(f, front)) return -3;
    if (slot) { slot->used = true; slot->seq = txSeq; slot->tries = 1; slot->due = 0; slot->f = f; }
    return txSeq;
}

static int sendText(uint8_t type, const char *text)
{
    size_t n = strnlen(text, MAX_TEXT);
    if (!n) return -4;
    int seq = linkSend(type, (const uint8_t *)text, n, true);
    if (seq > 0 && type == F_MSG) {
        Peer *p = peerMain();
        char who[12];
        snprintf(who, sizeof who, ">%s", p ? p->name : "all");
        inboxAdd(ST_SENDING, who, text, seq);
    }
    return seq;
}

static void sendPos()
{
    static uint8_t b[sizeof(PosPay) + sizeof cfg.name];
    PosPay p = {};
    if (gpsFix()) {
        p.lat = lround(gps.location.lat() * 1e7);
        p.lon = lround(gps.location.lng() * 1e7);
        p.flags |= 1;
    }
    if (gps.altitude.isValid()) p.alt = (int16_t)gps.altitude.meters();
    if (gps.speed.isValid()) p.kmh10 = (uint16_t)(gps.speed.kmph() * 10);
    if (gps.course.isValid()) p.course10 = (uint16_t)(gps.course.deg() * 10);
    p.sats = gps.satellites.isValid() ? gps.satellites.value() : 0;
    if (usbPower) p.flags |= 2;
    if (cfg.role == ROLE_DECK) p.flags |= 4;
    p.batt = battMv;
    size_t nl = strlen(cfg.name);
    memcpy(b, &p, sizeof p);
    memcpy(b + sizeof p, cfg.name, nl);
    linkSend(F_POS, b, sizeof p + nl, false);
}

static int sendPing()
{
    int seq = linkSend(F_PING, nullptr, 0, false);
    if (seq > 0) { pingSeq = seq; pingAt = millis(); }
    return seq;
}

// ---------------------------------------------------------------- receiving
static void onFrame(uint8_t *b, size_t n, float rssi, float snr)
{
    if (n < (size_t)(HDR_LEN + MIC_LEN) || b[0] != FRAME_MAGIC) { stats.bad++; return; } // some other LoRa sender on our sync word
    Hdr h;
    memcpy(&h, b, HDR_LEN);
    if (h.net != cfg.net || h.src == myId || (h.dst != BROADCAST && h.dst != myId)) return;
    uint8_t tag[4];
    mac4(b, n - MIC_LEN, tag);
    if (memcmp(tag, b + n - MIC_LEN, 4)) { stats.bad++; Out("bad").hex("src", h.src).s("why", "tag (other key?)").f("rssi", rssi, 0); return; }
    uint8_t *p = b + HDR_LEN;
    size_t pn = n - HDR_LEN - MIC_LEN;
    uint8_t nonce[14];
    memcpy(nonce, b + 2, 12);
    nonce[12] = h.type; nonce[13] = 0;
    ctrXor(nonce, p, pn);
    stats.rx++;

    Peer &pe = *peerFor(h.src);
    pe.heard = millis(); pe.rssi = rssi; pe.snr = snr;
    bool repeat = peerRepeat(pe, h.boot, h.seq);
    if (h.type == F_MSG || h.type == F_CMD || h.type == F_DATA) { // ACK every copy: the first ACK may have been lost
        uint8_t a[4] = {(uint8_t)h.seq, (uint8_t)(h.seq >> 8), (uint8_t)(int8_t)constrain(rssi, -128, 0), (uint8_t)(int8_t)constrain(snr * 4, -128, 127)};
        linkSend(F_ACK, a, 4, false, h.src, true);
    }
    if (repeat) return;

    static char text[MAX_TEXT + 1];
    switch (h.type) {
    case F_PING: {
        uint8_t a[4] = {(uint8_t)h.seq, (uint8_t)(h.seq >> 8), (uint8_t)(int8_t)constrain(rssi, -128, 0), (uint8_t)(int8_t)constrain(snr * 4, -128, 127)};
        linkSend(F_PONG, a, 4, false, h.src, true);
        Out("ping").hex("src", h.src).s("name", pe.name).f("rssi", rssi, 0).f("snr", snr, 1);
        break;
    }
    case F_PONG:
    case F_ACK: {
        if (pn < 4) break;
        uint16_t seq = p[0] | p[1] << 8;
        pe.rssiThere = (int8_t)p[2]; pe.snrThere = (int8_t)p[3] / 4.0; pe.thereAt = millis();
        if (h.type == F_PONG) {
            Out o("pong");
            o.hex("src", h.src).s("name", pe.name).f("rssi", rssi, 0).f("snr", snr, 1).f("rssi_there", pe.rssiThere, 0).f("snr_there", pe.snrThere, 1);
            if (seq == pingSeq) o.n("rtt_ms", millis() - pingAt);
            uiToast("pong");
            break;
        }
        for (Pending &q : pend) {
            if (!q.used || q.seq != seq) continue;
            q.used = false;
            inboxStatus(seq, ST_OK);
            Out("ack").n("seq", seq).hex("src", h.src).s("name", pe.name).n("tries", q.tries).f("rssi_there", pe.rssiThere, 0).f("snr_there", pe.snrThere, 1);
            uiToast("delivered");
        }
        break;
    }
    case F_POS: {
        if (pn < sizeof(PosPay)) break;
        PosPay q;
        memcpy(&q, p, sizeof q);
        size_t nl = min(pn - sizeof q, sizeof pe.name - 1);
        if (nl) { memcpy(pe.name, p + sizeof q, nl); pe.name[nl] = 0; }
        pe.fix = q.flags & 1; pe.usb = q.flags & 2; pe.deck = q.flags & 4;
        pe.sats = q.sats; pe.batt = q.batt;
        if (pe.fix) {
            pe.lat = q.lat / 1e7; pe.lon = q.lon / 1e7; pe.alt = q.alt;
            pe.kmh = q.kmh10 / 10.0; pe.course = q.course10 / 10.0; pe.posAt = millis();
        }
        Out o("pos");
        o.hex("src", h.src).s("name", pe.name).s("role", pe.deck ? "deck" : "mobile").b("fix", pe.fix);
        if (pe.fix) o.f("lat", pe.lat, 7).f("lon", pe.lon, 7).n("alt", q.alt).f("kmh", pe.kmh, 1).f("course", pe.course, 1);
        o.n("sats", q.sats).n("batt_mv", q.batt).b("usb", pe.usb).f("rssi", rssi, 0).f("snr", snr, 1);
        break;
    }
    case F_MSG:
    case F_CMD: {
        size_t k = min(pn, (size_t)MAX_TEXT);
        memcpy(text, p, k); text[k] = 0;
        Out(FNAMES[h.type]).hex("src", h.src).s("name", pe.name).n("seq", h.seq).f("rssi", rssi, 0).f("snr", snr, 1).s("text", text);
        if (h.type == F_MSG) { inboxAdd(ST_IN, pe.name, text, h.seq); unread++; alertMsg(); uiOnMessage(); }
        else if (!strcasecmp(text, "FIND")) { findStart(60); uiOnMessage(); }
        else if (!strcasecmp(text, "FIND STOP")) findStop();
        else if (!strcasecmp(text, "BEACON")) sendPos();
        break;
    }
    case F_DATA:
        Out("data").hex("src", h.src).s("name", pe.name).n("seq", h.seq).f("rssi", rssi, 0).f("snr", snr, 1).bytes("hex", p, pn);
        break;
    }
}

// ---------------------------------------------------------------- the pump, every loop
static void linkPoll()
{
    uint32_t now = millis();
    if (!radioOk) {
        if (now - radioRetryAt > 10000) { radioRetryAt = now; radioInit(); }
        return;
    }
    if (radioIrq) {
        radioIrq = false;
        if (txBusy) {
            radio.finishTransmit();
            txBusy = false;
            radio.startReceive();
            if (curPend)
                for (Pending &q : pend)
                    if (q.used && q.seq == curPend) q.due = now + toaMs(HDR_LEN + 4 + MIC_LEN) * 2 + toaMs(60) + 300 + random(0, 500);
            txHold = now + 10;
        } else {
            static uint8_t b[RADIO_MAX + 1];
            size_t n = radio.getPacketLength();
            int16_t st = radio.readData(b, n);
            float rssi = radio.getRSSI(), snr = radio.getSNR();
            radio.startReceive();
            if (st == RADIOLIB_ERR_NONE) onFrame(b, n, rssi, snr);
            else if (st == RADIOLIB_ERR_CRC_MISMATCH) stats.crc++;
            txHold = millis() + 30 + random(0, 40); // let the sender turn around to receive before we answer
        }
    }
    if (txBusy && now - txStartedAt > 8000) { // TX done never came
        radio.standby(); txBusy = false; radio.startReceive();
        Out("err").s("what", "tx timeout");
    }
    for (Pending &q : pend) {
        if (!q.used || !q.due || (int32_t)(now - q.due) < 0) continue;
        if (q.tries >= TRIES) {
            q.used = false; stats.fail++;
            inboxStatus(q.seq, ST_FAIL);
            Out("fail").n("seq", q.seq).n("tries", q.tries);
            uiToast("no ack");
        } else if (txPush(q.f, false)) { q.tries++; q.due = 0; }
        else q.due = now + 500;
    }
    if (cfg.beacon_s && (int32_t)(now - nextBeacon) >= 0) {
        sendPos();
        long j = cfg.beacon_s * 100L; // +-10% so two nodes on the same period drift apart
        nextBeacon = now + cfg.beacon_s * 1000UL + random(-j, j);
    }
    if (!txBusy && txCount && (int32_t)(now - txHold) >= 0) {
        Frame &f = txq[txHead];
        txHead = (txHead + 1) % TXQ_N; txCount--;
        curPend = f.pendSeq; curLen = f.len;
        int16_t st = radio.startTransmit(f.b, f.len);
        if (st == RADIOLIB_ERR_NONE) { txBusy = true; txStartedAt = now; stats.tx++; }
        else { Out("err").s("what", "tx").n("code", st); radio.startReceive(); }
    }
}
