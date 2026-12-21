// Stages A/B only. Serialized caller owns authentication, session, freshness
// and mute. Reset on session or delay changes and after a stopped output clock.
// All time here is in 480-sample packets at 48 kHz, not an absolute timebase.
#pragma once
#include <stdint.h>
#include <string.h>
#ifdef ESP_PLATFORM
#include <esp_heap_caps.h>
#else
#include <new>
#endif

namespace bwa {

class Playout {
    // Bit i tags head_ + i. The circular PCM index also wraps at 2^32.
    enum : uint32_t { Frames = 480, Slots = 32, One = 1u << 20, Packet = Frames * One,
                      FadeIn = 9600, FadeOut = 240 };
    typedef int16_t Block[Frames];
    Block* pcm_;
    uint32_t head_, mask_, phase_, gain_, underruns_;
    int32_t average_;
    uint16_t target_, quiet_;
    bool running_, sealed_;

    uint32_t span() const {
        uint32_t n = 0;
        for (uint32_t m = mask_; m; m >>= 1) ++n;
        return n;
    }

    void retire(uint32_t n) {
        head_ += n;
        mask_ = n >= Slots ? 0 : mask_ >> n;
        sealed_ = true;
    }

    bool ready() {
        // Use the newest complete run. An old disconnected prefix must not
        // be replayed when a gap ends or the sender advances during refill.
        const uint32_t width = span();
        if (width >= target_ && (mask_ >> (width - target_)) == ((uint32_t(1) << target_) - 1)) {
            retire(width - target_);
            return true;
        }
        if (mask_ && ++quiet_ > target_) retire(width);
        return false;
    }

    uint32_t step() {
        // Smoothed queue error at block entry. Around 1.28 s time constant,
        // ~2 ppm per excess sample, clamped to +/-488 ppm. This only follows
        // slow rate error. Do not use the occupancy as a speaker sync clock.
        const int32_t error = (int32_t(span()) - target_) * 480 - int32_t(phase_ / One);
        average_ += (error * 256 - average_) / 128;
        const int32_t correction = average_ / 128;
        return uint32_t(int32_t(One) + (correction > 512 ? 512 : correction < -512 ? -512 : correction));
    }

public:
    Playout() {
#ifdef ESP_PLATFORM
        pcm_ = static_cast<Block*>(heap_caps_malloc(sizeof(Block) * Slots, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
#else
        pcm_ = new (std::nothrow) Block[Slots];
#endif
        reset();
    }
    ~Playout() {
#ifdef ESP_PLATFORM
        heap_caps_free(pcm_);
#else
        delete[] pcm_;
#endif
    }
    Playout(const Playout&) = delete;
    Playout& operator=(const Playout&) = delete;
    bool valid() const { return pcm_ != nullptr; }

    void reset() {
        // The mask makes old PCM inaccessible without a 30 KiB clear.
        head_ = mask_ = phase_ = gain_ = underruns_ = 0;
        average_ = target_ = quiet_ = 0;
        running_ = sealed_ = false;
    }

    bool push(uint32_t seq, const int16_t* mono, uint16_t delay_ms) {
        if (!valid() || !mono || delay_ms < 40 || delay_ms > 250 || delay_ms % 10) return false;
        if (!target_) {
            head_ = seq;
            target_ = delay_ms / 10;
        } else if (target_ != delay_ms / 10) return false;
        uint32_t delta = seq - head_;
        if (delta >= 0x80000000u) {
            // Permit initial reordering only before any audio is retired.
            const uint32_t back = head_ - seq;
            if (sealed_ || back >= Slots || (mask_ >> (Slots - back))) return false;
            mask_ <<= back;
            head_ = seq;
            delta = 0;
        } else if (delta >= Slots) {
            // Never overwrite an active sample. Let queued audio fade before
            // accepting a far-forward jump into a new refill window.
            if (running_) return false;
            retire(delta - (Slots - 1));
            delta = Slots - 1;
        }
        const uint32_t bit = uint32_t(1) << delta;
        if (mask_ & bit) return false;
        memcpy(pcm_[seq % Slots], mono, sizeof(pcm_[0]));
        mask_ |= bit;
        quiet_ = 0;
        return true;
    }

    void render(int16_t* mono) {
        if (!mono) return;
        memset(mono, 0, sizeof(pcm_[0]));
        if (!running_) {
            if (!target_ || !ready()) return;
            running_ = true;
        }
        const uint32_t advance = step();
        uint32_t contiguous = 0;
        for (uint32_t m = mask_; m & 1; m >>= 1) ++contiguous;
        for (uint32_t i = 0; i < Frames; ++i) {
            const uint32_t index = phase_ / One;
            const uint32_t left = contiguous * Frames - index;
            const int16_t* src = pcm_[head_ % Slots];
            const int32_t a = src[index];
            const int32_t b = index + 1 < Frames ? src[index + 1] :
                              contiguous > 1 ? pcm_[(head_ + 1) % Slots][0] : a;
            // Q15 interpolation weights sum to 32768. All products and sums
            // fit int32_t, including opposite full-scale samples.
            const int32_t f = int32_t((phase_ % One) >> 5);
            const int32_t sample = (a * (32768 - f) + b * f) / 32768;
            // 200 ms up, last 5 ms down to zero before a known hole.
            // A late continuation ramps up from the reduced gain too.
            if (left <= FadeOut) {
                const uint32_t ceiling = (left - 1) * (FadeIn / FadeOut);
                if (gain_ > ceiling) gain_ = ceiling;
            }
#if BWA_V3_SHARED
            // The shared-pin build applies its own bounded, variable speaker gain.
            mono[i] = int16_t(sample * int32_t(gain_) / int32_t(FadeIn));
#else
            mono[i] = int16_t(sample * int32_t(gain_) / (16 * int32_t(FadeIn)));
#endif
            if (gain_ < FadeIn) ++gain_;
            phase_ += advance;
            if (phase_ >= Packet) {
                phase_ -= Packet;
                retire(1);
                if (!--contiguous) {
                    running_ = false;
                    ++underruns_;
                    average_ = 0;
                    phase_ = gain_ = quiet_ = 0;
                    break;
                }
            }
        }
    }

    bool playing() const { return running_; }
    uint16_t depth() const {
        uint16_t n = 0;
        for (uint32_t m = mask_; m; m &= m - 1) ++n;
        return n;
    }
    uint32_t underruns() const { return underruns_; }
};

}  // namespace bwa
