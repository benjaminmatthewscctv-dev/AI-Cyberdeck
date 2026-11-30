/*
 * Setup mode: WiFi settings over the USB network (the dongle is 192.168.4.1 and hands the host an address).
 *
 *   POST /   body = two lines:  <ssid>\n<password>     (plain text; an empty password joins an open network)
 *
 * The dongle tries the network before answering: "OK ..." (settings kept, it restarts as a bridge) or
 * "FAIL reason <n>" (settings dropped, still in setup mode). Changed from Espressif's sta2eth manual_config.c, which
 * took the password in the URL, logged it, cut it at 31 characters and saved it untested.
 */
#include <string.h>
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_http_server.h"
#include "wifi_config.h"
#include "led.h"

#define TRY_OK    BIT0
#define TRY_FAIL  BIT1

static httpd_handle_t s_web_server = NULL;
static EventGroupHandle_t *s_flags = NULL;
static int s_success_bit;
static EventGroupHandle_t s_try;
static volatile int s_reason;

bool is_provisioned(void)
{
    wifi_config_t wifi_cfg;
    return esp_wifi_get_config(WIFI_IF_STA, &wifi_cfg) == ESP_OK && strlen((const char *)wifi_cfg.sta.ssid) > 0;
}

static void try_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (id == WIFI_EVENT_STA_CONNECTED) {
        xEventGroupSetBits(s_try, TRY_OK);
    } else if (id == WIFI_EVENT_STA_DISCONNECTED) {
        s_reason = ((wifi_event_sta_disconnected_t *)data)->reason;
        xEventGroupSetBits(s_try, TRY_FAIL);
    }
}

/* up to 3 attempts of 12 s: a first scan can miss the access point */
static bool try_connect(void)
{
    for (int attempt = 0; attempt < 3; attempt++) {
        xEventGroupClearBits(s_try, TRY_OK | TRY_FAIL);
        s_reason = 0;
        esp_wifi_connect();
        EventBits_t b = xEventGroupWaitBits(s_try, TRY_OK | TRY_FAIL, pdFALSE, pdFALSE, pdMS_TO_TICKS(12000));
        if (b & TRY_OK) {
            return true;
        }
        esp_wifi_disconnect();
        vTaskDelay(pdMS_TO_TICKS(500));
    }
    return false;
}

static esp_err_t get_handler(httpd_req_t *req)
{
    static const char page[] =
        "T-Dongle WiFi adapter: setup mode.\n"
        "POST / with a plain-text body of two lines: the network name, then the password.\n"
        "The reply is OK (it restarts as an adapter) or FAIL reason <n>.\n";
    httpd_resp_set_type(req, "text/plain");
    return httpd_resp_send(req, page, sizeof(page) - 1);
}

static esp_err_t post_handler(httpd_req_t *req)
{
    char body[128];
    httpd_resp_set_type(req, "text/plain");
    if (req->content_len == 0 || req->content_len >= sizeof(body)) {
        httpd_resp_set_status(req, "400 Bad Request");
        return httpd_resp_sendstr(req, "FAIL body must be: ssid, newline, password\n");
    }
    size_t got = 0;
    while (got < req->content_len) {
        int r = httpd_req_recv(req, body + got, req->content_len - got);
        if (r <= 0) {
            return ESP_FAIL;
        }
        got += r;
    }
    body[got] = '\0';

    char *pass = strchr(body, '\n');
    if (pass) {
        *pass++ = '\0';
    } else {
        pass = body + got;                           // no second line: open network
    }
    body[strcspn(body, "\r")] = '\0';
    pass[strcspn(pass, "\r\n")] = '\0';

    wifi_config_t cfg = {};
    if (strlen(body) == 0 || strlen(body) > sizeof(cfg.sta.ssid) || strlen(pass) >= sizeof(cfg.sta.password)) {
        memset(body, 0, sizeof(body));
        httpd_resp_set_status(req, "400 Bad Request");
        return httpd_resp_sendstr(req, "FAIL ssid is 1-32 characters, password up to 63\n");
    }
    memcpy(cfg.sta.ssid, body, strlen(body));        // 32 characters is allowed to fill the field
    strcpy((char *)cfg.sta.password, pass);
    memset(body, 0, sizeof(body));

    LED_CONNECTING();
    esp_wifi_disconnect();
    bool ok = esp_wifi_set_storage(WIFI_STORAGE_FLASH) == ESP_OK && esp_wifi_set_config(WIFI_IF_STA, &cfg) == ESP_OK && try_connect();
    memset(&cfg, 0, sizeof(cfg));
    if (!ok) {
        esp_wifi_set_config(WIFI_IF_STA, &cfg);      // drop what did not work: stay in setup mode after a restart too
        LED_SETUP();
        char msg[48];
        snprintf(msg, sizeof(msg), "FAIL reason %d\n", s_reason);
        httpd_resp_set_status(req, "400 Bad Request");
        return httpd_resp_sendstr(req, msg);
    }
    LED_BRIDGED();
    httpd_resp_sendstr(req, "OK connected; restarting as an adapter\n");
    if (s_flags) {
        xEventGroupSetBits(*s_flags, s_success_bit);
    }
    return ESP_OK;
}

static const httpd_uri_t uri_get  = { .uri = "/", .method = HTTP_GET,  .handler = get_handler };
static const httpd_uri_t uri_post = { .uri = "/", .method = HTTP_POST, .handler = post_handler };

esp_err_t start_provisioning(EventGroupHandle_t *flags, int success_bit, int fail_bit)
{
    s_flags = flags;
    s_success_bit = success_bit;
    s_try = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, try_handler, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());

    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.max_open_sockets = 3;
    config.lru_purge_enable = true;
    config.recv_wait_timeout = 10;
    config.send_wait_timeout = 60;
    if (httpd_start(&s_web_server, &config) != ESP_OK) {
        return ESP_FAIL;
    }
    httpd_register_uri_handler(s_web_server, &uri_get);
    httpd_register_uri_handler(s_web_server, &uri_post);
    return ESP_OK;
}
