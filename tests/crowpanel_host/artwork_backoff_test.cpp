#include "artwork_backoff.h"

#include <assert.h>
#include <stdint.h>

using artwork_backoff::GATE_FAILURES;
using artwork_backoff::Gate;
using artwork_backoff::gate_note;
using artwork_backoff::gate_open;
using artwork_backoff::retry_wait_ms;

static_assert(GATE_FAILURES == 3, "failures in a row that shut a catalog's gate");

static const uint32_t HOLD = 600000;

static void a_failed_lookup_waits_longer_each_time_up_to_the_cap() {
    // The worker's own figures: one minute, doubling, five minutes at most.
    assert(retry_wait_ms(0, 60000, 300000) == 60000);
    assert(retry_wait_ms(1, 60000, 300000) == 120000);
    assert(retry_wait_ms(2, 60000, 300000) == 240000);
    assert(retry_wait_ms(3, 60000, 300000) == 300000);
    assert(retry_wait_ms(4, 60000, 300000) == 300000);
    assert(retry_wait_ms(0xFFFFFFFFu, 60000, 300000) == 300000);
    uint32_t previous = 0;
    for (unsigned failures = 0; failures < 64; ++failures) {
        const uint32_t wait = retry_wait_ms(failures, 60000, 300000);
        assert(wait >= previous && wait >= 60000 && wait <= 300000);
        previous = wait;
    }
}

static void odd_bounds_neither_overflow_nor_spin() {
    assert(retry_wait_ms(0, 500000, 300000) == 300000);  // A base above the cap is held to it.
    assert(retry_wait_ms(9, 300000, 300000) == 300000);
    assert(retry_wait_ms(0xFFFFFFFFu, 0, 300000) == 0);  // Nothing to double, and no long loop.
    assert(retry_wait_ms(7, 60000, 0) == 0);
    assert(retry_wait_ms(1, 0x7FFFFFFFu, 0xFFFFFFFFu) == 0xFFFFFFFEu);
    assert(retry_wait_ms(2, 0x7FFFFFFFu, 0xFFFFFFFFu) == 0xFFFFFFFFu);
    assert(retry_wait_ms(40, 0x80000000u, 0xFFFFFFFFu) == 0xFFFFFFFFu);
    assert(retry_wait_ms(40, 1, 0xFFFFFFFFu) == 0xFFFFFFFFu);
}

static void three_failures_in_a_row_shut_the_gate_for_the_hold() {
    Gate gate = {};
    assert(gate_open(gate, 0, HOLD));  // Zero-initialized is open.
    gate_note(gate, false, false, 1000);
    gate_note(gate, false, false, 2000);
    assert(gate_open(gate, 2000, HOLD));
    gate_note(gate, true, false, 2500);  // An answer in between starts the count again.
    gate_note(gate, false, false, 3000);
    gate_note(gate, false, false, 4000);
    assert(gate_open(gate, 4000, HOLD));
    gate_note(gate, false, false, 5000);
    assert(!gate_open(gate, 5000, HOLD));
    assert(!gate_open(gate, 5000 + HOLD - 1, HOLD));
    assert(gate_open(gate, 5000 + HOLD, HOLD));
}

static void a_refusal_shuts_the_gate_at_once() {
    Gate gate = {};
    gate_note(gate, false, true, 7000);
    assert(!gate_open(gate, 7000, HOLD));
    assert(!gate_open(gate, 7000 + HOLD - 1, HOLD));
    assert(gate_open(gate, 7000 + HOLD, HOLD));
    // An answer clears a refusal like any other failure: one plain failure
    // after it leaves the gate open.
    gate_note(gate, true, false, 7000 + HOLD);
    assert(gate.failures == 0);
    gate_note(gate, false, false, 7000 + HOLD + 1);
    assert(gate_open(gate, 7000 + HOLD + 1, HOLD));
}

static void the_trial_call_after_a_hold_decides() {
    Gate gate = {};
    for (unsigned i = 0; i < GATE_FAILURES; ++i) gate_note(gate, false, false, 100);
    assert(!gate_open(gate, 100, HOLD));
    // Failing the trial shuts the gate again for a whole hold.
    assert(gate_open(gate, 100 + HOLD, HOLD));
    gate_note(gate, false, false, 100 + HOLD + 50);
    assert(!gate_open(gate, 100 + HOLD + 50, HOLD));
    assert(!gate_open(gate, 100 + 2 * HOLD + 49, HOLD));
    assert(gate_open(gate, 100 + 2 * HOLD + 50, HOLD));
    // Passing it restores the full allowance.
    gate_note(gate, true, false, 100 + 2 * HOLD + 60);
    assert(gate.failures == 0);
    gate_note(gate, false, false, 100 + 2 * HOLD + 70);
    gate_note(gate, false, false, 100 + 2 * HOLD + 80);
    assert(gate_open(gate, 100 + 2 * HOLD + 80, HOLD));
}

static void the_trial_call_after_a_refusal_decides_too() {
    Gate gate = {};
    gate_note(gate, false, true, 100);
    assert(gate.failures == GATE_FAILURES);  // One refusal fills the count.
    assert(!gate_open(gate, 100 + HOLD - 1, HOLD) && gate_open(gate, 100 + HOLD, HOLD));
    // The trial fails without being refused again: shut for another whole hold.
    gate_note(gate, false, false, 100 + HOLD + 50);
    assert(!gate_open(gate, 100 + HOLD + 50, HOLD));
    assert(!gate_open(gate, 100 + 2 * HOLD + 49, HOLD));
    assert(gate_open(gate, 100 + 2 * HOLD + 50, HOLD));
    // A second refusal on the trial does the same, and the count stays full.
    gate_note(gate, false, true, 100 + 2 * HOLD + 60);
    assert(gate.failures == GATE_FAILURES && !gate_open(gate, 100 + 2 * HOLD + 60, HOLD));
    assert(gate_open(gate, 100 + 3 * HOLD + 60, HOLD));
    gate_note(gate, true, false, 100 + 3 * HOLD + 70);
    assert(gate.failures == 0 && gate_open(gate, 100 + 3 * HOLD + 70, HOLD));
}

static void the_failure_count_cannot_run_away() {
    Gate gate = {};
    for (unsigned i = 0; i < 1000; ++i) gate_note(gate, false, false, i);
    assert(gate.failures == GATE_FAILURES);
    assert(!gate_open(gate, 999, HOLD) && gate_open(gate, 999 + HOLD, HOLD));
}

static void a_hold_spans_a_millis_wrap() {
    Gate gate = {};
    const uint32_t shut_at = 0xFFFFFF00u;
    gate_note(gate, false, true, shut_at);
    assert(!gate_open(gate, 0x00000100u, HOLD));  // 512 ms later.
    assert(!gate_open(gate, static_cast<uint32_t>(shut_at + HOLD - 1), HOLD));
    assert(gate_open(gate, static_cast<uint32_t>(shut_at + HOLD), HOLD));
}

int main() {
    a_failed_lookup_waits_longer_each_time_up_to_the_cap();
    odd_bounds_neither_overflow_nor_spin();
    three_failures_in_a_row_shut_the_gate_for_the_hold();
    a_refusal_shuts_the_gate_at_once();
    the_trial_call_after_a_hold_decides();
    the_trial_call_after_a_refusal_decides_too();
    the_failure_count_cannot_run_away();
    a_hold_spans_a_millis_wrap();
    return 0;
}
