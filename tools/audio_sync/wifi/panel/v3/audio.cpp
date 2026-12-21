// One UDP/I2S task. It cannot connect GPIO17 until the LVGL task has
// invalidated the gauge and suspended all ADC access.
#include "audio.h"
#include "power_guard.h"
#include "bwa_key.h"
#include <Arduino.h>
#include <WiFi.h>
#include <atomic>
#include <new>
#include <driver/i2s.h>
#include <driver/gpio.h>
#include <driver/rtc_io.h>
#include <esp_heap_caps.h>
#include <esp_rom_gpio.h>
#include <soc/gpio_sig_map.h>
#include "transport.h"

static_assert(BWA_V3_SHARED == 1 && BATTERY_ADC_PIN == 17, "Only V3 shared data pad");
#if BWA_VERIFIED_V3_R4_GPIO38 || BWA_COMPILE_TEST_ONLY
#error Conflicting speaker variant
#endif

namespace panel_speaker {
namespace {
constexpr gpio_num_t Data = GPIO_NUM_17, Clock = GPIO_NUM_42, Word = GPIO_NUM_18;
constexpr i2s_port_t Port = I2S_NUM_0;
enum class Pad : uint8_t { Adc, Offered, Audio, Stopping, Released, Unsafe };
std::atomic<Pad> pad{Pad::Adc};
std::atomic<uint32_t> command{0}, idle{0}, refreshed{0}, level{0};
std::atomic<bool> wants{false};
std::atomic<State> state{State::Off};
bool created = false;

bool current(uint32_t id) {
    return command.load() == id && millis() - refreshed.load() < 500 &&
           WiFi.status() == WL_CONNECTED;
}

bool floating(gpio_num_t pin) {
    gpio_config_t cfg = {};
    cfg.pin_bit_mask = 1ULL << pin;
    cfg.mode = GPIO_MODE_DISABLE;
    if (gpio_config(&cfg) != ESP_OK) return false;
    esp_rom_gpio_connect_out_signal(pin, SIG_GPIO_OUT_IDX, false, false);
    return gpio_set_direction(pin, GPIO_MODE_DISABLE) == ESP_OK &&
           gpio_set_pull_mode(pin, GPIO_FLOATING) == ESP_OK;
}

struct Worker {
    bwa::Transport rx;
    Level gain;
    int16_t mono[480], stereo[240];
    bool installed = false;
    uint32_t last_signal = 0;

    bool open() {
        i2s_config_t cfg = {};
        cfg.mode = static_cast<i2s_mode_t>(I2S_MODE_MASTER | I2S_MODE_TX);
        cfg.sample_rate = 48000;
        cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
        cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
        cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
        cfg.dma_buf_count = 4;
        cfg.dma_buf_len = 120;
        cfg.tx_desc_auto_clear = true;
        i2s_pin_config_t pins = {};
        pins.mck_io_num = pins.data_in_num = I2S_PIN_NO_CHANGE;
        pins.bck_io_num = Clock;
        pins.ws_io_num = Word;
        pins.data_out_num = Data;
        if (i2s_driver_install(Port, &cfg, 0, nullptr) != ESP_OK) return false;
        installed = true;
        last_signal = millis();
        gain = Level{};
        return rtc_gpio_deinit(Data) == ESP_OK && i2s_zero_dma_buffer(Port) == ESP_OK &&
               i2s_set_pin(Port, &pins) == ESP_OK;
    }

    bool release() {
        wants.store(false);
        if (pad.load() == Pad::Offered) revoke();
        if (pad.load() != Pad::Audio && pad.load() != Pad::Stopping) return true;
        bool ok = true;
        if (installed) {
            // Flush the tail, halt the peripheral and leave all three pads
            // unloaded. gpio_reset_pin would transiently enable a pull-up.
            ok = i2s_zero_dma_buffer(Port) == ESP_OK;
            vTaskDelay(pdMS_TO_TICKS(15));
            ok &= i2s_stop(Port) == ESP_OK;
            ok &= i2s_driver_uninstall(Port) == ESP_OK;
            installed = false;
        }
        ok &= floating(Clock);
        ok &= floating(Word);
        ok &= floating(Data);
        pad.store(ok ? Pad::Released : Pad::Unsafe);
        return ok;
    }

    bool valid(uint32_t id) {
        return current(id) && pad.load() == Pad::Audio && level.load() > 0;
    }

    bool stream(uint32_t id) {
        if (!rx.begin(bwa_key)) return false;
        uint32_t next = millis();
        while (current(id)) {
            rx.poll();
            rx.render(mono);
            bool signal = false;
            if (rx.playing()) {
                for (auto v : mono) if (audible_sample(v)) { signal = true; break; }
            }
            if (!installed) {
                // Neither Wi-Fi, probes, nor silence request the ADC pad.
                wants.store(signal && level.load() > 0);
                Pad expected = Pad::Offered;
                if (!wants.load() || !pad.compare_exchange_strong(expected, Pad::Audio)) {
                    next += 10;
                    const int32_t left = int32_t(next - millis());
                    if (left < 0 || left > 10) next = millis();
                    vTaskDelay(pdMS_TO_TICKS(left > 0 && left <= 10 ? left : 1));
                    continue;
                }
                wants.store(false);
                if (!valid(id)) break;
                if (!open()) return false;
            }
            if (signal) last_signal = millis();
            if (!valid(id) || millis() - last_signal >= 600) break;
            gain.scale(mono, level.load());
            for (unsigned offset = 0; offset < 480; offset += 120) {
                if (!valid(id)) return true;
                if (offset) rx.poll();
                for (unsigned j = 0; j < 120; ++j)
                    stereo[2*j] = stereo[2*j+1] = mono[offset+j];
                size_t bytes = 0;
                if (i2s_write(Port, stereo, sizeof(stereo), &bytes, pdMS_TO_TICKS(20)) != ESP_OK ||
                    bytes != sizeof(stereo)) return false;
            }
            state.store(State::Playing);
            vTaskDelay(1);
        }
        return true;
    }
};

void run(void *) {
    for (;;) {
        const uint32_t id = command.load();
        if (!(id & 1)) {
            state.store(State::Off);
            idle.store(id);
        } else if (state.load() != State::Fault && current(id)) {
            state.store(State::Waiting);
            void *ptr = heap_caps_malloc(sizeof(Worker), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
            if (!ptr) { state.store(State::Fault); continue; }
            auto *w = new (ptr) Worker{};
            bool ok = w->stream(id);
            ok &= w->release();
            w->~Worker();
            heap_caps_free(ptr);
            state.store(ok ? State::Waiting : State::Fault);
        }
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
} // namespace

bool offer() {
    if (!wants.load() || pad.load() != Pad::Adc) return false;
    pad.store(Pad::Offered);
    return true;
}
void revoke() {
    Pad p = Pad::Offered;
    if (pad.compare_exchange_strong(p, Pad::Released)) return;
    p = Pad::Audio;
    pad.compare_exchange_strong(p, Pad::Stopping);
}
bool take_release() {
    Pad p = Pad::Released;
    return pad.compare_exchange_strong(p, Pad::Adc);
}
bool adc_owned() { return pad.load() == Pad::Adc; }

Status tick(bool request, uint32_t network, unsigned volume) {
    static uint32_t generation = 0;
    level.store(volume);
    if (request && !created) {
        if (xTaskCreatePinnedToCore(run, "panel_audio", 12288, nullptr, 2, nullptr, 1) != pdPASS)
            return {State::Fault, false, true};
        created = true;
    }
    uint32_t id = command.load();
    if (request && !(id & 1) && id != idle.load()) return {State::Off, false, false};
    if (!request || generation != network) revoke();
    if (request) refreshed.store(millis());
    if (request != bool(id & 1)) command.store(++id);
    else if (request && generation != network) { id += 2; command.store(id); }
    generation = network;
    const bool unsafe = pad.load() == Pad::Unsafe;
    return {unsafe ? State::Fault : state.load(), wants.load(),
            !unsafe && !(id & 1) && idle.load() == id && adc_owned()};
}
} // namespace panel_speaker
