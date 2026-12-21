// Link-only ESP32-S3 feasibility probe. No caller, task, or boot hook.
// A separately reviewed board profile, worker and transport are required.
#include "panel_speaker.h"
#include <driver/i2s.h>

namespace {
constexpr i2s_port_t Port = I2S_NUM_0;
constexpr int Clock = 42, Word = 18, CandidateData = 38;
static_assert(BATTERY_ADC_PIN == 17 && CandidateData != BATTERY_ADC_PIN, "ADC conflict");
constexpr size_t Frames = 64;

struct Output {
    speaker::Renderer renderer;
    uint32_t rate = 0;
    uint64_t session = 0;
    int16_t scratch[2 * Frames] = {};

    bool close() {
        renderer.clear();
        session = 0;
        if (!rate) return true;
        const auto stopped = i2s_stop(Port);
        const auto result = i2s_driver_uninstall(Port);
        if (result == ESP_OK) rate = 0;
        return stopped == ESP_OK && result == ESP_OK;
    }

    bool start(const speaker::Feed &f) {
        i2s_config_t cfg = {};
        cfg.mode = static_cast<i2s_mode_t>(I2S_MODE_MASTER | I2S_MODE_TX);
        cfg.sample_rate = f.rate;
        cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
        cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
        cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
        cfg.dma_buf_count = 2;
        cfg.dma_buf_len = Frames;
        cfg.tx_desc_auto_clear = true;
        i2s_pin_config_t pins = {};
        pins.mck_io_num = I2S_PIN_NO_CHANGE;
        pins.data_in_num = I2S_PIN_NO_CHANGE;
        pins.bck_io_num = Clock;
        pins.ws_io_num = Word;
        pins.data_out_num = CandidateData;
        if (i2s_driver_install(Port, &cfg, 0, nullptr) != ESP_OK) return false;
        rate = f.rate;
        if (i2s_zero_dma_buffer(Port) != ESP_OK || i2s_set_pin(Port, &pins) != ESP_OK) {
            close();
            return false;
        }
        session = f.session;
        return true;
    }
};
}  // namespace

// Serialized worker contract. 0 = inactive, 1 = configured (no PCM consumed),
// 2 = accepted, -1 = fault. Start on a zero-length call. Use a fresh snapshot
// for every submission. Any short write or missed deadline requires re-priming.
extern "C" int panel_tx_probe(const speaker::Policy &p, const speaker::Route &route,
                              const speaker::Feed &f, uint32_t now,
                              const int16_t *mono, size_t count) {
    static Output tx;
    if (p.state() != speaker::State::Playing || !route.verified() ||
        !speaker::authorized(f, now, speaker::LeadMs + 5)) {
        return tx.close() ? 0 : -1;
    }
    if (tx.rate != f.rate || tx.session != f.session) {
        if (!tx.close() || count) return -1;
        return tx.start(f) ? 1 : -1;
    }
    if (count > Frames || !tx.renderer.fill(tx.scratch, 2 * Frames, mono, count,
                                             p, route, f, now)) {
        tx.close();
        return -1;
    }
    size_t accepted = 0;
    const size_t bytes = count * 2 * sizeof(int16_t);
    if (i2s_write(Port, tx.scratch, bytes, &accepted, 0) != ESP_OK || accepted != bytes) {
        tx.close();
        return -1;
    }
    return 2;
}
