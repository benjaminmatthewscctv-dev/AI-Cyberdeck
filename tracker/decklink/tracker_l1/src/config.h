// config - the settings each node keeps in internal flash (LittleFS /decklink.cfg); SET / SAVE over USB change them
#pragma once
#include <Adafruit_LittleFS.h>
#include <InternalFileSystem.h>
#include "secrets.h"
using namespace Adafruit_LittleFS_Namespace;

#ifndef DEFAULT_ROLE
#define DEFAULT_ROLE 0
#endif
#ifndef LINK_FREQ
#define LINK_FREQ 915.0 // US 902-928 MHz; the L1's front end covers 862-930
#endif

enum Role : uint8_t { ROLE_MOBILE = 0, ROLE_DECK = 1 };
enum OledKind : uint8_t { OLED_AUTO = 0, OLED_SH1106 = 1, OLED_SSD1306 = 2 };
#define CANNED_N 6
#define CANNED_LEN 32

struct Config {
    uint32_t magic;
    uint16_t ver;
    uint8_t built_role; // the build that saved this; a different build re-applies its role defaults
    uint8_t role;
    char name[12];
    uint16_t net;
    uint8_t key[16];
    float freq, bw;
    uint8_t sf, cr;
    int8_t power;
    uint8_t buzzer;
    uint16_t beacon_s; // position beacon period, 0 = off
    uint16_t screen_s; // OLED off after this long idle, 0 = always on
    uint8_t oled;
    char canned[CANNED_N][CANNED_LEN];
};

static Config cfg;
static const uint32_t CFG_MAGIC = 0xDEC11C0F;
static const uint16_t CFG_VER = 1;
static const char *CFG_PATH = "/decklink.cfg";

static void cfgRoleDefaults(uint8_t role)
{
    cfg.role = role;
    strlcpy(cfg.name, role == ROLE_DECK ? "DECK" : "MOBILE", sizeof cfg.name);
    cfg.beacon_s = role == ROLE_DECK ? 60 : 30;
    cfg.screen_s = role == ROLE_DECK ? 0 : 120;
}

static void cfgDefaults()
{
    memset(&cfg, 0, sizeof cfg);
    cfg.magic = CFG_MAGIC;
    cfg.ver = CFG_VER;
    cfg.built_role = DEFAULT_ROLE;
    cfgRoleDefaults(DEFAULT_ROLE);
    cfg.net = LINK_NET;
    const uint8_t k[16] = LINK_KEY;
    memcpy(cfg.key, k, 16);
    cfg.freq = LINK_FREQ; cfg.bw = 125.0; cfg.sf = 9; cfg.cr = 5; cfg.power = 22;
    cfg.buzzer = 1;
    cfg.oled = OLED_AUTO;
    const char *c[CANNED_N] = {"OK", "On my way", "Where are you?", "Need help", "Back at the deck", "Stand by"};
    for (int i = 0; i < CANNED_N; i++) strlcpy(cfg.canned[i], c[i], CANNED_LEN);
}

static bool cfgSave()
{
    InternalFS.remove(CFG_PATH);
    File f(InternalFS);
    if (!f.open(CFG_PATH, FILE_O_WRITE)) return false;
    bool ok = f.write((const uint8_t *)&cfg, sizeof cfg) == sizeof cfg;
    f.close();
    return ok;
}

static void cfgLoad()
{
    InternalFS.begin();
    File f(InternalFS);
    bool ok = false;
    if (f.open(CFG_PATH, FILE_O_READ)) {
        ok = f.read((uint8_t *)&cfg, sizeof cfg) == sizeof cfg && cfg.magic == CFG_MAGIC && cfg.ver == CFG_VER;
        f.close();
    }
    if (!ok) cfgDefaults();
    else if (cfg.built_role != DEFAULT_ROLE) { // flashed with the other build: take its role, keep the radio and key
        cfg.built_role = DEFAULT_ROLE;
        cfgRoleDefaults(DEFAULT_ROLE);
        cfgSave();
    }
}

static int hexVal(char c) { return c >= '0' && c <= '9' ? c - '0' : (c | 32) >= 'a' && (c | 32) <= 'f' ? (c | 32) - 'a' + 10 : -1; }

static int parseHex(const char *s, uint8_t *out, int max)
{
    int n = 0;
    while (s[0] && s[1] && n < max) {
        int hi = hexVal(s[0]), lo = hexVal(s[1]);
        if (hi < 0 || lo < 0) return -1;
        out[n++] = hi << 4 | lo; s += 2;
    }
    return *s ? -1 : n;
}

// SET <key> <value>: returns nullptr when applied, else why not. *radio is set when the radio needs re-init, *keys when the key changed.
static const char *cfgSet(const char *k, const char *v, bool *radio, bool *keys)
{
    float x = atof(v);
    long i = strtol(v, nullptr, 0);
    if (!strcasecmp(k, "name")) { if (!*v || strlen(v) >= sizeof cfg.name) return "name: 1-11 chars"; strlcpy(cfg.name, v, sizeof cfg.name); }
    else if (!strcasecmp(k, "role")) {
        if (!strcasecmp(v, "deck")) cfg.role = ROLE_DECK;
        else if (!strcasecmp(v, "mobile")) cfg.role = ROLE_MOBILE;
        else return "role: deck | mobile";
    }
    else if (!strcasecmp(k, "net")) { long n = strtol(v, nullptr, 16); if (n < 0 || n > 0xFFFE) return "net: hex 0000-FFFE"; cfg.net = n; }
    else if (!strcasecmp(k, "key")) { uint8_t b[16]; if (parseHex(v, b, 16) != 16) return "key: 32 hex digits"; memcpy(cfg.key, b, 16); *keys = true; }
    else if (!strcasecmp(k, "freq")) { if (x < 862 || x > 930) return "freq: 862-930 MHz"; cfg.freq = x; *radio = true; }
    else if (!strcasecmp(k, "bw")) {
        static const float ok[] = {62.5, 125, 250, 500};
        bool good = false;
        for (float b : ok) good |= fabsf(b - x) < 0.01;
        if (!good) return "bw: 62.5 | 125 | 250 | 500";
        cfg.bw = x; *radio = true;
    }
    else if (!strcasecmp(k, "sf")) { if (i < 7 || i > 12) return "sf: 7-12"; cfg.sf = i; *radio = true; }
    else if (!strcasecmp(k, "cr")) { if (i < 5 || i > 8) return "cr: 5-8 (4/5..4/8)"; cfg.cr = i; *radio = true; }
    else if (!strcasecmp(k, "power")) { if (i < -9 || i > 22) return "power: -9..22 dBm"; cfg.power = i; *radio = true; }
    else if (!strcasecmp(k, "beacon")) { if (i < 0 || (i > 0 && i < 10) || i > 3600) return "beacon: 0 (off) or 10-3600 s"; cfg.beacon_s = i; }
    else if (!strcasecmp(k, "screen")) { if (i < 0 || i > 3600) return "screen: 0 (always on) or seconds"; cfg.screen_s = i; }
    else if (!strcasecmp(k, "buzzer")) cfg.buzzer = i ? 1 : 0;
    else if (!strcasecmp(k, "oled")) {
        if (!strcasecmp(v, "auto")) cfg.oled = OLED_AUTO;
        else if (!strcasecmp(v, "sh1106")) cfg.oled = OLED_SH1106;
        else if (!strcasecmp(v, "ssd1306")) cfg.oled = OLED_SSD1306;
        else return "oled: auto | sh1106 | ssd1306 (takes effect after SAVE + REBOOT)";
    }
    else if (!strncasecmp(k, "canned", 6) && k[6] >= '1' && k[6] < '1' + CANNED_N && !k[7]) {
        if (strlen(v) >= CANNED_LEN) return "canned: up to 31 chars";
        strlcpy(cfg.canned[k[6] - '1'], v, CANNED_LEN);
    }
    else return "unknown key (name role net key freq bw sf cr power beacon screen buzzer oled canned1-6)";
    return nullptr;
}
