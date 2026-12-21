/* Standalone sizing probes. Define one or both AUDIO_*_BUILD in one TU.
 * No peripherals, allocation, locks or external callbacks. Caller owns the
 * typed, zero-initialized workspace. Each call is serialized by the host.
 * The queue here models a consumer stall, not concurrent ISR/task access. */
#ifndef BM83_AUDIO_SYNC_DSP_H
#define BM83_AUDIO_SYNC_DSP_H
#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

enum { AUDIO_MAX_DELAY = 7680, AUDIO_MAX_PACKET = 480, AUDIO_QUEUE = 4 };

#ifdef AUDIO_CONTROLLER_BUILD
typedef struct {
    uint32_t rate, delay, cursor, filled;
    uint32_t first, count, partial, dropped, high_water, skip;
    int32_t stereo[2 * AUDIO_MAX_DELAY];
    int16_t mono[AUDIO_QUEUE][AUDIO_MAX_PACKET];
} AudioController;

/* Set rate and delay in frames on a NEW workspace. Stereo words are
 * left-aligned, two's complement. Output has room for 2 * frames words.
 * Drop the new wireless block on saturation. Never modify a published slot. */
int audio_controller_probe(void *workspace, size_t bytes,
                           const int32_t *in, int32_t *out, size_t frames) {
    AudioController *s = (AudioController *)workspace;
    if (!s || bytes < sizeof(*s) || !in || !out || frames > AUDIO_MAX_PACKET ||
        (s->rate != 44100 && s->rate != 48000) ||
        s->delay < s->rate / 10 || s->delay > s->rate * 160 / 1000 ||
        s->cursor >= s->delay || s->filled > s->delay ||
        s->first >= AUDIO_QUEUE || s->count > AUDIO_QUEUE ||
        s->partial >= s->rate / 100) {
        return -1;
    }
    const uint32_t block = s->rate / 100;
    for (size_t n = 0; n < frames; ++n) {
        const int32_t l = in[2*n], r = in[2*n+1];
        int32_t *slot = s->stereo + 2*s->cursor;
        const int priming = s->filled < s->delay;
        out[2*n] = priming ? 0 : slot[0];
        out[2*n+1] = priming ? 0 : slot[1];
        if (priming) ++s->filled;
        slot[0] = l;
        slot[1] = r;
        if (++s->cursor == s->delay) s->cursor = 0;
        if (s->partial == 0) s->skip = (s->count == AUDIO_QUEUE);
        if (!s->skip && s->count < AUDIO_QUEUE) {
            const uint32_t idx = (s->first + s->count) % AUDIO_QUEUE;
            s->mono[idx][s->partial] = (int16_t)(((int64_t)l + r) / 131072);
        }
        if (++s->partial == block) {
            s->partial = 0;
            if (s->skip || s->count == AUDIO_QUEUE) ++s->dropped;
            else if (++s->count > s->high_water) s->high_water = s->count;
        }
    }
    return (int)frames;
}
#endif

#ifdef AUDIO_PANEL_BUILD
enum { AUDIO_ONE = 1 << 24 };
typedef struct {
    uint32_t rate, phase, step, gain_frames;
    int16_t previous;
    uint16_t primed;
} AudioPanel;

/* A positive panel frequency error requires a smaller source step.
 * 1..480 source samples per call, at most frames+1 stereo pairs out.
 * Reset state on discontinuity, first sample is the interpolation history.
 * Bounded linear interpolation is a timing prototype, not a hi-fi filter. */
int audio_panel_probe(void *workspace, size_t bytes, const int16_t *in,
                      int16_t *out, size_t frames) {
    AudioPanel *s = (AudioPanel *)workspace;
    if (!s || bytes < sizeof(*s) || !in || !out || !frames ||
        frames > AUDIO_MAX_PACKET || (s->rate != 44100 && s->rate != 48000) ||
        s->step < AUDIO_ONE - 10066 || s->step > AUDIO_ONE + 10066 ||
        s->phase >= AUDIO_ONE + 10066 || s->gain_frames > s->rate / 5) {
        return -1;
    }
    int pairs = 0;
    const uint32_t fade = s->rate / 5;
    for (size_t n = 0; n < frames; ++n) {
        const int32_t a = s->previous, b = in[n];
        s->previous = (int16_t)b;
        if (!s->primed) {
            s->primed = 1;
            continue;
        }
        while (s->phase < AUDIO_ONE) {
            const int32_t interpolated = a +
                (int32_t)(((int64_t)(b - a) * s->phase) / AUDIO_ONE);
            const int32_t v = interpolated * (int32_t)s->gain_frames / (int32_t)fade;
            if (s->gain_frames < fade) ++s->gain_frames;
            out[2*pairs] = out[2*pairs+1] = (int16_t)v;
            ++pairs;
            s->phase += s->step;
        }
        s->phase -= AUDIO_ONE;
    }
    return pairs;
}
#endif
#ifdef __cplusplus
}
#endif
#endif
