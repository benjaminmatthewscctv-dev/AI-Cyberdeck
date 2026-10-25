// crypto - AES-128 on the nRF52840's ECB block (the SoftDevice is never enabled, so the app owns it):
// CTR for the payload, CBC-MAC (length-prefixed) over header + ciphertext for a 4-byte tag. Separate keys for each, derived from the link key.
#pragma once
#include <Arduino.h>

static uint8_t kEnc[16], kMac[16], keyId[2];

static uint32_t ecbErrors;
static void aes128(const uint8_t *key, const uint8_t *in, uint8_t *out)
{
    // The ECB block reads key + cleartext and writes the ciphertext by DMA, so the compiler and the CPU must not move the
    // memcpys across the task/event accesses: without the barriers the block could read the previous call's input, or the
    // result be read before it landed. Both nodes then got the same wrong-but-deterministic MAC (tags passed) but different
    // CTR keystreams (send and receive call AES in a different order): every payload decrypted to garbage (1.0, 2026-10-25).
    static struct { uint8_t key[16], clear[16], cipher[16]; } __attribute__((aligned(4))) ecb;
    for (int attempt = 0; attempt < 3; attempt++) {
        memcpy(ecb.key, key, 16);
        memcpy(ecb.clear, in, 16);
        __asm volatile("" ::: "memory"); __DSB();
        NRF_ECB->ECBDATAPTR = (uint32_t)&ecb;
        NRF_ECB->EVENTS_ENDECB = 0;
        NRF_ECB->EVENTS_ERRORECB = 0;
        __DSB();
        NRF_ECB->TASKS_STARTECB = 1;
        while (!NRF_ECB->EVENTS_ENDECB && !NRF_ECB->EVENTS_ERRORECB) {}
        __DSB(); __asm volatile("" ::: "memory");
        if (NRF_ECB->EVENTS_ENDECB) break;
        ecbErrors++;                                   // aborted: run the block again
    }
    memcpy(out, ecb.cipher, 16);
}

static void cryptoInit(const uint8_t key[16])
{
    uint8_t b[16] = {0};
    memcpy(b, "decklink-enc", 12); aes128(key, b, kEnc);
    memset(b, 0, 16); memcpy(b, "decklink-mac", 12); aes128(key, b, kMac);
    memset(b, 0, 16); memcpy(b, "decklink-kid", 12); aes128(key, b, b);
    memcpy(keyId, b, 2); // shown by INFO so the two nodes can be compared without showing the key
}

// nonce: 14 bytes, unique per frame (net, src, dst, boot id, seq, type); the last 2 bytes count blocks
static void ctrXor(const uint8_t nonce[14], uint8_t *p, size_t n)
{
    uint8_t ctr[16], ks[16];
    memcpy(ctr, nonce, 14);
    for (uint16_t blk = 0; n; blk++) {
        ctr[14] = blk >> 8; ctr[15] = blk;
        aes128(kEnc, ctr, ks);
        size_t k = n < 16 ? n : 16;
        for (size_t i = 0; i < k; i++) p[i] ^= ks[i];
        p += k; n -= k;
    }
}

static void mac4(const uint8_t *p, size_t n, uint8_t out[4])
{
    uint8_t x[16] = {0};
    x[0] = n >> 8; x[1] = n;
    aes128(kMac, x, x);
    while (n) {
        size_t k = n < 16 ? n : 16;
        for (size_t i = 0; i < k; i++) x[i] ^= p[i];
        aes128(kMac, x, x);
        p += k; n -= k;
    }
    memcpy(out, x, 4);
}

static uint32_t hwRandom()
{
    uint32_t v = 0;
    NRF_RNG->CONFIG = 1; // bias correction
    NRF_RNG->TASKS_START = 1;
    for (int i = 0; i < 4; i++) {
        NRF_RNG->EVENTS_VALRDY = 0;
        while (!NRF_RNG->EVENTS_VALRDY) {}
        v = v << 8 | NRF_RNG->VALUE;
    }
    NRF_RNG->TASKS_STOP = 1;
    return v;
}
