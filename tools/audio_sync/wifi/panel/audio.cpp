// Stage B, independent CrowPanel output. Never claim or reconfigure the ADC.
#include "audio.h"
static_assert(BATTERY_ADC_PIN == 17, "The battery gauge must remain on GPIO17");
#if BWA_COMPILE_TEST_ONLY && BWA_VERIFIED_V3_R4_GPIO38
#error An offline compile test cannot attest a board
#endif

#if BWA_VERIFIED_V3_R4_GPIO38 || BWA_COMPILE_TEST_ONLY
#include <Arduino.h>
#include <WiFi.h>
#include <atomic>
#include <new>
#include <driver/gpio.h>
#include <driver/i2s.h>
#include <esp_heap_caps.h>
#include "bwa_key.h"
#include "transport.h"

namespace bwa_audio {
namespace {
constexpr i2s_port_t Port = I2S_NUM_0;
constexpr gpio_num_t Data = GPIO_NUM_38, Clock = GPIO_NUM_42, Word = GPIO_NUM_18;
constexpr size_t Frames = 480, Chunk = 120;
constexpr uint32_t Stack = 12288;
static_assert(sizeof(bwa_key) == 32 && Frames % Chunk == 0, "Receiver geometry");
static_assert(Clock != BATTERY_ADC_PIN && Word != BATTERY_ADC_PIN && Data != BATTERY_ADC_PIN, "Pin conflict");

// UI is the only writer of command and refreshed. The low bit grants output.
// A full change of generation forces the worker to close even on rapid Off/On.
std::atomic<uint32_t> command{0}, refreshed{0}, idle{0};
std::atomic<uint32_t> rendered_at{0};
std::atomic<State> progress{State::Off};
std::atomic<bool> failed{false};
bool created = false;
uint32_t network = 0;

struct Worker {
    bwa::Transport rx;
    int16_t mono[Frames];
    int16_t stereo[Chunk * 2];
    bool installed = false;

    bool open() {
        i2s_config_t cfg = {};
        cfg.mode = static_cast<i2s_mode_t>(I2S_MODE_MASTER | I2S_MODE_TX);
        cfg.sample_rate = 48000;
        cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
        cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
        cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
        cfg.dma_buf_count = 4;
        cfg.dma_buf_len = Chunk;
        cfg.tx_desc_auto_clear = true;
        i2s_pin_config_t pins = {};
        pins.mck_io_num = I2S_PIN_NO_CHANGE;
        pins.data_in_num = I2S_PIN_NO_CHANGE;
        pins.bck_io_num = Clock;
        pins.ws_io_num = Word;
        pins.data_out_num = Data;
        if (i2s_driver_install(Port, &cfg, 0, nullptr) != ESP_OK) return false;
        installed = true;
        return i2s_zero_dma_buffer(Port) == ESP_OK && i2s_set_pin(Port, &pins) == ESP_OK;
    }

    bool close() {
        if (!installed) return true;
        const auto stopped = i2s_stop(Port);
        const auto released = i2s_driver_uninstall(Port);
        const auto ws = gpio_reset_pin(Word);
        const auto bck = gpio_reset_pin(Clock);
        const auto sd = gpio_reset_pin(Data);
        installed = released != ESP_OK;
        return !installed && stopped == ESP_OK && bck == ESP_OK && ws == ESP_OK && sd == ESP_OK;
    }

    static bool current(uint32_t run) {
        const uint32_t seen = refreshed.load();
        return command.load() == run && millis() - seen < 500 && WiFi.status() == WL_CONNECTED;
    }

    State stream(uint32_t run) {
        if (!current(run)) return State::Offline;
        if (!rx.begin(bwa_key)) return State::Socket;
        if (!current(run)) return State::Offline;
        if (!open()) return State::Output;
        while (current(run)) {
            rx.poll();
            rx.render(mono);
            for (size_t offset = 0; offset < Frames; offset += Chunk) {
                if (offset && current(run)) rx.poll();
                if (!current(run)) return State::Offline;
                for (size_t j = 0; j < Chunk; ++j) stereo[j * 2] = stereo[j * 2 + 1] = mono[offset + j];
                size_t written = 0;
                if (i2s_write(Port, stereo, sizeof(stereo), &written, pdMS_TO_TICKS(12)) != ESP_OK ||
                    written != sizeof(stereo)) return State::Output;
            }
            if (rx.playing()) rendered_at.store(millis());
            progress.store(rx.playing() ? State::Playing : State::Waiting);
            vTaskDelay(1);  // Leave the UI runnable even on persistent DMA starvation.
        }
        return State::Offline;
    }
};

void run_audio(void *) {
    Worker *worker = nullptr;
    for (;;) {
        const uint32_t run = command.load();
        if (!(run & 1)) {
            if (worker) {
                if (worker->installed && !worker->close()) {
                    progress.store(State::Output);
                    vTaskDelay(pdMS_TO_TICKS(100));
                    continue;  // Never acknowledge sleep while the driver is still installed.
                }
                worker->~Worker();
                heap_caps_free(worker);
                worker = nullptr;
            }
            failed.store(false);
            progress.store(State::Off);
            idle.store(run);  // UDP and the driver have both been closed.
            vTaskDelay(pdMS_TO_TICKS(10));
            continue;
        }
        if (failed.load() || !Worker::current(run) || !attested()) {
            vTaskDelay(pdMS_TO_TICKS(10));
            continue;
        }
        if (!worker) {
            void *mem = heap_caps_malloc(sizeof(Worker), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
            if (!mem) {
                progress.store(State::Memory);
                failed.store(true);
                continue;
            }
            worker = new (mem) Worker{};
        }
        progress.store(State::Starting);
        State result = worker->stream(run);
        if (!worker->close()) result = State::Output;
        worker->rx.end();
        progress.store(result);
        if (result == State::Output) failed.store(true);
        if (result == State::Socket) {
            // begin() may also fail on PSRAM exhaustion. Recreate the
            // receiver so a later attempt can actually regain storage.
            worker->~Worker();
            heap_caps_free(worker);
            worker = nullptr;
            // Bound local bind retries. Permission revocation still interrupts promptly.
            for (int i = 0; i < 100 && Worker::current(run); ++i) vTaskDelay(pdMS_TO_TICKS(10));
        }
    }
}
}  // namespace

State tick(bool requested, bool committed, uint32_t generation) {
    // The compile-only link test has a false attestation in a separate TU.
    if (!attested()) return State::Locked;
    static bool allocation_failed = false;
    if (!requested) allocation_failed = false;
    if (allocation_failed) return State::Memory;
    const bool active = requested && committed;
    if (active && !created) {
        if (xTaskCreatePinnedToCore(run_audio, "wifi_audio", Stack, nullptr, 2, nullptr, 1) != pdPASS) {
            allocation_failed = true;
            return State::Memory;
        }
        created = true;
    }
    uint32_t prior = command.load();
    // After an error a full stop is required before starting a new session.
    if ((prior & 1) == 0 && created && idle.load() != prior) return State::Stopping;
    if (active) refreshed.store(millis());
    if (bool(prior & 1) != active) command.store(prior + 1);
    else if (active && network != generation) command.store(prior + 2);
    network = generation;
    if (!active) return stopped() ? (requested ? State::Offline : State::Off) : State::Stopping;
    const auto state = progress.load();
    if (state == State::Playing) {
        const uint32_t last = rendered_at.load();
        if (millis() - last >= 100) return State::Waiting;
    }
    return state == State::Off ? State::Starting : state;
}

bool stopped() {
    const auto run = command.load();
    return !(run & 1) && run == idle.load();
}
}  // namespace bwa_audio
#else
namespace bwa_audio {
State tick(bool, bool, uint32_t) { return State::Locked; }
bool stopped() { return true; }
}  // namespace bwa_audio
#endif
