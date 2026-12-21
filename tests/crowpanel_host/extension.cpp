// Single-threaded host witness from the stereo ring to duplicate panel slots.
// Keep the Phase 2 interpolator at full gain. Only the Phase 4 renderer ramps up.
#include "panel_speaker.h"
#include <algorithm>
extern "C" {
#include "../../tools/audio_sync/test_bridge.c"
}

extern "C" int output_block(uint64_t session, uint32_t rate, uint32_t now, uint32_t sent,
                            const int16_t *samples, int16_t *out, bool ending) {
    static speaker::Renderer dsp;
    static speaker::Policy policy;
    static const speaker::Route route{true, true, true, true, true, true};
    const speaker::Feed f{true, true, true, true, samples != nullptr, session, sent, rate};
    policy.enable(true);
    policy.update(now, route, f);
    if (!samples) {
        dsp.clear();
        return 0;
    }
    if (!speaker::supported(rate) || panel_state.rate != rate) return -1;
    // Aligned nominal-rate block. The last value is never interpolated with
    // its successor at unity, so edge-extend rather than reading past a gap.
    const unsigned n = rate / 100;
    panel_state.gain_frames = rate / 5;
    panel_state.primed = 1;
    panel_state.previous = samples[0];
    int16_t lookahead[AUDIO_MAX_PACKET], pairs[2 * (AUDIO_MAX_PACKET + 1)];
    std::copy(samples + 1, samples + n, lookahead);
    lookahead[n - 1] = samples[n - 1];
    if (panel_block(lookahead, pairs, n) != int(n)) return -2;
    for (unsigned i = 0; i < n; ++i) {
        if (pairs[2*i] != pairs[2*i+1]) return -3;
        lookahead[i] = pairs[2*i];
    }
    for (unsigned i = 0; i < n; i += 64) {
        const unsigned count = std::min(64u, n - i);
        if (!dsp.fill(out + 2*i, 2*(n-i), lookahead + i, count, policy, route, f, now))
            return -4;
    }
    // This harness models pre-fade from a known hole. DMA is not simulated.
    if (ending) {
        for (unsigned i = 0; i < n; ++i) {
            const int32_t scaled = int32_t(out[2*i]) * int32_t(n - i - 1);
            out[2*i] = out[2*i+1] = int16_t(scaled / int32_t(n-1));
        }
    }
    return int(n);
}
