// Seeed Wio Tracker L1 (nRF52840 + SX1262 + L76K + 1.3" OLED) for the Adafruit nRF52 core.
// Pin facts from Seeed's board docs and the Meshtastic / Zephyr board definitions; D numbers index g_ADigitalPinMap in variant.cpp.
#ifndef _VARIANT_WIO_TRACKER_L1_
#define _VARIANT_WIO_TRACKER_L1_

#define VARIANT_MCK (64000000ul)
#define USE_LFXO

#include "WVariant.h"

#ifdef __cplusplus
extern "C" {
#endif

#define PINS_COUNT (31u)
#define NUM_DIGITAL_PINS (31u)
#define NUM_ANALOG_INPUTS (1u)
#define NUM_ANALOG_OUTPUTS (0u)

// LED (P1.01), buzzer (P1.00)
#define PIN_LED1 (11)
#define LED_BUILTIN PIN_LED1
#define LED_RED PIN_LED1
#define LED_BLUE PIN_LED1
#define LED_STATE_ON 1
#define PIN_BUZZER (12)

// user button (P0.08) and the 5-way joystick, all active low
#define PIN_BUTTON1 (13)
#define PIN_JOY_UP (25)
#define PIN_JOY_DOWN (26)
#define PIN_JOY_LEFT (27)
#define PIN_JOY_RIGHT (28)
#define PIN_JOY_PRESS (29)

// battery: divider enable (P0.04) and sense (P0.31 = AIN7), 1:2 divider
#define PIN_VBAT_EN (30)
#define PIN_VBAT (16)
#define PIN_A0 PIN_VBAT
static const uint8_t A0 = PIN_A0;
#define ADC_RESOLUTION 12

// SX1262 on SPIM3: TCXO on DIO3 (1.8 V), DIO2 drives the RF switch, RXEN on P1.08
#define LORA_DIO1 (1)
#define LORA_RESET (2)
#define LORA_BUSY (3)
#define LORA_NSS (4)
#define LORA_RXEN (5)
#define SPI_INTERFACES_COUNT 1
#define PIN_SPI_SCK (8)
#define PIN_SPI_MISO (9)
#define PIN_SPI_MOSI (10)
static const uint8_t SS = LORA_NSS;
static const uint8_t MOSI = PIN_SPI_MOSI;
static const uint8_t MISO = PIN_SPI_MISO;
static const uint8_t SCK = PIN_SPI_SCK;

// L76K GNSS on Serial1 at 9600; P1.09 is its wake line (high = awake)
#define PIN_GPS_WAKE (0)
#define PIN_SERIAL1_TX (6)
#define PIN_SERIAL1_RX (7)
#define PIN_SERIAL2_TX (-1)
#define PIN_SERIAL2_RX (-1)

// I2C: the OLED (SH1106/SSD1306 at 0x3C) on Wire, the Grove port on Wire1
#define WIRE_INTERFACES_COUNT 2
#define PIN_WIRE_SDA (14)
#define PIN_WIRE_SCL (15)
#define PIN_WIRE1_SDA (18)
#define PIN_WIRE1_SCL (17)
static const uint8_t SDA = PIN_WIRE_SDA;
static const uint8_t SCL = PIN_WIRE_SCL;

// QSPI flash (P25Q16H), unused by DeckLink but parked deselected
#define PIN_QSPI_SCK (19)
#define PIN_QSPI_CS (20)
#define PIN_QSPI_IO0 (21)
#define PIN_QSPI_IO1 (22)
#define PIN_QSPI_IO2 (23)
#define PIN_QSPI_IO3 (24)

#ifdef __cplusplus
}
#endif

#endif
