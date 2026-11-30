#pragma once
#include <stdint.h>
void led_init(void);
void led_set(uint8_t r, uint8_t g, uint8_t b);   // the T-Dongle-S3's APA102 (data GPIO40, clock GPIO39)
#define LED_SETUP()      led_set(0, 0, 40)    /* blue: waiting for WiFi settings */
#define LED_CONNECTING() led_set(40, 20, 0)   /* amber: joining WiFi */
#define LED_BRIDGED()    led_set(0, 30, 0)    /* green: WiFi up, forwarding */
