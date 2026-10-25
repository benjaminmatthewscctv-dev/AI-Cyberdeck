// Wio Tracker L1: D number -> nRF52840 GPIO (port * 32 + pin)
#include "variant.h"
#include "nrf.h"
#include "wiring_constants.h"
#include "wiring_digital.h"

const uint32_t g_ADigitalPinMap[] = {
    41, // D0  P1.09 GNSS wake
    7,  // D1  P0.07 LoRa DIO1
    39, // D2  P1.07 LoRa RESET
    42, // D3  P1.10 LoRa BUSY
    46, // D4  P1.14 LoRa NSS
    40, // D5  P1.08 LoRa RXEN
    27, // D6  P0.27 GNSS UART (MCU TX)
    26, // D7  P0.26 GNSS UART (MCU RX)
    30, // D8  P0.30 SPI SCK
    3,  // D9  P0.03 SPI MISO
    28, // D10 P0.28 SPI MOSI
    33, // D11 P1.01 user LED
    32, // D12 P1.00 buzzer
    8,  // D13 P0.08 user button
    6,  // D14 P0.06 OLED SDA
    5,  // D15 P0.05 OLED SCL
    31, // D16 P0.31 VBAT sense (AIN7)
    43, // D17 P1.11 Grove SCL
    44, // D18 P1.12 Grove SDA
    21, // D19 P0.21 QSPI SCK
    25, // D20 P0.25 QSPI CS
    20, // D21 P0.20 QSPI IO0
    24, // D22 P0.24 QSPI IO1
    22, // D23 P0.22 QSPI IO2
    23, // D24 P0.23 QSPI IO3
    36, // D25 P1.04 joystick up
    12, // D26 P0.12 joystick down
    11, // D27 P0.11 joystick left
    35, // D28 P1.03 joystick right
    37, // D29 P1.05 joystick press
    4,  // D30 P0.04 battery divider enable
};

void initVariant()
{
    pinMode(PIN_QSPI_CS, OUTPUT);
    digitalWrite(PIN_QSPI_CS, HIGH);
    pinMode(PIN_VBAT_EN, OUTPUT);
    digitalWrite(PIN_VBAT_EN, HIGH);
    pinMode(PIN_LED1, OUTPUT);
    digitalWrite(PIN_LED1, LOW);
    pinMode(PIN_BUZZER, OUTPUT); // left floating it can whine
    digitalWrite(PIN_BUZZER, LOW);
}
