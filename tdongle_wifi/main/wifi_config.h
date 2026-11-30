#pragma once
#include <stdbool.h>
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"

bool is_provisioned(void);
esp_err_t start_provisioning(EventGroupHandle_t *flags, int success_bit, int fail_bit);
