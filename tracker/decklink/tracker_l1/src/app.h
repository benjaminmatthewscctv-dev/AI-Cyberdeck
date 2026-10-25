// app - what both the link and the screen share: the message list, GPS and battery, the buzzer / LED alerts
#pragma once
#include <TinyGPSPlus.h>

#define MAX_TEXT 200
#define INBOX_N 8

enum NoteSt : uint8_t { ST_IN, ST_SENDING, ST_OK, ST_FAIL };
struct Note {
    uint8_t st;
    uint16_t seq;
    uint32_t t;
    char who[12];
    char text[MAX_TEXT + 1];
};
static Note inbox[INBOX_N];
static uint8_t inboxCount, inboxNewest = INBOX_N - 1, unread;

static Note *inboxAt(int i) { return i >= 0 && i < inboxCount ? &inbox[(inboxNewest + INBOX_N - i) % INBOX_N] : nullptr; }

static Note *inboxAdd(uint8_t st, const char *who, const char *text, uint16_t seq)
{
    inboxNewest = (inboxNewest + 1) % INBOX_N;
    if (inboxCount < INBOX_N) inboxCount++;
    Note &n = inbox[inboxNewest];
    n.st = st; n.seq = seq; n.t = millis();
    strlcpy(n.who, who, sizeof n.who);
    strlcpy(n.text, text, sizeof n.text);
    return &n;
}

static void inboxStatus(uint16_t seq, uint8_t st)
{
    for (int i = 0; i < inboxCount; i++)
        if (inbox[i].st == ST_SENDING && inbox[i].seq == seq) inbox[i].st = st;
}

// ---------------------------------------------------------------- GPS (L76K on Serial1) and battery
static TinyGPSPlus gps;
static uint16_t battMv;
static bool usbPower;
static uint32_t battAt;

static bool gpsFix() { return gps.location.isValid() && gps.location.age() < 5000; }
static int battPct() { return battMv < 3000 ? -1 : constrain(((int)battMv - 3300) * 100 / (4150 - 3300), 0, 100); }

static void sensorsPoll()
{
    while (Serial1.available()) gps.encode(Serial1.read());
    uint32_t now = millis();
    if (!battAt || now - battAt > 5000) {
        battAt = now;
        battMv = (uint32_t)analogRead(PIN_VBAT) * 3600UL * 2 / 4096; // 3.6 V reference, 1:2 divider
        usbPower = NRF_POWER->USBREGSTATUS & POWER_USBREGSTATUS_VBUSDETECT_Msk;
    }
}

// ---------------------------------------------------------------- buzzer and LED
static uint8_t chirps;
static uint32_t chirpAt, findUntil, findBeepAt, ledFlashUntil;

static void alertMsg()
{
    if (cfg.buzzer) chirps = 2;
    ledFlashUntil = millis() + 1500;
}
static bool findActive() { return findUntil && (int32_t)(millis() - findUntil) < 0; }
static void findStart(uint32_t s) { findUntil = millis() + s * 1000UL; findBeepAt = 0; }
static void findStop() { findUntil = 0; chirps = 0; noTone(PIN_BUZZER); digitalWrite(PIN_BUZZER, LOW); }

static void alertsPoll()
{
    uint32_t now = millis();
    if (findUntil && !findActive()) findStop();
    if (findActive() && (int32_t)(now - findBeepAt) >= 0) { chirps = 3; findBeepAt = now + 1500; } // FIND beeps even with the buzzer off
    if (chirps && (int32_t)(now - chirpAt) >= 0) { tone(PIN_BUZZER, 2700, 60); chirps--; chirpAt = now + 140; }
    bool on = findActive() ? (now / 150) % 2
            : (int32_t)(now - ledFlashUntil) < 0 ? (now / 100) % 2
            : unread ? now % 2000 < 80 : false;
    digitalWrite(PIN_LED1, on ? LED_STATE_ON : !LED_STATE_ON);
}
