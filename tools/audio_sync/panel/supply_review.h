// Host-only alternative. There is no qualified independent USB signal
// on the current panel. Nothing here is wired into the build or a sensor.
#pragma once
#include "battery.h"

namespace supply_review {

enum class Presence { Unavailable, Present, Absent };
struct Evidence {
    Presence usb = Presence::Unavailable;
    uint64_t captured_ms = 0;
};
struct Reading {
    float volts;
    int percent;
    Supply supply;
    bool battery_timers() const { return supply == Supply::Battery; }
};

// Keep polling the real gauge at 1 Hz. Re-evaluate at every sleep decision
// with the latest independent observation on the same monotonic boot clock.
// A sample must postdate the last ambiguous event, including transitions to
// Off. The caller supplies a qualified expiry interval and discards prior
// observations on reset. A reading can still miss changes between samples.
//
// Unknown retains USB timings, at a possible cost to battery life. The SOC
// value remains the existing driver's rate-limited estimate. Its internal
// top-off calculation still uses voltage-derived supply history. This view
// neither corrects that history nor treats USB presence as charging evidence.
inline Reading review(BatteryState gauge, Evidence evidence, uint64_t now_ms,
                      uint64_t last_ambiguous_ms, uint64_t max_age_ms) {
    Supply source = Supply::Unknown;
    if (gauge.percent >= 0 && evidence.captured_ms > last_ambiguous_ms &&
        evidence.captured_ms <= now_ms && now_ms - evidence.captured_ms < max_age_ms) {
        if (evidence.usb == Presence::Present) source = Supply::Usb;
        if (evidence.usb == Presence::Absent) source = Supply::Battery;
    }
    return {gauge.volts, gauge.percent, source};
}

}  // namespace supply_review
