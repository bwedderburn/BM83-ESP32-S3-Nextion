// Link the real panel_tx.cpp to a synchronous, fault-injectable I2S sink.
// No target SDK, radio, audio device, or wall clock is involved.
#include "panel_speaker.h"
#include <driver/i2s.h>
#include <algorithm>
#include <array>
#include <cassert>
#include <cmath>
#include <fstream>
#include <string>
#include <vector>

using namespace speaker;
extern "C" int panel_tx_probe(const Policy &, const Route &, const Feed &, uint32_t,
                              const int16_t *, size_t);

namespace {
const Route ready{true, true, true, true, true, true};
const Feed fresh{true, true, true, true, true, 1, 100, 48000};
enum class Fault { None, Install, Zero, Pin, Write, Short, Stop, Uninstall };

struct Sink {
    bool installed = false, cleared = false, routed = false;
    Fault fault = Fault::None;
    uint32_t rate = 0;
    std::string events;
    std::vector<int16_t> samples;
} sink;

void expect(const char *trace) {
    assert(sink.events == trace);
    sink.events.clear();
}
}  // namespace

esp_err_t i2s_driver_install(i2s_port_t port, const i2s_config_t *cfg, int len, void *queue) {
    assert(port == I2S_NUM_0 && !sink.installed && !len && !queue);
    assert(cfg->mode == (I2S_MODE_MASTER | I2S_MODE_TX));
    assert(cfg->bits_per_sample == 16 && cfg->channel_format == I2S_CHANNEL_FMT_RIGHT_LEFT);
    assert(cfg->communication_format == I2S_COMM_FORMAT_STAND_I2S);
    assert(cfg->dma_buf_count == 2 && cfg->dma_buf_len == 64 && cfg->tx_desc_auto_clear);
    assert(cfg->sample_rate == 44100 || cfg->sample_rate == 48000);
    sink.events += 'I';
    if (sink.fault == Fault::Install) return -1;
    sink.installed = true;
    sink.rate = cfg->sample_rate;
    return ESP_OK;
}

esp_err_t i2s_zero_dma_buffer(i2s_port_t port) {
    assert(port == I2S_NUM_0 && sink.installed && !sink.routed);
    sink.events += 'Z';
    if (sink.fault == Fault::Zero) return -1;
    sink.cleared = true;
    return ESP_OK;
}

esp_err_t i2s_set_pin(i2s_port_t port, const i2s_pin_config_t *p) {
    assert(port == I2S_NUM_0 && sink.cleared && !sink.routed);
    assert(p->mck_io_num == -1 && p->data_in_num == -1);
    assert(p->bck_io_num == 42 && p->ws_io_num == 18 && p->data_out_num == 38);
    sink.events += 'P';
    if (sink.fault == Fault::Pin) return -1;
    sink.routed = true;
    return ESP_OK;
}

esp_err_t i2s_write(i2s_port_t port, const void *data, size_t bytes, size_t *accepted, uint32_t wait) {
    assert(port == I2S_NUM_0 && sink.installed && sink.routed && !wait);
    assert(data && bytes && bytes <= 64 * 4 && bytes % 4 == 0);
    sink.events += 'W';
    if (sink.fault == Fault::Write) return -1;
    *accepted = sink.fault == Fault::Short ? bytes - 4 : bytes;
    const auto *pcm = static_cast<const int16_t *>(data);
    for (size_t i = 0; i < bytes / 2; i += 2) assert(pcm[i] == pcm[i + 1]);
    sink.samples.insert(sink.samples.end(), pcm, pcm + *accepted / 2);
    return ESP_OK;
}

esp_err_t i2s_stop(i2s_port_t port) {
    assert(port == I2S_NUM_0 && sink.installed);
    sink.events += 'S';
    return sink.fault == Fault::Stop ? -1 : ESP_OK;
}

esp_err_t i2s_driver_uninstall(i2s_port_t port) {
    assert(port == I2S_NUM_0 && sink.installed);
    sink.events += 'U';
    if (sink.fault == Fault::Uninstall) return -1;
    sink.installed = sink.cleared = sink.routed = false;
    return ESP_OK;
}

namespace {
struct Stream {
    Policy p;
    Route r = ready;
    Feed f = fresh;
    uint32_t now = 100;
    std::array<int16_t, 64> block{};
    Stream() {
        block.fill(30000);
        p.enable(true);
        assert(update() == State::Playing);
    }
    State update() { return p.update(now, r, f); }
    int tx(size_t n = 0) { return panel_tx_probe(p, r, f, now, n ? block.data() : nullptr, n); }
    void start() {
        assert(tx() == 1);
        expect("IZP");
        assert(sink.rate == f.rate);
    }
    void stop() {
        p.enable(false);
        assert(tx() == 0);
        expect("SU");
    }
};

void policy() {
    Policy p;
    assert(!p.enabled() && !p.muted() && p.level() == 10);
    assert(!Route{}.verified() && !authorized(Feed{}, 0, 0));
    assert(p.update(100, ready, fresh) == State::Off);
    p.mute(true);
    assert(!p.muted());
    for (int level : {-1, 0, 5, 10, 25, 30, 1000}) {
        p.limit(level);
        assert(int(p.level()) == std::clamp(level, 5, 25));
    }
    p.enable(true);
    assert(p.update(100, {}, fresh) == State::Blocked);
    assert(p.update(100, ready, {}) == State::Waiting);
    assert(!p.holdAwake(100, fresh));
    Feed f = fresh;
    // Lease and sleep grace each cross the unsigned millisecond wrap.
    f.confirmedMs = UINT32_MAX - 16;
    const uint32_t t = f.confirmedMs;
    assert(authorized(f, t, 39) && !authorized(f, t, 40));
    assert(!authorized(f, t - 1, 0));
    assert(p.update(t + 29, ready, f) == State::Playing);
    assert(p.update(t + 30, ready, f) == State::Syncing);
    assert(p.update(t + 40, ready, f) == State::Reconnecting);
    assert(p.holdAwake(t + 29 + 29999, f) && !p.holdAwake(t + 29 + 30000, f));
    f.allowed = false;
    assert(!p.holdAwake(t + 50, f));
    p.enable(false);
    p.enable(true);
    assert(p.update(t + 51, ready, f) == State::Waiting);
}

void reject(Route r, Feed f, State expected, uint32_t now = 100) {
    Stream s;
    s.start();
    // A stale Playing UI state must not defeat fresh hardware or stream gates.
    s.r = r;
    s.f = f;
    s.now = now;
    Renderer renderer;
    int16_t pairs[2] = {321, -123};
    assert(!renderer.fill(pairs, 2, s.block.data(), 1, s.p, r, f, now));
    assert(pairs[0] == 0 && pairs[1] == 0);
    assert(s.tx(1) == 0);
    expect("SU");
    assert(s.update() == expected);
    assert(s.tx() == 0);
    expect("");
}

void gates() {
    for (auto field : {&Route::v3, &Route::r4Separated, &Route::gpio38Free,
                       &Route::batteryVerified, &Route::ampVerified, &Route::bypassVerified}) {
        Route r = ready;
        r.*field = false;
        assert(!r.verified());
        reject(r, fresh, State::Blocked);
    }
    for (auto field : {&Feed::allowed, &Feed::connected, &Feed::delayed, &Feed::locked, &Feed::refilled}) {
        Feed f = fresh;
        f.*field = false;
        const auto reason = !f.allowed || !f.connected ? State::Reconnecting :
                            !f.delayed ? State::Direct : State::Syncing;
        reject(ready, f, reason);
    }
    Feed f = fresh;
    f.session = 0;
    reject(ready, f, State::Reconnecting);
    for (uint32_t rate : {0, 22050, 44101, 96000}) {
        f = fresh;
        f.rate = rate;
        reject(ready, f, State::Syncing);
    }
    reject(ready, fresh, State::Syncing, 130);
    reject(ready, fresh, State::Reconnecting, 140);
    assert(sink.samples.empty());
}

void renderer() {
    assert(Renderer::mix(INT16_MIN, INT16_MIN) == INT16_MIN);
    assert(Renderer::mix(INT16_MAX, INT16_MAX) == INT16_MAX);
    assert(Renderer::mix(INT16_MIN, INT16_MAX) == 0);
    assert(Renderer::mix(-32767, 0) == -16383 && Renderer::mix(0, 32767) == 16383);
    assert(Renderer::mix(4096, -4096) == 0 && Renderer::mix(-4096, 4096) == 0);
    Stream s;
    Renderer dsp;
    int16_t in[241], pairs[482];
    std::fill_n(in, 241, INT16_MIN);
    std::fill_n(pairs, 482, 123);
    auto fill = [&](size_t n) { return dsp.fill(pairs, 482, in, n, s.p, s.r, s.f, s.now); };
    assert(!fill(0) && !fill(241));
    assert(!dsp.fill(pairs, 1, in, 1, s.p, s.r, s.f, s.now));
    assert(!dsp.fill(nullptr, 2, in, 1, s.p, s.r, s.f, s.now));
    assert(pairs[0] == 123 && pairs[481] == 123);
    s.p.limit(25);
    for (uint32_t rate : {44100, 48000}) {
        s.f.rate = rate;
        const uint32_t size = rate / 200;
        const uint32_t fade = rate / 5;
        for (uint32_t j = 0; j < fade + size; j += size) {
            assert(fill(size));
            for (uint32_t i = 0; i < size; ++i) {
                const int16_t expected = -int32_t(8192 * std::min(j + i, fade) / fade);
                assert(pairs[2*i] == expected && pairs[2*i+1] == expected);
            }
        }
        assert(pairs[0] == -8192 && pairs[481] == 123);
    }
    s.f.session += uint64_t{1} << 32;  // Same low word must still restart the renderer fade.
    assert(fill(64) && pairs[0] == 0 && pairs[126] < 0);
    assert(!dsp.fill(pairs, 482, nullptr, 64, s.p, s.r, s.f, s.now));
    assert(std::all_of(pairs, pairs + 128, [](int16_t x) { return x == 0; }));
    assert(fill(64) && pairs[0] == 0);
    s.f.rate = 44100;
    assert(!fill(221) && pairs[440] == 0 && pairs[441] == 0);
    assert(fill(64) && pairs[0] == 0 && pairs[126] < 0);
    s.p.mute(true);
    assert(!fill(64) && pairs[126] == 0);
    s.p.mute(false);
    assert(s.update() == State::Playing && fill(64) && pairs[0] == 0);
    s.p.enable(false);
    assert(!fill(64) && pairs[126] == 0);
}

void lifecycle() {
    Stream s;
    assert(s.tx(64) == -1);
    expect("");
    s.start();
    auto resumed = [&] {
        const auto begin = sink.samples.size();
        assert(s.tx(64) == 2);
        expect("W");
        assert(sink.samples.size() == begin + 128 && sink.samples[begin] == 0 && sink.samples.back() > 0);
    };
    resumed();
    s.p.mute(true);
    assert(s.update() == State::Muted && !s.p.holdAwake(s.now, s.f));
    assert(s.tx(64) == 0);
    expect("SU");
    s.p.mute(false);
    assert(s.update() == State::Playing);
    s.start();
    resumed();
    s.f.connected = false;
    assert(s.update() == State::Reconnecting && s.tx() == 0);
    expect("SU");
    s.f.connected = true;
    s.f.refilled = false;
    assert(s.update() == State::Syncing && s.tx() == 0);
    s.f.refilled = true;
    assert(s.update() == State::Playing);
    s.start();
    resumed();
    s.f.session += uint64_t{1} << 32;  // Force a reconfigure on a high-word-only change.
    assert(s.tx(1) == -1);
    expect("SU");
    s.start();
    resumed();
    s.f.rate = 44100;
    assert(s.tx() == 1 && sink.rate == 44100);
    expect("SUIZP");
    resumed();
    s.stop();
    assert(s.tx(1) == 0 && !s.p.holdAwake(s.now, s.f));
    expect("");
}

void errors() {
    Stream s;
    for (auto fault : {Fault::Install, Fault::Zero, Fault::Pin}) {
        sink.fault = fault;
        assert(s.tx() == -1 && !sink.installed);
        expect(fault == Fault::Install ? "I" : fault == Fault::Zero ? "IZSU" : "IZPSU");
    }
    for (auto fault : {Fault::Write, Fault::Short}) {
        sink.fault = fault;
        s.start();
        const auto begin = sink.samples.size();
        assert(s.tx(64) == -1);
        expect("WSU");
        // A short write can leave a real prefix. We can only stop later submissions.
        assert(sink.samples.size() - begin == (fault == Fault::Short ? 126u : 0u));
        assert(!sink.installed && s.tx(1) == -1);
        expect("");
    }
    sink.fault = Fault::None;
    s.start();
    assert(s.tx(65) == -1);
    expect("SU");
    s.start();
    assert(panel_tx_probe(s.p, s.r, s.f, s.now, nullptr, 1) == -1);
    expect("SU");
    for (auto fault : {Fault::Stop, Fault::Uninstall}) {
        s.start();
        sink.fault = fault;
        s.p.enable(false);
        assert(s.tx() == -1 && sink.installed == (fault == Fault::Uninstall));
        expect("SU");
        sink.fault = Fault::None;
        assert(s.tx() == 0 && !sink.installed);
        expect(fault == Fault::Uninstall ? "SU" : "");
        s.p.enable(true);
        assert(s.update() == State::Playing);
    }
}

void reference(uint32_t rate, const char *file) {
    // Silent pre-roll allows the actual 200 ms Renderer fade to settle.
    Stream s;
    s.f.rate = rate;
    s.p.limit(10);
    s.start();
    const unsigned length = rate * 4;
    for (unsigned start = 0; start < length; start += 64) {
        const auto n = std::min(64u, length - start);
        s.f.confirmedMs = s.now = 100 + start * 1000 / rate;
        assert(s.update() == State::Playing);
        for (unsigned i = 0; i < n; ++i) {
            const unsigned segment = (start + i) / rate;
            const unsigned pos = (start + i) % rate;
            const unsigned hz = segment == 1 ? 880 : 660;
            const unsigned lead = rate / 4;
            const unsigned fade = rate / 100;
            const unsigned scale = pos < lead ? 0 : std::min({pos - lead, rate - 1 - pos, fade});
            const double radians = 2 * std::acos(-1.0) * hz * (double(pos) - lead) / rate;
            const auto sine = int16_t(std::lround(4096 * std::sin(radians) * scale / fade));
            const int16_t left = segment == 1 ? 0 : sine;
            const int16_t right = segment == 0 ? 0 : segment == 3 ? -sine : sine;
            s.block[i] = Renderer::mix(left, right);
        }
        assert(s.tx(n) == 2);
        expect("W");
    }
    s.stop();
    assert(sink.samples.size() == length * 2);
    std::ofstream pcm(file, std::ios::binary);
    for (int16_t sample : sink.samples) {
        pcm.put(char(uint16_t(sample) & 255));
        pcm.put(char(uint16_t(sample) >> 8));
    }
    pcm.close();
    assert(pcm.good());
}
}  // namespace

int main(int argc, char **argv) {
    assert(argc >= 2);
    const std::string scenario = argv[1];
    if (scenario == "policy") policy();
    else if (scenario == "gates") gates();
    else if (scenario == "renderer") renderer();
    else if (scenario == "lifecycle") lifecycle();
    else if (scenario == "errors") errors();
    else if (scenario == "reference" && argc == 4) reference(unsigned(std::stoul(argv[2])), argv[3]);
    else return 2;
    assert(!sink.installed);
}
