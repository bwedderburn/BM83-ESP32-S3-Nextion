#include "artwork_network_budget.h"

#include <assert.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

using artwork_network_budget::BUSY_RESERVE_MS;
using artwork_network_budget::BodyWatch;
using artwork_network_budget::CALL_WINDOW_MS;
using artwork_network_budget::CallWindow;
using artwork_network_budget::MAX_BUSY_RETRIES;
using artwork_network_budget::body_watch_end;
using artwork_network_budget::body_watch_fed;
using artwork_network_budget::body_watch_start;
using artwork_network_budget::body_watch_starved;
using artwork_network_budget::call_window_allows;
using artwork_network_budget::call_window_note;
using artwork_network_budget::call_window_reset;
using artwork_network_budget::handshake_seconds;
using artwork_network_budget::parse_retry_after;
using artwork_network_budget::retry_delay_ms;

// The budgets are policy, and each must stay usable as a constant expression.
static_assert(MAX_BUSY_RETRIES == 2, "busy retries per request");
static_assert(BUSY_RESERVE_MS == 15000, "time kept back for the image download");
static_assert(CALL_WINDOW_MS == 60000, "length of the call window");
static_assert(CallWindow::CAPACITY == 12, "calls per window, well under Apple's approximately 20");
static_assert(sizeof(CallWindow::at) == CallWindow::CAPACITY * sizeof(uint32_t), "ring bound");

static const uint32_t JOB_MS = 45000;  // The worker's whole-job deadline.

// One answer to a request, 'elapsed' ms into a job that started at millis 1000.
static uint32_t busy_delay(int status, int retry_after_s, unsigned attempt = 0, uint32_t elapsed = 0) {
    return retry_delay_ms(status, retry_after_s, attempt, 1000, 1000 + elapsed, JOB_MS);
}

static void retry_after_is_one_to_three_ascii_digits() {
    assert(parse_retry_after("0") == 0);
    assert(parse_retry_after("1") == 1);
    assert(parse_retry_after("5") == 5);
    assert(parse_retry_after("999") == 999);
    assert(parse_retry_after("1000") == -1);
    assert(parse_retry_after("") == -1);
    assert(parse_retry_after(nullptr) == -1);
    assert(parse_retry_after(" 1") == -1);
    assert(parse_retry_after("1 ") == -1);
    assert(parse_retry_after("-1") == -1);
    assert(parse_retry_after("+1") == -1);
    assert(parse_retry_after("1.5") == -1);
    assert(parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") == -1);

    // Leading zeros are still digits; a fourth digit, a line ending, a unit,
    // another radix and non-ASCII digits (U+FF11, U+0661) are not a value.
    assert(parse_retry_after("60") == 60);
    assert(parse_retry_after("007") == 7);
    const char *rejected[] = {"0000", "0001", "9999", "12345678901234567890", "\t1", "1\n", "1\r\n",
                              "1s", "s1", "1,2", "1;", "1/2", "1:2", "0x1", "1e1", "one", "--1", "1-",
                              "\xEF\xBC\x91", "\xD9\xA1", "1\xC2\xA0"};
    for (const char *text : rejected) assert(parse_retry_after(text) == -1);
    // Any other byte, alone or on either side of a digit, spoils the value.
    for (int byte = 1; byte <= 255; ++byte) {
        const char value = static_cast<char>(byte);
        const char alone[] = {value, '\0'}, after[] = {'1', value, '\0'}, before[] = {value, '1', '\0'};
        const bool digit = byte >= '0' && byte <= '9';
        assert(parse_retry_after(alone) == (digit ? byte - '0' : -1));
        assert(parse_retry_after(after) == (digit ? 10 + byte - '0' : -1));
        assert(parse_retry_after(before) == (digit ? (byte - '0') * 10 + 1 : -1));
    }

    // Every value in range reads back, with or without padding; none above it.
    char digits[16];
    for (int seconds = 0; seconds <= 999; ++seconds) {
        snprintf(digits, sizeof(digits), "%d", seconds);
        assert(parse_retry_after(digits) == seconds);
        snprintf(digits, sizeof(digits), "%03d", seconds);
        assert(parse_retry_after(digits) == seconds);
    }
    for (int seconds = 1000; seconds <= 12000; ++seconds) {
        snprintf(digits, sizeof(digits), "%d", seconds);
        assert(parse_retry_after(digits) == -1);
    }
}

static void only_a_busy_503_is_retried() {
    assert(busy_delay(503, 1) == 1000);
    // Success, rate limiting (429, and Apple's 403), other server errors and
    // the worker's own transport (-1) and content (-2) codes are not "busy".
    const int others[] = {200, 429, 500, 502, 504, -1, -2,
                          0, 301, 400, 403, 404, 408, 501, 505, 530, 5030, -503};
    for (int status : others) {
        assert(busy_delay(status, 1) == 0);
        assert(busy_delay(status, -1) == 0);
    }
    for (int status = -1000; status <= 1000; ++status)
        assert((busy_delay(status, 1) != 0) == (status == 503));
}

static void busy_retries_are_capped_per_request() {
    assert(busy_delay(503, 1, 0) == 1000);  // First failure.
    assert(busy_delay(503, 1, 1) == 1000);  // One retry already made.
    assert(busy_delay(503, 1, 2) == 0);     // Both retries used.
    assert(busy_delay(503, 1, 3) == 0);
    assert(busy_delay(503, 1, UINT_MAX) == 0);
    for (unsigned attempt = 0; attempt < 16; ++attempt)
        assert((busy_delay(503, -1, attempt) != 0) == (attempt < MAX_BUSY_RETRIES));
}

static void server_delay_is_held_to_one_to_five_seconds() {
    assert(busy_delay(503, 0) == 1000);
    assert(busy_delay(503, 1) == 1000);
    assert(busy_delay(503, 2) == 2000);
    assert(busy_delay(503, 3) == 3000);
    assert(busy_delay(503, 4) == 4000);
    assert(busy_delay(503, 5) == 5000);
    assert(busy_delay(503, 6) == 5000);
    assert(busy_delay(503, 999) == 5000);
    assert(busy_delay(503, INT_MAX) == 5000);
    // No usable header: two seconds.
    assert(busy_delay(503, -1) == 2000);
    assert(busy_delay(503, -2) == 2000);
    assert(busy_delay(503, INT_MIN) == 2000);
    // Header text through to the wait.
    assert(busy_delay(503, parse_retry_after("1")) == 1000);
    assert(busy_delay(503, parse_retry_after("0")) == 1000);
    assert(busy_delay(503, parse_retry_after("999")) == 5000);
    assert(busy_delay(503, parse_retry_after("1000")) == 2000);
    assert(busy_delay(503, parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT")) == 2000);
    assert(busy_delay(503, parse_retry_after(nullptr)) == 2000);
}

static void a_retry_never_spends_the_image_reserve() {
    // 45 s job, 15 s reserve: a 1 s wait must begin before 29 s have elapsed.
    assert(busy_delay(503, 1, 0, 0) == 1000);
    assert(busy_delay(503, 1, 0, 28999) == 1000);
    assert(busy_delay(503, 1, 0, 29000) == 0);  // Exactly at the boundary.
    assert(busy_delay(503, 1, 0, 29001) == 0);
    assert(busy_delay(503, 1, 0, 40000) == 0);  // Remaining budget too small.
    assert(busy_delay(503, 1, 0, 44999) == 0);
    assert(busy_delay(503, 1, 0, 45000) == 0);  // Job already over.
    assert(busy_delay(503, 1, 0, 45001) == 0);
    assert(busy_delay(503, 1, 0, 100000) == 0);
    assert(busy_delay(503, 1, 0, 0x80000000u) == 0);  // Elapsed time is unsigned, never "negative".
    assert(busy_delay(503, 1, 0, 0xFFFFFFFFu) == 0);
    // A longer wait moves that boundary earlier by the same amount.
    assert(busy_delay(503, 5, 0, 24999) == 5000);
    assert(busy_delay(503, 5, 0, 25000) == 0);
    assert(busy_delay(503, 999, 0, 24999) == 5000);
    assert(busy_delay(503, 999, 0, 25000) == 0);
    assert(busy_delay(503, -1, 0, 27999) == 2000);
    assert(busy_delay(503, -1, 0, 28000) == 0);
    // The second retry is held to the same budget as the first.
    assert(busy_delay(503, 1, 1, 28999) == 1000);
    assert(busy_delay(503, 1, 1, 29000) == 0);

    // A job no longer than the wait plus the reserve never retries.
    assert(retry_delay_ms(503, 1, 0, 1000, 1000, 0) == 0);
    assert(retry_delay_ms(503, 1, 0, 1000, 1000, 15000) == 0);
    assert(retry_delay_ms(503, 1, 0, 1000, 1000, 16000) == 0);
    assert(retry_delay_ms(503, 1, 0, 1000, 1000, 16001) == 1000);

    // The sum is never formed, so the largest deadline cannot wrap into "fits".
    assert(retry_delay_ms(503, 5, 0, 0, 0, UINT32_MAX) == 5000);
    assert(retry_delay_ms(503, 5, 0, 0, UINT32_MAX - 20001, UINT32_MAX) == 5000);
    assert(retry_delay_ms(503, 5, 0, 0, UINT32_MAX - 20000, UINT32_MAX) == 0);
    assert(retry_delay_ms(503, 5, 0, 0, UINT32_MAX - 10, UINT32_MAX) == 0);
    assert(retry_delay_ms(503, 5, 0, 0, UINT32_MAX, UINT32_MAX) == 0);
}

static void retry_budget_survives_a_millis_wrap() {
    // 6144 ms have elapsed across the wrap, not 49.7 days.
    assert(retry_delay_ms(503, 1, 0, 0xFFFFF000u, 0x00000800u, JOB_MS) == 1000);
    assert(retry_delay_ms(503, 999, 0, 0xFFFFF000u, 0x00000800u, JOB_MS) == 5000);
    assert(retry_delay_ms(503, -1, 0, 0xFFFFF000u, 0x00000800u, JOB_MS) == 2000);
    const uint32_t start = 0xFFFFF000u;
    assert(retry_delay_ms(503, 1, 0, start, start + 28999, JOB_MS) == 1000);
    assert(retry_delay_ms(503, 1, 0, start, start + 29000, JOB_MS) == 0);
    assert(retry_delay_ms(503, 1, 0, start, start + 44999, JOB_MS) == 0);
    assert(retry_delay_ms(503, 1, 0, start, start + 45000, JOB_MS) == 0);

    // For every sampled point in a wrapped job, a wait is granted exactly when
    // a 64-bit sum says more than the reserve is left after it.
    for (uint32_t elapsed = 0; elapsed <= 46000; elapsed += 137) {
        for (int after = -1; after <= 6; ++after) {
            const uint32_t delay = after < 0 ? 2000 : after == 0 ? 1000 : after >= 5 ? 5000
                                   : 1000 * static_cast<uint32_t>(after);
            const bool fits = static_cast<uint64_t>(elapsed) + delay + BUSY_RESERVE_MS < JOB_MS;
            const uint32_t wait = retry_delay_ms(503, after, 0, start, start + elapsed, JOB_MS);
            assert(wait == (fits ? delay : 0));
            if (wait) assert(JOB_MS - elapsed - wait > BUSY_RESERVE_MS);
        }
    }
}

static void call_window_allows_capacity_calls_per_window() {
    CallWindow window;
    memset(&window, 0xA5, sizeof(window));  // A reset must not depend on earlier contents.
    call_window_reset(window);
    assert(window.next == 0 && window.used == 0);
    for (size_t i = 0; i < CallWindow::CAPACITY; ++i) assert(window.at[i] == 0);

    // The first CAPACITY calls are allowed, however close together.
    const uint32_t base = 5000;
    for (uint32_t i = 0; i < CallWindow::CAPACITY; ++i) {
        assert(call_window_allows(window, base + i * 10));
        call_window_note(window, base + i * 10);
        assert(window.at[i] == base + i * 10 && window.used == i + 1);
        assert(window.next == (i + 1) % CallWindow::CAPACITY);
    }
    // The next is refused while the oldest of them is inside the window ...
    assert(!call_window_allows(window, base + 110));
    assert(!call_window_allows(window, base + 30000));
    assert(!call_window_allows(window, base + 59999));
    // ... and allowed again once that oldest call is 60 s old.
    assert(call_window_allows(window, base + 60000));
    assert(call_window_allows(window, base + 60001));
    assert(call_window_allows(window, base + 3600000));
    // Age is unsigned: 24.9 days (2^31 ms) and one ms short of a whole millis
    // cycle are both still old, never "negative".
    assert(call_window_allows(window, base + 0x80000000u));
    assert(call_window_allows(window, base + 0xFFFFFFFFu));
    // Asking records nothing.
    assert(window.next == 0 && window.used == CallWindow::CAPACITY && window.at[0] == base);

    // A burst is CAPACITY calls at one instant: the whole window opens at once
    // 60 s later, takes CAPACITY more, and is then closed for another 60 s.
    call_window_reset(window);
    for (size_t i = 0; i < CallWindow::CAPACITY; ++i) {
        assert(call_window_allows(window, 7000));  // Calls inside the budget need no spacing at all.
        call_window_note(window, 7000);
    }
    assert(!call_window_allows(window, 7000) && !call_window_allows(window, 66999));
    for (size_t i = 0; i < CallWindow::CAPACITY; ++i) {
        assert(call_window_allows(window, 67000));
        call_window_note(window, 67000);
    }
    assert(!call_window_allows(window, 67000) && !call_window_allows(window, 126999));
    assert(call_window_allows(window, 127000));
}

// Fill the ring with calls 'spacing' ms apart from 'base', then go once round
// it. Each further call replaces the oldest entry, so the entry noted after
// that one becomes the limit: slot 0, then slot 1, and so on in order.
static void ring_lap(uint32_t base, uint32_t spacing) {
    CallWindow window;
    call_window_reset(window);
    for (uint32_t i = 0; i < CallWindow::CAPACITY; ++i) call_window_note(window, base + i * spacing);
    for (uint32_t i = 0; i < CallWindow::CAPACITY; ++i) {
        const uint32_t due = base + i * spacing + CALL_WINDOW_MS;  // Slot i's first call is 60 s old.
        assert(window.next == i && window.at[i] == base + i * spacing);
        assert(!call_window_allows(window, due - 1));
        assert(call_window_allows(window, due));
        call_window_note(window, due);
        assert(window.at[i] == due && window.used == CallWindow::CAPACITY);
        assert(window.next == (i + 1) % CallWindow::CAPACITY);
        assert(!call_window_allows(window, due));  // The next-oldest is 'spacing' ms short of 60 s.
    }
    // Second lap: slot 0 is the oldest again, now with its replacement time.
    assert(window.next == 0);
    assert(!call_window_allows(window, base + 2 * CALL_WINDOW_MS - 1));
    assert(call_window_allows(window, base + 2 * CALL_WINDOW_MS));
}

static void call_window_overwrites_oldest_first_across_a_millis_wrap() {
    ring_lap(5000, 10);
    ring_lap(5000, 1000);

    // Calls noted just before millis wraps still count just after it: the
    // oldest is 6144 ms old at 0x00000800, not 49.7 days.
    CallWindow window;
    call_window_reset(window);
    const uint32_t start = 0xFFFFF000u;
    for (size_t i = 0; i < CallWindow::CAPACITY; ++i) call_window_note(window, start);
    assert(!call_window_allows(window, start));
    assert(!call_window_allows(window, 0xFFFFFFFFu));
    assert(!call_window_allows(window, 0x00000000u));
    assert(!call_window_allows(window, 0x00000800u));
    assert(!call_window_allows(window, start + 59999));  // 0x0000DA5F.
    assert(call_window_allows(window, start + 60000));   // 0x0000DA60.

    ring_lap(start, 10);          // Filled before the wrap, replaced after it.
    ring_lap(start, 1000);        // The fill itself straddles the wrap.
    ring_lap(0xFFFF1000u, 1000);  // The replacements straddle the wrap.
    ring_lap(0x7FFFF000u, 1000);  // Nothing special about the sign bit either.
}

static void call_window_counts_calls_made_while_closed() {
    // A call made while the window is closed is recorded all the same, since
    // dropping it would under-count and let an extra call through later. It
    // replaces the oldest entry, and the next-oldest then decides.
    CallWindow window;
    call_window_reset(window);
    const uint32_t base = 5000;
    for (uint32_t i = 0; i < CallWindow::CAPACITY; ++i) call_window_note(window, base + i * 10);
    assert(!call_window_allows(window, base + 200));
    call_window_note(window, base + 200);
    assert(window.at[0] == base + 200 && window.next == 1 && window.used == CallWindow::CAPACITY);
    assert(!call_window_allows(window, base + 60000));  // The call it replaced would be 60 s old here.
    assert(!call_window_allows(window, base + 60009));  // Slot 1 (base + 10) is 1 ms short.
    assert(call_window_allows(window, base + 60010));

    // A caller that ignores the answer: three calls at once every 10 s, from
    // 65 s before millis wraps. Only the first CAPACITY find the window open:
    // after that the ring is the last four bursts, its oldest entry 40 s old
    // at every call, wrap or no wrap.
    call_window_reset(window);
    const uint32_t start = 0xFFFF0000u, calls = 100;
    uint32_t oldest = 0;
    for (uint32_t i = 0; i < calls; ++i) {
        const uint32_t now = start + i / 3 * 10000;
        assert(call_window_allows(window, now) == (i < CallWindow::CAPACITY));
        call_window_note(window, now);
        assert(window.at[i % CallWindow::CAPACITY] == now);
        assert(window.next == (i + 1) % CallWindow::CAPACITY);
        if (i + CallWindow::CAPACITY == calls) oldest = now;  // First of the latest CAPACITY calls.
    }
    // The ring holds only those latest calls, and the first of them decides.
    assert(!call_window_allows(window, oldest + CALL_WINDOW_MS - 1));
    assert(call_window_allows(window, oldest + CALL_WINDOW_MS));
}

static uint32_t next_random(uint32_t &state) {
    state = state * 1664525u + 1013904223u;  // Any fixed, repeatable sequence will do.
    return state >> 8;
}

// The ring must agree, request by request, with a plain count over the whole
// history of accepted calls kept in 64-bit time, on a timeline of bursts and
// pauses that starts at 'start' and so can cross the 32-bit wrap.
static void ring_matches_full_history(uint32_t start) {
    static uint64_t accepted[2000];
    size_t count = 0, refused = 0;
    CallWindow window;
    call_window_reset(window);
    uint64_t now = start;
    uint32_t state = start ^ 20261207u;
    for (unsigned step = 0; step < 2000; ++step) {
        const bool pause = next_random(state) % 16 == 0;
        now += next_random(state) % (pause ? 90000u : 7000u);
        size_t recent = 0;
        for (size_t i = 0; i < count; ++i)
            if (now - accepted[i] < CALL_WINDOW_MS) ++recent;
        assert(recent <= CallWindow::CAPACITY);  // Accepted calls never exceed the budget.
        const bool expected = recent < CallWindow::CAPACITY;
        assert(call_window_allows(window, static_cast<uint32_t>(now)) == expected);
        if (!expected) { ++refused; continue; }
        call_window_note(window, static_cast<uint32_t>(now));
        accepted[count++] = now;
    }
    assert(count > 100 && refused > 100);  // Both answers were really exercised ...
    assert(now - start > 3600000);         // ... over hours, so well past any wrap near 'start'.
}

static void call_window_matches_a_full_history_count() {
    ring_matches_full_history(0);
    ring_matches_full_history(0x7FFF0000u);
    ring_matches_full_history(0xFFFF0000u);  // About 65 s before millis wraps.
    ring_matches_full_history(0xFFFFFFFFu);
}

static void call_window_stays_inside_its_array_without_a_reset() {
    // Static storage starts as the same empty state that a reset leaves.
    static CallWindow zeroed;
    assert(zeroed.next == 0 && zeroed.used == 0 && call_window_allows(zeroed, 0));
    call_window_note(zeroed, 42);
    assert(zeroed.at[0] == 42 && zeroed.next == 1 && zeroed.used == 1);

    // An index that was never reset is reduced into the ring, not trusted.
    CallWindow window;
    call_window_reset(window);
    window.next = CallWindow::CAPACITY;  // One past the end.
    call_window_note(window, 777);
    assert(window.at[0] == 777 && window.next == 1 && window.used == 1);
    window.next = SIZE_MAX;
    const size_t slot = SIZE_MAX % CallWindow::CAPACITY;
    call_window_note(window, 888);
    assert(window.at[slot] == 888 && window.next == (slot + 1) % CallWindow::CAPACITY && window.used == 2);

    // The check reads the same reduced slot of a full ring.
    call_window_reset(window);
    for (size_t i = 0; i < CallWindow::CAPACITY; ++i) call_window_note(window, 1000);
    window.next = CallWindow::CAPACITY;
    assert(!call_window_allows(window, 1000 + CALL_WINDOW_MS - 1));
    assert(call_window_allows(window, 1000 + CALL_WINDOW_MS));
}

static const uint32_t IDLE_MS = 10000;  // The worker's limit on a silent reply body.

static void a_watch_that_was_not_started_never_cuts() {
    // Static storage starts as the state a new client holds: not watching.
    static BodyWatch zeroed;
    assert(!zeroed.armed && !zeroed.cut && !zeroed.fed);
    // The header wait polls through the same call and must be left alone,
    // however long it is silent and whatever has become of the job.
    assert(!body_watch_starved(zeroed, 0, true, IDLE_MS));
    assert(!body_watch_starved(zeroed, 0xFFFFFFFFu, true, IDLE_MS));
    assert(!body_watch_starved(zeroed, 5000, false, IDLE_MS));
    assert(!body_watch_starved(zeroed, 5000, true, 0));
    body_watch_fed(zeroed);
    assert(!body_watch_starved(zeroed, 99999, false, 0));
    assert(!body_watch_end(zeroed) && !zeroed.armed && !zeroed.cut);
}

static void a_silent_body_is_cut_at_the_idle_limit() {
    BodyWatch watch;
    memset(&watch, 0xA5, sizeof(watch));  // A start must not depend on earlier contents.
    body_watch_start(watch, 1000);
    assert(watch.armed && !watch.cut && !watch.fed && watch.quiet_since == 1000);
    for (uint32_t now = 1000; now < 1000 + IDLE_MS; ++now) assert(!body_watch_starved(watch, now, true, IDLE_MS));
    assert(!watch.cut);
    assert(body_watch_starved(watch, 1000 + IDLE_MS, true, IDLE_MS));
    assert(watch.cut && watch.armed);
    // It says so once, so the connection is closed once ...
    assert(!body_watch_starved(watch, 1001 + IDLE_MS, true, IDLE_MS));
    assert(!body_watch_starved(watch, 99999, false, IDLE_MS));
    // ... and the caller still learns of it when the copy returns.
    assert(body_watch_end(watch));
    assert(!watch.armed);
    assert(!body_watch_starved(watch, 199999, false, 0));
}

static void arriving_bytes_start_the_silence_again() {
    BodyWatch watch = BodyWatch();
    body_watch_start(watch, 1000);
    assert(!body_watch_starved(watch, 9000, true, IDLE_MS));
    // A read polls once for every byte: none of that touches the clock.
    for (int byte = 0; byte < 4096; ++byte) body_watch_fed(watch);
    assert(watch.fed && watch.quiet_since == 1000);
    // The first empty poll after them is where the new silence begins.
    assert(!body_watch_starved(watch, 9500, true, IDLE_MS));
    assert(!watch.fed && watch.quiet_since == 9500);
    assert(!body_watch_starved(watch, 11000, true, IDLE_MS));  // The old silence would have ended here.
    assert(!body_watch_starved(watch, 9499 + IDLE_MS, true, IDLE_MS));
    assert(body_watch_starved(watch, 9500 + IDLE_MS, true, IDLE_MS));
    assert(body_watch_end(watch));

    // A slow body that keeps coming is never cut for silence: an hour of one
    // record every 9.999 s, each found by a poll just before the next empty one.
    body_watch_start(watch, 0);
    for (uint32_t now = 0; now < 3600000; now += IDLE_MS - 1) {
        assert(!body_watch_starved(watch, now, true, IDLE_MS));
        assert(!body_watch_starved(watch, now + IDLE_MS - 2, true, IDLE_MS));
        body_watch_fed(watch);
    }
    assert(!body_watch_end(watch));
}

static void a_job_that_is_over_cuts_at_the_next_empty_poll() {
    BodyWatch watch = BodyWatch();
    body_watch_start(watch, 1000);
    assert(!body_watch_starved(watch, 1001, true, IDLE_MS));
    assert(body_watch_starved(watch, 1002, false, IDLE_MS));  // Replaced, or out of time.
    assert(body_watch_end(watch));
    // Bytes seen a moment ago do not keep a finished job's connection open.
    body_watch_start(watch, 5000);
    body_watch_fed(watch);
    assert(body_watch_starved(watch, 5000, false, IDLE_MS));
    assert(body_watch_end(watch));
}

static void a_new_watch_forgets_the_last_and_a_wrap_changes_nothing() {
    BodyWatch watch = BodyWatch();
    body_watch_start(watch, 1000);
    body_watch_fed(watch);
    assert(body_watch_starved(watch, 1000, false, IDLE_MS));
    assert(body_watch_end(watch));
    // The next reply on the same client starts clean, with nothing fed or cut.
    const uint32_t start = 0xFFFFF000u;  // 4096 ms before millis wraps.
    body_watch_start(watch, start);
    assert(watch.armed && !watch.cut && !watch.fed && watch.quiet_since == start);
    assert(!body_watch_starved(watch, 0xFFFFFFFFu, true, IDLE_MS));
    assert(!body_watch_starved(watch, 0x00000000u, true, IDLE_MS));
    assert(!body_watch_starved(watch, start + IDLE_MS - 1, true, IDLE_MS));  // 0x0000170F: 9999 ms, not 49.7 days.
    assert(body_watch_starved(watch, start + IDLE_MS, true, IDLE_MS));
    assert(body_watch_end(watch));
    // A body that ended in time was not cut.
    body_watch_start(watch, 7000);
    body_watch_fed(watch);
    assert(!body_watch_starved(watch, 7400, true, IDLE_MS));
    assert(!body_watch_end(watch));
    // A limit of zero allows no silence at all.
    body_watch_start(watch, 7000);
    assert(body_watch_starved(watch, 7000, true, 0));
}

int main() {
    // A fresh job gets a larger handshake allowance without extending its
    // total deadline, even when a caller requests an excessive allowance.
    assert(handshake_seconds(1000, 1000) == 12);
    assert(handshake_seconds(1000, 1000, 45000, 1000) == 12);
    assert(handshake_seconds(1000, 1000, 45000, 4) == 4);
    assert(handshake_seconds(1000, 1000, 45000, 0) == 0);

    assert(handshake_seconds(1000, 34000) == 12);
    assert(handshake_seconds(1000, 34001) == 11);
    assert(handshake_seconds(1000, 42000) == 4);
    assert(handshake_seconds(1000, 45000) == 1);
    assert(handshake_seconds(1000, 45001) == 0);
    assert(handshake_seconds(1000, 46000) == 0);
    assert(handshake_seconds(1000, 100000) == 0);
    assert(handshake_seconds(1000, 1000, 0) == 0);
    assert(handshake_seconds(1000, 1000, 999) == 0);
    assert(handshake_seconds(1000, 1000, 1000) == 1);

    // Millis wrapping must retain the actual short elapsed interval.
    const uint32_t start = UINT32_MAX - 1999;
    assert(handshake_seconds(start, 1000) == 12);  // 3000 ms elapsed.
    assert(handshake_seconds(start, 41000) == 2);  // 43000 ms elapsed.
    assert(handshake_seconds(start, 42001) == 0);  // Less than one second left.
    assert(handshake_seconds(start, 43000) == 0);  // Exactly expired.
    assert(handshake_seconds(start, 43001) == 0);

    // For every sampled point in the job, seconds never exceed the available
    // whole-second budget and never exceed the explicit handshake ceiling.
    for (uint32_t elapsed = 0; elapsed <= 46000; elapsed += 137) {
        const unsigned seconds = handshake_seconds(start, start + elapsed);
        assert(seconds <= 12);
        if (elapsed >= 45000) assert(seconds == 0);
        else {
            const uint32_t remaining = 45000 - elapsed;
            assert(seconds * 1000 <= remaining);
            assert((seconds > 0) == (remaining >= 1000));
        }
    }

    retry_after_is_one_to_three_ascii_digits();
    only_a_busy_503_is_retried();
    busy_retries_are_capped_per_request();
    server_delay_is_held_to_one_to_five_seconds();
    a_retry_never_spends_the_image_reserve();
    retry_budget_survives_a_millis_wrap();
    call_window_allows_capacity_calls_per_window();
    call_window_overwrites_oldest_first_across_a_millis_wrap();
    call_window_counts_calls_made_while_closed();
    call_window_matches_a_full_history_count();
    call_window_stays_inside_its_array_without_a_reset();
    a_watch_that_was_not_started_never_cuts();
    a_silent_body_is_cut_at_the_idle_limit();
    arriving_bytes_start_the_silence_again();
    a_job_that_is_over_cuts_at_the_next_empty_poll();
    a_new_watch_forgets_the_last_and_a_wrap_changes_nothing();
    return 0;
}
