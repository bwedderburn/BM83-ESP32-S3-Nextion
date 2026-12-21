#pragma once
#include <stdint.h>

namespace panel_speaker {
// V3 cannot detect USB power or cell presence. The user confirms USB-C
// power for this session, with or without a battery. Once selected, the
// shared pad stays unavailable for gauge readings until the next boot.
class PowerChoice {
public:
    bool monitoring() const { return monitoring_; }
    bool listening_allowed() const { return usb_; }
    bool can_select_cell() const { return !monitoring_ && !used_usb_; }
    void confirm_cell() { if (can_select_cell()) monitoring_ = true; }
    void confirm_usb_power() { if (!monitoring_) usb_ = used_usb_ = true; }
    void stop() { usb_ = false; }
private:
    bool monitoring_ = false, usb_ = false, used_usb_ = false;
};

// The sender does not raise blocks at or below this floor.
inline bool audible_sample(int16_t v) { return v < -32 || v > 32; }

// On the test panel, both clock outputs low produced 0.61 times the
// high-impedance reading before I2S. After I2S the ratio was nearly 1.
// This is a rejection test for changed loading, never a voltage correction.
inline bool normal_loading(float low, float released) {
    return released >= 2.50f && released <= 4.22f &&
           low > 0.55f * released && low < 0.68f * released;
}

class Gauge {
public:
    static constexpr uint32_t FreshMs = 1450;
    void clear() { count_ = 0; live_ = false; }
    bool fresh(uint32_t now) const { return live_ && now - last_ < FreshMs; }
    bool sample(uint32_t now, int pct, float v) {
        if (pct < 0 || pct > 100 || !(v >= 2.50f && v <= 4.22f)) {
            clear();
            return false;
        }
        if (count_ && (now - last_ >= FreshMs || v < low_ - 0.060f || v > high_ + 0.060f))
            clear();
        if (!count_) low_ = high_ = v;
        if (v < low_) low_ = v;
        if (v > high_) high_ = v;
        if (high_ - low_ > 0.060f) {
            clear();
            low_ = high_ = v;
        }
        // Do not count repeated sleep-preparation polls in the same UI tick.
        if (!count_ || now - last_ >= 350) {
            last_ = now;
            if (count_ < 3) ++count_;
        }
        live_ = count_ == 3;
        if (live_) low_ = high_ = v;
        return live_;
    }
private:
    uint32_t last_ = 0;
    int count_ = 0;
    float low_ = 0, high_ = 0;
    bool live_ = false;
};

// Smooth gain changes over one 10 ms block. Keep the local speaker bounded
// even when a paired peer sends full-scale PCM. Zero is a true local mute.
class Level {
public:
    void scale(int16_t *mono, unsigned percent) {
        if (percent > 100) percent = 100;
        const int32_t target = int32_t(percent * percent);
        for (int i = 0; i < 480; ++i) {
            const int32_t gain = prior_ + (target - prior_) * (i + 1) / 480;
            int32_t x = int32_t(mono[i]) * gain / 10000;
            mono[i] = int16_t(x > 10000 ? 10000 : x < -10000 ? -10000 : x);
        }
        prior_ = target;
    }
private:
    int32_t prior_ = 0;
};
} // namespace panel_speaker
