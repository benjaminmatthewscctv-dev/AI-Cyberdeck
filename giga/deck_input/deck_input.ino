// AI Cyberdeck - input console for the Arduino GIGA R1 WiFi + GIGA Display Shield.
//
// The GIGA's USB-C port enumerates on the UNO Q as a composite device:
//   * HID keyboard + mouse  -> the touch screen is an on-screen keyboard and a trackpad for the UNO Q's Linux desktop
//   * CDC serial            -> a line protocol to the "deckd" service on the UNO Q (voice audio, GPS, macro buttons, status)
//
// Pages (tabs along the top):  STATS  RADAR  KEYS  PAD  VOICE  DECK  APPS  INFO
//   STATS  the front statistics display: up to 4 pages of 8 tiles whose titles, labels and values come from deckd (config.yaml
//          "stats:"), fed by the UNO Q (sensors, its GPS, the AI) and the Pi 5 (roadwatch, radar). Swipe left/right to change
//          page or tap a page dot, tap a tile to run the action deckd attached to it. This is the start page.
//   RADAR  the radar detector: band, frequency, signal bar, direction, the alert banner and the last alerts (Y lines from deckd,
//          fed by the radar bridge under radar.*). Buttons: VOL -, VOL +, MUTE, TEST (12 s simulated Ka + the bridge's tone),
//          FALSE (marks the last alert as a false detection, for training), CLEAR -> E,RADAR,<VOLDN|VOLUP|MUTE|TEST|FALSE|CLEAR>.
//          The bridge's alert volume comes back as Y,vol,<0-100>.
//   KEYS   full keyboard with sticky Ctrl/Shift/Alt/Super and an Fn layer (F-keys, Home/End/PgUp/PgDn)
//   PAD    trackpad: drag = move, tap = left click, two-finger tap = right click, two-finger drag or right strip = scroll
//   VOICE  push-to-talk: DICTATE (speech -> text typed into the focused field) and ASK AI (talk with the assistant, spoken reply
//          through the Pi 5's speaker); VOL - / VOL + at the bottom set that speaker's level (E,VOL,DOWN|UP; shown from Y,vol)
//   DECK   12 macro buttons whose labels and actions are defined on the UNO Q (config.yaml)
//   INFO   GPS fix, link state, counters
//
// Serial protocol, one line per message, fields separated by commas:
//   GIGA -> Q   H,deck_input,<version>                     hello (at boot and in answer to "?")
//               G,<fix>,<lat>,<lon>,<alt_m>,<sats>,<knots>,<course>,<hhmmss>,<ddmmyy>     once per second
//               V,START,<DICTATE|ASK>,<rate>   A,<base64 s16le pcm>   V,STOP
//               E,BTN,<n>      E,TTS_STOP      E,PAGE,<name>      E,STATS,<page>  (swiped to a stats page)   E,TILE,<page>,<tile>  (tapped)
//               E,RADAR,<VOLDN|VOLUP|MUTE|TEST|CLEAR>   a RADAR page button
//   Q -> GIGA   T,<text>            type text through the HID keyboard (\n \t \\ escapes)
//               K,<usage>,<mods>    raw HID key (hex)          M,<dx>,<dy>,<buttons>,<wheel>   mouse
//               S,<text>            status line                R,<text>   assistant reply shown on the VOICE page
//               B,<n>,<label>       label of macro button n    P  keep-alive      ?  request hello
//               X,<page>,T,<title>  title of stats page 0-3    X,<page>,<tile>,<label>,<value>   one tile (0-7); the value may hold
//                                   commas, and a leading '!' '~' '^' colours it bad / warning / good
//               Y,<key>,<value>     RADAR page field: band freq str(0-100) dir alert age count mute mode src(live|offline|none|test) vol h0..h3
//
// GPS: GPS TX -> any hardware RX pin (0, 19, 17 or 15). The port and baud rate are found automatically; both NMEA text and
// u-blox UBX binary are decoded. The current module is a u-blox sending UBX at 115200 on pin 0 (RX0).

#include <Arduino_GigaDisplay_GFX.h>
#include <Arduino_GigaDisplayTouch.h>
#include <Fonts/FreeSansBold12pt7b.h>
#include <Fonts/FreeSans9pt7b.h>
#include <PDM.h>
#include "PluggableUSBHID.h"
#include "USBMouseKeyboard.h"
#include "types.h"
#include "pinDefinitions.h"      // 0.37: digitalPinToPinName() for the PIN ID raw GPIO reads
// a USB host talking the protocol (the Pi 5 app) owns the control link: declared before net.h, which checks it
static uint32_t serialHostMs = 0;
static inline bool serialHostUp() { return serialHostMs && millis() - serialHostMs < 10000; }
#include "net.h"

#define FW_VERSION   "0.41"
#define WDT_MS       8000      // 0.41: hardware watchdog timeout; loop() kicks it every pass
#define AUDIO_RATE   16000
#define TOUCH_FLIP   0          // set to 1 if touches land mirrored (shield mounted the other way round)

// ---------------------------------------------------------------- HID
class DeckHID : public USBMouseKeyboard {
public:
  DeckHID() : USBMouseKeyboard(false) {}
  bool keyRaw(uint8_t usage, uint8_t mods) {            // press + release of one HID usage
    HID_REPORT r; memset(r.data, 0, 9);
    r.data[0] = REPORT_ID_KEYBOARD; r.data[1] = mods; r.data[3] = usage; r.length = 9;
    if (!send(&r)) return false;
    r.data[1] = 0; r.data[3] = 0;
    return send(&r);
  }
};
DeckHID usbhid;

// Input goes to the UNO Q over WiFi (deckd injects it through uinput) when the control link is up, otherwise out of the USB-C port as HID.
// USB first (2026-10-15, the build where everything hangs off the Pi 5 "cyberdeck"): when a host on the USB-C serial port is
// talking the protocol (its keep-alives arrive), every line goes there and the WiFi control link to deckd is left down; WiFi is
// the fallback when no USB host has spoken for 10 s. The service link (frames, OTA) stays on WiFi either way.
// USB first: the cyberdeck app reads the GIGA over USB serial, so stream there whenever the port is open; fall back to the WiFi
// link only when USB is unplugged. (Was: once the USB "host active" window lapsed it routed data to WiFi, which the cyberdeck app
// does not read - so GPS/HMMD stopped reaching the Pi.)
static void linkLine(const char *line) { if (Serial) Serial.println(line); else if (netCtrlUp) netSend(line); }
class Input {
  uint8_t held = 0;
  void ev(const char *fmt, int a = 0, int b = 0, int c = 0) { char l[40]; snprintf(l, sizeof l, fmt, a, b, c); netSend(l); }
public:
  void keyRaw(uint8_t usage, uint8_t mods) { if (netCtrlUp) { flush(); ev("I,K,%d,%d", usage, mods); } else usbhid.keyRaw(usage, mods); }
  int pendX = 0, pendY = 0, pendZ = 0;
  void move(int dx, int dy) { if (netCtrlUp) { pendX += dx; pendY += dy; } else usbhid.move(dx, dy); }
  void scroll(int z) { if (netCtrlUp) pendZ += z; else usbhid.scroll(z); }
  void flush() {                                                    // called once per loop: the accumulated motion is one message
    if (!netCtrlUp || (!pendX && !pendY && !pendZ)) return;
    ev("I,M,%d,%d,%d", pendX, pendY, pendZ); pendX = pendY = pendZ = 0;
  }
  void click(uint8_t b) { if (netCtrlUp) { flush(); ev("I,C,%d", b); } else usbhid.click(b); }
  void press(uint8_t b) { if (netCtrlUp) { flush(); ev("I,D,%d,1", b); } else usbhid.press(b); }
  void release(uint8_t b) { if (netCtrlUp) { flush(); ev("I,D,%d,0", b); } else usbhid.release(b); }
  void update(int dx, int dy, int b, int wh) { usbhid.update(dx, dy, b, wh); }
};
Input hid;

enum { MOD_CTRL = 0x01, MOD_SHIFT = 0x02, MOD_ALT = 0x04, MOD_SUPER = 0x08 };

// ASCII -> HID usage (+ shift). Returns 0 when the character has no key.
static uint8_t asciiToUsage(char c, uint8_t *shift) {
  *shift = 0;
  if (c >= 'a' && c <= 'z') return 0x04 + (c - 'a');
  if (c >= 'A' && c <= 'Z') { *shift = 1; return 0x04 + (c - 'A'); }
  if (c >= '1' && c <= '9') return 0x1e + (c - '1');
  if (c == '0') return 0x27;
  const char *sd = "!@#$%^&*()"; const char *p = strchr(sd, c);
  if (c && p) { *shift = 1; return 0x1e + (p - sd); }
  static const struct { char plain, shifted; uint8_t usage; } t[] = {
    {'-', '_', 0x2d}, {'=', '+', 0x2e}, {'[', '{', 0x2f}, {']', '}', 0x30}, {'\\', '|', 0x31}, {';', ':', 0x33},
    {'\'', '"', 0x34}, {'`', '~', 0x35}, {',', '<', 0x36}, {'.', '>', 0x37}, {'/', '?', 0x38} };
  for (unsigned i = 0; i < sizeof t / sizeof t[0]; i++) {
    if (c == t[i].plain) return t[i].usage;
    if (c == t[i].shifted) { *shift = 1; return t[i].usage; }
  }
  switch (c) { case ' ': return 0x2c; case '\n': return 0x28; case '\t': return 0x2b; case 8: return 0x2a; case 27: return 0x29; case 127: return 0x4c; }
  return 0;
}
static void typeChar(char c, uint8_t mods) {
  uint8_t sh, u = asciiToUsage(c, &sh);
  if (u) hid.keyRaw(u, mods | (sh ? MOD_SHIFT : 0));
}

// ---------------------------------------------------------------- display
GigaDisplay_GFX tft;
Arduino_GigaDisplayTouch touch;
#define W 800
#define H 480
#define BAR_H 44
static inline uint16_t rgb(uint8_t r, uint8_t g, uint8_t b) { return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3); }
static uint16_t C_BG, C_KEY, C_KEY_HI, C_KEY_MOD, C_TEXT, C_DIM, C_ACC, C_OK, C_WARN, C_BAD, C_PANEL;

static void textCentered(const char *s, int x, int y, int w, int h, const GFXfont *f, uint16_t col) {
  int16_t bx, by; uint16_t bw, bh;
  tft.setFont(f); tft.setTextSize(1); tft.setTextColor(col);
  tft.getTextBounds(s, 0, 0, &bx, &by, &bw, &bh);
  tft.setCursor(x + (w - (int)bw) / 2 - bx, y + (h - (int)bh) / 2 - by);
  tft.print(s);
}
static void textAt(const char *s, int x, int y, const GFXfont *f, uint16_t col) {
  tft.setFont(f); tft.setTextSize(1); tft.setTextColor(col); tft.setCursor(x, y); tft.print(s);
}

// ---------------------------------------------------------------- pages
static const char *pageName[PG_COUNT] = { "STATS", "RADAR", "KEYS", "PAD", "VOICE", "DECK", "APPS", "HMMD", "SNIFF", "INFO" };
static Page page = PG_STATS;
static char statusLine[64] = "waiting for UNO Q";
static char replyText[600] = "";
static uint32_t lastRxMs = 0;
static bool linked() { return lastRxMs && millis() - lastRxMs < 6000; }

// ---------------------------------------------------------------- keyboard layout
// code: printable ASCII, or one of the specials below. w is in half-key units; every row adds up to 30.
enum { K_ESC = 0x100, K_BKSP, K_TAB, K_ENTER, K_DEL, K_UP, K_DOWN, K_LEFT, K_RIGHT, K_SPACE, K_CTRL, K_SHIFT, K_ALT, K_SUPER, K_FN };
static const Key row0[] = { {"Esc", 0, K_ESC, 2}, {"1", "!", '1', 2}, {"2", "@", '2', 2}, {"3", "#", '3', 2}, {"4", "$", '4', 2}, {"5", "%", '5', 2}, {"6", "^", '6', 2},
  {"7", "&", '7', 2}, {"8", "*", '8', 2}, {"9", "(", '9', 2}, {"0", ")", '0', 2}, {"-", "_", '-', 2}, {"=", "+", '=', 2}, {"Bksp", 0, K_BKSP, 4} };
static const Key row1[] = { {"Tab", 0, K_TAB, 3}, {"q", "Q", 'q', 2}, {"w", "W", 'w', 2}, {"e", "E", 'e', 2}, {"r", "R", 'r', 2}, {"t", "T", 't', 2}, {"y", "Y", 'y', 2},
  {"u", "U", 'u', 2}, {"i", "I", 'i', 2}, {"o", "O", 'o', 2}, {"p", "P", 'p', 2}, {"[", "{", '[', 2}, {"]", "}", ']', 2}, {"\\", "|", '\\', 3} };
static const Key row2[] = { {"Ctrl", 0, K_CTRL, 4}, {"a", "A", 'a', 2}, {"s", "S", 's', 2}, {"d", "D", 'd', 2}, {"f", "F", 'f', 2}, {"g", "G", 'g', 2}, {"h", "H", 'h', 2},
  {"j", "J", 'j', 2}, {"k", "K", 'k', 2}, {"l", "L", 'l', 2}, {";", ":", ';', 2}, {"'", "\"", '\'', 2}, {"Enter", 0, K_ENTER, 4} };
static const Key row3[] = { {"Shift", 0, K_SHIFT, 4}, {"z", "Z", 'z', 2}, {"x", "X", 'x', 2}, {"c", "C", 'c', 2}, {"v", "V", 'v', 2}, {"b", "B", 'b', 2}, {"n", "N", 'n', 2},
  {"m", "M", 'm', 2}, {",", "<", ',', 2}, {".", ">", '.', 2}, {"/", "?", '/', 2}, {"", 0, K_UP, 2}, {"Del", 0, K_DEL, 4} };
static const Key row4[] = { {"Fn", 0, K_FN, 3}, {"Alt", 0, K_ALT, 3}, {"Sup", 0, K_SUPER, 3}, {"`", "~", '`', 2}, {"", 0, K_SPACE, 13}, {"", 0, K_LEFT, 2}, {"", 0, K_DOWN, 2}, {"", 0, K_RIGHT, 2} };
static const Key *rows[5] = { row0, row1, row2, row3, row4 };
static const uint8_t rowLen[5] = { sizeof row0 / sizeof(Key), sizeof row1 / sizeof(Key), sizeof row2 / sizeof(Key), sizeof row3 / sizeof(Key), sizeof row4 / sizeof(Key) };
#define ROW_H ((H - BAR_H) / 5)

// sticky modifiers: 0 = off, 1 = one-shot, 2 = locked
static uint8_t modState[4] = {0, 0, 0, 0};      // ctrl shift alt super
static bool fnLayer = false;
static uint8_t modBits() { uint8_t m = 0; for (int i = 0; i < 4; i++) if (modState[i]) m |= (1 << i); return m; }
static void modsConsume() { for (int i = 0; i < 4; i++) if (modState[i] == 1) modState[i] = 0; }

static void keyRect(int r, int k, int *x, int *y, int *w, int *h) {
  int u = 0; for (int i = 0; i < k; i++) u += rows[r][i].w;
  *x = u * W / 30; *w = (u + rows[r][k].w) * W / 30 - *x; *y = BAR_H + r * ROW_H; *h = ROW_H;
}
static void drawArrow(int cx, int cy, uint16_t code, uint16_t col) {
  int s = 11;
  if (code == K_UP) tft.fillTriangle(cx, cy - s, cx - s, cy + s, cx + s, cy + s, col);
  if (code == K_DOWN) tft.fillTriangle(cx, cy + s, cx - s, cy - s, cx + s, cy - s, col);
  if (code == K_LEFT) tft.fillTriangle(cx - s, cy, cx + s, cy - s, cx + s, cy + s, col);
  if (code == K_RIGHT) tft.fillTriangle(cx + s, cy, cx - s, cy - s, cx - s, cy + s, col);
}
static const char *fnLabel(const Key &k) {
  static char b[5];
  if (k.code >= '1' && k.code <= '9') { snprintf(b, sizeof b, "F%d", k.code - '0'); return b; }
  if (k.code == '0') return "F10"; if (k.code == '-') return "F11"; if (k.code == '=') return "F12";
  if (k.code == K_UP) return "PgU"; if (k.code == K_DOWN) return "PgD"; if (k.code == K_LEFT) return "Hom"; if (k.code == K_RIGHT) return "End";
  if (k.code == K_BKSP) return "Del";
  return 0;
}
static void drawKey(int r, int k, bool pressed) {
  int x, y, w, h; keyRect(r, k, &x, &y, &w, &h);
  const Key &key = rows[r][k];
  uint16_t fill = C_KEY;
  int mi = key.code == K_CTRL ? 0 : key.code == K_SHIFT ? 1 : key.code == K_ALT ? 2 : key.code == K_SUPER ? 3 : -1;
  if (mi >= 0 && modState[mi]) fill = modState[mi] == 2 ? C_ACC : C_KEY_MOD;
  if (key.code == K_FN && fnLayer) fill = C_ACC;
  if (pressed) fill = C_KEY_HI;
  tft.fillRect(x, y, w, h, C_BG);
  tft.fillRoundRect(x + 2, y + 2, w - 4, h - 4, 7, fill);
  const char *fl = fnLayer ? fnLabel(key) : 0;
  bool shiftOn = modState[1] != 0;
  if (fl) textCentered(fl, x, y, w, h, &FreeSans9pt7b, C_TEXT);
  else if (key.code >= K_UP && key.code <= K_RIGHT) drawArrow(x + w / 2, y + h / 2, key.code, C_TEXT);
  else {
    const char *s = (shiftOn && key.shifted) ? key.shifted : key.label;
    textCentered(s, x, y, w, h, strlen(s) > 1 ? &FreeSans9pt7b : &FreeSansBold12pt7b, C_TEXT);
    if (key.shifted && !shiftOn && !(key.code >= 'a' && key.code <= 'z')) textAt(key.shifted, x + 8, y + 20, &FreeSans9pt7b, C_DIM);
  }
}
static void drawKeys() { for (int r = 0; r < 5; r++) for (int k = 0; k < rowLen[r]; k++) drawKey(r, k, false); }

static void sendKey(const Key &key) {
  uint8_t mods = modBits();
  if (fnLayer) {
    uint8_t u = 0;
    if (key.code >= '1' && key.code <= '9') u = 0x3a + (key.code - '1');
    else if (key.code == '0') u = 0x43; else if (key.code == '-') u = 0x44; else if (key.code == '=') u = 0x45;
    else if (key.code == K_UP) u = 0x4b; else if (key.code == K_DOWN) u = 0x4e; else if (key.code == K_LEFT) u = 0x4a; else if (key.code == K_RIGHT) u = 0x4d;
    else if (key.code == K_BKSP) u = 0x4c;
    if (u) { hid.keyRaw(u, mods); return; }
  }
  switch (key.code) {
    case K_ESC: hid.keyRaw(0x29, mods); break;    case K_BKSP: hid.keyRaw(0x2a, mods); break;
    case K_TAB: hid.keyRaw(0x2b, mods); break;    case K_ENTER: hid.keyRaw(0x28, mods); break;
    case K_DEL: hid.keyRaw(0x4c, mods); break;    case K_SPACE: hid.keyRaw(0x2c, mods); break;
    case K_UP: hid.keyRaw(0x52, mods); break;     case K_DOWN: hid.keyRaw(0x51, mods); break;
    case K_LEFT: hid.keyRaw(0x50, mods); break;   case K_RIGHT: hid.keyRaw(0x4f, mods); break;
    default: if (key.code < 0x80) typeChar((char)key.code, mods); break;
  }
}

// ---------------------------------------------------------------- top bar
#define TAB_W 66
static void drawBar() {
  tft.fillRect(0, 0, W, BAR_H, C_PANEL);
  for (int i = 0; i < PG_COUNT; i++) {
    bool on = i == page;
    tft.fillRoundRect(i * TAB_W + 3, 4, TAB_W - 6, BAR_H - 8, 6, on ? C_ACC : C_KEY);
    textCentered(pageName[i], i * TAB_W, 0, TAB_W, BAR_H, &FreeSans9pt7b, on ? C_BG : C_TEXT);
  }
  tft.fillCircle(PG_COUNT * TAB_W + 18, BAR_H / 2, 7, linked() ? C_OK : C_BAD);
  textAt(statusLine, PG_COUNT * TAB_W + 34, 28, &FreeSans9pt7b, C_TEXT);
}

// ---------------------------------------------------------------- trackpad page
#define PAD_BTN_H 90
#define PAD_SCROLL_W 80
static bool dragLock = false;
static void drawPad() {
  tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG);
  tft.drawRoundRect(4, BAR_H + 4, W - PAD_SCROLL_W - 8, H - BAR_H - PAD_BTN_H - 8, 10, C_DIM);
  textCentered("drag = move   tap = click   2 fingers: tap = right click, drag = scroll", 4, BAR_H + 4, W - PAD_SCROLL_W - 8, 40, &FreeSans9pt7b, C_DIM);
  tft.fillRoundRect(W - PAD_SCROLL_W + 2, BAR_H + 4, PAD_SCROLL_W - 6, H - BAR_H - PAD_BTN_H - 8, 10, C_PANEL);
  textCentered("scroll", W - PAD_SCROLL_W, BAR_H + 4, PAD_SCROLL_W, 40, &FreeSans9pt7b, C_DIM);
  const char *lbl[4] = { "LEFT", dragLock ? "DRAG ON" : "DRAG", "MIDDLE", "RIGHT" };
  for (int i = 0; i < 4; i++) {
    tft.fillRoundRect(i * 200 + 3, H - PAD_BTN_H + 3, 194, PAD_BTN_H - 6, 8, (i == 1 && dragLock) ? C_ACC : C_KEY);
    textCentered(lbl[i], i * 200, H - PAD_BTN_H, 200, PAD_BTN_H, &FreeSansBold12pt7b, C_TEXT);
  }
}

// ---------------------------------------------------------------- voice page
static VoiceMode voice = V_IDLE;
static bool voiceLatched = false;
static int voiceLevel = 0;
static void drawWrapped(const char *s, int x, int y, int cols, int maxLines, uint16_t col) {
  tft.setFont(); tft.setTextSize(2); tft.setTextColor(col);
  int line = 0; const char *p = s;
  while (*p && line < maxLines) {
    int n = 0, lastSp = -1;
    while (p[n] && p[n] != '\n' && n < cols) { if (p[n] == ' ') lastSp = n; n++; }
    int take = (p[n] && p[n] != '\n' && lastSp > 0) ? lastSp : n;
    tft.setCursor(x, y + line * 20);
    for (int i = 0; i < take; i++) tft.write(p[i]);
    p += take; while (*p == ' ' || *p == '\n') { p++; if (p[-1] == '\n') break; }
    line++;
  }
}
static void drawVoiceButtons() {
  const char *l0 = voice == V_DICTATE ? "LISTENING..." : "DICTATE", *l1 = voice == V_ASK ? "LISTENING..." : "ASK AI";
  tft.fillRoundRect(10, BAR_H + 10, 300, 170, 14, voice == V_DICTATE ? C_BAD : C_KEY);
  textCentered(l0, 10, BAR_H + 10, 300, 130, &FreeSansBold12pt7b, C_TEXT);
  textCentered("speech -> typed text", 10, BAR_H + 110, 300, 60, &FreeSans9pt7b, C_DIM);
  tft.fillRoundRect(320, BAR_H + 10, 300, 170, 14, voice == V_ASK ? C_BAD : C_KEY);
  textCentered(l1, 320, BAR_H + 10, 300, 130, &FreeSansBold12pt7b, C_TEXT);
  textCentered("talk with the assistant", 320, BAR_H + 110, 300, 60, &FreeSans9pt7b, C_DIM);
  tft.fillRoundRect(630, BAR_H + 10, 160, 170, 14, C_KEY_MOD);
  textCentered("STOP", 630, BAR_H + 10, 160, 130, &FreeSansBold12pt7b, C_TEXT);
  textCentered("silence speech", 630, BAR_H + 110, 160, 60, &FreeSans9pt7b, C_DIM);
}
static void drawVoiceLevel() {
  tft.fillRect(10, BAR_H + 190, 780, 16, C_PANEL);
  int w = voiceLevel * 780 / 100; if (w > 780) w = 780;
  if (voice != V_IDLE) tft.fillRect(10, BAR_H + 190, w, 16, w > 600 ? C_WARN : C_OK);
}
#define VOL_ROW_H 66
static void drawVoiceVolume();
static void drawVoiceReply() {
  tft.fillRect(0, BAR_H + 214, W, H - BAR_H - 214 - VOL_ROW_H, C_BG);
  drawWrapped(replyText[0] ? replyText : "hold a button to talk (or tap once to latch, tap again to finish)", 12, BAR_H + 220, 64, 8, replyText[0] ? C_TEXT : C_DIM);
}
static void drawVoice() { tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG); drawVoiceButtons(); drawVoiceLevel(); drawVoiceReply(); drawVoiceVolume(); }

// ---------------------------------------------------------------- deck (macro) page
static char btnLabel[12][20] = { "Dashboard", "Chat", "Coder", "Vision", "Sensors", "GPS map", "Terminal", "New chat", "Snapshot", "Mute voice", "Theme", "Restart AI" };
static void deckRect(int i, int *x, int *y, int *w, int *h) { *w = W / 4; *h = (H - BAR_H) / 3; *x = (i % 4) * *w; *y = BAR_H + (i / 4) * *h; }
static void drawDeckBtn(int i, bool pressed) {
  int x, y, w, h; deckRect(i, &x, &y, &w, &h);
  tft.fillRect(x, y, w, h, C_BG);
  tft.fillRoundRect(x + 5, y + 5, w - 10, h - 10, 12, pressed ? C_KEY_HI : C_KEY);
  textCentered(btnLabel[i], x, y, w, h, &FreeSansBold12pt7b, C_TEXT);
}
static void drawDeck() { for (int i = 0; i < 12; i++) drawDeckBtn(i, false); }

// ---------------------------------------------------------------- apps (launcher): the list comes from the app store on the UNO Q
struct AppEntry { char id[34], target[8], name[24]; };
static AppEntry appList[10]; static int appCount = 0, appArmed = -1; static uint32_t appArmedMs = 0;
static void appRect(int i, int *x, int *y, int *w, int *h) { *w = W / 2; *h = (H - BAR_H) / 5; *x = (i % 2) * *w; *y = BAR_H + (i / 2) * *h; }
static void drawApps() {
  tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG);
  if (!appCount) { textCentered("no apps yet - upload them on the web dashboard of the UNO Q", 0, BAR_H, W, H - BAR_H, &FreeSans9pt7b, C_DIM); return; }
  for (int i = 0; i < appCount; i++) {
    int x, y, w, h; appRect(i, &x, &y, &w, &h); bool armed = i == appArmed;
    tft.fillRoundRect(x + 5, y + 5, w - 10, h - 10, 12, armed ? C_WARN : C_KEY);
    textAt(appList[i].name, x + 22, y + 38, &FreeSansBold12pt7b, armed ? C_BG : C_TEXT);
    char sub[48]; bool run = !strcmp(appList[i].target, "linux"); snprintf(sub, sizeof sub, armed ? "tap again to %s" : "%s", armed ? (run ? "run" : "flash") : appList[i].target);
    textAt(sub, x + 22, y + 64, &FreeSans9pt7b, armed ? C_BG : C_DIM);
  }
}

// ---------------------------------------------------------------- stats pages (the front display): content comes from deckd as X lines
#define ST_PAGES 5                          // 0.26: a fifth page (NAV - the drive, mapped) beside GPS / ROAD / SYSTEM / SENSORS
#define ST_TILES 8
#define ST_HEAD  30
struct Tile { char label[16]; char value[24]; };
static struct { char title[16]; Tile t[ST_TILES]; } stats[ST_PAGES];
static int statPage = 0, heldTile = -1; static uint32_t statsRxMs = 0;
static bool tDown = false;                                                 // finger on the screen (touch handling, further down)
static bool statsFresh() { return statsRxMs && millis() - statsRxMs < 6000; }
static void tileRect(int i, int *x, int *y, int *w, int *h) { *w = W / 4; *h = (H - BAR_H - ST_HEAD) / 2; *x = (i % 4) * *w; *y = BAR_H + ST_HEAD + (i / 4) * *h; }
static uint16_t statusColour(const char **v, uint16_t normal) {        // strips the '!' '~' '^' prefix, returns its colour
  if (**v == '!') { (*v)++; return C_BAD; } if (**v == '~') { (*v)++; return C_WARN; } if (**v == '^') { (*v)++; return C_OK; }
  return normal;
}
static int numericPrefix(const char *v) {                                 // "88 F" -> 2, "0/1" -> 3, "27 NNE" -> 2, "no fix" -> 0
  int n = 0; if (*v == '-') n++;
  while (v[n] && (isdigit((unsigned char)v[n]) || v[n] == '.' || v[n] == '/' || v[n] == ':')) n++;
  return (n && isdigit((unsigned char)v[n - 1])) ? n : 0;
}
static void drawTile(int i, bool pressed) {
  int x, y, w, h; tileRect(i, &x, &y, &w, &h); const Tile &t = stats[statPage].t[i];
  tft.fillRect(x, y, w, h, C_BG);
  if (!t.label[0] && !t.value[0]) return;                                 // an unused tile stays blank
  const char *v = t.value; uint16_t col = statusColour(&v, statsFresh() ? C_TEXT : C_DIM);
  uint16_t stripe = (col == C_TEXT || col == C_DIM) ? C_KEY : col;
  tft.fillRoundRect(x + 5, y + 5, w - 10, h - 10, 12, pressed ? C_KEY_HI : C_PANEL);
  tft.fillRoundRect(x + 5, y + 5, 7, h - 10, 3, stripe);                  // status stripe on the left edge
  char lab[16]; strncpy(lab, t.label, 15); lab[15] = 0; for (char *c = lab; *c; c++) *c = toupper((unsigned char)*c);
  textAt(lab, x + 20, y + 30, &FreeSans9pt7b, C_DIM);
  int np = numericPrefix(v); char num[24], unit[24]; unit[0] = 0;
  if (np) { strncpy(num, v, np); num[np] = 0; const char *u = v + np; while (*u == ' ') u++; strncpy(unit, u, 23); unit[23] = 0; }
  else { strncpy(num, v, 23); num[23] = 0; }
  int n = strlen(num), size = np ? (n <= 4 ? 5 : n <= 6 ? 4 : 3) : (n <= 6 ? 4 : n <= 9 ? 3 : n <= 15 ? 2 : 1);
  int uw = unit[0] ? (int)strlen(unit) * 6 * 2 + 8 : 0, tw = n * 6 * size + uw;
  if (tw > w - 24) { size = np ? 3 : 2; tw = n * 6 * size + uw; }
  int tx = x + (w - tw) / 2, ty = y + 44 + (h - 44 - 8 * size) / 2;
  tft.setFont(); tft.setTextSize(size); tft.setTextColor(col); tft.setCursor(tx, ty); tft.print(num);
  if (unit[0]) { tft.setTextSize(2); tft.setTextColor(C_DIM); tft.setCursor(tx + n * 6 * size + 8, ty + 8 * size - 16); tft.print(unit); }
}
static int dotX(int i) { return W / 2 - (ST_PAGES - 1) * 16 + i * 32; }
static void drawStatsHead() {
  tft.fillRect(0, BAR_H, W, ST_HEAD, C_BG);
  const char *title = stats[statPage].title[0] ? stats[statPage].title : "STATS";
  textAt(title, 14, BAR_H + 22, &FreeSansBold12pt7b, C_ACC);
  int16_t bx, by; uint16_t bw, bh; tft.getTextBounds(title, 14, BAR_H + 22, &bx, &by, &bw, &bh);
  tft.fillRect(14, BAR_H + 27, bw, 2, C_ACC);
  for (int i = 0; i < ST_PAGES; i++) tft.fillCircle(dotX(i), BAR_H + 15, i == statPage ? 7 : 4, i == statPage ? C_ACC : C_KEY);
  const char *st = statsFresh() ? "live" : netCtrlUp ? "waiting for stats" : "no deckd link";
  tft.fillCircle(W - 160, BAR_H + 15, 5, statsFresh() ? C_OK : C_BAD);
  textAt(st, W - 148, BAR_H + 21, &FreeSans9pt7b, statsFresh() ? C_OK : C_BAD);
}
static void drawStats() { tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG); drawStatsHead(); for (int i = 0; i < ST_TILES; i++) drawTile(i, false); }
static void statsGoto(int pg) {
  statPage = (pg + ST_PAGES) % ST_PAGES; tft.startBuffering(); drawStats(); tft.endBuffering();
  char l[20]; snprintf(l, sizeof l, "E,STATS,%d", statPage); linkLine(l);
}
static void statsSwipe(int dir) { statsGoto(statPage + dir); }
static int dotAt(Pt p) { if (p.y >= BAR_H + ST_HEAD) return -1; for (int i = 0; i < ST_PAGES; i++) if (abs(p.x - dotX(i)) <= 14) return i; return -1; }
static int tileAt(Pt p) { if (p.y < BAR_H + ST_HEAD) return -1; int i = p.x / (W / 4) + ((p.y - BAR_H - ST_HEAD) / ((H - BAR_H - ST_HEAD) / 2)) * 4; return i >= 0 && i < ST_TILES ? i : -1; }

// ---------------------------------------------------------------- radar page: Y lines from deckd (radar.py), three buttons back
#define RD_HIST 4
#define RD_BTN_H 84
static struct { char band[8], freq[12], dir[8], alert[42], mode[12], src[10], age[8], count[8], vol[6], link[16], hist[RD_HIST][42]; int str, mute; uint32_t rxMs; bool dirty; } radar;
#define RD_BTNS 6
static int heldRadarBtn = -1;
static bool radarFresh() { return radar.rxMs && millis() - radar.rxMs < 6000; }
static const char *radarBtnLabel(int i) { return i == 0 ? "VOL -" : i == 1 ? "VOL +" : i == 2 ? (radar.mute ? "UNMUTE" : "MUTE") : i == 3 ? "TEST" : i == 4 ? "FALSE" : "CLEAR"; }
static void radarBtnRect(int i, int *x, int *y, int *w, int *h) { *w = W / RD_BTNS; *h = RD_BTN_H; *x = i * *w; *y = H - RD_BTN_H; }
static void drawRadarBtn(int i, bool pressed) {
  int x, y, w, h; radarBtnRect(i, &x, &y, &w, &h); bool muteOn = i == 2 && radar.mute;
  uint16_t fill = pressed ? C_KEY_HI : muteOn ? C_WARN : C_KEY;
  tft.fillRect(x, y, w, h, C_BG); tft.fillRoundRect(x + 6, y + 6, w - 12, h - 12, 12, fill);
  textCentered(radarBtnLabel(i), x, y, w, h, &FreeSansBold12pt7b, (muteOn && !pressed) ? C_BG : C_TEXT);
}
static void drawRadar() {
  tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG);
  bool live = radarFresh() && strcmp(radar.src, "offline") && strcmp(radar.src, "none") && strcmp(radar.src, "silent");
  bool alerting = radar.alert[0] != 0;
  // header
  textAt("RADAR", 14, BAR_H + 22, &FreeSansBold12pt7b, C_ACC); tft.fillRect(14, BAR_H + 27, 74, 2, C_ACC);
  const char *st = !radarFresh() ? (netCtrlUp ? "waiting for deckd" : "no deckd link") : !strcmp(radar.src, "none") ? "no radar bridge configured" :
                   !strcmp(radar.src, "offline") ? "bridge offline" : !strcmp(radar.src, "silent") ? "detector silent" : !strcmp(radar.src, "test") ? "TEST alert" : "live";
  uint16_t sc = live ? (alerting ? C_BAD : C_OK) : C_WARN;
  char stl[48]; snprintf(stl, sizeof stl, "%s%s%s", st, (radar.link[0] && strcmp(radar.link, "--")) ? "  Rad " : "", (radar.link[0] && strcmp(radar.link, "--")) ? radar.link : "");   // e.g. "live  Rad udp 0.3s"
  tft.fillCircle(W - 300, BAR_H + 15, 5, sc); textAt(stl, W - 288, BAR_H + 21, &FreeSans9pt7b, sc);
  // alert banner
  int by = BAR_H + 34;
  tft.fillRoundRect(8, by, W - 16, 46, 10, alerting ? C_BAD : C_PANEL);
  if (alerting) { char b[64]; snprintf(b, sizeof b, "ALERT   %s", radar.alert); textCentered(b, 8, by, W - 16, 46, &FreeSansBold12pt7b, C_TEXT); }
  else { char b[64]; if (atoi(radar.count) > 0 && strcmp(radar.age, "--")) snprintf(b, sizeof b, "no alert   -   last one %s s ago, %s today", radar.age, radar.count); else strcpy(b, "no alert");
         textCentered(b, 8, by, W - 16, 46, &FreeSans9pt7b, C_DIM); }
  // band card (left)
  int cy = by + 54, ch = H - RD_BTN_H - cy - 8;
  tft.fillRoundRect(8, cy, 292, ch, 12, C_PANEL);
  textAt("BAND", 24, cy + 24, &FreeSans9pt7b, C_DIM);
  const char *band = radar.band[0] ? radar.band : "--"; int bl = strlen(band), bs = bl <= 2 ? 9 : bl <= 3 ? 6 : 4;
  uint16_t bc = !strcmp(band, "--") ? C_DIM : alerting ? C_BAD : radar.str > 0 ? C_WARN : C_TEXT;
  tft.setFont(); tft.setTextSize(bs); tft.setTextColor(bc); tft.setCursor(8 + (292 - bl * 6 * bs) / 2, cy + 40); tft.print(band);
  { char b[32]; snprintf(b, sizeof b, "%s GHz", radar.freq); bool hasF = radar.freq[0] && strcmp(radar.freq, "--");
    textCentered(hasF ? b : "frequency --", 8, cy + 118, 292, 30, &FreeSansBold12pt7b, hasF ? C_TEXT : C_DIM); }
  { int ax = 8 + 146, ay = cy + 170; bool front = !strcmp(radar.dir, "front"), rear = !strcmp(radar.dir, "rear");
    uint16_t dc = (front || rear) ? C_ACC : C_KEY;
    if (rear) tft.fillTriangle(ax, ay + 14, ax - 16, ay - 10, ax + 16, ay - 10, dc); else tft.fillTriangle(ax, ay - 14, ax - 16, ay + 10, ax + 16, ay + 10, dc);
    const char *dt = front ? "FRONT" : rear ? "REAR" : (radar.dir[0] && strcmp(radar.dir, "--")) ? radar.dir : "direction --";
    textCentered(dt, 8, ay + 18, 292, 24, &FreeSans9pt7b, (front || rear) ? C_TEXT : C_DIM); }
  { char b[48]; snprintf(b, sizeof b, "mode %s     vol %s%s", radar.mode[0] ? radar.mode : "--", radar.vol[0] ? radar.vol : "--", (radar.vol[0] && strcmp(radar.vol, "--")) ? "%" : "");
    textAt(b, 24, cy + ch - 14, &FreeSans9pt7b, radar.mute ? C_WARN : C_DIM); }
  // signal card (right, top)
  int sx = 308, sw = W - 316, sh = 120;
  tft.fillRoundRect(sx, cy, sw, sh, 12, C_PANEL);
  textAt("SIGNAL", sx + 16, cy + 24, &FreeSans9pt7b, C_DIM);
  { char b[16]; snprintf(b, sizeof b, "%d%%", radar.str); tft.setFont(); tft.setTextSize(4); tft.setTextColor(radar.str >= 70 ? C_BAD : radar.str >= 35 ? C_WARN : radar.str > 0 ? C_OK : C_DIM);
    tft.setCursor(sx + sw - 16 - (int)strlen(b) * 24, cy + 14); tft.print(b); }
  { const int segs = 12, gap = 6, x0 = sx + 16, bw = (sw - 32 - gap * (segs - 1)) / segs, yb = cy + 62, hb = 40; int lit = (radar.str * segs + 50) / 100;
    for (int i = 0; i < segs; i++) { uint16_t c = i < 6 ? C_OK : i < 9 ? C_WARN : C_BAD; bool on = i < lit;
      if (on) tft.fillRoundRect(x0 + i * (bw + gap), yb, bw, hb, 4, c); else { tft.fillRoundRect(x0 + i * (bw + gap), yb, bw, hb, 4, C_BG); tft.drawRoundRect(x0 + i * (bw + gap), yb, bw, hb, 4, C_KEY); } } }
  // recent alerts (right, bottom)
  int ry = cy + sh + 8, rh = ch - sh - 8;
  tft.fillRoundRect(sx, ry, sw, rh, 12, C_PANEL);
  { char b[32]; snprintf(b, sizeof b, "RECENT   (%s today)", radar.count[0] ? radar.count : "0"); textAt(b, sx + 16, ry + 24, &FreeSans9pt7b, C_DIM); }
  bool any = false;
  for (int i = 0; i < RD_HIST; i++) if (radar.hist[i][0]) { any = true; textAt(radar.hist[i], sx + 16, ry + 50 + i * 24, &FreeSans9pt7b, i == 0 ? C_TEXT : C_DIM); }
  if (!any) textAt("nothing yet", sx + 16, ry + 50, &FreeSans9pt7b, C_DIM);
  for (int i = 0; i < RD_BTNS; i++) drawRadarBtn(i, heldRadarBtn == i);
  radar.dirty = false;
}
static void radarField(const char *k, const char *v) {
  radar.rxMs = millis(); radar.dirty = true;
  #define RDS(name, f) if (!strcmp(k, name)) { strncpy(radar.f, v, sizeof radar.f - 1); radar.f[sizeof radar.f - 1] = 0; return; }
  RDS("band", band) RDS("freq", freq) RDS("dir", dir) RDS("alert", alert) RDS("mode", mode) RDS("src", src) RDS("age", age) RDS("count", count) RDS("vol", vol) RDS("link", link)
  #undef RDS
  if (!strcmp(k, "str")) { radar.str = atoi(v); if (radar.str < 0) radar.str = 0; if (radar.str > 100) radar.str = 100; return; }
  if (!strcmp(k, "mute")) { radar.mute = atoi(v); return; }
  if (k[0] == 'h' && k[1] >= '0' && k[1] < '0' + RD_HIST && !k[2]) { int i = k[1] - '0'; strncpy(radar.hist[i], v, sizeof radar.hist[i] - 1); radar.hist[i][sizeof radar.hist[i] - 1] = 0; }
}
static void drawVoiceVolume() {                                            // VOL - | the Pi 5 speaker level | VOL +   (same level as the RADAR page)
  int y = H - VOL_ROW_H;
  tft.fillRect(0, y, W, VOL_ROW_H, C_BG);
  tft.fillRoundRect(10, y + 6, 180, VOL_ROW_H - 12, 12, C_KEY); textCentered("VOL -", 10, y + 6, 180, VOL_ROW_H - 12, &FreeSansBold12pt7b, C_TEXT);
  tft.fillRoundRect(W - 190, y + 6, 180, VOL_ROW_H - 12, 12, C_KEY); textCentered("VOL +", W - 190, y + 6, 180, VOL_ROW_H - 12, &FreeSansBold12pt7b, C_TEXT);
  int v = (radar.vol[0] && strcmp(radar.vol, "--")) ? atoi(radar.vol) : -1;
  int bx = 210, bw = W - 420, by = y + VOL_ROW_H / 2 - 7;
  tft.fillRoundRect(bx, by, bw, 14, 7, C_PANEL);
  if (v >= 0) tft.fillRoundRect(bx, by, bw * v / 100 < 14 ? 14 : bw * v / 100, 14, 7, radar.mute ? C_WARN : C_ACC);
  char b[32]; snprintf(b, sizeof b, v >= 0 ? "speaker %d%%%s" : "speaker --", v, radar.mute ? "  (muted)" : "");
  textCentered(b, bx, y + 2, bw, 26, &FreeSans9pt7b, C_DIM);
}
static void radarRefresh() {                                              // at most 4 redraws a second, never under a finger
  static uint32_t lastMs = 0;
  if (page != PG_RADAR || !radar.dirty || tDown || millis() - lastMs < 250) return;
  lastMs = millis(); tft.startBuffering(); drawRadar(); tft.endBuffering();
}

// ---------------------------------------------------------------- GPS
static struct { int fix; double lat, lon; float alt, knots, course, hdop; int sats, vis; char hms[8], dmy[8]; uint32_t sentences, lastMs; } gps;
static double nmeaDeg(const char *v, const char *hemi) {
  if (!*v) return 0; double d = atof(v); int deg = (int)(d / 100); double r = deg + (d - deg * 100) / 60.0;
  return (*hemi == 'S' || *hemi == 'W') ? -r : r;
}
static bool gpsNmea = false, gpsNewFix = false, gpsRateSet = false; static uint32_t gpsRateAt = 0, lastGpsFixTx = 0;
static void gpsSentence(char *s) {
  char *star = strchr(s, '*'); if (!star) return;
  uint8_t cs = 0; for (char *p = s + 1; p < star; p++) cs ^= (uint8_t)*p;
  if (cs != (uint8_t)strtoul(star + 1, 0, 16)) return;
  *star = 0;
  char *f[20]; int n = 0; f[n++] = s;
  for (char *p = s; *p && n < 20; p++) if (*p == ',') { *p = 0; f[n++] = p + 1; }
  gps.sentences++; gps.lastMs = millis(); gpsNmea = true;
  if (strlen(f[0]) < 6) return;
  const char *type = f[0] + 3;
  if (!strcmp(type, "GGA") && n >= 10) {
    gpsNewFix = true;                                                  // 0.27: one G line to the Pi per fix (5 Hz once the rate is set)
    gps.fix = atoi(f[6]); gps.sats = atoi(f[7]); gps.alt = atof(f[9]);
    if (gps.fix) { gps.lat = nmeaDeg(f[2], f[3]); gps.lon = nmeaDeg(f[4], f[5]); }
    strncpy(gps.hms, f[1], 6); gps.hms[6] = 0;
  } else if (!strcmp(type, "RMC") && n >= 10) {
    if (*f[2] == 'A') { gps.lat = nmeaDeg(f[3], f[4]); gps.lon = nmeaDeg(f[5], f[6]); gps.knots = atof(f[7]); gps.course = atof(f[8]); if (!gps.fix) gps.fix = 1; }
    else gps.fix = 0;
    strncpy(gps.hms, f[1], 6); gps.hms[6] = 0; strncpy(gps.dmy, f[9], 6); gps.dmy[6] = 0;
  } else if (!strcmp(type, "GSV") && n >= 4) {
    gps.vis = atoi(f[3]);                                              // satellites in view (per constellation: the largest talker wins)
  } else if (!strcmp(type, "GSA") && n >= 18) {
    if (*f[16]) gps.hdop = atof(f[16]);
  }
}
// u-blox binary (UBX) decoder: drone-style GPS modules ship with NMEA switched off and send NAV-* frames instead.
static int32_t ubxI4(const uint8_t *p) { return (int32_t)((uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24)); }
static void ubxFrame(uint8_t cls, uint8_t id, const uint8_t *p, uint16_t len) {
  gps.sentences++; gps.lastMs = millis();
  if (cls != 0x01) return;
  if (id == 0x02 && len >= 28) { gps.lon = ubxI4(p + 4) * 1e-7; gps.lat = ubxI4(p + 8) * 1e-7; gps.alt = ubxI4(p + 16) / 1000.0f; }
  else if (id == 0x06 && len >= 52) { gps.fix = (p[10] == 2 || p[10] == 3) && (p[11] & 1) ? 1 : 0; gps.sats = p[47]; gps.hdop = (p[44] | (p[45] << 8)) * 0.01f; }
  else if (id == 0x03 && len >= 16) { gps.fix = (p[4] == 2 || p[4] == 3) && (p[5] & 1) ? 1 : 0; }
  else if (id == 0x12 && len >= 36) { gps.knots = (uint32_t)ubxI4(p + 20) * 0.0194384f; gps.course = ubxI4(p + 24) * 1e-5f; }
  else if (id == 0x21 && len >= 20 && (p[19] & 0x04)) { snprintf(gps.hms, sizeof gps.hms, "%02d%02d%02d", p[16], p[17], p[18]); snprintf(gps.dmy, sizeof gps.dmy, "%02d%02d%02d", p[15], p[14], (p[12] | (p[13] << 8)) % 100); }
  else if (id == 0x07 && len >= 92) {
    gps.fix = (p[20] == 2 || p[20] == 3) && (p[21] & 1) ? 1 : 0; gps.sats = p[23]; gps.hdop = (p[76] | (p[77] << 8)) * 0.01f;
    gps.lon = ubxI4(p + 24) * 1e-7; gps.lat = ubxI4(p + 28) * 1e-7; gps.alt = ubxI4(p + 36) / 1000.0f;
    gps.knots = ubxI4(p + 60) * 0.00194384f; gps.course = ubxI4(p + 64) * 1e-5f;
    snprintf(gps.hms, sizeof gps.hms, "%02d%02d%02d", p[8], p[9], p[10]); snprintf(gps.dmy, sizeof gps.dmy, "%02d%02d%02d", p[7], p[6], (p[4] | (p[5] << 8)) % 100);
  }
}
static void ubxByte(uint8_t c) {
  static uint8_t st = 0, cls, id, ckA, ckB, buf[100]; static uint16_t len, n;
  switch (st) {
    case 0: if (c == 0xB5) st = 1; break;
    case 1: st = c == 0x62 ? 2 : (c == 0xB5 ? 1 : 0); break;
    case 2: cls = c; ckA = c; ckB = ckA; st = 3; break;
    case 3: id = c; ckA += c; ckB += ckA; st = 4; break;
    case 4: len = c; ckA += c; ckB += ckA; st = 5; break;
    case 5: len |= (uint16_t)c << 8; ckA += c; ckB += ckA; n = 0; st = len ? 6 : 7; if (len > 512) st = 0; break;
    case 6: if (n < sizeof buf) buf[n] = c; n++; ckA += c; ckB += ckA; if (n >= len) st = 7; break;
    case 7: st = c == ckA ? 8 : 0; break;
    case 8: if (c == ckB) ubxFrame(cls, id, buf, len < sizeof buf ? len : sizeof buf); st = 0; break;
  }
}
// The GPS may sit on any hardware UART at any common baud rate: until valid NMEA arrives, step through the candidates every 3 s.
// Serial2 (D18/D19) is dedicated to the HMMD mmWave sensor, so the GPS scan skips it (Serial1 is the Road Scout GPS on pin0).
static arduino::UART *const gpsPorts[] = { &Serial1, &Serial3, &Serial1, &Serial3 };     // 0.37: Serial4 (D14/D15) belongs to the SNIFF page
static const char *const gpsPortName[] = { "Serial1 RX0=pin0", "Serial3 RX2=pin17", "Serial1 RX0=pin0", "Serial3 RX2=pin17" };
static const uint32_t gpsBauds[] = { 9600, 38400, 115200, 4800 };
static uint8_t gpsDump[40]; static int gpsDumpN = 0;
static int gpsCand = 0; static uint32_t gpsCandMs = 0, gpsRaw = 0; static bool gpsLocked = false;
static arduino::UART *gpsPort() { return gpsPorts[(gpsCand / 4) % 4]; }
static void gpsOpen() { gpsPort()->begin(gpsBauds[gpsCand % 4]); gpsCandMs = millis(); }
// Electrical check while no GPS is found: edges and idle level on every UART pin, RX and TX (a wire one pin off is the usual mistake).
// "pin:edges:level" - a live GPS TX line shows hundreds of edges and idles high; a floating pin shows 0 edges and reads low (pull-down).
static char gpsPins[120] = "";
static void gpsProbePins() {
  static const uint8_t pins[] = { 0, 1, 17, 16 }; int o = 0; gpsPins[0] = 0;   // 18/19 = the HMMD (Serial2), 14/15 = the sniffer (Serial4): never probe them as GPIO
  for (unsigned i = 0; i < sizeof pins; i++) {
    pinMode(pins[i], INPUT_PULLDOWN); delay(2);
    int last = digitalRead(pins[i]), edges = 0, highs = 0, n = 0; uint32_t t0 = micros();
    // 30 ms is ~30 characters at 9600 baud: plenty of edges, and the UI is frozen for 8 x 30 ms instead of a second
    while (micros() - t0 < 30000) { int v = digitalRead(pins[i]); if (v != last) { edges++; last = v; } highs += v; n++; }
    o += snprintf(gpsPins + o, sizeof gpsPins - o, "%s%d:%d:%d", i ? "," : "", pins[i], edges, highs * 2 > n ? 1 : 0);
  }
}
// 0.27: 5 fixes a second from the Road Scout's MediaTek receiver (PMTK, RAM only: re-sent after it goes quiet and comes back).
// Thin the sentence set first (GGA+RMC every fix, GSA/GSV every 5th, GLL/VTG off), move the port to 38400 if it is slower
// (5 Hz does not fit 9600), then ask for 200 ms fixes. A u-blox ignores PMTK, so this is harmless on the other receiver.
// 0.27 on the road: the request made the Road Scout receiver go quiet (it took 38400, then stopped within 30 s of the sentence/rate
// commands) and the UART scanner went hunting. OFF until a bench session with the raw dump shows what it answers; 1 Hz meanwhile.
#define GPS_RATE_REQUEST 0
static void gpsSetRate() {
  arduino::UART *port = gpsPorts[(gpsCand / 4) % 4];
  port->print("$PMTK314,0,1,0,1,5,5,0,0,0,0,0,0,0,0,0,0,0,0,0*28\r\n");
  if (gpsBauds[gpsCand % 4] < 38400) {
    port->print("$PMTK251,38400*27\r\n"); port->flush(); delay(120);
    port->end(); gpsCand = (gpsCand / 4) * 4 + 1; port->begin(38400); gpsCandMs = millis(); delay(50);
  }
  port->print("$PMTK220,200*2C\r\n");
  gpsRateSet = true; gpsRateAt = millis();
}
static void gpsScan() {
  bool alive = gps.lastMs && millis() - gps.lastMs < 5000;
  if (alive) {
    gpsLocked = true;
    if (GPS_RATE_REQUEST && gpsNmea && !gpsRateSet && gps.sentences > 5) gpsSetRate();     // the receiver is talking: ask for 5 Hz
    return;
  }
  gpsRateSet = false; gpsNmea = false;                                 // quiet (power cycle?): ask again once it is back
  if (millis() - gpsCandMs < (gps.sentences ? 30000u : 3000u)) return;   // a port that has worked before gets 30 s of patience before the scan resumes
  gpsLocked = false; gpsPort()->end(); gpsCand = (gpsCand + 1) % 16; gpsRaw = 0;
  if (gpsCand == 0) gpsProbePins();                                   // once per full cycle, with every UART closed
  gpsOpen();
}
static void gpsPoll() {
  gpsScan();
  static char line[100]; static int len = 0;
  while (gpsPort()->available()) {
    char c = gpsPort()->read(); gpsRaw++; ubxByte((uint8_t)c); if (gpsDumpN < (int)sizeof gpsDump) gpsDump[gpsDumpN++] = c;
    if (c == '$') len = 0;
    if (c == '\r' || c == '\n') { if (len > 6) { line[len] = 0; gpsSentence(line); } len = 0; }
    else if (len < (int)sizeof line - 1) line[len++] = c;
  }
}
// ---------------------------------------------------------------- HMMD 24GHz mmWave sensor (Serial2, D18 TX / D19 RX, 115200 8N1)
// Waveshare HMMD. Report-mode frame: F4 F3 F2 F1 | len(2 LE) | present(1) | distance(2 LE, cm) | 16 gate energies(2 LE each) | F8 F7 F6 F5
// Config comes from the Pi as "W,<hex>" (a full FD FC FB FA ... 04 03 02 01 frame); we write it to Serial2 and relay the sensor's
// reply as "D,hmmdack,<hex>". Until a report frame parses, the first bytes seen are dumped as "D,hmraw,<hex>" (like the GPS raw dump).
static bool hmPresent = false; static uint16_t hmDist = 0; static uint16_t hmGate[16] = {0};
static uint32_t hmLastMs = 0; static bool hmNew = false; static uint32_t hmFrames = 0;
static uint8_t hmRawDump[40]; static int hmRawN = 0;

static void hmmdSetReport() {                                        // command 0x0012, mode byte 0x04 -> structured report output
  const uint8_t rm[] = { 0xFD,0xFC,0xFB,0xFA, 0x08,0x00, 0x12,0x00, 0x00,0x00,0x04,0x00,0x00,0x00, 0x04,0x03,0x02,0x01 };
  Serial2.write(rm, sizeof rm);
}
static void hmmdWriteHex(const char *hex) {                          // write a raw config frame (hex string) to the sensor
  uint8_t b[64]; int n = 0;
  for (const char *p = hex; p[0] && p[1] && n < 64; p += 2) { char c[3] = { p[0], p[1], 0 }; b[n++] = (uint8_t)strtoul(c, 0, 16); }
  if (n > 0) Serial2.write(b, n);
}
static void hmmdPoll() {
  static uint8_t fb[72]; static int fn = 0; static uint8_t h[4] = {0,0,0,0}; static int mode = 0;   // 0 hunting, 1 report, 2 ack
  while (Serial2.available()) {
    uint8_t c = Serial2.read();
    if (hmLastMs == 0 && hmRawN < (int)sizeof hmRawDump) hmRawDump[hmRawN++] = c;    // capture first bytes for the protocol check
    if (mode == 0) {
      h[0] = h[1]; h[1] = h[2]; h[2] = h[3]; h[3] = c;
      if (h[0]==0xF4 && h[1]==0xF3 && h[2]==0xF2 && h[3]==0xF1) { mode = 1; fn = 0; }
      else if (h[0]==0xFD && h[1]==0xFC && h[2]==0xFB && h[3]==0xFA) { mode = 2; fn = 0; }
    } else {
      if (fn < (int)sizeof fb) fb[fn++] = c;
      if (mode==1 && fn>=4 && fb[fn-4]==0xF8 && fb[fn-3]==0xF7 && fb[fn-2]==0xF6 && fb[fn-1]==0xF5) {
        int dataN = fn - 4 - 2;                                     // minus the 4-byte tail and the 2-byte length field
        if (dataN >= 35) {
          hmPresent = fb[2] != 0; hmDist = fb[3] | (fb[4] << 8);
          for (int i = 0; i < 16; i++) hmGate[i] = fb[5 + i*2] | (fb[5 + i*2 + 1] << 8);
          hmLastMs = millis(); hmNew = true; hmFrames++;
        }
        mode = 0; h[0]=h[1]=h[2]=h[3]=0;
      } else if (mode==2 && fn>=4 && fb[fn-4]==0x04 && fb[fn-3]==0x03 && fb[fn-2]==0x02 && fb[fn-1]==0x01) {
        char line[170]; int o = snprintf(line, sizeof line, "D,hmmdack,FDFCFBFA");
        for (int i = 0; i < fn && o < (int)sizeof line - 3; i++) o += snprintf(line + o, sizeof line - o, "%02X", fb[i]);
        linkLine(line);
        mode = 0; h[0]=h[1]=h[2]=h[3]=0;
      }
      if (fn >= (int)sizeof fb) { mode = 0; fn = 0; h[0]=h[1]=h[2]=h[3]=0; }         // overrun guard
    }
  }
}
static void drawHmmd() {
  char b[80];
  tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG);
  bool fresh = hmLastMs && millis() - hmLastMs < 2000;
  textAt("HMMD mmWave  (Serial2 D18/D19)", 16, BAR_H + 28, &FreeSans9pt7b, C_DIM);
  textAt(!fresh ? "NO DATA" : hmPresent ? "PRESENT" : "clear", 16, BAR_H + 70, &FreeSansBold12pt7b, !fresh ? C_BAD : hmPresent ? C_OK : C_DIM);
  snprintf(b, sizeof b, "distance %u cm   frames %lu", hmDist, (unsigned long)hmFrames); textAt(b, 250, BAR_H + 66, &FreeSans9pt7b, fresh ? C_TEXT : C_DIM);
  int x0 = 16, y0 = BAR_H + 94, bw = (W - 32) / 16, bh = H - y0 - 22;    // 16 range-gate energy bars (one gate = 70 cm)
  uint16_t mx = 1; for (int i = 0; i < 16; i++) if (hmGate[i] > mx) mx = hmGate[i];
  for (int i = 0; i < 16; i++) {
    int hgt = (int)((long)hmGate[i] * bh / mx); if (hgt < 0) hgt = 0; if (hgt > bh) hgt = bh;
    tft.fillRect(x0 + i*bw, y0, bw - 2, bh, C_PANEL);
    tft.fillRect(x0 + i*bw, y0 + bh - hgt, bw - 2, hgt, fresh ? C_ACC : C_DIM);
  }
  textAt("gate 0 (near)  ->  gate 15 (far)      one gate = 70 cm", 16, H - 6, &FreeSans9pt7b, C_DIM);
}
static void drawInfo() {
  char b[120];
  tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG);
  textAt("AI Cyberdeck input console  v" FW_VERSION, 16, BAR_H + 34, &FreeSansBold12pt7b, C_ACC);
  snprintf(b, sizeof b, "UNO Q link: %s", linked() ? "connected" : "no traffic from deckd"); textAt(b, 16, BAR_H + 74, &FreeSans9pt7b, C_TEXT);
  bool alive = gps.lastMs && millis() - gps.lastMs < 3000;
  snprintf(b, sizeof b, "GPS: %s   sentences %lu   satellites %d used / %d in view   HDOP %.1f", !alive ? "scanning UARTs for NMEA..." : gps.fix ? "FIX" : "searching", (unsigned long)gps.sentences, gps.sats, gps.vis, gps.hdop); textAt(b, 16, BAR_H + 104, &FreeSans9pt7b, alive ? (gps.fix ? C_OK : C_WARN) : C_BAD);
  snprintf(b, sizeof b, "lat %.6f   lon %.6f   alt %.0f ft", gps.lat, gps.lon, gps.alt * 3.28084f); textAt(b, 16, BAR_H + 134, &FreeSans9pt7b, C_TEXT);
  snprintf(b, sizeof b, "speed %.1f mph   course %.0f   UTC %s  date %s", gps.knots * 1.15078f, gps.course, gps.hms, gps.dmy); textAt(b, 16, BAR_H + 164, &FreeSans9pt7b, C_TEXT);
  snprintf(b, sizeof b, "uptime %lu s", (unsigned long)(millis() / 1000)); textAt(b, 16, BAR_H + 194, &FreeSans9pt7b, C_DIM);
  snprintf(b, sizeof b, "WiFi: %s %s   %s", netInfo.wifi ? netInfo.ssid : "-", netInfo.wifi ? netInfo.ip : "", netInfo.note); textAt(b, 16, BAR_H + 224, &FreeSans9pt7b, netInfo.wifi ? C_OK : C_WARN);
  snprintf(b, sizeof b, "deckd: %s   control %s   display %s", netInfo.host[0] ? netInfo.host : "not found", netCtrlUp ? "up" : "down", netInfo.display ? "up" : "down"); textAt(b, 16, BAR_H + 254, &FreeSans9pt7b, netCtrlUp ? C_OK : C_DIM);
  snprintf(b, sizeof b, "gauge on USB-A: %s   frames %lu   last %lu bytes in %lu ms", netInfo.gauge ? "connected" : "not found", (unsigned long)netInfo.frames, (unsigned long)netInfo.lastFrameBytes, (unsigned long)netInfo.lastFrameMs); textAt(b, 16, BAR_H + 284, &FreeSans9pt7b, netInfo.gauge ? C_OK : C_DIM);
  textAt(netCtrlUp ? "input: over WiFi to deckd (uinput)" : "input: USB HID keyboard + mouse on the USB-C port", 16, BAR_H + 314, &FreeSans9pt7b, C_DIM);
}

// ---- 0.37 SNIFF page (owner 2026-10-20: "put the sniffer back on the giga"), ported from giga_deck_pro's SNIFF tab and speaking the
// cyberdeck app's protocol (the Pi's SNIFF tab): a passive UART sniffer on Serial4 (D15 = RX; never wire D14, the GIGA drives it),
// a 4 KB ring shown as HEX or TEXT, a baud picker, ->PI streaming as U,<base64> lines (the Pi writes them to ~/sniff), and PIN ID:
// probes A = D15, B = D22, C = D24 watched while the target boots -> TX pin + baud. Target GND -> GIGA GND.
//   Pi -> GIGA:  U,ON (capture + stream)  U,OFF  U,STAT  U,CLEAR  U,BAUD,<n>  U,PINS (3 s look)  U,PINID (25 s boot window)
//                U,TX,<base64>  (0.39) bytes out on D14 = Serial4 TX -> wire it to the target's RX (3.3 V logic; check the target first)
//   GIGA -> Pi:  U,<base64 bytes>   D,snif,<armed>,<baud>,<total>,<rate>,<stream>   D,pinid,<A|B|C>,<pin>,<verdict>,...  D,pinid,END,<msg>
static const long SNIFF_BAUDS[] = { 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1500000 };
#define SNIFF_NB 9
#define SBUF 4096
static int sniffBi = 4; static long sniffBaud = 115200;
static uint8_t sbuf[SBUF]; static uint32_t sbufN = 0, sTail = 0;
static uint32_t sniffTotal = 0, sniffSec = 0, sniffRate = 0, sniffLastSec = 0;
static bool sniffArmed = true, sniffStream = false, sniffText = false;
static void sniffStatus() { char b[80]; snprintf(b, sizeof b, "D,snif,%d,%ld,%lu,%lu,%d", sniffArmed ? 1 : 0, sniffBaud, (unsigned long)sniffTotal, (unsigned long)sniffRate, sniffStream ? 1 : 0); linkLine(b); }
static void sniffSetBaud(long baud) {
  int best = 4; long be = 0x7fffffff; for (int i = 0; i < SNIFF_NB; i++) { long e = labs(SNIFF_BAUDS[i] - baud); if (e < be) { be = e; best = i; } }
  sniffBi = best; sniffBaud = SNIFF_BAUDS[best]; if (sniffArmed) { Serial4.end(); Serial4.begin(sniffBaud); }
}
static void sniffArm(bool on) { if (on && !sniffArmed) Serial4.begin(sniffBaud); if (!on && sniffArmed) Serial4.end(); sniffArmed = on; if (!on) sniffStream = false; }
static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
static void sniffSendChunk(const uint8_t *d, int n) {                 // U,<base64> - one line per <= 48 bytes
  char line[2 + 64 + 2]; int o = 0; line[o++] = 'U'; line[o++] = ',';
  for (int i = 0; i < n; i += 3) {
    uint32_t v = (uint32_t)d[i] << 16 | (i + 1 < n ? (uint32_t)d[i + 1] << 8 : 0) | (i + 2 < n ? d[i + 2] : 0);
    line[o++] = B64[(v >> 18) & 63]; line[o++] = B64[(v >> 12) & 63]; line[o++] = i + 1 < n ? B64[(v >> 6) & 63] : '='; line[o++] = i + 2 < n ? B64[v & 63] : '=';
  }
  line[o] = 0; linkLine(line);
}
static uint32_t txLowUntil = 0;                                       // 0.40: U,TXLOW,<ms> holds D14 LOW as a plain output (a meter test of the TX wire)
static void sniffPoll() {
  if (txLowUntil) { if ((int32_t)(millis() - txLowUntil) < 0) return; txLowUntil = 0; pinMode(14, INPUT); if (sniffArmed) Serial4.begin(sniffBaud); }
  if (sniffArmed) while (Serial4.available()) { uint8_t c = Serial4.read(); sniffTotal++; sniffSec++; sbuf[sbufN % SBUF] = c; sbufN++; }
  if (sniffStream) {
    if (sbufN - sTail > (uint32_t)SBUF) sTail = sbufN - SBUF;            // a full ring behind: skip ahead
    int budget = 8;                                                     // at most 8 lines (384 bytes) per pass keeps the UI responsive
    while (sTail != sbufN && budget--) { uint8_t ch[48]; int n = 0; while (n < 48 && sTail != sbufN) ch[n++] = sbuf[(sTail++) % SBUF]; sniffSendChunk(ch, n); }
  } else sTail = sbufN;
  uint32_t now = millis(); if (now - sniffLastSec >= 1000) { sniffRate = sniffSec; sniffSec = 0; sniffLastSec = now; }
}
// ---- PIN ID
#define NPROBE 3
static const pin_size_t PROBE_PIN[NPROBE] = { 15, 22, 24 };
static const char PROBE_TAG[NPROBE] = { 'A', 'B', 'C' };
enum PVerdict { PV_NONE, PV_TX, PV_RAIL, PV_PULLUP, PV_LOW, PV_FLOAT };
static const char *const PV_TEXT[] = { "--", "TX", "RAIL", "PULL-UP", "LOW", "FLOAT" };
#define PKS 24
#define PNOISE 250
#define PID_MIN_EDGES 100
struct Probe { uint32_t edges, small[PKS], bitCyc, baud; uint8_t idlePct, pdPct, verdict; };
static Probe probe[NPROBE];
static int pidTx = -1; static bool pidRan = false, pidScanning = false;
static char pidMsg[110] = "target on, tap PIN SCAN, then power-cycle the target";
static void dwtOn() { CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk; DWT->LAR = 0xC5ACCE55; DWT->CYCCNT = 0; DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk; }
static long nearestBaud(uint32_t baud) { int best = 0; float be = 1e30f; for (int i = 0; i < SNIFF_NB; i++) { float e = fabsf((float)baud - SNIFF_BAUDS[i]) / SNIFF_BAUDS[i]; if (e < be) { be = e; best = i; } } return SNIFF_BAUDS[best]; }
static void drawSniff();
static void pidScan(uint32_t winMs) {
  bool wasArmed = sniffArmed; if (sniffArmed) Serial4.end();           // free D15 for raw GPIO reads
  GPIO_TypeDef *port[NPROBE]; uint32_t mask[NPROBE], prev[NPROBE], last[NPROBE]; bool seen[NPROBE]; uint8_t pinNo[NPROBE];
  // 0.38: set the probe pins up in the GPIO registers themselves. After a first scan had found TX, Serial4 took D15 back as a UART
  // pin and the next scans read it LOW: Arduino's pinMode() keeps a cached pin object and did not reliably take the pin back out of
  // the UART's alternate function. MODER = 00 (input), PUPDR = 00 (no pull) on every scan, clock on - whatever owned the pin before.
  char modes[40] = ""; int mo = 0;
  for (int i = 0; i < NPROBE; i++) {
    PinName pn = digitalPinToPinName(PROBE_PIN[i]); int pi = STM_PIN(pn); pinNo[i] = pi;
    RCC->AHB4ENR |= (1UL << STM_PORT(pn)); (void)RCC->AHB4ENR;
    port[i] = (GPIO_TypeDef *)(GPIOA_BASE + 0x400UL * STM_PORT(pn)); mask[i] = 1UL << pi;
    mo += snprintf(modes + mo, sizeof modes - mo, "%s%c:%lu", i ? " " : "", PROBE_TAG[i], (unsigned long)((port[i]->MODER >> (pi * 2)) & 3));   // what it was: 0 in 1 out 2 AF 3 analog
    port[i]->MODER &= ~(3UL << (pi * 2)); port[i]->PUPDR &= ~(3UL << (pi * 2));
    Probe &p = probe[i]; p.edges = 0; p.bitCyc = 0; p.baud = 0; p.idlePct = 0; p.pdPct = 0; p.verdict = PV_NONE;
    for (int k = 0; k < PKS; k++) p.small[k] = 0xFFFFFFFF;
    prev[i] = port[i]->IDR & mask[i]; seen[i] = false; last[i] = 0;
  }
  dwtOn(); pidTx = -1; pidRan = false; pidScanning = true;
  snprintf(pidMsg, sizeof pidMsg, "POWER-CYCLE THE TARGET NOW  (%lu s window, tap to end early)", (unsigned long)(winMs / 1000));
  if (page == PG_SNIFF) { tft.startBuffering(); drawSniff(); tft.endBuffering(); }
  const uint32_t chunk = SystemCoreClock / 20;                          // 50 ms with IRQs off, then a 2 ms breather (USB, WiFi, touch)
  uint32_t t0 = millis(), lastUi = 0; bool released = false, stop = false;
  while (!stop && millis() - t0 < winMs) {
    __disable_irq();
    uint32_t c0 = DWT->CYCCNT;
    while (DWT->CYCCNT - c0 < chunk) {
      uint32_t now = DWT->CYCCNT;
      for (int i = 0; i < NPROBE; i++) {
        uint32_t v = port[i]->IDR & mask[i]; if (v == prev[i]) continue;
        prev[i] = v; Probe &p = probe[i]; p.edges++;
        if (seen[i]) { uint32_t g = now - last[i]; if (g >= PNOISE && g < p.small[PKS - 1]) { int k = PKS - 1; while (k > 0 && p.small[k - 1] > g) { p.small[k] = p.small[k - 1]; k--; } p.small[k] = g; } }
        seen[i] = true; last[i] = now;
      }
    }
    __enable_irq();
    delay(2);
    for (int i = 0; i < NPROBE; i++) { seen[i] = false; prev[i] = port[i]->IDR & mask[i]; }
    uint32_t el = millis() - t0;
    if (el - lastUi >= 1000) {
      lastUi = el; snprintf(pidMsg, sizeof pidMsg, "POWER-CYCLE THE TARGET NOW  %lu s left  (tap to end early)", (unsigned long)((winMs - el + 999) / 1000));
      if (page == PG_SNIFF) { tft.startBuffering(); drawSniff(); tft.endBuffering(); }
      GDTpoint_t pts[5]; uint8_t n = touch.getTouchPoints(pts); if (n == 0) released = true; else if (released) stop = true;
    }
  }
  { GDTpoint_t pts[5]; uint32_t w = millis(); while (touch.getTouchPoints(pts) > 0 && millis() - w < 2000) delay(20); }
  uint32_t hi[NPROBE] = { 0 }, pdh[NPROBE] = { 0 }, ns = 0, nd = 0;
  uint32_t ts = millis(); while (millis() - ts < 200) { for (int i = 0; i < NPROBE; i++) if (port[i]->IDR & mask[i]) hi[i]++; ns++; }
  for (int i = 0; i < NPROBE; i++) port[i]->PUPDR = (port[i]->PUPDR & ~(3UL << (pinNo[i] * 2))) | (2UL << (pinNo[i] * 2));   // pull-down on
  delay(20); ts = millis(); while (millis() - ts < 100) { for (int i = 0; i < NPROBE; i++) if (port[i]->IDR & mask[i]) pdh[i]++; nd++; }
  for (int i = 0; i < NPROBE; i++) port[i]->PUPDR &= ~(3UL << (pinNo[i] * 2));                                               // pull-down off
  for (int i = 0; i < NPROBE; i++) {
    Probe &p = probe[i]; p.idlePct = ns ? (uint8_t)(hi[i] * 100 / ns) : 0; p.pdPct = nd ? (uint8_t)(pdh[i] * 100 / nd) : 0;
    if (p.small[2] != 0xFFFFFFFF) { uint32_t s0 = p.small[2], lim = s0 + s0 * 3 / 10; uint64_t sum = 0; uint32_t cnt = 0;
      for (int k = 2; k < PKS && p.small[k] <= lim; k++) { sum += p.small[k]; cnt++; }
      if (cnt >= 8) { p.bitCyc = (uint32_t)(sum / cnt); p.baud = (uint32_t)((uint64_t)SystemCoreClock / p.bitCyc); } }
    if (p.edges >= PID_MIN_EDGES && p.bitCyc) p.verdict = PV_TX;
    else if (p.idlePct >= 95) p.verdict = (p.pdPct >= 90) ? PV_RAIL : PV_PULLUP;
    else if (p.idlePct <= 5) p.verdict = PV_LOW; else p.verdict = PV_FLOAT;
    if (p.verdict == PV_TX && (pidTx < 0 || p.edges > probe[pidTx].edges)) pidTx = i;
  }
  pidScanning = false; pidRan = true;
  if (pidTx >= 0) { Probe &t = probe[pidTx]; sniffSetBaud(nearestBaud(t.baud));
    if (pidTx == 0) snprintf(pidMsg, sizeof pidMsg, "TX on probe A (D15) @ %ld 8N1 - decoding. Power-cycle again to read the boot log.", sniffBaud);
    else snprintf(pidMsg, sizeof pidMsg, "TX on probe %c (D%d) @ %ld - move that wire to D15, then power-cycle to decode.", PROBE_TAG[pidTx], (int)PROBE_PIN[pidTx], sniffBaud);
  } else snprintf(pidMsg, sizeof pidMsg, "No UART traffic seen (pin modes before: %s). Check GND and wires, power-cycle inside the window.", modes);
  sbufN = 0; sTail = 0; sniffTotal = 0;
  if (wasArmed) Serial4.begin(sniffBaud);
  sniffArmed = wasArmed;
}
static void pidReport() {
  char b[140];
  for (int i = 0; i < NPROBE; i++) { Probe &p = probe[i];
    snprintf(b, sizeof b, "D,pinid,%c,%d,%s,%lu,%u,%u,%lu,%lu,%ld", PROBE_TAG[i], (int)PROBE_PIN[i], PV_TEXT[p.verdict], (unsigned long)p.edges, p.idlePct, p.pdPct,
             (unsigned long)p.bitCyc, (unsigned long)p.baud, p.verdict == PV_TX ? nearestBaud(p.baud) : 0L); linkLine(b); }
  snprintf(b, sizeof b, "D,pinid,END,%s", pidMsg); linkLine(b);
}
// ---- the page
#define SN_BY (BAR_H + 8)
#define SN_BH 44
static const int SN_BX[5] = { 12, 168, 324, 452, 580 }, SN_BW[5] = { 148, 148, 120, 120, 208 };
static void sniffBtn(int i, const char *label, const char *sub, bool hot) {
  tft.fillRoundRect(SN_BX[i], SN_BY, SN_BW[i], SN_BH, 8, hot ? C_BAD : C_KEY);
  if (sub) { textCentered(label, SN_BX[i], SN_BY - 4, SN_BW[i], SN_BH / 2 + 4, &FreeSans9pt7b, hot ? C_TEXT : C_DIM); textCentered(sub, SN_BX[i], SN_BY + SN_BH / 2 - 4, SN_BW[i], SN_BH / 2, &FreeSans9pt7b, C_TEXT); }
  else textCentered(label, SN_BX[i], SN_BY, SN_BW[i], SN_BH, &FreeSansBold12pt7b, C_TEXT);
}
static void drawSniff() {
  char b[140];
  tft.fillRect(0, BAR_H, W, H - BAR_H, C_BG);
  snprintf(b, sizeof b, "%ld", sniffBaud); sniffBtn(0, "BAUD", b, false);
  sniffBtn(1, sniffStream ? "STREAMING" : "-> PI", sniffStream ? "tap to stop" : "stream bytes", sniffStream);
  sniffBtn(2, "VIEW", sniffText ? "TEXT" : "HEX", false);
  sniffBtn(3, "CLEAR", nullptr, false);
  sniffBtn(4, pidScanning ? "SCANNING" : "PIN SCAN", pidScanning ? "power-cycle now" : "find TX + baud", pidScanning);
  int y = SN_BY + SN_BH + 22;
  snprintf(b, sizeof b, "Serial4  RX = D15  @ %ld 8N1   %s   %lu bytes   %lu B/s", sniffBaud, sniffArmed ? "listening" : "off", (unsigned long)sniffTotal, (unsigned long)sniffRate);
  textAt(b, 12, y, &FreeSans9pt7b, sniffRate ? C_OK : C_DIM);
  y += 24;                                                              // PIN ID: one line per probe
  for (int i = 0; i < NPROBE; i++) { Probe &p = probe[i]; char bd[12] = "";
    if (pidRan && p.verdict == PV_TX) snprintf(bd, sizeof bd, "%ld", nearestBaud(p.baud));
    if (pidScanning) snprintf(b, sizeof b, "%c D%d  watching  edges %lu", PROBE_TAG[i], (int)PROBE_PIN[i], (unsigned long)p.edges);
    else if (!pidRan) snprintf(b, sizeof b, "%c D%d  --", PROBE_TAG[i], (int)PROBE_PIN[i]);
    else snprintf(b, sizeof b, "%c D%d  %s %s  e%lu i%u%% pd%u%%", PROBE_TAG[i], (int)PROBE_PIN[i], PV_TEXT[p.verdict], bd, (unsigned long)p.edges, p.idlePct, p.pdPct);
    textAt(b, 12 + i * 262, y, &FreeSans9pt7b, pidRan && p.verdict == PV_TX ? C_OK : C_DIM);
  }
  y += 22; textAt(pidMsg, 12, y, &FreeSans9pt7b, pidScanning ? C_WARN : pidTx >= 0 ? C_OK : C_DIM);
  int top = y + 10, rows = (H - top - 6) / 16;                          // the capture: 16 bytes a row (HEX) or text lines (TEXT)
  tft.drawRect(8, top, W - 16, rows * 16 + 4, C_KEY);
  tft.setFont(); tft.setTextSize(1); tft.setTextColor(C_TEXT);
  if (!sniffText) {
    uint32_t show = sbufN < (uint32_t)(rows * 16) ? sbufN : (uint32_t)(rows * 16); uint32_t start = sbufN - show;
    for (int r = 0; r * 16 < (int)show; r++) {
      char line[96]; int o = snprintf(line, sizeof line, "%06lX  ", (unsigned long)(start + r * 16)); char asc[17];
      for (int c = 0; c < 16; c++) { uint32_t k = start + r * 16 + c;
        if (k < sbufN) { uint8_t v = sbuf[k % SBUF]; o += snprintf(line + o, sizeof line - o, "%02X ", v); asc[c] = (v >= 32 && v < 127) ? v : '.'; }
        else { o += snprintf(line + o, sizeof line - o, "   "); asc[c] = ' '; } }
      asc[16] = 0; snprintf(line + o, sizeof line - o, " %s", asc);
      tft.setCursor(14, top + 5 + r * 16); tft.print(line);
    }
  } else {
    const int COLS = 128; static char ln[24][COLS + 1]; char cur[COLS + 1]; int head = 0, count = 0, cl = 0, R = rows < 24 ? rows : 24;
    uint32_t avail = sbufN < (uint32_t)SBUF ? sbufN : (uint32_t)SBUF, take = avail < 2400 ? avail : 2400;
    for (uint32_t k = sbufN - take; k < sbufN; k++) { uint8_t v = sbuf[k % SBUF];
      if (v == '\n' || cl >= COLS) { cur[cl] = 0; memcpy(ln[head], cur, cl + 1); head = (head + 1) % R; if (count < R) count++; cl = 0; if (v == '\n') continue; }
      if (v == '\r') continue;
      cur[cl++] = (v >= 32 && v < 127) ? (char)v : (v == '\t' ? ' ' : '.'); }
    if (cl) { cur[cl] = 0; memcpy(ln[head], cur, cl + 1); head = (head + 1) % R; if (count < R) count++; }
    for (int r = 0; r < count; r++) { tft.setCursor(14, top + 5 + r * 16); tft.print(ln[(head - count + r + R) % R]); }
  }
}
static void sniffTap(int x, int y) {
  if (y < SN_BY || y > SN_BY + SN_BH) return;
  int b = -1; for (int i = 0; i < 5; i++) if (x >= SN_BX[i] && x < SN_BX[i] + SN_BW[i]) b = i;
  if (b == 0) sniffSetBaud(SNIFF_BAUDS[(sniffBi + 1) % SNIFF_NB]);
  else if (b == 1) { if (!sniffArmed) sniffArm(true); sniffStream = !sniffStream; if (sniffStream) sTail = sbufN - (sbufN < (uint32_t)SBUF ? sbufN : (uint32_t)SBUF); }
  else if (b == 2) sniffText = !sniffText;
  else if (b == 3) { sbufN = sTail = 0; sniffTotal = 0; }
  else if (b == 4) { pidScan(25000); pidReport(); }
  else return;
  sniffStatus(); tft.startBuffering(); drawSniff(); tft.endBuffering();
}
static int b64val(char c) { if (c >= 'A' && c <= 'Z') return c - 'A'; if (c >= 'a' && c <= 'z') return c - 'a' + 26; if (c >= '0' && c <= '9') return c - '0' + 52; if (c == '+') return 62; if (c == '/') return 63; return -1; }
static uint32_t sniffTxBytes = 0;
static void sniffTx(const char *b64) {                                  // 0.39: U,TX,<base64> -> the target's RX on D14 (Serial4 TX): a two-way console
  if (!sniffArmed) sniffArm(true);
  uint32_t v = 0; int bits = 0;
  for (const char *p = b64; *p; p++) { int d = b64val(*p); if (d < 0) continue; v = (v << 6) | d; bits += 6;
    if (bits >= 8) { bits -= 8; Serial4.write((uint8_t)((v >> bits) & 0xFF)); sniffTxBytes++; } }
}
static void sniffCmd(char *a) {                                         // U,<cmd> from the Pi
  if (!strncmp(a, "TX,", 3)) { sniffTx(a + 3); return; }
  if (!strncmp(a, "TXLOW,", 6)) { long ms = atol(a + 6); if (ms < 100) ms = 100; if (ms > 10000) ms = 10000;   // D14 low for ms, then back to the UART
    Serial4.end(); pinMode(14, OUTPUT); digitalWrite(14, LOW); txLowUntil = millis() + ms; return; }               // console keystrokes: no status echo, no redraw (fast path)
  if (!strcmp(a, "ON")) { sniffArm(true); sniffStream = true; sTail = sbufN; }
  else if (!strcmp(a, "OFF")) sniffStream = false;
  else if (!strcmp(a, "CLEAR")) { sbufN = sTail = 0; sniffTotal = 0; }
  else if (!strncmp(a, "BAUD,", 5)) sniffSetBaud(atol(a + 5));
  else if (!strcmp(a, "PINS")) { pidScan(3000); pidReport(); }
  else if (!strcmp(a, "PINID")) { page = PG_SNIFF; drawPage(); pidScan(25000); pidReport(); }
  sniffStatus();
  if (page == PG_SNIFF) { tft.startBuffering(); drawSniff(); tft.endBuffering(); }
}

static void drawPage() {
  tft.startBuffering();
  drawBar();
  if (page == PG_STATS) drawStats(); else if (page == PG_RADAR) drawRadar(); else if (page == PG_KEYS) drawKeys(); else if (page == PG_PAD) drawPad(); else if (page == PG_VOICE) drawVoice(); else if (page == PG_DECK) drawDeck(); else if (page == PG_SNIFF) drawSniff(); else if (page == PG_APPS) drawApps(); else if (page == PG_HMMD) drawHmmd(); else drawInfo();
  tft.endBuffering();
}

// ---------------------------------------------------------------- audio (PDM microphone on the display shield)
#define ARING 16384
static int16_t aring[ARING]; static volatile uint32_t aHead = 0, aTail = 0;
static volatile bool micOn = false;
static void onPDM() {
  static int16_t tmp[512];
  int n = PDM.available(); if (n > (int)sizeof tmp) n = sizeof tmp;
  n = PDM.read(tmp, n) / 2;
  if (!micOn) return;
  for (int i = 0; i < n; i++) { uint32_t nh = (aHead + 1) % ARING; if (nh == aTail) break; aring[aHead] = tmp[i]; aHead = nh; }
}
static void b64line(const uint8_t *d, int n) {            // n is a multiple of 3
  static const char tb[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  static char out[2 + 700 + 1]; int o = 0; out[o++] = 'A'; out[o++] = ',';
  for (int i = 0; i < n; i += 3) { uint32_t v = (d[i] << 16) | (d[i + 1] << 8) | d[i + 2]; out[o++] = tb[v >> 18]; out[o++] = tb[(v >> 12) & 63]; out[o++] = tb[(v >> 6) & 63]; out[o++] = tb[v & 63]; }
  out[o++] = '\n'; out[--o] = 0; linkLine(out);
}
static void audioPump(bool flush) {
  static uint8_t chunk[510]; static int fill = 0; static uint32_t peakAt = 0; static int peak = 0;
  while (aTail != aHead) {
    int16_t s = aring[aTail]; aTail = (aTail + 1) % ARING;
    int a = s < 0 ? -s : s; if (a > peak) peak = a;
    chunk[fill++] = s & 0xFF; chunk[fill++] = (s >> 8) & 0xFF;
    if (fill == 510) { b64line(chunk, 510); fill = 0; }
  }
  if (flush && fill) { while (fill % 6) chunk[fill++] = 0; b64line(chunk, fill); fill = 0; }
  if (millis() - peakAt > 80) { peakAt = millis(); voiceLevel = peak * 100 / 12000; peak = 0; if (page == PG_VOICE && voice != V_IDLE) { tft.startBuffering(); drawVoiceLevel(); tft.endBuffering(); } }
}
static void voiceStart(VoiceMode m) {
  if (voice != V_IDLE) return;
  aHead = aTail = 0; voice = m; micOn = true; replyText[0] = 0;
  { char l[40]; snprintf(l, sizeof l, "V,START,%s,%d", m == V_DICTATE ? "DICTATE" : "ASK", AUDIO_RATE); linkLine(l); }
  tft.startBuffering(); drawVoiceButtons(); drawVoiceReply(); tft.endBuffering();
}
static void voiceStop() {
  if (voice == V_IDLE) return;
  micOn = false; audioPump(true); voice = V_IDLE; voiceLatched = false; voiceLevel = 0;
  linkLine("V,STOP");
  tft.startBuffering(); drawVoiceButtons(); drawVoiceLevel(); tft.endBuffering();
}

// ---------------------------------------------------------------- serial protocol (from the UNO Q)
static void unescape(char *s) { char *o = s; for (; *s; s++) { if (*s == '\\' && s[1]) { s++; *o++ = *s == 'n' ? '\n' : *s == 't' ? '\t' : *s; } else *o++ = *s; } *o = 0; }

// ---- 0.36 IR PULSE GENERATOR on D10 (owner 2026-10-19): an IR LED array driven by hardware PWM, the test source for Rad's laser
// pulse-timing classifier. Line from the Pi:  I,<hz>,<width_us>,<seconds>[,<burst_hz>,<burst_on_ms>]   I,0 = off.
//   steady:  I,300,20,20          300 pulses/s, 20 us wide, for 20 s     (police-lidar-like)
//   bursts:  I,5000,10,20,10,3    5 kHz pulses gated on 3 ms every 100 ms  (spinning-scanner-like)
// The PWM edge timing comes from the timer, so the main loop's jitter only touches the burst gate (ms scale). Max 600 s; answers D,irpwm.
static mbed::PwmOut *irPwm = nullptr;
static uint32_t irHz = 0, irW = 0, irUntil = 0, irBurstMs = 0, irBurstOn = 0, irBurstAt = 0; static bool irGateOn = false; static float irDuty = 0;
static void irReport() { char b[80]; snprintf(b, sizeof b, "D,irpwm,%d,%lu,%lu,%lu,%lu,%ld", irHz ? 1 : 0, (unsigned long)irHz, (unsigned long)irW,
  (unsigned long)(irBurstMs ? 1000 / irBurstMs : 0), (unsigned long)irBurstOn, irHz ? (long)((irUntil - millis()) / 1000) : 0L); linkLine(b); }
static void irOff() { if (irPwm) irPwm->write(0.0f); irHz = 0; irGateOn = false; }
static void irSet(char *a) {
  unsigned long hz = 0, w = 20, sec = 20, bhz = 0, bon = 0; sscanf(a, "%lu,%lu,%lu,%lu,%lu", &hz, &w, &sec, &bhz, &bon);
  if (!hz) { irOff(); irReport(); return; }
  hz = constrain(hz, 1UL, 50000UL); uint32_t period = 1000000UL / hz; w = constrain(w, 1UL, period / 2);   // never more than 50 % duty
  if (!irPwm) irPwm = new mbed::PwmOut(digitalPinToPinName(10));
  irPwm->period_us(period); irPwm->pulsewidth_us(w); irDuty = (float)w / period;
  irHz = hz; irW = w; irUntil = millis() + constrain(sec, 1UL, 600UL) * 1000UL;
  irBurstMs = bhz ? 1000UL / constrain(bhz, 1UL, 200UL) : 0; irBurstOn = bhz ? constrain(bon, 1UL, irBurstMs) : 0; irBurstAt = millis(); irGateOn = true;
  irReport();
}
static void irPoll() {
  if (!irHz) return;
  if ((int32_t)(millis() - irUntil) >= 0) { irOff(); irReport(); return; }
  if (!irBurstMs) return;
  uint32_t ph = (millis() - irBurstAt) % irBurstMs; bool want = ph < irBurstOn;
  if (want != irGateOn) { irGateOn = want; if (want) { irPwm->period_us(1000000UL / irHz); irPwm->pulsewidth_us(irW); } else irPwm->write(0.0f); }
}
static void handleLine(char *l) {
  lastRxMs = millis();
  if (l[0] == '?') { linkLine("H,deck_input," FW_VERSION); return; }
  if (l[0] == 'P') return;
  if (l[1] != ',') return;
  char *a = l + 2;
  switch (l[0]) {
    case 'T': unescape(a); for (char *p = a; *p; p++) { typeChar(*p, 0); } break;
    case 'K': { char *e; uint8_t u = strtoul(a, &e, 16); uint8_t m = *e == ',' ? strtoul(e + 1, 0, 16) : 0; hid.keyRaw(u, m); } break;
    case 'M': { int dx = 0, dy = 0, b = 0, wh = 0; sscanf(a, "%d,%d,%d,%d", &dx, &dy, &b, &wh); hid.update(dx, dy, b, wh); } break;
    case 'S': strncpy(statusLine, a, sizeof statusLine - 1); statusLine[sizeof statusLine - 1] = 0; tft.startBuffering(); drawBar(); tft.endBuffering(); break;
    case 'R': unescape(a); strncpy(replyText, a, sizeof replyText - 1); replyText[sizeof replyText - 1] = 0; if (page == PG_VOICE) { tft.startBuffering(); drawVoiceReply(); tft.endBuffering(); } break;
    case 'L': {                                                        // L,<count>   or   L,<index>,<id>,<target>,<name>
      char *f[4]; int n = 0; f[n++] = a; for (char *q = a; *q && n < 4; q++) if (*q == ',') { *q = 0; f[n++] = q + 1; }
      if (n == 1) { appCount = atoi(f[0]); if (appCount > 10) appCount = 10; if (appCount < 0) appCount = 0; appArmed = -1; }
      else if (n == 4) { int i = atoi(f[0]); if (i >= 0 && i < 10) { strncpy(appList[i].id, f[1], 33); appList[i].id[33] = 0; strncpy(appList[i].target, f[2], 7); appList[i].target[7] = 0; strncpy(appList[i].name, f[3], 23); appList[i].name[23] = 0; } }
      if (page == PG_APPS) { tft.startBuffering(); drawApps(); tft.endBuffering(); } } break;
    case 'X': {                                                        // X,<page>,T,<title>   or   X,<page>,<tile>,<label>,<value...>
      char *f[3]; int n = 0; f[n++] = a; for (char *q = a; *q && n < 3; q++) if (*q == ',') { *q = 0; f[n++] = q + 1; }
      if (n < 3) break; int p = atoi(f[0]); if (p < 0 || p >= ST_PAGES) break; statsRxMs = millis();
      if (f[1][0] == 'T') { strncpy(stats[p].title, f[2], 15); stats[p].title[15] = 0; if (page == PG_STATS && p == statPage && !tDown) { tft.startBuffering(); drawStatsHead(); tft.endBuffering(); } break; }
      int i = atoi(f[1]); if (i < 0 || i >= ST_TILES) break;
      char *v = strchr(f[2], ','); if (!v) break; *v++ = 0;
      strncpy(stats[p].t[i].label, f[2], 15); stats[p].t[i].label[15] = 0; strncpy(stats[p].t[i].value, v, 23); stats[p].t[i].value[23] = 0;
      if (page == PG_STATS && p == statPage && !tDown) { tft.startBuffering(); drawTile(i, false); tft.endBuffering(); } } break;
    case 'Y': { char *c = strchr(a, ','); if (!c) break; *c++ = 0; radarField(a, c);
                if (page == PG_VOICE && !tDown && (!strcmp(a, "vol") || !strcmp(a, "mute"))) { tft.startBuffering(); drawVoiceVolume(); tft.endBuffering(); } } break;
    case 'B': { int i = atoi(a); char *c = strchr(a, ','); if (c && i >= 0 && i < 12) { strncpy(btnLabel[i], c + 1, 19); btnLabel[i][19] = 0; if (page == PG_DECK) { tft.startBuffering(); drawDeckBtn(i, false); tft.endBuffering(); } } } break;
    case 'W': hmmdWriteHex(a); break;
    case 'I': irSet(a); break;
    case 'U': sniffCmd(a); break;                                    // 0.37: the SNIFF page, driven by the Pi's SNIFF tab                                      // 0.36: IR pulse generator on D10                                // HMMD config: a raw FD FC FB FA ... 04 03 02 01 frame (hex) -> Serial2
  }
}
static void serialPoll() {
  static char line[700]; static int len = 0;
  static char nline[700]; static int nlen = 0; static bool wasUp = false;
  static uint32_t netRxMs = 0;
  if (netCtrlUp != wasUp) { wasUp = netCtrlUp; nlen = 0; netRxMs = millis(); if (wasUp) { netSend("H,deck_input," FW_VERSION); } tft.startBuffering(); drawBar(); tft.endBuffering(); }
  if (netCtrlUp) {
    // deckd pings every 2 s: 10 s of silence means it is gone even if the socket still looks open (a crash sends no FIN)
    if (!ctrlClient.connected() || millis() - netRxMs > 10000) netCtrlUp = false;
    else for (int budget = 2048; budget > 0 && ctrlClient.available(); budget--) {
      char c = ctrlClient.read(); netRxMs = millis();
      if (c == 10 || c == 13) { if (nlen) { nline[nlen] = 0; handleLine(nline); } nlen = 0; }
      else if (nlen < (int)sizeof nline - 1) nline[nlen++] = c;
    }
  }
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') { if (len) { line[len] = 0; serialHostMs = millis(); handleLine(line); } len = 0; }
    else if (len < (int)sizeof line - 1) line[len++] = c;
  }
}

// ---------------------------------------------------------------- touch handling
static int tCount = 0, tMaxCount = 0; static Pt tStart, tLast, tNow; static uint32_t tDownMs, tSeenMs; static float tTravel;
static int heldRow = -1, heldKey = -1; static uint32_t repeatAt = 0;
static int heldDeck = -1; static int padZone = 0;      // 1 pad, 2 scroll strip, 3 buttons
static float scrollAcc = 0, mvx = 0, mvy = 0;
static uint32_t voiceDownMs = 0;

static Pt mapTouch(const GDTpoint_t &p) {
  Pt q; q.x = 799 - p.y; q.y = p.x;                                           // rotation 3: the panel is turned 180 degrees (rotation 1 was q.x = p.y; q.y = 479 - p.x)
#if TOUCH_FLIP
  q.x = 799 - q.x; q.y = 479 - q.y;
#endif
  return q;
}
static bool findKey(Pt p, int *r, int *k) {
  if (p.y < BAR_H) return false;
  *r = (p.y - BAR_H) / ROW_H; if (*r > 4) *r = 4;
  for (int i = 0; i < rowLen[*r]; i++) { int x, y, w, h; keyRect(*r, i, &x, &y, &w, &h); if (p.x >= x && p.x < x + w) { *k = i; return true; } }
  return false;
}
static void setPage(Page p) {
  if (voice != V_IDLE) voiceStop();
  page = p; drawPage();
  { char l[24]; snprintf(l, sizeof l, "E,PAGE,%s", pageName[p]); linkLine(l); }
}

static void onDown(Pt p) {
  if (p.y < BAR_H) { int t = p.x / TAB_W; if (t < PG_COUNT && t != page) setPage((Page)t); return; }
  if (page == PG_RADAR) {
    if (p.y >= H - RD_BTN_H) { heldRadarBtn = p.x / (W / RD_BTNS); if (heldRadarBtn >= RD_BTNS) heldRadarBtn = RD_BTNS - 1; tft.startBuffering(); drawRadarBtn(heldRadarBtn, true); tft.endBuffering(); }
    return;
  }
  if (page == PG_STATS) {
    int d = dotAt(p); if (d >= 0) { if (d != statPage) statsGoto(d); return; }
    heldTile = tileAt(p);
    if (heldTile >= 0 && (stats[statPage].t[heldTile].label[0] || stats[statPage].t[heldTile].value[0])) { tft.startBuffering(); drawTile(heldTile, true); tft.endBuffering(); }
    else heldTile = -1;
  } else if (page == PG_KEYS) {
    int r, k; if (!findKey(p, &r, &k)) return;
    const Key &key = rows[r][k];
    int mi = key.code == K_CTRL ? 0 : key.code == K_SHIFT ? 1 : key.code == K_ALT ? 2 : key.code == K_SUPER ? 3 : -1;
    tft.startBuffering();
    if (mi >= 0) { modState[mi] = (modState[mi] + 1) % 3; if (mi == 1) drawKeys(); else drawKey(r, k, false); }
    else if (key.code == K_FN) { fnLayer = !fnLayer; drawKeys(); }
    else {
      heldRow = r; heldKey = k; repeatAt = millis() + 450;
      bool hadShift = modState[1] == 1;
      sendKey(key); modsConsume();
      if (hadShift) drawKeys(); else { for (int rr = 2; rr < 5; rr++) for (int kk = 0; kk < rowLen[rr]; kk++) if (rows[rr][kk].code >= K_CTRL && rows[rr][kk].code <= K_SUPER) drawKey(rr, kk, false); }
      drawKey(r, k, true);
    }
    tft.endBuffering();
  } else if (page == PG_PAD) {
    if (p.y >= H - PAD_BTN_H) {
      padZone = 3; int b = p.x / 200;
      if (b == 0) hid.click(MOUSE_LEFT); else if (b == 2) hid.click(MOUSE_MIDDLE); else if (b == 3) hid.click(MOUSE_RIGHT);
      else { dragLock = !dragLock; if (dragLock) hid.press(MOUSE_LEFT); else hid.release(MOUSE_LEFT); tft.startBuffering(); drawPad(); tft.endBuffering(); }
    } else padZone = p.x >= W - PAD_SCROLL_W ? 2 : 1;
    scrollAcc = mvx = mvy = 0;
  } else if (page == PG_VOICE) {
    if (p.y >= H - VOL_ROW_H) { if (p.x < 200) linkLine("E,VOL,DOWN"); else if (p.x >= W - 200) linkLine("E,VOL,UP"); return; }
    if (p.y < BAR_H + 190) {
      if (p.x >= 630) { if (voice != V_IDLE) voiceStop(); linkLine("E,TTS_STOP"); }
      else if (voice != V_IDLE) voiceStop();                                   // a tap while latched ends the recording
      else { voiceDownMs = millis(); voiceStart(p.x < 315 ? V_DICTATE : V_ASK); }
    }
  } else if (page == PG_APPS) {
    int i = (p.x / (W / 2)) + ((p.y - BAR_H) / ((H - BAR_H) / 5)) * 2;
    if (i >= 0 && i < appCount) {
      if (appArmed == i && millis() - appArmedMs < 4000) { char l[48]; snprintf(l, sizeof l, "E,APP,%s", appList[i].id); linkLine(l); appArmed = -1; }   // two taps: flashing a board is not a casual action
      else { appArmed = i; appArmedMs = millis(); }
      tft.startBuffering(); drawApps(); tft.endBuffering();
    }
  } else if (page == PG_DECK) {
    int i = (p.x / (W / 4)) + ((p.y - BAR_H) / ((H - BAR_H) / 3)) * 4;
    if (i >= 0 && i < 12) { heldDeck = i; tft.startBuffering(); drawDeckBtn(i, true); tft.endBuffering(); { char l[16]; snprintf(l, sizeof l, "E,BTN,%d", i); linkLine(l); } }
  }
}
static void onMove(Pt p, Pt prev, int fingers) {
  if (page != PG_PAD || padZone == 3) return;
  float dx = p.x - prev.x, dy = p.y - prev.y;
  if (padZone == 2 || fingers >= 2) {
    scrollAcc += dy / 18.0f; int s = (int)scrollAcc;
    if (s) { scrollAcc -= s; hid.scroll(-s); }
    return;
  }
  float sp = sqrtf(dx * dx + dy * dy), gain = sp < 2 ? 1.0f : sp < 8 ? 1.6f : 2.6f;      // simple pointer acceleration
  mvx += dx * gain; mvy += dy * gain;
  int ix = (int)mvx, iy = (int)mvy;
  if (ix || iy) { mvx -= ix; mvy -= iy; hid.move(ix, iy); }
}
static void onUp() {
  uint32_t held = millis() - tDownMs;
  if (page == PG_STATS) {
    int dx = tLast.x - tStart.x, dy = tLast.y - tStart.y;
    if (heldTile >= 0) { tft.startBuffering(); drawTile(heldTile, false); tft.endBuffering(); }
    if (held < 800 && (dx > 70 || dx < -70) && dy < 90 && dy > -90) statsSwipe(dx < 0 ? 1 : -1);          // swipe left = next page
    else if (heldTile >= 0 && held < 600 && tTravel < 14) { char l[24]; snprintf(l, sizeof l, "E,TILE,%d,%d", statPage, heldTile); linkLine(l); }
    heldTile = -1;
  }
  if (page == PG_RADAR && heldRadarBtn >= 0) {
    int b = heldRadarBtn; heldRadarBtn = -1; tft.startBuffering(); drawRadarBtn(b, false); tft.endBuffering();
    if (held < 1500 && tTravel < 30) { static const char *verbs[RD_BTNS] = { "VOLDN", "VOLUP", "MUTE", "TEST", "FALSE", "CLEAR" }; char l[20]; snprintf(l, sizeof l, "E,RADAR,%s", verbs[b]); linkLine(l); }
  }
  if (page == PG_KEYS && heldRow >= 0) { tft.startBuffering(); drawKey(heldRow, heldKey, false); tft.endBuffering(); heldRow = heldKey = -1; }
  if (page == PG_PAD && padZone == 1 && held < 220 && tTravel < 12) { if (tMaxCount >= 2) hid.click(MOUSE_RIGHT); else hid.click(MOUSE_LEFT); }
  if (page == PG_VOICE && voice != V_IDLE && voiceDownMs) {
    if (millis() - voiceDownMs < 350) voiceLatched = true;                     // short tap: keep listening until the next tap
    else voiceStop();
    voiceDownMs = 0;
  }
  if (page == PG_DECK && heldDeck >= 0) { tft.startBuffering(); drawDeckBtn(heldDeck, false); tft.endBuffering(); heldDeck = -1; }
  if (page == PG_SNIFF && held < 900 && tTravel < 24) sniffTap((int)tLast.x, (int)tLast.y);
  padZone = 0;
}
static void touchPoll() {
  static uint32_t lastPoll = 0;
  if (millis() - lastPoll < 8) return; lastPoll = millis();
  GDTpoint_t pts[5]; int n = touch.getTouchPoints(pts);
  if (n > 0) {
    Pt p = mapTouch(pts[0]); tSeenMs = millis();
    if (!tDown) { tDown = true; tStart = tLast = p; tDownMs = millis(); tTravel = 0; tCount = tMaxCount = n; onDown(p); }
    else {
      if (n != tCount) { tCount = n; tLast = p; if (n > tMaxCount) tMaxCount = n; }          // finger added/removed: no jump
      else if (p.x != tLast.x || p.y != tLast.y) { tTravel += fabsf(p.x - tLast.x) + fabsf(p.y - tLast.y); onMove(p, tLast, n); tLast = p; }
    }
  } else if (tDown && millis() - tSeenMs > 45) { tDown = false; onUp(); }
  if (tDown && page == PG_KEYS && heldRow >= 0 && millis() >= repeatAt) { repeatAt = millis() + 70; sendKey(rows[heldRow][heldKey]); }
}

// ---------------------------------------------------------------- setup / loop
void setup() {
  Serial.begin(115200);
  gpsOpen();
  Serial2.begin(115200); hmmdSetReport();
  Serial4.begin(sniffBaud);                                          // 0.37: the sniffer listens from boot (D15 RX)                           // HMMD mmWave sensor on D18/D19; ask for structured report frames
  C_BG = rgb(10, 14, 20); C_KEY = rgb(38, 48, 62); C_KEY_HI = rgb(90, 140, 210); C_KEY_MOD = rgb(70, 60, 110); C_TEXT = rgb(235, 240, 245);
  C_DIM = rgb(120, 135, 150); C_ACC = rgb(60, 200, 190); C_OK = rgb(70, 210, 110); C_WARN = rgb(240, 180, 50); C_BAD = rgb(225, 70, 70); C_PANEL = rgb(22, 28, 38);
  tft.begin(); tft.setRotation(3); tft.setTextWrap(false);                  // 3 = the shield mounted upside down on the deck (was 1)
  touch.begin();
  PDM.onReceive(onPDM); PDM.setBufferSize(1024);
  if (!PDM.begin(1, AUDIO_RATE)) strcpy(statusLine, "mic failed");
  drawPage();
  netBegin();
  // 0.41: the hardware watchdog (IWDG). A lock anywhere - the WiFi driver on a dropped link was the one seen - reboots the board
  // within WDT_MS instead of staying frozen until someone cycles the power. loop() kicks it on every pass.
  mbed::Watchdog::get_instance().start(WDT_MS);
  Serial.println("H,deck_input," FW_VERSION);
}

void loop() {
  mbed::Watchdog::get_instance().kick();
  hid.flush(); netFlush();                                          // one packet per pass keeps the pointer responsive
  if (!tDown && voice == V_IDLE) delay(2);                          // leave CPU time for the network and USB-host threads
  static uint32_t lastGpsTx = 0, lastBar = 0, lastHmTx = 0; static bool wasLinked = false;
  touchPoll();
  serialPoll();
  radarRefresh();
  gpsPoll();
  hmmdPoll();
  irPoll();
  sniffPoll();
  { static uint32_t lastSnDraw = 0, lastSnN = 0, lastSnSt = 0;           // the SNIFF page follows the capture (~3 Hz); status to the Pi every 2 s
    if (page == PG_SNIFF && !tDown && sbufN != lastSnN && millis() - lastSnDraw >= 330) { lastSnDraw = millis(); lastSnN = sbufN; tft.startBuffering(); drawSniff(); tft.endBuffering(); }
    if (millis() - lastSnSt >= 2000 && voice == V_IDLE) { lastSnSt = millis(); sniffStatus(); } }
  if (voice != V_IDLE) audioPump(false);
  static uint32_t lastHmDraw = 0, hmDrawnFrames = 0;                  // 0.35: the HMMD tab redraws itself on new frames (~5 Hz), not only on a tab switch
  if (page == PG_HMMD && !tDown && hmFrames != hmDrawnFrames && millis() - lastHmDraw >= 200) {
    lastHmDraw = millis(); hmDrawnFrames = hmFrames; tft.startBuffering(); drawHmmd(); tft.endBuffering();
  }
  if (hmNew && voice == V_IDLE && millis() - lastHmTx >= 100) {      // HMMD presence/distance/energy to the Pi on every frame (~10 Hz; the Pi keeps the history)
    hmNew = false; lastHmTx = millis();
    char b[160]; int o = snprintf(b, sizeof b, "D,hmmd,%d,%u", (int)hmPresent, hmDist);
    for (int i = 0; i < 16; i++) o += snprintf(b + o, sizeof b - o, ",%u", hmGate[i]);
    linkLine(b);
  }
  if (gpsNewFix && voice == V_IDLE && millis() - lastGpsFixTx >= 150) {   // 0.27: every fix goes to the Pi as it arrives
    gpsNewFix = false; lastGpsFixTx = millis();
    char b[180]; snprintf(b, sizeof b, "G,%d,%.6f,%.6f,%.1f,%d,%.2f,%.1f,%s,%s,%d,%.1f", gps.lastMs && millis() - gps.lastMs < 3000 ? gps.fix : -1, gps.lat, gps.lon, gps.alt, gps.sats, gps.knots, gps.course, gps.hms, gps.dmy, gps.vis, gps.hdop);
    linkLine(b);
  }
  if (millis() - lastGpsTx >= 1000) {
    lastGpsTx = millis();
    if (voice == V_IDLE) { char u[96]; snprintf(u, sizeof u, "D,gps,%d,%s,%lu,%lu,%lu", (int)gpsLocked, gpsPortName[(gpsCand / 4) % 4], (unsigned long)gpsBauds[gpsCand % 4], (unsigned long)gps.sentences, (unsigned long)gpsRaw); linkLine(u);
      if (!gpsLocked && gpsDumpN) { char h[100] = "D,gpsraw,"; int o = 9; for (int i = 0; i < gpsDumpN; i++) o += snprintf(h + o, sizeof h - o, "%02X", gpsDump[i]); linkLine(h); }
      gpsDumpN = 0;
      if (hmLastMs == 0 && hmRawN) { char h2[100] = "D,hmraw,"; int o = 8; for (int i = 0; i < hmRawN; i++) o += snprintf(h2 + o, sizeof h2 - o, "%02X", hmRawDump[i]); linkLine(h2); hmRawN = 0; }   // what the HMMD actually sends, until a report frame parses
      if (!gpsLocked && gpsPins[0]) { char h[140]; snprintf(h, sizeof h, "D,gpspins,%s", gpsPins); linkLine(h); } }
    if (voice == V_IDLE) { char u[140]; snprintf(u, sizeof u, "D,usb,%d,%lu,%lu,%lu,%s", (int)netInfo.gauge, (unsigned long)netInfo.frames, (unsigned long)netInfo.lastFrameMs, (unsigned long)netInfo.lastFrameBytes, gaugeHost.seen); linkLine(u); }
    if (voice == V_IDLE) {
      char b[180]; snprintf(b, sizeof b, "G,%d,%.6f,%.6f,%.1f,%d,%.2f,%.1f,%s,%s,%d,%.1f", gps.lastMs && millis() - gps.lastMs < 3000 ? gps.fix : -1, gps.lat, gps.lon, gps.alt, gps.sats, gps.knots, gps.course, gps.hms, gps.dmy, gps.vis, gps.hdop);
      linkLine(b);
    }
    if (page == PG_INFO && !tDown) { tft.startBuffering(); drawInfo(); tft.endBuffering(); }
    if (page == PG_STATS && !tDown) { tft.startBuffering(); drawStatsHead(); tft.endBuffering(); }
  }
  if (millis() - lastBar > 1000) { lastBar = millis(); if (linked() != wasLinked) { wasLinked = linked(); tft.startBuffering(); drawBar(); tft.endBuffering(); } }
}
