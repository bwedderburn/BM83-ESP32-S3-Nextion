#pragma once
#include <stdint.h>
#include <atomic>

namespace panel_speaker {
// A single state machine makes withdrawal and the UI offer mutually exclusive.
// The ADC owner must first blank the display. Only the worker can acknowledge
// completed GPIO release. A failed shutdown cannot grant the ADC again.
class PadControl {
    enum class Phase : uint8_t { Adc, Wanted, Offered, Audio, Stopping, Released, Unsafe };
    std::atomic<Phase> phase_{Phase::Adc};
    bool move(Phase from, Phase to) { return phase_.compare_exchange_strong(from, to); }
public:
    bool adc_owned() const {
        const auto p = phase_.load();
        return p == Phase::Adc || p == Phase::Wanted;
    }
    bool wants() const { return phase_.load() == Phase::Wanted; }
    bool grant() { return move(Phase::Wanted, Phase::Offered); }
    bool claim(bool signal) {
        if (!signal) { revoke(); return false; }
        if (move(Phase::Adc, Phase::Wanted)) return false;
        return move(Phase::Offered, Phase::Audio);
    }
    void revoke() {
        if (move(Phase::Wanted, Phase::Adc)) return;
        if (move(Phase::Offered, Phase::Released)) return;
        move(Phase::Audio, Phase::Stopping);
    }
    bool streaming() const { return phase_.load() == Phase::Audio; }
    bool stopping() const { return phase_.load() == Phase::Stopping; }
    bool unsafe() const { return phase_.load() == Phase::Unsafe; }
    void finish(bool ok) { move(Phase::Stopping, ok ? Phase::Released : Phase::Unsafe); }
    bool take_release() { return move(Phase::Released, Phase::Adc); }
};

// A long scheduling gap outlasts the DMA buffer. Rejoin at live audio
// instead of playing an old queue and preserving the offset.
inline bool render_stalled(uint32_t now, uint32_t last) { return now - last >= 40; }

enum class State : uint8_t { Off, Waiting, Playing, Fault };
struct Status {
    State state;
    bool needs_pad;
    bool stopped;
};
Status tick(bool request, uint32_t network, unsigned volume);
bool offer();
void revoke();
bool take_release();
bool adc_owned();
} // namespace panel_speaker
