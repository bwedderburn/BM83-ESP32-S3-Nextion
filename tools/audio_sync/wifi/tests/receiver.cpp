// Linux test harness. Never opens an audio output. Input starts with 32 raw
// key bytes on stdin. No key or PCM files are created by this process.
#include "../panel/transport.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <thread>

namespace {
using namespace std::chrono;
using bwa::Receiver;

bool randomBytes(void* buf, size_t size) {
    return getrandom(buf, size, 0) == ssize_t(size);
}

// Synthetic harness for precise packet ordering and timeout tests. Requests
// carry <uint64 peer, uint32 milliseconds, uint16 length, datagram>. A zero
// length advances playout once. Only this test mode returns PCM over the pipe.
int scripted(const uint8_t* key) {
    Receiver rx;
    if (!rx.init(key, randomBytes)) return 1;
    uint64_t peer;
    uint32_t now;
    uint16_t n;
    uint8_t wire[Receiver::AudioSize + 1], ack[Receiver::ControlSize];
    int16_t samples[480];
    while (fread(&peer, sizeof(peer), 1, stdin)) {
        if (!fread(&now, sizeof(now), 1, stdin) || !fread(&n, sizeof(n), 1, stdin)
            || n > sizeof(wire) || fread(wire, 1, n, stdin) != n) return 2;
        if (!n) {
            rx.expire(now);
            rx.render(samples);
            fwrite(samples, sizeof(samples), 1, stdout);
        } else {
            n = uint16_t(rx.ingest(peer, now, wire, n, ack));
            fwrite(&n, sizeof(n), 1, stdout);
            fwrite(ack, 1, n, stdout);
        }
        fflush(stdout);
    }
    return ferror(stdin) ? 3 : 0;
}

int udp(const uint8_t* key, unsigned seconds) {
    if (!seconds || seconds > 60) return 1;
    bwa::Transport rx;
    if (!rx.begin(key)) return 2;
    puts("loopback ready");
    fflush(stdout);
    int peak = 0, active = 0, nonzero = 0;
    int16_t mono[480];
    auto next = steady_clock::now();
    for (unsigned frame = 0; frame < seconds * 100; ++frame) {
        rx.poll();
        rx.render(mono);
        active += rx.playing();
        bool any = false;
        for (auto sample : mono) {
            peak = std::max(peak, std::abs(int(sample)));
            any |= sample != 0;
        }
        nonzero += any;
        next += milliseconds(10);
        do {
            rx.poll();
            std::this_thread::sleep_for(milliseconds(1));
        } while (steady_clock::now() < next);
    }
    rx.end();
    printf("{\"host_only\":true,\"rendering_blocks\":%d,\"nonzero_blocks\":%d,"
           "\"peak\":%d,\"worker_bytes\":%zu}\n", active, nonzero, peak, sizeof(rx));
    return 0;
}
} // namespace

int main(int argc, char** argv) {
    uint8_t key[32];
    if (fread(key, 1, sizeof(key), stdin) != sizeof(key)) return 1;
    if (argc == 2 && !strcmp(argv[1], "--script")) return scripted(key);
    if (argc == 3 && !strcmp(argv[1], "--udp")) return udp(key, unsigned(atoi(argv[2])));
    return 1;
}
