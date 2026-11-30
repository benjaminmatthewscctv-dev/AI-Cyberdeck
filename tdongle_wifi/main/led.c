// The T-Dongle-S3's single APA102 LED, bit-banged (a few bytes per colour change).
#include "driver/gpio.h"
#include "led.h"

#define LED_DI 40
#define LED_CI 39

static void out(uint8_t b)
{
    for (int i = 7; i >= 0; i--) {
        gpio_set_level(LED_DI, (b >> i) & 1);
        gpio_set_level(LED_CI, 1);
        gpio_set_level(LED_CI, 0);
    }
}

void led_init(void)
{
    gpio_config_t io = { .pin_bit_mask = (1ULL << LED_DI) | (1ULL << LED_CI), .mode = GPIO_MODE_OUTPUT };
    gpio_config(&io);
    led_set(0, 0, 0);
}

void led_set(uint8_t r, uint8_t g, uint8_t b)
{
    for (int i = 0; i < 4; i++) out(0x00);          // start frame
    out(0xE0 | 4); out(b); out(g); out(r);          // global brightness 4/31, then B G R
    for (int i = 0; i < 4; i++) out(0xFF);          // end frame
}
