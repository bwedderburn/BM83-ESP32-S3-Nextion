// Synthetic voltages and one-second policy snapshots. No UI, radio or power hardware.
#include "battery.h"
#include "display_init.h"
#include "panel_speaker.h"
#include "supply_review.h"
#include <cassert>
#include <cmath>
#include <string>

constexpr auto Battery = Supply::Battery, Usb = Supply::Usb, Unknown = Supply::Unknown;

static int raw, reads, sleeps;
static bool guarded = true, due, held, was_dim;
static speaker::Policy policy;
static speaker::Load load;
static speaker::Route route{true, true, true, true, true, true};
static speaker::Feed feed{true, true, true, true, true, 1, 0, 48000};

void set_backlight(uint8_t) {}
void enter_light_sleep_until_boot() { ++sleeps; }  // immediate fake BOOT return
int analogRead(int pin) {
    assert(pin == 17);
    int i = reads++;
    // Exactly eight high and eight low outliers per poll, shuffled.
    return i % 4 == 0 ? 4095 : i % 4 == 1 ? 0 : raw;
}

static BatteryState poll(double volts) {
    now_ms += 1000;
    feed.confirmedMs = now_ms;
    policy.update(now_ms, route, feed);
    due = screen_idle_tick(SCREEN_DIM_AFTER_MS);
    held = policy.holdAwake(now_ms, feed);
    if (was_dim != screen_is_dimmed()) {
        was_dim = screen_is_dimmed();
        battery_note_load_change(!was_dim);
    }
    int change = load.transition(policy);
    if (guarded && change) battery_note_load_change(change > 0);
    raw = int(std::lround(volts * 4095 / (3.30 * BATTERY_DIVIDER_RATIO)));
    reads = 0;
    auto s = battery_poll();
    assert(reads == 32 && std::abs(s.volts - volts) < 0.0011);
    if (volts) assert(s.percent >= 0 && s.percent <= 100);
    screen_set_battery_mode(s.supply == Battery);
    return s;
}

static void touch(bool pressed, int expected) {
    touched = pressed;
    lv_indev_data_t data{};
    touch_read(nullptr, &data);
    assert(data.state == expected);
}

using supply_review::Presence;
using supply_review::Evidence;
using supply_review::review;
constexpr uint64_t expiry = 1000;  // test input only, no hardware freshness bound

static void compare(BatteryState gauge, Presence physical) {
    // Model a separate sensor acquisition one tick after the ambiguous load.
    const uint64_t t = now_ms + 1;
    const auto fresh = review(gauge, {physical, t}, t, now_ms, expiry);
    const auto missing = review(gauge, {}, t, now_ms, expiry);
    assert(fresh.supply == (physical == Presence::Present ? Usb : Battery));
    assert(missing.supply == Unknown && !missing.battery_timers());
    assert(fresh.volts == gauge.volts && fresh.percent == gauge.percent);
    assert(missing.volts == gauge.volts && missing.percent == gauge.percent);
}

static void ages(Presence physical) {
    const auto gauge = poll(3.80);
    const uint64_t t = (uint64_t{1} << 32) - 250;  // cross the 32-bit millis boundary
    const Evidence sample{physical, t};
    const auto fresh = review(gauge, sample, t + expiry - 1, t - 1, expiry);
    assert(fresh.supply == (physical == Presence::Present ? Usb : Battery));
    assert(fresh.battery_timers() == (physical == Presence::Absent));
    assert(review(gauge, sample, t - 1, 0, expiry).supply == Unknown);  // future
    assert(review(gauge, sample, t + 1, t, expiry).supply == Unknown);  // ambiguous order
    assert(review(gauge, sample, t + 2, t + 1, expiry).supply == Unknown);  // pre-event
    assert(review(gauge, sample, t, 0, 0).supply == Unknown);
    const auto expired = review(gauge, sample, t + expiry, t - 1, expiry);
    assert(expired.supply == Unknown && !expired.battery_timers());
    screen_set_battery_mode(expired.battery_timers());
    now_ms += 601000;
    assert(!screen_idle_tick(SCREEN_DIM_AFTER_MS) && screen_is_dimmed());
    // A fresh sample is required to restore a known source.
    assert(review(gauge, sample, t + 601000, t + 1, expiry).supply == Unknown);
    Evidence renewed{physical, t + 601000};
    assert(review(gauge, renewed, t + 601000, t + 1, expiry).supply == fresh.supply);
}

static void after_off() {
    assert(poll(3.70).supply == Battery);
    policy.enable(true);
    auto first = poll(3.64);
    const Evidence prior{Presence::Absent, now_ms};
    assert(review(first, prior, now_ms, now_ms - 1, expiry).battery_timers());
    policy.enable(false);
    const uint64_t off = now_ms + 1;
    auto view = review(first, prior, off, off, expiry);
    assert(view.supply == Unknown);  // invalidated even before expiry
    screen_set_battery_mode(view.battery_timers());
    BatteryState s{};
    for (int second = 1; second <= 601; ++second) {
        s = poll(3.70);
        assert(!due && !held && s.supply == Battery);
        view = review(s, prior, now_ms, off, expiry);
        assert(view.supply == Unknown && view.volts == s.volts && view.percent == s.percent);
        screen_set_battery_mode(view.battery_timers());
    }
    assert(screen_is_dimmed() && view.percent < first.percent);
    assert(review(s, {Presence::Absent, now_ms}, now_ms, off, expiry).battery_timers());
}

static void idle() {
    auto first = poll(4.05);
    auto last = poll(3.65);  // establish battery before playback
    assert(last.supply == Battery);
    policy.enable(true);
    last = poll(3.59);
    assert(last.supply == Battery);
    for (int second = 4; second <= 630; ++second) {
        last = poll(3.59);
        assert(last.supply == Battery && held);
        assert(screen_is_dimmed() == (second > 120));
        assert(due == (second > 600));
    }
    assert(first.percent - last.percent >= 30 && first.percent - last.percent <= 32);
    touch(true, LV_INDEV_STATE_REL);  // swallowed wake gesture
    touch(true, LV_INDEV_STATE_REL);
    touch(false, LV_INDEV_STATE_REL);
    touch(true, LV_INDEV_STATE_PR);
    touch(false, LV_INDEV_STATE_REL);
    policy.enable(false);
    for (int i = 1; i <= 601; ++i) {
        assert(poll(3.65).supply == Battery && !held);
        assert(due == (i > 600));
    }
    screen_light_sleep();
    assert(sleeps == 1 && !screen_is_dimmed());
    touch(true, LV_INDEV_STATE_REL);  // phantom after BOOT
    touch(false, LV_INDEV_STATE_REL);
    for (int i = 1; i <= 630; ++i) {
        assert(poll(3.80).supply == Usb && !due && !held);
        assert(screen_is_dimmed() == (i > 600));
    }
}

int main(int argc, char **argv) {
    assert(argc == 2);
    std::string test = argv[1];
    battery_init(nullptr);
    assert(!screen_idle_tick(SCREEN_DIM_AFTER_MS));
    if (test == "idle") {
        idle();
        return 0;
    }
    assert(poll(3.80).supply == Unknown);
    assert(poll(3.90).supply == Usb);
    if (test == "unguarded" || test == "guarded") {
        guarded = test == "guarded";
        policy.enable(true);
        for (int i = 0; i < 20; ++i) assert(poll(3.84).supply == (guarded ? Usb : Battery));
        assert(poll(3.74).supply == Battery);  // real unplug
        policy.limit(20);
        assert(poll(3.68).supply == Battery);
        policy.limit(10);
        assert(poll(3.74).supply == (guarded ? Battery : Usb));
        policy.mute(true);
        assert(poll(3.80).supply == (guarded ? Battery : Usb));
        policy.mute(false);
        assert(poll(3.74).supply == Battery);
        policy.enable(false);
        assert(poll(3.80).supply == (guarded ? Battery : Usb));
    } else if (test == "plug") {
        assert(poll(3.80).supply == Battery);
        policy.enable(true);
        assert(poll(3.86).supply == Usb);  // step opposite to load hint
        policy.mute(true);
        assert(poll(3.78).supply == Battery);
    } else if (test == "invalid") {
        auto invalid = poll(0);
        assert(invalid.supply == Unknown && invalid.percent == -1);
        assert(review(invalid, {Presence::Absent, now_ms}, now_ms, 0, expiry).supply == Unknown);
        assert(poll(3.90).supply == Unknown);
    } else if (test == "ages_usb" || test == "ages_battery") {
        ages(test == "ages_usb" ? Presence::Present : Presence::Absent);
    } else if (test == "after_off") {
        after_off();
    } else if (test == "trend" || test == "gradual_sag") {
        const bool plug = test == "trend";
        if (plug) assert(poll(3.80).supply == Battery);
        policy.enable(true);
        double base = plug ? 3.74 : 3.84;
        for (int i = 0; i <= 15; ++i) {
            auto s = poll(base + (plug ? 0.004 : -0.004) * i);
            // A gradual content-driven sag looks just like a real unplug.
            assert(s.supply == ((i == 15) == plug ? Usb : Battery));
            if (!plug) compare(s, Presence::Present);
        }
    } else if (test == "masked_unplug") {
        policy.enable(true);
        // Counterexample: real unplug coincides with a heavier load.
        for (int i = 0; i < 30; ++i) {
            auto s = poll(3.73);
            assert(s.supply == Usb);
            compare(s, Presence::Absent);
        }
    } else if (test == "opposing_hints") {
        for (int i = 3; i <= 120; ++i) assert(poll(3.80).supply == Battery);
        policy.enable(true);
        // Backlight dim dominates. The later speaker hint overwrites it.
        auto s = poll(3.86);
        assert(s.supply == Usb && screen_is_dimmed());
        compare(s, Presence::Absent);
    } else {
        return 2;
    }
}
