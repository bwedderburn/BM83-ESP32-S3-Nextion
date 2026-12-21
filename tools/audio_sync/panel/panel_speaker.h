// Offline experiment. No I/O or background tasks. One serialized owner.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace speaker {

constexpr unsigned MaxLevel = 25;
constexpr uint32_t GraceMs = 30000;
constexpr uint32_t LeaseMs = 40;
constexpr uint32_t LeadMs = 5;

enum class State : uint8_t { Off, Blocked, Waiting, Syncing, Direct, Playing, Muted, Reconnecting };

inline const char *name(State state) {
    switch (state) {
    case State::Off: return "Off";
    case State::Blocked: return "Hardware check required";
    case State::Waiting: return "Waiting for audio";
    case State::Syncing: return "Syncing";
    case State::Direct: return "Main audio direct";
    case State::Playing: return "Playing";
    case State::Muted: return "Muted";
    case State::Reconnecting: return "Reconnecting";
    }
    return "Unavailable";
}

// Defaults deliberately block even a requested On. These must come from a
// reviewed board profile, never from the network or a touchscreen button.
struct Route {
    bool v3 = false, r4Separated = false, gpio38Free = false;
    bool batteryVerified = false, ampVerified = false, bypassVerified = false;
    bool verified() const {
        return v3 && r4Separated && gpio38Free && batteryVerified && ampVerified && bypassVerified;
    }
};

// Inputs are snapshots from a trusted receiver in the converted local timebase.
// Refill is true only for current, contiguous samples after a discontinuity.
struct Feed {
    bool allowed = false, connected = false, delayed = false;
    bool locked = false, refilled = false;
    uint64_t session = 0;
    uint32_t confirmedMs = 0, rate = 0;
};

inline bool supported(uint32_t hz) { return hz == 44100 || hz == 48000; }

inline bool authorized(const Feed &f, uint32_t now, unsigned spanMs) {
    return f.allowed && f.connected && f.delayed && f.session && f.locked && f.refilled &&
           supported(f.rate) && spanMs < LeaseMs && now - f.confirmedMs < LeaseMs - spanMs;
}

class Policy {
    bool enabled_ = false, muted_ = false, played_ = false;
    unsigned level_ = 10;
    uint32_t lastAudio_ = 0;
    State state_ = State::Off;
public:
    void enable(bool on) {
        if (on == enabled_) return;
        enabled_ = on;
        muted_ = played_ = false;
        state_ = on ? State::Waiting : State::Off;
    }
    void mute(bool flag) {
        muted_ = enabled_ && flag;
        if (muted_) state_ = State::Muted;
    }
    void limit(int amount) {
        level_ = amount < 5 ? 5u : amount > int(MaxLevel) ? MaxLevel : unsigned(amount);
    }
    bool enabled() const { return enabled_; }
    bool muted() const { return muted_; }
    unsigned level() const { return level_; }
    State state() const { return state_; }
    State update(uint32_t now, const Route &r, const Feed &f) {
        if (!enabled_) state_ = State::Off;
        else if (!r.verified()) state_ = State::Blocked;
        else if (muted_) state_ = State::Muted;
        else if (!f.allowed || !f.connected || !f.session || now - f.confirmedMs >= LeaseMs)
            state_ = played_ ? State::Reconnecting : State::Waiting;
        else if (!f.delayed) state_ = State::Direct;
        else if (!authorized(f, now, LeadMs + 5)) state_ = State::Syncing;
        else {
            state_ = State::Playing;
            lastAudio_ = now;
            played_ = true;
        }
        return state_;
    }
    bool holdAwake(uint32_t now, const Feed &f) const {
        if (!enabled_ || !f.allowed || muted_ || !played_) return false;
        return (state_ == State::Playing || state_ == State::Reconnecting ||
                state_ == State::Syncing) && now - lastAudio_ < GraceMs;
    }
};

// Preserve the battery driver's regular sampling. Pass a directional hint
// for known output load changes before the next poll. Does not sense USB.
class Load {
    unsigned last_ = 0;
public:
    int transition(const Policy &policy) {
        const unsigned next = policy.state() == State::Playing ? policy.level() : 0;
        const int direction = (next > last_) - (next < last_);
        last_ = next;
        return direction;
    }
};

// Feed a single current PCM16 mono block from the upstream resampler.
// The same value occupies both slots. Exactly one owner applies the fade.
class Renderer {
    uint64_t session_ = 0;
    uint32_t rate_ = 0, ramp_ = 0;
public:
    void clear() { session_ = rate_ = ramp_ = 0; }
    static int16_t mix(int16_t left, int16_t right) {
        return int16_t((int32_t(left) + right) / 2);
    }
    bool fill(int16_t *pairs, size_t capacity, const int16_t *mono, size_t n,
              const Policy &p, const Route &r, const Feed &f, uint32_t now) {
        if (!pairs || n == 0 || n > 240 || capacity < n * 2) {
            clear();
            return false;  // caller must discard the whole buffer
        }
        const bool ok = mono && p.state() == State::Playing && r.verified() &&
                        authorized(f, now, LeadMs + 5) && n <= f.rate / 200;
        if (!ok) {
            clear();
            for (size_t i = 0; i < 2 * n; ++i) pairs[i] = 0;
            return false;
        }
        if (f.session != session_ || rate_ != f.rate) {
            session_ = f.session;
            rate_ = f.rate;
            ramp_ = 0;
        }
        const uint32_t fade = rate_ / 5;
        for (size_t i = 0; i < n; ++i) {
            const int64_t x = int64_t(mono[i]) * p.level() * ramp_;
            pairs[2*i] = pairs[2*i+1] = int16_t(x / (100 * fade));
            if (ramp_ < fade) ++ramp_;
        }
        return true;
    }
};

}  // namespace speaker
