// out - one JSON object per line to the USB host: {"ev":"msg","src":"1A2B",...}. Built in one shared buffer (the loop task's
// stack is 4 KB; only one Out is ever alive at a time), written in one go.
#pragma once
#include <Arduino.h>

class Out {
public:
    explicit Out(const char *ev) : buf_(store()), n_(0) { put("{\"ev\":"); str(ev); }
    ~Out() { n_ = n_ < CAP - 3 ? n_ : CAP - 3; buf_[n_++] = '}'; buf_[n_++] = '\r'; buf_[n_++] = '\n'; Serial.write(buf_, n_); }
    Out &n(const char *k, long v) { key(k); char b[16]; snprintf(b, sizeof b, "%ld", v); put(b); return *this; }
    Out &f(const char *k, double v, int d = 2) { key(k); if (isnan(v)) put("null"); else { char b[24]; snprintf(b, sizeof b, "%.*f", d, v); put(b); } return *this; }
    Out &s(const char *k, const char *v) { key(k); str(v); return *this; }
    Out &b(const char *k, bool v) { key(k); put(v ? "true" : "false"); return *this; }
    Out &hex(const char *k, uint16_t v) { char b[5]; snprintf(b, sizeof b, "%04X", v); return s(k, b); }
    Out &bytes(const char *k, const uint8_t *p, size_t len) {
        key(k); putc('"');
        for (size_t i = 0; i < len; i++) { char b[3]; snprintf(b, sizeof b, "%02X", p[i]); put(b); }
        putc('"'); return *this;
    }

private:
    static const size_t CAP = 1100;
    static char *store() { static char b[CAP]; return b; }
    char *buf_; size_t n_;
    void putc(char c) { if (n_ < CAP - 4) buf_[n_++] = c; }
    void put(const char *p) { while (*p) putc(*p++); }
    void key(const char *k) { putc(','); str(k); putc(':'); }
    void str(const char *v) {
        putc('"');
        for (; *v; v++) {
            uint8_t c = *v;
            if (c == '"' || c == '\\') { putc('\\'); putc(c); }
            else if (c < 0x20) { char e[7]; snprintf(e, sizeof e, "\\u%04x", c); put(e); }
            else putc(c);
        }
        putc('"');
    }
};
