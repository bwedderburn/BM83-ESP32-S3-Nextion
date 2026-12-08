// Keep a verified TLS handshake inside the artwork job's remaining deadline.
// Millisecond subtraction is wrap-safe for these short, bounded jobs.
// The busy-retry and call-rate budgets and the reply body watch below rely on
// the same unsigned subtraction of two millis() timestamps. No Arduino, HTTP,
// JSON, filesystem or hardware dependencies.
#pragma once

#include <stddef.h>
#include <stdint.h>

namespace artwork_network_budget {

inline unsigned handshake_seconds(uint32_t started_ms, uint32_t now_ms,
                                  uint32_t job_ms = 45000, unsigned max_seconds = 12) {
    const uint32_t elapsed = static_cast<uint32_t>(now_ms - started_ms);
    if (elapsed >= job_ms) return 0;
    const uint32_t remaining_seconds = (job_ms - elapsed) / 1000;
    const unsigned ceiling = max_seconds < 12 ? max_seconds : 12;
    return remaining_seconds < ceiling ? static_cast<unsigned>(remaining_seconds) : ceiling;
}

// A busy MusicBrainz server answers HTTP 503 with "Retry-After: 1". Repeating
// that one request inside the same job beats failing the lookup and waiting a
// minute, but only a bounded number of times and never out of the time the
// image download still needs.
static const unsigned MAX_BUSY_RETRIES = 2;
static const uint32_t BUSY_RESERVE_MS = 15000;  // Time kept back for the image download after a retry.

// Value of a Retry-After header in whole seconds, or -1 when it is absent or
// not 1 to 3 ASCII digits. HTTP-date forms, signs, spaces and fractions are
// never guessed at: -1 only selects the default delay below.
inline int parse_retry_after(const char *text) {
    if (!text || !*text) return -1;
    int seconds = 0;
    for (size_t i = 0; text[i]; ++i) {
        if (i == 3 || text[i] < '0' || text[i] > '9') return -1;
        seconds = seconds * 10 + (text[i] - '0');
    }
    return seconds;
}

// Milliseconds to wait before repeating a request inside the same job, or 0
// for "do not retry". 'attempt' is the number of retries already made for this
// request (0 for the first failure). Only a busy 503 is repeated: every other
// status and the worker's negative transport/content codes keep their handling.
inline uint32_t retry_delay_ms(int status, int retry_after_s, unsigned attempt,
                               uint32_t started, uint32_t now, uint32_t job_ms) {
    if (status != 503 || attempt >= MAX_BUSY_RETRIES) return 0;
    // The server's own delay, held to 1..5 seconds so a busy server is never
    // asked again at once and a long wait cannot use up the job; 2 if none.
    const uint32_t delay_ms = retry_after_s < 0 ? 2000 : retry_after_s < 1 ? 1000 :
                              retry_after_s > 5 ? 5000 : static_cast<uint32_t>(retry_after_s) * 1000;
    const uint32_t elapsed = static_cast<uint32_t>(now - started);
    if (elapsed >= job_ms) return 0;
    // Same as elapsed + delay_ms + BUSY_RESERVE_MS >= job_ms, without overflow.
    if (delay_ms + BUSY_RESERVE_MS >= job_ms - elapsed) return 0;
    return delay_ms;
}

// Rolling window of recent call times for one rate-limited service. Apple's
// catalog search allows "approximately 20 calls per minute" and is reported to
// answer an over-limit client with HTTP 403 for a while, so the worker stays
// well below that figure instead of finding the real limit by exceeding it.
struct CallWindow {
    static const size_t CAPACITY = 12;  // Calls allowed per window; well under Apple's "approximately 20".
    uint32_t at[CAPACITY];
    size_t next;  // Index that the next call overwrites.
    size_t used;  // Number of valid entries, <= CAPACITY.
};
static const uint32_t CALL_WINDOW_MS = 60000;

// Zero everything. A zero-initialized window is the same empty state.
inline void call_window_reset(CallWindow &window) {
    for (size_t i = 0; i < CallWindow::CAPACITY; ++i) window.at[i] = 0;
    window.next = window.used = 0;
}

// True if fewer than CAPACITY calls were noted in the last CALL_WINDOW_MS.
// Once the ring is full its oldest call is the entry the next call overwrites.
// A full window left idle for a whole millis cycle (about 49.7 days) can look
// recent again; that errs toward waiting and clears within one window.
inline bool call_window_allows(const CallWindow &window, uint32_t now) {
    if (window.used < CallWindow::CAPACITY) return true;
    const uint32_t oldest = window.at[window.next % CallWindow::CAPACITY];
    return static_cast<uint32_t>(now - oldest) >= CALL_WINDOW_MS;
}

// Record one call at 'now'. Like the check above, this reduces 'next' into the
// ring first, so a window that was never reset cannot reach outside its array.
inline void call_window_note(CallWindow &window, uint32_t now) {
    const size_t slot = window.next % CallWindow::CAPACITY;
    window.at[slot] = now;
    window.next = (slot + 1) % CallWindow::CAPACITY;
    if (window.used < CallWindow::CAPACITY) ++window.used;
}

// HTTPClient copies a reply body by polling the socket: it takes what is
// waiting, sleeps a millisecond when nothing is, and leaves only when the
// socket reports closed or the declared length has arrived. It has no clock
// of its own. A far end that goes quiet without closing, as when the uplink
// dies in the middle of a download, would be polled for ever and the worker
// with it. The socket wrapper reports each poll to a BodyWatch and closes the
// connection when the watch says so. A zeroed watch is not watching.
struct BodyWatch {
    bool armed;            // A body is being copied.
    bool cut;              // The watch had the connection closed.
    bool fed;              // Bytes were waiting since the last empty poll.
    uint32_t quiet_since;  // The empty poll that began the present silence.
};

// Starts watching at 'now', once the reply's headers are in.
inline void body_watch_start(BodyWatch &watch, uint32_t now) {
    watch.armed = true;
    watch.cut = watch.fed = false;
    watch.quiet_since = now;
}

// Stops watching. True if the watch had the connection closed: what was copied
// is then not a whole body, whatever the HTTP client reports. For a body sent
// without a length it cannot tell that cut from the proper end.
inline bool body_watch_end(BodyWatch &watch) {
    watch.armed = false;
    return watch.cut;
}

// A poll found bytes waiting. This runs for every byte read, so it only sets
// a flag; the clock is read on empty polls alone.
inline void body_watch_fed(BodyWatch &watch) { watch.fed = true; }

// A poll at 'now' found nothing waiting. True when the connection must be
// closed: the job is over, or nothing has arrived for 'idle_ms'. It says so
// once; a watch that has cut has nothing more to close.
inline bool body_watch_starved(BodyWatch &watch, uint32_t now, bool job_active, uint32_t idle_ms) {
    if (!watch.armed || watch.cut) return false;
    if (watch.fed) {
        watch.fed = false;
        watch.quiet_since = now;
    }
    if (job_active && static_cast<uint32_t>(now - watch.quiet_since) < idle_ms) return false;
    watch.cut = true;
    return true;
}

}  // namespace artwork_network_budget
