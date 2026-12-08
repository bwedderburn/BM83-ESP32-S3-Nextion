// Replays the CrowPanel artwork lookup against recorded HTTP exchanges.
//
// The driver cuts the lookup out of firmware/crowpanel-remote/src/artwork.cpp
// into the .inc files included below, so what runs here is the firmware's own
// request building, pacing, redirect handling, parsing and selection, its own
// checked socket class and its own reading and filing of the card, with the
// real ArduinoJson. Only the Arduino, TLS socket, HTTP, SD and JPEG layers are
// stand-ins. No network is used: every reply comes from the index file. The
// card is held in memory, and there is none unless a run starts with --card.
//
// Index: one exchange per line, tab separated, '-' for an empty field:
//   status  elapsed_ms  flags  content_type  retry_after  location  body_file  url
// A url ending in '*' matches by prefix. Lines with the same url are served
// in order and the last one repeats. Flags, comma separated:
//   chunked            the body is sent chunked, so the reply declares no length
//   nolength           no length and not chunked: the body ends when the far end closes
//   tls=<n>            the handshake fails with this mbedTLS error
//   expired            the handshake succeeds with a certificate past its date
//   stall=<bytes>      only this much of the body ever arrives; the connection stays open
//   close=<bytes>      the far end closes after this much of the body
//   offline            the Wi-Fi link is lost while the request is out: no reply comes
//   pace=<bytes>/<ms>  the body arrives this many bytes at a time, this far apart
// Without pace the whole body is there when the headers are.
#include <ctype.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <ArduinoJson.h>

#include "album_fallback.h"
#include "apple_catalog.h"
#include "arduino_text.h"
#include "artist_aliases.h"
#include "artwork.h"
#include "artwork_backoff.h"
#include "artwork_network_budget.h"
#include "artwork_tls_policy.h"
#include "matching.h"
#include "memory_card.h"
#include "tls_time.h"

#include "artwork_lookup_build.inc"

namespace replay {
uint32_t clock_ms = 100000;  // Arbitrary; nothing may depend on starting at zero.
int wifi_status = 3;
bool cancelled = false, cancel_timed = false;
unsigned cancel_after = 0, requests = 0;
uint32_t cancel_in = 0, cancel_at = 0;
size_t heap_now = 0, heap_peak = 0;
// Simulated time a body copy may poll an open, silent socket before the run
// is reported as hung. The panel's HTTP client would poll it for ever.
const uint32_t HANG_MS = 600000;

struct Exchange {
    int status, tls_error;
    uint32_t elapsed_ms;
    bool chunked, no_length, hangs_up, expired, offline;
    size_t arrives;                // Body bytes that ever arrive.
    uint32_t pace_bytes, pace_ms;  // Zero bytes: all of it at once.
    std::string type, retry_after, location, body_file;
};
struct Route {
    std::string url;
    bool prefix;
    std::vector<Exchange> replies;
    size_t served;
};
std::vector<Route> routes;
std::string directory;

std::string field(const std::string &text) { return text == "-" ? std::string() : text; }

bool load(const char *path) {
    std::ifstream file(path);
    if (!file) return false;
    directory = path;
    const size_t slash = directory.find_last_of("/\\");
    directory = slash == std::string::npos ? std::string(".") : directory.substr(0, slash);
    std::string line;
    while (std::getline(file, line)) {
        if (!line.empty() && line[line.size() - 1] == '\r') line.erase(line.size() - 1);
        if (line.empty() || line[0] == '#') continue;
        std::vector<std::string> columns;
        std::stringstream stream(line);
        std::string column;
        while (std::getline(stream, column, '\t')) columns.push_back(column);
        if (columns.size() != 8) {
            fprintf(stderr, "index line needs 8 fields: %s\n", line.c_str());
            return false;
        }
        Exchange exchange = {atoi(columns[0].c_str()), 0, static_cast<uint32_t>(atol(columns[1].c_str())),
                             false, false, false, false, false, SIZE_MAX, 0, 0,
                             field(columns[3]), field(columns[4]), field(columns[5]), field(columns[6])};
        std::stringstream flags(field(columns[2]));
        std::string flag;
        bool stalls = false;
        while (std::getline(flags, flag, ',')) {
            char *rest = nullptr;
            if (flag == "chunked") exchange.chunked = true;
            else if (flag == "nolength") exchange.no_length = true;
            else if (flag == "expired") exchange.expired = true;
            else if (flag == "offline") exchange.offline = true;
            else if (flag.compare(0, 4, "tls=") == 0) exchange.tls_error = atoi(flag.c_str() + 4);
            else if (flag.compare(0, 6, "stall=") == 0) {
                exchange.arrives = strtoul(flag.c_str() + 6, nullptr, 10);
                stalls = true;
            } else if (flag.compare(0, 6, "close=") == 0) {
                exchange.arrives = strtoul(flag.c_str() + 6, nullptr, 10);
                exchange.hangs_up = true;
            } else if (flag.compare(0, 5, "pace=") == 0) {
                exchange.pace_bytes = static_cast<uint32_t>(strtoul(flag.c_str() + 5, &rest, 10));
                exchange.pace_ms = *rest == '/' ? static_cast<uint32_t>(strtoul(rest + 1, nullptr, 10)) : 0;
                if (!exchange.pace_bytes || !exchange.pace_ms) {
                    fprintf(stderr, "pace needs bytes/ms: %s\n", flag.c_str());
                    return false;
                }
            } else { fprintf(stderr, "unknown flag: %s\n", flag.c_str()); return false; }
        }
        // A body sent without a length ends by the far end closing, unless it stalls first.
        if (exchange.no_length && !stalls) exchange.hangs_up = true;
        std::string url = columns[7];
        const bool prefix = !url.empty() && url[url.size() - 1] == '*';
        if (prefix) url.erase(url.size() - 1);
        Route *route = nullptr;
        for (size_t i = 0; i < routes.size(); ++i)
            if (routes[i].url == url && routes[i].prefix == prefix) route = &routes[i];
        if (!route) {
            routes.push_back(Route{url, prefix, std::vector<Exchange>(), 0});
            route = &routes.back();
        }
        route->replies.push_back(exchange);
    }
    return true;
}
const Exchange *next(const std::string &url) {
    Route *found = nullptr;
    for (size_t i = 0; i < routes.size() && !found; ++i)
        if (!routes[i].prefix && routes[i].url == url) found = &routes[i];
    for (size_t i = 0; i < routes.size() && !found; ++i)
        if (routes[i].prefix && url.compare(0, routes[i].url.size(), routes[i].url) == 0) found = &routes[i];
    if (!found) return nullptr;
    const size_t index = found->served < found->replies.size() ? found->served : found->replies.size() - 1;
    ++found->served;
    return &found->replies[index];
}
void log(const char *format, ...) {
    va_list arguments;
    va_start(arguments, format);
    printf("LOG\t%lu\t", static_cast<unsigned long>(clock_ms));
    vprintf(format, arguments);
    printf("\n");
    va_end(arguments);
}
}  // namespace replay

// ---- Arduino stand-ins -----------------------------------------------------
class Stream {
public:
    virtual ~Stream() {}
    virtual size_t write(uint8_t value) = 0;
    virtual size_t write(const uint8_t *data, size_t length) = 0;
    virtual int available() = 0;
    virtual int read() = 0;
    virtual int peek() = 0;
    virtual void flush() = 0;
};
enum { WL_CONNECTED = 3, HTTPC_DISABLE_FOLLOW_REDIRECTS = 0, MALLOC_CAP_SPIRAM = 1, MALLOC_CAP_8BIT = 2 };
struct WiFiStandIn {
    int status() const { return replay::wifi_status; }
} WiFi;
uint32_t millis() { return replay::clock_ms; }
uint32_t pdMS_TO_TICKS(uint32_t milliseconds) { return milliseconds; }
void vTaskDelay(uint32_t ticks) { replay::clock_ms += ticks; }
#define log_i(...) replay::log(__VA_ARGS__)
#define log_w(...) replay::log(__VA_ARGS__)

// The JSON budget and the body buffers come from here. Sizes are tracked so a
// run can report the most the lookup held at once.
struct Block { size_t size; size_t padding; };
void *heap_caps_malloc(size_t size, int) {
    Block *block = static_cast<Block *>(malloc(sizeof(Block) + size));
    if (!block) return nullptr;
    block->size = size;
    replay::heap_now += size;
    if (replay::heap_now > replay::heap_peak) replay::heap_peak = replay::heap_now;
    return block + 1;
}
void heap_caps_free(void *pointer) {
    if (!pointer) return;
    Block *block = static_cast<Block *>(pointer) - 1;
    replay::heap_now -= block->size;
    free(block);
}
void *heap_caps_realloc(void *pointer, size_t size, int capabilities) {
    if (!pointer) return heap_caps_malloc(size, capabilities);
    Block *old = static_cast<Block *>(pointer) - 1;
    const size_t previous = old->size;
    Block *block = static_cast<Block *>(realloc(old, sizeof(Block) + size));
    if (!block) return nullptr;
    block->size = size;
    replay::heap_now = replay::heap_now - previous + size;
    if (replay::heap_now > replay::heap_peak) replay::heap_peak = replay::heap_now;
    return block + 1;
}

// ---- Socket and HTTP stand-ins ---------------------------------------------
struct IPAddress {};
struct mbedtls_x509_time { int year, mon, day, hour, min, sec; };
struct mbedtls_x509_crt {
    mbedtls_x509_time valid_from, valid_to;
    const mbedtls_x509_crt *next;
};
// Stands in for the core's TLS socket, far enough for the firmware's own
// client class to sit on it. A reply body arrives on the replay clock, and
// polls are answered as the core answers them: available() finds out that the
// far end has closed and closes this end, and connected() and read() ask
// through that same virtual call.
class WiFiClientSecure {
public:
    virtual ~WiFiClientSecure() {}
    void setCACert(const char *) { trust = "pem"; }
    void setCACertBundle(const uint8_t *) { trust = "bundle"; }
    void setHandshakeTimeout(uint32_t) {}
    void setTimeout(uint32_t) {}
    int lastError(char *, size_t) const { return error; }
    virtual int connect(const char *, uint16_t) {
        error = exchange_ ? exchange_->tls_error : -1;
        open_ = !error;
        return open_ ? 1 : 0;
    }
    virtual int connect(const char *host, uint16_t port, int32_t timeout) {
        _timeout = timeout;
        return connect(host, port);
    }
    virtual int connect(IPAddress, uint16_t) { return 0; }
    virtual int connect(IPAddress, uint16_t, int32_t) { return 0; }
    const mbedtls_x509_crt *getPeerCertificate() const {
        static const mbedtls_x509_crt in_date = {{2000, 1, 1, 0, 0, 0}, {2100, 1, 1, 0, 0, 0}, nullptr};
        static const mbedtls_x509_crt lapsed = {{2000, 1, 1, 0, 0, 0}, {2001, 1, 1, 0, 0, 0}, nullptr};
        return !open_ ? nullptr : exchange_->expired ? &lapsed : &in_date;
    }
    virtual int available() {
        if (!open_) return 0;
        const size_t arrived = arrived_by_now();
        if (arrived > taken_) return static_cast<int>(arrived - taken_);
        if (!exchange_->hangs_up || taken_ < last_byte()) return 0;
        stop();
        return -0x7880;  // The core hands back the TLS layer's "peer closed" code.
    }
    virtual uint8_t connected() {
        available();
        return open_ ? 1 : 0;
    }
    virtual void stop() { open_ = false; }
    int read(uint8_t *buffer, size_t size) {
        const int waiting = available();
        if (waiting <= 0) return -1;
        const size_t count = size < static_cast<size_t>(waiting) ? size : static_cast<size_t>(waiting);
        memcpy(buffer, body_.data() + taken_, count);
        taken_ += count;
        return static_cast<int>(count);
    }
    // What the next connection will meet, and the body it then carries.
    void expect(const replay::Exchange *exchange) { exchange_ = exchange; }
    void carry(const std::string &body) {
        body_ = body;
        taken_ = 0;
        carried_at_ = replay::clock_ms;
    }
    int error = 0;
    const char *trust = "none";
protected:
    int _timeout = 0;
private:
    size_t last_byte() const { return exchange_->arrives < body_.size() ? exchange_->arrives : body_.size(); }
    size_t arrived_by_now() const {
        const size_t last = last_byte();
        if (!exchange_->pace_bytes) return last;
        const uint64_t pieces = 1 + static_cast<uint32_t>(replay::clock_ms - carried_at_) / exchange_->pace_ms;
        const uint64_t paced = pieces * exchange_->pace_bytes;
        return paced < last ? static_cast<size_t>(paced) : last;
    }
    const replay::Exchange *exchange_ = nullptr;
    std::string body_;
    size_t taken_ = 0;
    uint32_t carried_at_ = 0;
    bool open_ = false;
};
class HTTPClient {
public:
    void setConnectTimeout(int timeout) { connect_timeout_ = timeout; }
    void setTimeout(int) {}
    void setFollowRedirects(int) {}
    void setUserAgent(const char *agent) { agent_ = agent; }
    void collectHeaders(const char **names, size_t count) {
        collected_.assign(names, names + count);
    }
    bool begin(WiFiClientSecure &client, const String &url) {
        client_ = &client;
        url_ = url;
        return true;
    }
    int GET() {
        ++replay::requests;
        reply_ = replay::next(url_);
        body_.clear();
        int status = -1;
        uint32_t elapsed = 250;
        if (!reply_) printf("MISSING\t%s\n", url_.c_str());
        else {
            status = reply_->status;
            elapsed = reply_->elapsed_ms;
            if (!reply_->body_file.empty()) {
                std::ifstream file((replay::directory + "/" + reply_->body_file).c_str(), std::ios::binary);
                if (!file) {
                    fprintf(stderr, "missing body file: %s\n", reply_->body_file.c_str());
                    exit(2);
                }
                std::stringstream content;
                content << file.rdbuf();
                body_ = content.str();
            }
        }
        // The connection is made by the firmware's own client class, checks and all.
        client_->expect(reply_);
        const size_t slash = url_.find('/', 8);
        const std::string host = url_.substr(8, slash == std::string::npos ? slash : slash - 8);
        if (!client_->connect(host.c_str(), 443, connect_timeout_)) status = -1;
        if (reply_ && reply_->offline) {
            replay::wifi_status = 0;
            status = -1;
        }
        printf("REQUEST\t%u\t%lu\t%d\t%s\t%s\t%s\n", replay::requests, static_cast<unsigned long>(replay::clock_ms),
               status, client_->trust, agent_.c_str(), url_.c_str());
        replay::clock_ms += elapsed;
        client_->carry(body_);
        if (replay::cancel_after && replay::requests >= replay::cancel_after) replay::cancelled = true;
        return status;
    }
    // Like the real client, only a header asked for with collectHeaders() is kept.
    String header(const char *name) const {
        if (!reply_) return String();
        bool kept = false;
        for (size_t i = 0; i < collected_.size(); ++i) kept = kept || collected_[i] == name;
        if (!kept) return String();
        const std::string wanted = name;
        if (wanted == "Location") return reply_->location;
        if (wanted == "Content-Type") return reply_->type;
        if (wanted == "Retry-After") return reply_->retry_after;
        return String();
    }
    int getSize() const {
        return reply_ && !reply_->chunked && !reply_->no_length ? static_cast<int>(body_.size()) : -1;
    }
    // The core's copy loop: take what is waiting, sleep a millisecond when
    // nothing is, and leave when the socket reports closed or the count it
    // expects has come. Like the core it keeps no clock, so a body that stalls
    // on an open socket holds it here until the socket itself is closed.
    int writeToStream(Stream *stream) {
        if (!connected()) return failed(-4);
        // Inside a chunk the core knows the count too; one chunk stands for a chunked body.
        const int expected = reply_->no_length ? -1 : static_cast<int>(body_.size());
        int left = expected, written = 0;
        uint8_t block[1024];
        const uint32_t began = replay::clock_ms;
        while (connected() && (left > 0 || left == -1)) {
            int count = client_->available();
            if (count <= 0) {
                vTaskDelay(1);
                if (static_cast<uint32_t>(replay::clock_ms - began) < replay::HANG_MS) continue;
                printf("HUNG\t%s\n", url_.c_str());
                exit(4);
            }
            if (left > 0 && count > left) count = left;
            if (count > static_cast<int>(sizeof(block))) count = static_cast<int>(sizeof(block));
            count = client_->read(block, static_cast<size_t>(count));
            if (count <= 0) continue;
            if (stream->write(block, static_cast<size_t>(count)) != static_cast<size_t>(count)) return failed(-10);
            written += count;
            if (left > 0) left -= count;
        }
        if (expected > 0 && written != expected) return failed(-10);
        return written;
    }
    void end() {
        if (client_) client_->stop();
    }
private:
    // As the core: an available byte counts as connected, whatever the socket says.
    bool connected() { return client_->available() > 0 || client_->connected(); }
    int failed(int code) {
        if (connected()) client_->stop();
        return code;
    }
    WiFiClientSecure *client_ = nullptr;
    const replay::Exchange *reply_ = nullptr;
    int connect_timeout_ = 0;
    std::string url_, agent_, body_;
    std::vector<std::string> collected_;
};
// Stands in for SHA-256 only to give each job a card key. Not a digest.
int mbedtls_sha256_ret(const uint8_t *data, size_t size, uint8_t digest[32], int) {
    uint32_t state = 2166136261u;
    for (size_t i = 0; i < 32; ++i) {
        for (size_t j = 0; j < size; ++j) state = (state ^ data[j] ^ static_cast<uint32_t>(i)) * 16777619u;
        digest[i] = static_cast<uint8_t>(state >> 13);
    }
    return 0;
}

namespace {
#include "artwork_lookup_constants.inc"

ArtworkConfig configuration;
char ntp_server[64] = "pool.ntp.org";
// No card until --card puts one in: nothing is read back or kept, so every
// job is looked up and none puts its question to the catalog afterwards.
bool sd_ready = false, ntp_started = false, have_http = false;
uint32_t last_http = 0;

// A job is replaced either after a numbered request or at a point in time.
bool current(uint32_t) {
    return !replay::cancelled &&
           !(replay::cancel_timed && static_cast<int32_t>(replay::clock_ms - replay::cancel_at) >= 0);
}
bool active(const Job &job, uint32_t started) {
    return current(job.id) && static_cast<uint32_t>(millis() - started) < JOB_MS;
}
bool clock_ready() { return true; }
// The card's clock runs with the replay's, from a date the firmware accepts.
uint64_t epoch() { return 1800000000ULL + replay::clock_ms / 1000; }

#include "artwork_lookup_client.inc"

void configTime(long, int, const char *) {}
void mount_card() {}
unsigned uxTaskGetStackHighWaterMark(void *) { return 0; }
// Reads the frame header the way the panel's decoder would accept it:
// baseline only, 8-bit, grey or three components, edges within the limit.
// The panel's decoder also fails on an image cut short of its end marker.
bool decode_jpeg(const Job &job, uint32_t started, const uint8_t *data, size_t length, ArtworkResult &result) {
    if (!active(job, started) || length < 4 || length > JPEG_MAX || data[0] != 0xFF || data[1] != 0xD8 ||
        data[length - 2] != 0xFF || data[length - 1] != 0xD9) return false;
    for (size_t at = 2; at + 4 <= length;) {
        if (data[at] != 0xFF) return false;
        const uint8_t marker = data[at + 1];
        if (marker == 0xFF) { ++at; continue; }
        if (marker == 0x01 || (marker >= 0xD0 && marker <= 0xD8)) { at += 2; continue; }
        const size_t size = (static_cast<size_t>(data[at + 2]) << 8) | data[at + 3];
        if (size < 2 || at + 2 + size > length) return false;
        if (marker == 0xC0) {
            if (size < 8 || data[at + 4] != 8) return false;
            const unsigned height = (data[at + 5] << 8) | data[at + 6], width = (data[at + 7] << 8) | data[at + 8];
            if (!width || !height || width > IMAGE_EDGE_MAX || height > IMAGE_EDGE_MAX ||
                (data[at + 9] != 1 && data[at + 9] != 3)) return false;
            result.width = static_cast<uint16_t>(width);
            result.height = static_cast<uint16_t>(height);
            return true;
        }
        // Any other frame type (progressive, extended, lossless, arithmetic)
        // or image data before a frame header.
        if ((marker >= 0xC1 && marker <= 0xCF && marker != 0xC4 && marker != 0xC8 && marker != 0xCC) ||
            marker == 0xDA) return false;
        at += 2 + size;
    }
    return false;
}

#include "artwork_lookup_card.inc"
#include "artwork_lookup_cached.inc"
#include "artwork_lookup_network.inc"
#include "artwork_lookup_process.inc"

const char *name(ArtworkStatus status) {
    switch (status) {
    case ArtworkStatus::Ready: return "Ready";
    case ArtworkStatus::NoMatch: return "NoMatch";
    case ArtworkStatus::Offline: return "Offline";
    case ArtworkStatus::ClockUnavailable: return "ClockUnavailable";
    case ArtworkStatus::TrustUnavailable: return "TrustUnavailable";
    case ArtworkStatus::NetworkError: return "NetworkError";
    case ArtworkStatus::InvalidImage: return "InvalidImage";
    case ArtworkStatus::StorageError: return "StorageError";
    }
    return "?";
}
bool copy(char *out, const std::string &text) {
    if (text.size() > TEXT_MAX) return false;
    memcpy(out, text.c_str(), text.size() + 1);
    return true;
}
void run(uint32_t id, const std::string &artist, const std::string &album, const std::string &title) {
    Job job = {};
    job.id = id;
    if (!copy(job.title, title) || !copy(job.artist, artist) || !copy(job.album, album)) {
        printf("RESULT\tstatus=Rejected\n");
        return;
    }
    const uint32_t began = millis();
    const unsigned before = replay::requests;
    replay::cancel_timed = replay::cancel_in != 0;
    replay::cancel_at = began + replay::cancel_in;
    replay::heap_peak = replay::heap_now;
    Store store;
    const ArtworkResult result = process(job, store);
    // keep_s is how long the worker would keep a miss on the card.
    printf("RESULT\tstatus=%s\tsource=%s\tstore=%s\tkeep_s=%lu\tbytes=%lu\twidth=%u\theight=%u\tms=%lu\trequests=%u\theap_peak=%lu\tfrom_card=%u\n",
           name(result.status), result.release_group,
           !store.wanted ? "none" : store.negative ? "miss" : "cover",
           static_cast<unsigned long>(store.wanted && store.negative ? store.negative_seconds : 0),
           static_cast<unsigned long>(store.length), result.width, result.height,
           static_cast<unsigned long>(millis() - began), replay::requests - before,
           static_cast<unsigned long>(replay::heap_peak), static_cast<unsigned>(result.from_cache));
    // As the worker does it: the result goes to the screen, then to the card.
    if (store.wanted && current(job.id)) {
        const unsigned asked = replay::requests;
        const uint32_t then = millis();
        file_result(job, store);
        printf("FILED\trequests=%u\tfiling_ms=%lu\n", replay::requests - asked,
               static_cast<unsigned long>(millis() - then));
    }
    heap_caps_free(store.jpeg);
}
}  // namespace

int main(int argc, char **argv) {
    static const uint8_t bundle[1] = {0};
    configuration.ca_bundle = bundle;
    configuration.archive_ca_pem = "anchor";
    std::string artist, album, title;
    uint32_t id = 0;
    for (int i = 1; i < argc; ++i) {
        const std::string option = argv[i];
        const bool valued = option != "--run" && option != "--offline" && option != "--online" && option != "--card";
        if (valued && ++i == argc) { fprintf(stderr, "%s needs a value\n", option.c_str()); return 2; }
        if (option == "--index") {
            if (!replay::load(argv[i])) { fprintf(stderr, "cannot read index %s\n", argv[i]); return 2; }
        } else if (option == "--artist") artist = argv[i];
        else if (option == "--album") album = argv[i];
        else if (option == "--title") title = argv[i];
        else if (option == "--advance") replay::clock_ms += static_cast<uint32_t>(atol(argv[i]));
        else if (option == "--cancel-after") replay::cancel_after = replay::requests + static_cast<unsigned>(atoi(argv[i]));
        else if (option == "--cancel-in") replay::cancel_in = static_cast<uint32_t>(atol(argv[i]));
        else if (option == "--offline") replay::wifi_status = 0;
        else if (option == "--online") replay::wifi_status = WL_CONNECTED;
        else if (option == "--card") {
            // An empty card, mounted and tidied as the panel does it.
            memory_card::blank();
            SD.mkdir(CACHE_DIR);
            sd_ready = true;
            clean_incomplete_cache();
        }
        else if (option == "--run") {
            run(++id, artist, album, title);
            replay::cancelled = replay::cancel_timed = false;
            replay::cancel_after = 0;
            replay::cancel_in = 0;
        } else { fprintf(stderr, "unknown option %s\n", option.c_str()); return 2; }
    }
    if (replay::heap_now) { fprintf(stderr, "lookup leaked %lu bytes\n", static_cast<unsigned long>(replay::heap_now)); return 3; }
    return 0;
}
