idf_component_register(SRCS main.c usb_ncm_iface.c wifi_config.c led.c
                       PRIV_REQUIRES esp_wifi esp_timer esp_http_server nvs_flash esp_driver_gpio esp_netif esp_event lwip
                       INCLUDE_DIRS ".")
