// Types used in function signatures live here so the Arduino prototype generator sees them first.
#pragma once
#include <stdint.h>
struct Pt { int x, y; };
struct Key { const char *label; const char *shifted; uint16_t code; uint8_t w; };
enum Page { PG_STATS, PG_RADAR, PG_KEYS, PG_PAD, PG_VOICE, PG_DECK, PG_APPS, PG_HMMD, PG_SNIFF, PG_INFO, PG_COUNT };
enum VoiceMode { V_IDLE, V_DICTATE, V_ASK };
