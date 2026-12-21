/* Host test and sizing witness. No hardware headers or peripherals. */
#define AUDIO_CONTROLLER_BUILD
#define AUDIO_PANEL_BUILD
#include "dsp.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int32_t sample(uint32_t n, int channel, unsigned bits) {
    uint32_t word = n * 2654435761u + (channel ? 0x146A239Eu : 0xEC92B783u);
    if (n < 2) word = n ? 0x80000000u : 0x7fffffffu;
    return (int32_t)(word & (UINT32_MAX << (32 - bits)));
}

static unsigned stereo(uint32_t rate, unsigned ms, unsigned bits) {
    AudioController s;
    memset(&s, 0, sizeof s);
    s.rate = rate;
    s.delay = rate * ms / 1000;
    int32_t input[960], output[960];
    const unsigned count = rate + 77;
    unsigned total = 0;
    /* Deliberately never consume a wireless packet. Drain with valid silent
     * frames. This is an explicit clock-tail assumption for the test. */
    while (total < count + s.delay) {
        unsigned batch = 1 + (total * 17 + 57) % AUDIO_MAX_PACKET;
        if (total + batch > count + s.delay) batch = count + s.delay - total;
        for (unsigned j = 0; j < 2 * batch; ++j) {
            uint32_t idx = total + j / 2;
            input[j] = idx < count ? sample(idx, j % 2, bits) : 0;
        }
        assert(audio_controller_probe(&s, sizeof s, input, output, batch) == (int)batch);
        for (unsigned j = 0; j < 2 * batch; ++j) {
            uint32_t idx = total + j / 2;
            int32_t expected = idx < s.delay ? 0 : sample(idx - s.delay, j % 2, bits);
            assert(expected == output[j]);
        }
        total += batch;
    }
    assert(s.filled == s.delay && s.high_water == AUDIO_QUEUE);
    assert(s.dropped == total / (rate / 100) - AUDIO_QUEUE);
    for (unsigned i = 0; i < rate / 100; ++i) {
        int64_t sum = (int64_t)sample(i, 0, bits) + sample(i, 1, bits);
        assert(s.mono[0][i] == sum / 131072);
    }
    return count;
}

static void stalled_consumer(void) {
    AudioController s;
    memset(&s, 0, sizeof s);
    int32_t in[960] = {0}, out[960];
    s.rate = 48000;
    s.delay = 5760;
    assert(audio_controller_probe(&s, sizeof s - 1, in, out, 1) == -1);
    assert(audio_controller_probe(&s, sizeof s, in, out, 481) == -1);
    for (int i = 0; i < AUDIO_QUEUE; ++i)
        assert(audio_controller_probe(&s, sizeof s, in, out, 480) == 480);
    assert(audio_controller_probe(&s, sizeof s, in, out, 1) == 1);
    s.first = 1;
    --s.count;
    assert(audio_controller_probe(&s, sizeof s, in, out, 479) == 479);
    assert(s.count == 3 && s.dropped == 1);
    for (int i = 0; i < 960; ++i) in[i] = i % 2 ? -65536 : 327680;
    assert(audio_controller_probe(&s, sizeof s, in, out, 480) == 480);
    assert(s.count == 4 && s.dropped == 1);
    for (int i = 0; i < 480; ++i) assert(s.mono[0][i] == 2);
}

static void panel(unsigned rate, int step) {
    AudioPanel s;
    memset(&s, 0, sizeof s);
    int16_t in[480] = {0}, out[964];
    s.rate = rate;
    s.step = AUDIO_ONE + step;
    const unsigned block = rate / 100;
    assert(audio_panel_probe(&s, sizeof s - 1, in, out, 1) == -1);
    uint64_t frames = 0;
    for (unsigned b = 0; b < 1000; ++b) {
        for (unsigned i = 0; i < block; ++i)
            in[i] = ((i + b*block) & 1) ? INT16_MAX : INT16_MIN;
        out[2*(block+1)] = 1234;
        int n = audio_panel_probe(&s, sizeof s, in, out, block);
        assert(n > 0 && n <= (int)block + 1 && out[2*(block+1)] == 1234);
        for (int i = 0; i < n; ++i, ++frames) {
            uint64_t phase = frames * s.step;
            int a = ((phase / AUDIO_ONE) & 1) ? INT16_MAX : INT16_MIN;
            int delta = a < 0 ? 65535 : -65535;
            int v = a + (int)((int64_t)delta * (int)(phase % AUDIO_ONE) / AUDIO_ONE);
            if (frames < rate / 5) v = v * (int)frames / (int)(rate / 5);
            assert(out[2*i] == v && out[2*i+1] == v);
        }
        uint64_t span = ((uint64_t)(b+1) * block - 1) * AUDIO_ONE;
        assert(frames == (span + s.step - 1) / s.step);
    }
    assert(s.gain_frames == rate / 5);
}

int main(void) {
    unsigned checked = 0;
    const unsigned rates[] = {44100, 48000};
    const int steps[] = {-10066, -1678, -839, 0, 839, 1678, 10066};
    for (int i = 0; i < 2; ++i) {
        for (unsigned ms = 100; ms <= 160; ms += 10)
            for (unsigned bits = 16; bits <= 32; bits += 8)
                checked += stereo(rates[i], ms, bits);
        for (int j = 0; j < 7; ++j) panel(rates[i], steps[j]);
    }
    stalled_consumer();
    printf("%u stereo frames, 42 delay cases, 14 resampler cases. "
           "Workspaces %zu and %zu bytes.\n",
           checked, sizeof(AudioController), sizeof(AudioPanel));
    return 0;
}
