// DeckLink link secrets. The first build writes include/secrets.h with a random key; this file only shows the shape.
// Both Tracker L1s (deck and mobile) must carry the same LINK_NET and LINK_KEY, or they ignore each other.
#define LINK_NET 0x1234
#define LINK_KEY {0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88, 0x99, 0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF}
