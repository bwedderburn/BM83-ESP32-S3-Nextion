
#include "power_guard.h"
#include "audio.h"
#include <driver/gpio.h>

// Called only by the UI while the I2S worker has no pad permit. Never drive
// the battery pad to test the divider. The loaded reading stays private.
bool battery_check_loading() {
    if (!panel_speaker::adc_owned()) return false;
    gpio_config_t cfg = {};
    cfg.pin_bit_mask = (1ULL << GPIO_NUM_42) | (1ULL << GPIO_NUM_18);
    cfg.mode = GPIO_MODE_OUTPUT;
    bool ok = gpio_set_level(GPIO_NUM_42, 0) == ESP_OK;
    ok &= gpio_set_level(GPIO_NUM_18, 0) == ESP_OK;
    if (ok) ok = gpio_config(&cfg) == ESP_OK;
    delay(25);
    const float loaded = ok ? read_battery_volts() : -1;
    cfg.mode = GPIO_MODE_DISABLE;
    ok &= gpio_config(&cfg) == ESP_OK;
    delay(25);
    return ok && panel_speaker::normal_loading(loaded, read_battery_volts());
}
