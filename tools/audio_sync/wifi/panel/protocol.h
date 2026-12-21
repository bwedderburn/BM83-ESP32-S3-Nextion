#pragma once

#include <stdint.h>
#include <string.h>
#include <mbedtls/gcm.h>
#include "playout.h"

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error BWA1 PCM and header require a little-endian host
#endif

namespace bwa {

// Same framing, tag validation and session code on the panel and Linux bench.
// Raw PCM is only accepted after a probe/response for the current receiver epoch.
class Receiver {
    enum : uint8_t { Probe = 1, Status = 2, Audio = 3, Stop = 4 };
    struct Header {
        uint64_t session, epoch;
        uint32_t seq, underruns;
        uint16_t delay, depth;
        uint8_t kind, playing;
        uint16_t reserved;
    };
    struct Body {
        Header h;
        int16_t mono[480];
    };
    static_assert(sizeof(Header) == 32 && sizeof(Body) == 992, "BWA1 packing");

public:
    static constexpr size_t ControlSize = 64;
    static constexpr size_t AudioSize = 1024;
    using Random = bool (*)(void*, size_t);

    Receiver() { mbedtls_gcm_init(&gcm_); }
    Receiver(const Receiver&) = delete;
    Receiver& operator=(const Receiver&) = delete;
    ~Receiver() { mbedtls_gcm_free(&gcm_); }

    bool init(const uint8_t* key, Random rng) {
        clear();
        rng_ = rng;
        ready_ = playout_.valid() && key && rng &&
            mbedtls_gcm_setkey(&gcm_, MBEDTLS_CIPHER_ID_AES, key, 256) == 0;
        return ready_;
    }

    void clear() {
        owner_ = epoch_ = session_ = seen_ = 0;
        playout_.reset();
    }

    void expire(uint32_t now) {
        // Probes cannot prolong a stalled data session. Never drain an old
        // queue after a capture stall or a scheduling pause.
        if (owner_ && now - last_ >= (seen_ ? 350u : 800u)) clear();
    }

    // peer is IPv4 and UDP port, now is monotonic milliseconds. A positive
    // result is a status packet to return to that same peer.
    size_t ingest(uint64_t peer, uint32_t now, const uint8_t* wire, size_t size,
                  uint8_t* reply) {
        expire(now);
        if (!ready_ || !peer || (owner_ && peer != owner_) ||
            (size != ControlSize && size != AudioSize) || memcmp(wire, "BWA1", 4))
            return 0;
        if (mbedtls_gcm_auth_decrypt(&gcm_, size - 32, wire + 4, 12, wire, 4,
                wire + size - 16, 16, wire + 16, reinterpret_cast<uint8_t*>(&body_)))
            return 0;
        const Header& h = body_.h;
        if (!h.session || (owner_ && h.session != session_) || h.reserved ||
            h.playing || h.underruns || h.depth || h.delay < 40 || h.delay > 250 ||
            h.delay % 10 || (owner_ && h.delay != delay_))
            return 0;
        if (h.kind == Probe && size == ControlSize && !h.epoch) {
            if (!owner_) {
                if (!rng_(&epoch_, sizeof(epoch_)) || !epoch_) return 0;
                owner_ = peer;
                session_ = h.session;
                last_ = now;
                delay_ = h.delay;
            }
            return status(reply, h.seq);
        }
        if (!owner_ || h.epoch != epoch_) return 0;
        if (h.kind == Stop && size == ControlSize) {
            clear();
        } else if (h.kind == Audio && size == AudioSize && fresh(h.seq)) {
            if (playout_.push(h.seq, body_.mono, delay_)) last_ = now;
        }
        return 0;
    }

    void render(int16_t* mono) { playout_.render(mono); }
    bool playing() const { return playout_.playing(); }

private:
    bool fresh(uint32_t seq) {
        // Session lifetime is capped by the sender before sequence wrap.
        if (!seen_ || seq > high_) {
            const uint32_t gap = seq - high_;
            seen_ = (gap >= 64 ? 0 : seen_ << gap) | 1;
            high_ = seq;
            return true;
        }
        const uint32_t back = high_ - seq;
        if (back >= 64 || (seen_ & (uint64_t(1) << back))) return false;
        seen_ |= uint64_t(1) << back;
        return true;
    }

    size_t status(uint8_t* out, uint32_t seq) {
        Header response = {session_, epoch_, seq, playout_.underruns(), delay_,
                           playout_.depth(), Status, uint8_t(playing()), 0};
        memcpy(out, "BWA1", 4);
        if (!rng_(out + 4, 12)) return 0;
        if (mbedtls_gcm_crypt_and_tag(&gcm_, MBEDTLS_GCM_ENCRYPT, sizeof(Header),
                out + 4, 12, out, 4, reinterpret_cast<uint8_t*>(&response),
                out + 16, 16, out + 48)) return 0;
        return ControlSize;
    }

    Playout playout_;
    mbedtls_gcm_context gcm_;
    Random rng_ = nullptr;
    Body body_;
    uint64_t owner_ = 0, session_ = 0, epoch_ = 0, seen_ = 0;
    uint32_t high_ = 0, last_ = 0;
    uint16_t delay_ = 0;
    bool ready_ = false;
};

} // namespace bwa
