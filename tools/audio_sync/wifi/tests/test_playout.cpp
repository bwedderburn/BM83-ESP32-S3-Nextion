// Portable C++11 host checks. Use --soak for the 30 minute simulated clocks.
#include "../panel/playout.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <type_traits>

using bwa::Playout;
static_assert(sizeof(Playout) + 32 * 480 * sizeof(int16_t) <= 32 * 1024, "receiver working set");
static_assert(!std::is_copy_constructible<Playout>::value && !std::is_copy_assignable<Playout>::value, "owned PCM");
static const unsigned N = 480;
static int16_t src[N], out[N];

static void constant(int16_t value) {
    for (unsigned i = 0; i < N; ++i) src[i] = value;
}

static void silence(Playout& p) {
    memset(out, 1, sizeof out);
    p.render(out);
    for (unsigned i = 0; i < N; ++i) assert(out[i] == 0);
}

static void startup() {
    Playout p;
    assert(p.valid());
    constant(-32768);
    for (unsigned delay = 0; delay <= 260; ++delay) {
        p.reset();
        assert(!p.push(0, nullptr, uint16_t(delay)));
        const bool legal = delay >= 40 && delay <= 250 && delay % 10 == 0;
        assert(p.push(0, src, uint16_t(delay)) == legal);
        assert(p.depth() == unsigned(legal));
        if (!legal) continue;
        assert(!p.push(0, src, uint16_t(delay)));
        assert(!p.push(1, src, delay == 40 ? 50 : 40));
        for (unsigned seq = 1; seq < delay / 10; ++seq) {
            silence(p);
            assert(!p.playing() && p.depth() == seq);
            assert(p.push(seq, src, uint16_t(delay)));
        }
        int16_t previous = 0;
        for (unsigned t = 0; t < 25; ++t) {
            p.render(out);
            assert(p.playing() && p.underruns() == 0 && p.depth() == delay / 10 - 1);
            for (unsigned j = 0; j < N; ++j) {
                assert(out[j] <= previous && previous - out[j] <= 1 && out[j] >= -2048);
                if (t == 0 && j == 0) assert(!out[j]);
                previous = out[j];
            }
            assert(!p.push(t, src, uint16_t(delay)));
            assert(p.push(t + delay / 10, src, uint16_t(delay)));
        }
        assert(previous == -2048);
    }
    p.reset();
    silence(p);
    assert(!p.playing() && !p.depth() && !p.underruns());
}

static void fill_code(uint32_t seq) {
    for (unsigned i = 0; i < N; ++i) src[i] = int16_t(int((seq * N + i) & 65535u) - 32768);
}

static void reorder() {
    Playout p;
    const uint32_t base = UINT32_MAX - 26;
    // Reorder the very first packets and continue across sequence wrap.
    const uint32_t order[] = {2, 0, 3, 1};
    for (uint32_t n : order) {
        fill_code(base + n);
        assert(p.push(base + n, src, 40));
        constant(0);  // caller owns the packet buffer, duplicates must never overwrite
        assert(!p.push(base + n, src, 40));
    }
    for (uint32_t tick = 0; tick < 120; ++tick) {
        p.render(out);
        fill_code(base + tick);
        for (unsigned i = 0; i < N; ++i) {
            const int gain = tick >= 20 ? 9600 : int(tick * N + i);
            assert(out[i] == int(src[i]) * gain / (16 * 9600));
        }
        assert(!p.push(base + tick, src, 40));
        assert(!p.push(base + tick - 50, src, 40));
        fill_code(base + tick + 4);
        assert(p.push(base + tick + 4, src, 40));
    }
    assert(p.playing() && !p.underruns());
}

static void loss(unsigned missing) {
    Playout p;
    constant(32767);
    int previous = 0;
    unsigned silent = 0, largest = 0, resume = 0;
    for (unsigned t = 0; t < 120 + missing; ++t) {
        if (t < 40 || t >= 40 + missing) assert(p.push(t, src, 120));
        p.render(out);
        if (p.underruns() && !p.playing()) ++silent;
        if (p.underruns() && p.playing() && !resume) resume = t;
        for (int sample : out) {
            assert(sample >= 0 && sample <= 2047);
            const unsigned step = unsigned(sample >= previous ? sample - previous : previous - sample);
            if (step > largest) largest = step;
            previous = sample;
        }
    }
    assert(p.underruns() == 1 && p.playing() && previous == 2047);
    assert(largest <= 10 && silent && resume >= 40 + missing + 11);
    printf("missing=%u, refill ticks=%u, peak step=%u\n", missing, resume - (40 + missing) + 1, largest);
    p.reset();
    silence(p);
    assert(p.underruns() == 0);
}

static void stale_and_jumps() {
    Playout p;
    constant(16000);
    assert(p.push(0, src, 40));
    for (unsigned t = 0; t < 6; ++t) silence(p);
    assert(!p.depth() && !p.push(0, src, 40));
    for (unsigned t = 0; t < 100; ++t) {
        assert(p.push(1000 + t, src, 40));
        assert(p.depth() <= 32);
    }
    p.render(out);
    assert(p.playing() && p.depth() == 3);
    assert(!p.push(20000, src, 40));
    assert(!p.push(1095, src, 40));
    for (unsigned t = 0; t < 5; ++t) p.render(out);
    assert(!p.playing() && !p.depth() && p.underruns() == 1);
    for (uint32_t seq = 20000; seq < 20004; ++seq) assert(p.push(seq, src, 40));
    p.render(out);
    assert(p.playing() && out[0] == 0 && out[N - 1] > 0);
}

static void drift(int ppm, uint16_t delay, uint32_t seconds) {
    Playout p;
    const uint32_t target = delay / 10;
    uint32_t sent = 0, low = 32, high = 0;
    constant(16000);
    for (uint32_t t = 0; t < seconds * 100; ++t) {
        // Independent sender clock and occasional one-block arrival jitter.
        const uint64_t ticks = uint64_t(t) * uint32_t(1000000 + ppm);
        const uint32_t due = target + uint32_t(ticks / 1000000) - (t % 17 == 3 ? 1u : 0u);
        while (sent < due) {
            assert(p.push(sent, src, delay));
            ++sent;
        }
        const uint32_t d = p.depth();
        if (d < low) low = d;
        if (d > high) high = d;
        p.render(out);
        assert(p.playing() && p.underruns() == 0);
        for (int sample : out) {
            assert(sample >= 0 && sample <= 1000);
            if (t >= 20) assert(sample == 1000);
        }
    }
    printf("%us %+d ppm %ums: depth=%u..%u, underruns=%u\n",
           seconds, ppm, unsigned(delay), low, high, unsigned(p.underruns()));
    assert(low + 2 >= target && high <= target + 2);
}

int main(int argc, char** argv) {
    const uint32_t seconds = argc == 2 && !strcmp(argv[1], "--soak") ? 1800 : 240;
    printf("Playout=%zu bytes plus 30720 bytes PCM\n", sizeof(Playout));
    startup();
    reorder();
    loss(1);
    loss(3);
    loss(500);
    stale_and_jumps();
    const uint16_t delays[] = {40, 120, 250};
    for (uint16_t d : delays) {
        drift(100, d, seconds);
        drift(-100, d, seconds);
    }
}
