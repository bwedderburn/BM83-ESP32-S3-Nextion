// Backing off from a lookup or a catalog that keeps failing, so a fault that
// never clears is not asked about with every track.
// No Arduino, HTTP, JSON, filesystem or hardware dependencies. Times are
// millis() values; unsigned subtraction keeps them right across a wrap.
#pragma once

#include <stdint.h>

namespace artwork_backoff {

// Wait before a failed lookup is repeated for the same track: 'base_ms',
// doubled for each earlier failure in a row and held to 'max_ms'.
inline uint32_t retry_wait_ms(unsigned failures, uint32_t base_ms, uint32_t max_ms) {
    uint32_t wait = base_ms < max_ms ? base_ms : max_ms;
    if (!wait) return 0;
    for (; failures && wait < max_ms; --failures) wait = wait > max_ms / 2 ? max_ms : wait * 2;
    return wait;
}

// One catalog's standing with this client. Zero-initialized is open.
struct Gate {
    unsigned failures;  // Calls in a row without a usable answer, up to GATE_FAILURES; a refusal fills it.
    bool shut;
    uint32_t shut_at;
};
static const unsigned GATE_FAILURES = 3;

// True while the catalog may be called. A shut gate opens 'hold_ms' after it
// shut. The first call after that is a trial: the failure count is kept until
// a call succeeds, so one more failure shuts the gate again at once.
// A gate left shut for a whole millis cycle (about 49.7 days) can look newly
// shut; that errs toward waiting and clears within one hold.
inline bool gate_open(Gate &gate, uint32_t now, uint32_t hold_ms) {
    if (gate.shut && static_cast<uint32_t>(now - gate.shut_at) >= hold_ms) gate.shut = false;
    return !gate.shut;
}

// Records how one call ended. 'answered' is a reply the caller could read,
// whether or not it held a match. 'refused' is the service turning this
// client away (HTTP 403 or 429), which shuts the gate without waiting for
// further failures. It fills the count as well, so the trial call after its
// hold decides like the one after three failures.
inline void gate_note(Gate &gate, bool answered, bool refused, uint32_t now) {
    if (answered) {
        gate.failures = 0;
        gate.shut = false;
        return;
    }
    if (refused) gate.failures = GATE_FAILURES;
    else if (gate.failures < GATE_FAILURES) ++gate.failures;
    if (gate.failures >= GATE_FAILURES) {
        gate.shut = true;
        gate.shut_at = now;
    }
}

}  // namespace artwork_backoff
