// Native CrowPanel artwork worker; see ../lib/artwork_trust/README.md for trust provenance.
#include "artwork.h"
#include "artwork_backoff.h"
#include "artwork_network_budget.h"
#include "artwork_tls_policy.h"
#include "album_fallback.h"
#include "apple_catalog.h"
#include "artist_aliases.h"
#include "matching.h"
#include "tls_time.h"

#include <Arduino.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <SD.h>
#include <SPI.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <esp_heap_caps.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include <mbedtls/sha256.h>
#include <time.h>
#include <vector>
#include <lvgl.h>
#include <src/extra/libs/sjpg/tjpgd.h>

#if !LV_USE_SJPG
#error "Artwork worker needs LV_USE_SJPG=1 in its isolated LVGL config"
#endif
#if JD_FORMAT != 0
#error "Artwork RGB565 conversion expects LVGL TJpgDec JD_FORMAT=0 (RGB888)"
#endif

// Which catalogs the worker may ask, fixed at build time:
//   0  MusicBrainz and the Cover Art Archive only (Deezer after an archive 404).
//      The default. Apple is never contacted, and a cover that a build with
//      Apple's catalog left on the card is looked up again, not shown.
//   1  The same, then Apple's catalog search when they yield no cover.
//   2  Apple's catalog search first, then MusicBrainz as above.
// Apple's search lists an album under the same words an Apple Music listener's
// metadata carries, edition labels included; see include/apple_catalog.h.
// It stays out unless the builder asks for it, because its terms of use are
// the builder's to accept: https://performance-partners.apple.com/search-api
#ifndef ARTWORK_APPLE_CATALOG
#define ARTWORK_APPLE_CATALOG 0
#endif

namespace {
constexpr size_t TEXT_MAX = 96, JSON_MAX = 48 * 1024, JPEG_MAX = 128 * 1024;
constexpr size_t JSON_HEAP_MAX = 96 * 1024, CACHE_BYTES = 8 * 1024 * 1024;
constexpr size_t CACHE_ENTRIES = 64, DIRECTORY_SCAN_MAX = 256, SEARCH_LIMIT = 8;
constexpr uint16_t IMAGE_EDGE_MAX = 256;
constexpr uint32_t JOB_MS = 45000, HTTP_GAP_MS = 1100, NEGATIVE_SECONDS = 86400;
// MusicBrainz repeats every alias of a credited artist in each result, so
// eight results for a famous artist pass 80 KB. That reply is read through a
// filter which keeps only the fields selection uses.
constexpr size_t MUSICBRAINZ_JSON_MAX = 256 * 1024, MUSICBRAINZ_HEAP_MAX = 192 * 1024;
// A page of 25 songs has measured up to 43 KB.
constexpr size_t APPLE_JSON_MAX = 96 * 1024;
constexpr uint32_t RETRY_MS = 60000, RETRY_MAX_MS = 300000, APPLE_HOLD_MS = 600000;
// A reply body that stops arriving is given this long before its connection
// is closed. TLS hands data over a record at a time, up to 16 KB, so a slow
// download that is still alive shows gaps; the limit sits well above them.
constexpr uint32_t BODY_IDLE_MS = 10000;
// A miss found while a catalog of this build was being left alone is kept
// only this long, about one track, so the album is asked about again soon
// after that catalog is back.
constexpr uint32_t PARTIAL_NEGATIVE_SECONDS = 300;
const char CACHE_DIR[] = "/bm83-artwork";
const char USER_AGENT[] =
    "BM83-CrowPanel/0.1 (https://github.com/bwedderburn/BM83-ESP32-S3-Nextion)";
// MusicBrainz asks clients for a contact address. Apple's search does not.
const char APPLE_USER_AGENT[] = "BM83-CrowPanel/0.1";
const char META_MAGIC_V1[8] = {'B','M','A','R','T','0','0','1'};
const char META_MAGIC_V2[8] = {'B','M','A','R','T','0','0','2'};
const char META_MAGIC_V3[8] = {'B','M','A','R','T','0','0','3'};
const char META_MAGIC_V4[8] = {'B','M','A','R','T','0','0','4'};
const char META_MAGIC_V5[8] = {'B','M','A','R','T','0','0','5'};
// Same layout/MB identity and keys; old misses must retry declared aliases.
const char META_MAGIC_V6[8] = {'B','M','A','R','T','0','0','6'};
// Same layout and keys. Old misses must retry the edition-label, preferred-type
// and truncated-page rules and the catalog source. A cover's identity may now
// be "apple:<collectionId>" as well as a MusicBrainz release-group id.
const char META_MAGIC_V7[8] = {'B','M','A','R','T','0','0','7'};
// Same layout. A record is kept for an album's name as before, or for one
// title of it when the name may belong to two albums; see file_result(). The
// format before kept every catalog cover for the album's name unchecked, so
// one of its catalog covers is looked up once more. A miss names the catalogs
// its build asks, and counts only in a build that asks the same ones.
const char META_MAGIC[8] = {'B','M','A','R','T','0','0','8'};
const char *const MISS_ASKED = ARTWORK_APPLE_CATALOG ? "asked:am" : "asked:m";
// The catalogs this build asks, in order: 'a' Apple's, 'm' MusicBrainz.
const char *const SOURCE_ORDER = ARTWORK_APPLE_CATALOG == 2 ? "am" : ARTWORK_APPLE_CATALOG == 1 ? "ma" : "m";

struct Job {
    uint32_t id;
    char title[TEXT_MAX + 1], artist[TEXT_MAX + 1], album[TEXT_MAX + 1];
};
struct Meta {
    char magic[8];
    uint64_t used, negative_until;
    uint8_t negative;
    char group[37];
};
struct Entry { String hash; Meta meta; size_t bytes; };
QueueHandle_t jobs = nullptr;
portMUX_TYPE result_mux = portMUX_INITIALIZER_UNLOCKED;
uint32_t current_id = 0;
bool has_result = false, have_job = false;
bool suspended = false, worker_busy = false;
ArtworkResult pending;
Job last_job = {};
ArtworkConfig configuration;
char ntp_server[64];
SPIClass card_spi(FSPI);
bool sd_ready = false, spi_started = false, ntp_started = false;
uint32_t last_mount_try = 0, last_http = 0;
bool have_http = false;
void clean_incomplete_cache();

bool current(uint32_t id) {
    portENTER_CRITICAL(&result_mux);
    const bool yes = id == current_id && !suspended;
    portEXIT_CRITICAL(&result_mux);
    return yes;
}
bool active(const Job &job, uint32_t started) {
    return current(job.id) && static_cast<uint32_t>(millis() - started) < JOB_MS;
}
bool clock_ready() {
    const time_t now = time(nullptr);
    return now >= 1704067200LL && now < 4102444800LL;
}
uint64_t epoch() { return clock_ready() ? static_cast<uint64_t>(time(nullptr)) : 0; }
class TimeCheckedClient : public WiFiClientSecure {
public:
    int connect(const char *host, uint16_t port, int32_t timeout) override {
        _timeout = timeout;
        return checked_connect(host, port);
    }
    int connect(const char *host, uint16_t port) override {
        _timeout = 4000;
        return checked_connect(host, port);
    }
    // HTTPClient uses the hostname overload. An IP-only connection cannot
    // establish the intended service hostname, so refuse that path entirely.
    int connect(IPAddress, uint16_t) override { return 0; }
    int connect(IPAddress, uint16_t, int32_t) override { return 0; }
    // From here until end_body_watch() a poll that finds nothing waiting
    // closes the connection once the job is over or the body has gone quiet.
    void watch_body(const Job &job, uint32_t started) {
        watched_ = &job;
        started_ = started;
        artwork_network_budget::body_watch_start(watch_, millis());
    }
    // True if the watch closed the connection: the body copied is not whole.
    bool end_body_watch() { return artwork_network_budget::body_watch_end(watch_); }
    // HTTPClient learns the socket's state only by polling it, and every poll
    // comes through this call: its own, and the ones inside connected() and
    // read(). While it copies a body it has no clock, so the watch is kept here.
    int available() override {
        const int waiting = WiFiClientSecure::available();
        if (waiting > 0) {
            artwork_network_budget::body_watch_fed(watch_);
            return waiting;
        }
        if (!watch_.armed) return waiting;
        const uint32_t now = millis();
        const bool alive = active(*watched_, started_);
        if (!artwork_network_budget::body_watch_starved(watch_, now, alive, BODY_IDLE_MS)) return waiting;
        log_i("[artwork-fetch] body-cut reason=%s quiet_ms=%lu", alive ? "quiet" : "job-over",
              static_cast<unsigned long>(now - watch_.quiet_since));
        stop();
        return 0;
    }
private:
    const Job *watched_ = nullptr;  // Set whenever watch_ is armed.
    uint32_t started_ = 0;
    artwork_network_budget::BodyWatch watch_ = artwork_network_budget::BodyWatch();
    int checked_connect(const char *host, uint16_t port) {
        if (!clock_ready() || !host || !*host || port != 443) return 0;
        // Qualified call avoids re-entering our overloads. Base TLS verifies
        // the trusted issuer chain and DNS hostname; this SDK omits date checks.
        if (!WiFiClientSecure::connect(host, port)) return 0;
        const time_t now = time(nullptr);
        struct tm utc;
        if (!clock_ready() || !gmtime_r(&now, &utc)) { stop(); return 0; }
        const artwork_tls_time::Date current = {
            utc.tm_year + 1900, utc.tm_mon + 1, utc.tm_mday,
            utc.tm_hour, utc.tm_min, utc.tm_sec
        };
        const mbedtls_x509_crt *certificate = getPeerCertificate();
        if (!certificate) { stop(); return 0; }
        unsigned depth = 0;
        for (; certificate; certificate = certificate->next) {
            if (++depth > 16) { stop(); return 0; }
            const auto &from = certificate->valid_from;
            const auto &until = certificate->valid_to;
            if (!artwork_tls_time::certificate_valid_now(
                    {from.year, from.mon, from.day, from.hour, from.min, from.sec},
                    {until.year, until.mon, until.day, until.hour, until.min, until.sec}, current)) {
                log_w("[artwork-tls] host=%s error=certificate-date", host);
                stop();
                return 0;
            }
        }
        // No HTTP request or metadata has been written before this success.
        return 1;
    }
};
void publish(ArtworkResult result) {
    uint16_t *old = nullptr;
    portENTER_CRITICAL(&result_mux);
    if (result.request_id == current_id && !suspended) {
        if (has_result) old = pending.rgb565;
        pending = result;
        has_result = true;
    } else old = result.rgb565;
    portEXIT_CRITICAL(&result_mux);
    artwork_release(old);
}
void mount_card() {
    if (sd_ready) return;
    if (spi_started && static_cast<uint32_t>(millis() - last_mount_try) < 60000) return;
    last_mount_try = millis();
    if (!spi_started) {
        card_spi.begin(12, 13, 11, 10);
        spi_started = true;
    }
    // Explicit false: a failed mount must never erase or format the user's card.
    sd_ready = SD.begin(10, card_spi, 4000000, "/sd", 5, false);
    if (sd_ready && !SD.exists(CACHE_DIR)) sd_ready = SD.mkdir(CACHE_DIR);
    if (sd_ready) {
        File folder = SD.open(CACHE_DIR);
        sd_ready = folder && folder.isDirectory();
        folder.close();
        if (sd_ready) clean_incomplete_cache();
    }
}
String path_for(const String &hash, const char *suffix) {
    return String(CACHE_DIR) + "/aw-" + hash + suffix;
}
// The card name of what is kept for an album, or with 'titled' for one title
// of it. Normalized text holds no control character, so neither key can be
// taken for the other. A track without an album has the first key only.
bool cache_hash(const Job &job, bool titled, String &hash) {
    const std::string artist = artwork_matching::normalized_key(job.artist);
    const std::string album = artwork_matching::normalized_key(job.album, true);
    const std::string title = artwork_matching::normalized_key(job.title, true);
    if (artist.empty() || (album.empty() && title.empty())) return false;
    if (titled && (album.empty() || title.empty())) return false;
    std::string key = artist + "\x1f" + (album.empty() ? "track:" + title : "album:" + album);
    if (titled) key += std::string("\x1f") + "title:" + title;
    uint8_t digest[32];
    if (mbedtls_sha256_ret(reinterpret_cast<const uint8_t *>(key.data()), key.size(), digest, 0) != 0) return false;
    static const char HEX_DIGITS[] = "0123456789abcdef";
    char output[65];
    for (size_t i = 0; i < 32; ++i) {
        output[i * 2] = HEX_DIGITS[digest[i] >> 4];
        output[i * 2 + 1] = HEX_DIGITS[digest[i] & 15];
    }
    output[64] = 0;
    hash = output;
    return true;
}
bool managed_name(const String &name, const char *suffix, String &hash) {
    const int slash = name.lastIndexOf('/');
    const String leaf = slash < 0 ? name : name.substring(slash + 1);
    if (leaf.length() != 3 + 64 + strlen(suffix) || !leaf.startsWith("aw-") || !leaf.endsWith(suffix)) return false;
    hash = leaf.substring(3, 67);
    for (size_t i = 0; i < 64; ++i)
        if (!((hash[i] >= '0' && hash[i] <= '9') || (hash[i] >= 'a' && hash[i] <= 'f'))) return false;
    return true;
}
bool read_meta(const String &hash, Meta &meta) {
    File file = SD.open(path_for(hash, ".meta"), FILE_READ);
    return file && file.size() == sizeof(meta) &&
           file.read(reinterpret_cast<uint8_t *>(&meta), sizeof(meta)) == sizeof(meta) &&
           (memcmp(meta.magic, META_MAGIC, sizeof(META_MAGIC)) == 0 ||
            memcmp(meta.magic, META_MAGIC_V1, sizeof(META_MAGIC_V1)) == 0 ||
            memcmp(meta.magic, META_MAGIC_V2, sizeof(META_MAGIC_V2)) == 0 ||
            memcmp(meta.magic, META_MAGIC_V3, sizeof(META_MAGIC_V3)) == 0 ||
            memcmp(meta.magic, META_MAGIC_V4, sizeof(META_MAGIC_V4)) == 0 ||
            memcmp(meta.magic, META_MAGIC_V5, sizeof(META_MAGIC_V5)) == 0 ||
            memcmp(meta.magic, META_MAGIC_V6, sizeof(META_MAGIC_V6)) == 0 ||
            memcmp(meta.magic, META_MAGIC_V7, sizeof(META_MAGIC_V7)) == 0) && meta.negative <= 1 &&
           meta.group[36] == '\0' &&
           (meta.negative || artwork_matching::valid_mbid(meta.group) ||
            // Only these two formats ever stored a catalog identity.
            ((memcmp(meta.magic, META_MAGIC, sizeof(META_MAGIC)) == 0 ||
              memcmp(meta.magic, META_MAGIC_V7, sizeof(META_MAGIC_V7)) == 0) &&
             apple_catalog::valid_source_id(meta.group)));
}
void clean_incomplete_cache() {
    // The aw-<SHA256> namespace belongs exclusively to this cache. Leave all
    // other names/directories untouched, including inside our cache folder.
    File folder = SD.open(CACHE_DIR);
    size_t scanned = 0;
    for (;;) {
        // Names only. Opening each entry would search this folder twice more.
        bool directory = false;
        const String name = folder.getNextFileName(&directory);
        if (!name.length() || ++scanned > DIRECTORY_SCAN_MAX) break;
        if (directory) continue;
        String hash;
        if (managed_name(name, ".jpg.part", hash)) SD.remove(path_for(hash, ".jpg.part"));
        else if (managed_name(name, ".meta.part", hash)) SD.remove(path_for(hash, ".meta.part"));
        else if (managed_name(name, ".jpg", hash)) {
            Meta meta;
            if (!read_meta(hash, meta) || meta.negative) SD.remove(path_for(hash, ".jpg"));
        }
    }
}
bool replace_file(const String &temporary, const String &destination) {
    // FAT rename need not overwrite an existing file. Both paths are private,
    // derived solely from our fixed prefix and SHA256 key, never source text.
    if (SD.exists(destination) && !SD.remove(destination)) return false;
    return SD.rename(temporary, destination);
}
bool write_meta(const String &hash, const Meta &meta) {
    const String temporary = path_for(hash, ".meta.part");
    File file = SD.open(temporary, FILE_WRITE);
    if (!file) return false;
    const bool okay = file.write(reinterpret_cast<const uint8_t *>(&meta), sizeof(meta)) == sizeof(meta);
    file.flush();
    file.close();
    if (!okay) { SD.remove(temporary); return false; }
    return replace_file(temporary, path_for(hash, ".meta"));
}
void remove_entry(const String &hash) {
    // Only called after validating this exact entry's metadata magic.
    SD.remove(path_for(hash, ".jpg"));
    SD.remove(path_for(hash, ".meta"));
}
// Removes the least recently used of the collected entries from the card.
void evict_oldest(std::vector<Entry> &entries, size_t &total) {
    size_t oldest = 0;
    for (size_t i = 1; i < entries.size(); ++i)
        if (entries[i].meta.used < entries[oldest].meta.used) oldest = i;
    remove_entry(entries[oldest].hash);
    total -= entries[oldest].bytes;
    entries.erase(entries.begin() + oldest);
}
bool cache_room(const String &protected_hash, size_t incoming) {
    File folder = SD.open(CACHE_DIR);
    if (!folder || !folder.isDirectory()) return false;
    std::vector<Entry> entries;
    entries.reserve(CACHE_ENTRIES + 2);
    size_t total = 0, scanned = 0;
    for (;;) {
        // Names only, as in clean_incomplete_cache(): each open of an entry
        // is a fresh search of this folder, and the scan runs on every store.
        bool directory = false;
        const String name = folder.getNextFileName(&directory);
        if (!name.length()) break;
        if (++scanned > DIRECTORY_SCAN_MAX) return false;  // Preserve unexpected contents.
        String hash;
        Meta meta;
        if (directory || !managed_name(name, ".meta", hash) || hash == protected_hash ||
            !read_meta(hash, meta)) continue;
        size_t size = 0;
        if (!meta.negative) {  // A stored miss has no image to look for.
            File image = SD.open(path_for(hash, ".jpg"), FILE_READ);
            size = image ? image.size() : 0;
            image.close();
        }
        if (size > JPEG_MAX) { remove_entry(hash); continue; }
        entries.push_back({hash, meta, size});
        total += size;
        // A card can hold more records than this build keeps: a build that
        // does not know this format adds its own beside them. Trim while
        // scanning, so that the list stays bounded and such a card is brought
        // back within the limit by the first store.
        if (entries.size() > CACHE_ENTRIES + 1) evict_oldest(entries, total);
    }
    folder.close();
    while (entries.size() + 1 > CACHE_ENTRIES || total + incoming > CACHE_BYTES) {
        if (entries.empty()) return false;
        evict_oldest(entries, total);
    }
    return true;
}
bool store_cache(const String &hash, const char *group, const uint8_t *jpeg, size_t size, bool negative,
                 uint32_t negative_seconds = NEGATIVE_SECONDS) {
    if (!sd_ready || (!negative && (!jpeg || size == 0 || size > JPEG_MAX)) || !cache_room(hash, size)) return false;
    Meta meta = {};
    memcpy(meta.magic, META_MAGIC, sizeof(META_MAGIC));
    meta.used = epoch();
    meta.negative = negative;
    meta.negative_until = negative && meta.used ? meta.used + negative_seconds : 0;
    // A miss names the catalogs this build asks where a cover names its album.
    const char *identity = negative ? MISS_ASKED : group;
    if (identity) strncpy(meta.group, identity, 36);
    if (!negative) {
        const String temporary = path_for(hash, ".jpg.part");
        File file = SD.open(temporary, FILE_WRITE);
        if (!file) return false;
        const bool okay = file.write(jpeg, size) == size;
        file.flush();
        file.close();
        if (!okay) { SD.remove(temporary); return false; }
        if (!replace_file(temporary, path_for(hash, ".jpg"))) return false;
    } else {
        // This hash belongs to our managed entry; no other card data is touched.
        Meta existing;
        if (read_meta(hash, existing)) SD.remove(path_for(hash, ".jpg"));
    }
    return write_meta(hash, meta);
}
struct JpegSource {
    const uint8_t *data;
    size_t length, offset;
    uint16_t *pixels;
    uint16_t width, height;
    const Job *job;
    uint32_t started;
};
size_t jpeg_input(JDEC *decoder, uint8_t *buffer, size_t count) {
    auto &source = *static_cast<JpegSource *>(decoder->device);
    if (!active(*source.job, source.started)) return 0;
    const size_t remaining = source.length - source.offset;
    if (count > remaining) count = remaining;
    if (buffer) memcpy(buffer, source.data + source.offset, count);
    source.offset += count;
    return count;
}
int jpeg_output(JDEC *decoder, void *data, JRECT *rect) {
    auto &source = *static_cast<JpegSource *>(decoder->device);
    if (!active(*source.job, source.started) || rect->right >= source.width || rect->bottom >= source.height) return 0;
    const auto *rgb = static_cast<const uint8_t *>(data);  // LVGL TJpgDec uses JD_FORMAT=0.
    for (uint16_t y = rect->top; y <= rect->bottom; ++y) {
        for (uint16_t x = rect->left; x <= rect->right; ++x) {
            const uint16_t pixel = ((rgb[0] & 0xF8) << 8) | ((rgb[1] & 0xFC) << 3) | (rgb[2] >> 3);
            source.pixels[static_cast<size_t>(y) * source.width + x] = pixel;
            rgb += 3;
        }
    }
    return 1;
}
bool decode_jpeg(const Job &job, uint32_t started, const uint8_t *data, size_t length, ArtworkResult &result) {
    if (length < 4 || length > JPEG_MAX || data[0] != 0xFF || data[1] != 0xD8) return false;
    void *work = heap_caps_malloc(4096, MALLOC_CAP_8BIT);
    if (!work) return false;
    JpegSource source = {data, length, 0, nullptr, 0, 0, &job, started};
    JDEC decoder;
    JRESULT status = jd_prepare(&decoder, jpeg_input, work, 4096, &source);
    if (status == JDR_OK && decoder.width > 0 && decoder.height > 0 &&
        decoder.width <= IMAGE_EDGE_MAX && decoder.height <= IMAGE_EDGE_MAX) {
        source.width = decoder.width;
        source.height = decoder.height;
        source.pixels = static_cast<uint16_t *>(heap_caps_malloc(
            static_cast<size_t>(source.width) * source.height * 2, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
        if (source.pixels) status = jd_decomp(&decoder, jpeg_output, 0);
        else status = JDR_MEM1;
    } else status = JDR_FMT1;
    heap_caps_free(work);
    if (status != JDR_OK) { artwork_release(source.pixels); return false; }
    result.rgb565 = source.pixels;
    result.width = source.width;
    result.height = source.height;
    return true;
}
bool cached(const Job &job, uint32_t started, const String &hash, ArtworkResult &result) {
    if (!sd_ready) return false;
    Meta meta;
    if (!read_meta(hash, meta)) return false;
    const bool present_format = memcmp(meta.magic, META_MAGIC, sizeof(META_MAGIC)) == 0;
    if (meta.negative) {
        // Legacy entries still belong to this cache for cleanup/eviction,
        // but an old matcher's miss must not hide newly supported artwork.
        // Nor may the miss of a build that asked other catalogs than this one.
        if (!present_format || strcmp(meta.group, MISS_ASKED) != 0) return false;
        if (!epoch() || epoch() >= meta.negative_until) return false;
        result.status = ArtworkStatus::NoMatch;
        result.from_cache = true;
        return true;
    }
    // A build without Apple's catalog does not show its covers either, and
    // one that the format before kept was never checked for a second album
    // of its name. Either entry stays ours for cleanup and eviction, and
    // whatever this build's own lookup finds for the album replaces it.
    if (apple_catalog::valid_source_id(meta.group) && (!ARTWORK_APPLE_CATALOG || !present_format)) return false;
    File file = SD.open(path_for(hash, ".jpg"), FILE_READ);
    if (!file || file.size() == 0 || file.size() > JPEG_MAX) return false;
    const size_t size = file.size();
    auto *jpeg = static_cast<uint8_t *>(heap_caps_malloc(size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    if (!jpeg) return false;
    const bool okay = file.read(jpeg, size) == size;
    file.close();
    const bool decoded = okay && decode_jpeg(job, started, jpeg, size, result);
    heap_caps_free(jpeg);
    if (!decoded) return false;
    result.status = ArtworkStatus::Ready;
    result.from_cache = true;
    memcpy(result.release_group, meta.group, sizeof(meta.group));
    if (epoch()) { meta.used = epoch(); write_meta(hash, meta); }
    return true;
}
String request_host(const String &url) {
    const int slash = url.indexOf('/', 8);
    String host = slash < 0 ? url.substring(8) : url.substring(8, slash);
    host.toLowerCase();
    return host;
}
bool archive_host(const String &host) {
    return host == "archive.org" || host.endsWith(".archive.org");
}
bool apple_host(const String &host) {
    return host == "itunes.apple.com" || host.endsWith(".mzstatic.com");
}
bool allowed_url(String &url, bool json) {
    // CAA currently documents HTTP redirect URLs; upgrade before any request.
    if (url.startsWith("http://")) url = "https://" + url.substring(7);
    if (!url.startsWith("https://") || url.length() > 1536) return false;
    for (size_t i = 0; i < url.length(); ++i) if (static_cast<uint8_t>(url[i]) < 33 || url[i] == '\\') return false;
    const String host = request_host(url);
    if (host.indexOf('@') >= 0 || host.indexOf(':') >= 0 || host.indexOf('%') >= 0 ||
        host.indexOf('?') >= 0 || host.indexOf('#') >= 0) return false;
    if (host == "api.deezer.com")
        return json ? url.startsWith("https://api.deezer.com/search/album?")
                    : album_fallback::valid_api_image_url(url.c_str());
    if (host == "cdn-images.dzcdn.net")
        return !json && album_fallback::valid_image_url(url.c_str());
    // One search endpoint and one thumbnail form, and only in a build that
    // asks this catalog at all.
    if (apple_host(host))
        return ARTWORK_APPLE_CATALOG != 0 &&
               (json ? apple_catalog::valid_search_url(url.c_str())
                     : apple_catalog::valid_artwork_url(url.c_str()));
    return host == "musicbrainz.org" || host == "coverartarchive.org" || archive_host(host);
}
class BodySink : public Stream {
public:
    BodySink(uint8_t *buffer, size_t capacity, const Job &job, uint32_t started)
        : buffer_(buffer), capacity_(capacity), job_(job), started_(started) {}
    size_t write(uint8_t value) override { return write(&value, 1); }
    size_t write(const uint8_t *data, size_t length) override {
        if (!active(job_, started_) || length > capacity_ - used_) { failed = true; return 0; }
        memcpy(buffer_ + used_, data, length);
        used_ += length;
        return length;
    }
    int available() override { return 0; }
    int read() override { return -1; }
    int peek() override { return -1; }
    void flush() override {}
    size_t size() const { return used_; }
    bool failed = false;
private:
    uint8_t *buffer_;
    size_t capacity_, used_ = 0;
    const Job &job_;
    uint32_t started_;
};
// Set once a host has sent an HTTP status of any kind: one of Apple's, or one
// of the others. lookup() tells by them a catalog that does not answer from a
// way out that is down.
bool apple_replied = false, other_replied = false;
// Returns 200 with the body in 'buffer', another HTTP status, -2 for a body
// of the wrong type or over 'capacity', or -1 for every other failure. With a
// non-200 status 'retry_after' receives the server's Retry-After seconds, or -1.
int fetch(const Job &job, uint32_t started, String url, uint8_t *buffer,
          size_t capacity, size_t &length, bool json, int *retry_after = nullptr) {
    length = 0;
    if (retry_after) *retry_after = -1;
    bool retry_archive_pem = false;
    for (unsigned redirects = 0; redirects <= 3;) {
        if (!allowed_url(url, json) || !active(job, started) || WiFi.status() != WL_CONNECTED) return -1;
        const String host = request_host(url);  // Already passed the strict allowlist.
        // MusicBrainz asks for at most one request a second, and this gap has
        // always covered its image hosts too. Apple's search is held to its own
        // calls-per-minute window instead, and its image CDN needs no pacing.
        const bool apple = apple_host(host);
        while (!apple && have_http && static_cast<uint32_t>(millis() - last_http) < HTTP_GAP_MS) {
            if (!active(job, started)) return -1;
            vTaskDelay(pdMS_TO_TICKS(20));
        }
        TimeCheckedClient client;
        // archive.org sends a redundant cross-signed G2 -> legacy Class2 tail.
        // The old compressed-bundle callback cannot terminate that chain at
        // its trusted G2 anchor. Ordinary PEM trust lets mbedTLS build the
        // shorter valid path; the anchor is from the same Mozilla root set.
        // CDN subdomains can use different issuers; retain their full bundle.
        const bool using_archive_pem = configuration.archive_ca_pem &&
                                      (host == "archive.org" || retry_archive_pem);
        if (using_archive_pem) client.setCACert(configuration.archive_ca_pem);
        else if (configuration.ca_bundle) client.setCACertBundle(configuration.ca_bundle);
        else if (configuration.ca_pem) client.setCACert(configuration.ca_pem);
        else return -1;
        // A four-second TLS budget can expire while verifying CAA's longer
        // certificate chain on the ESP32, even after the root validates.
        // Allow the handshake to finish without starting beyond this job's
        // remaining window. TCP and HTTP read timeouts stay independent.
        const uint32_t handshake_seconds =
            artwork_network_budget::handshake_seconds(started, millis(), JOB_MS);
        if (!handshake_seconds) return -1;
        client.setHandshakeTimeout(handshake_seconds);
        client.setTimeout(6);
        HTTPClient http;
        http.setConnectTimeout(4000);
        http.setTimeout(6000);
        http.setFollowRedirects(HTTPC_DISABLE_FOLLOW_REDIRECTS);
        http.setUserAgent(apple ? APPLE_USER_AGENT : USER_AGENT);
        const char *headers[] = {"Location", "Content-Type", "Retry-After"};
        http.collectHeaders(headers, 3);
        if (!http.begin(client, url)) return -1;
        if (!apple) {
            last_http = millis();
            have_http = true;
        }
        const uint32_t request_started = millis();
        const int code = http.GET();
        if (code > 0) {
            if (apple) apple_replied = true;
            else other_replied = true;
        }
        char tls_diagnostic[1] = {};
        const int tls_error = client.lastError(tls_diagnostic, sizeof(tls_diagnostic));
        // Bound diagnostics to provider hostname/stage/status only. URLs and
        // query strings contain track text and must not enter this log.
        log_i("[artwork-fetch] stage=%s host=%s http=%d redirect=%u elapsed_ms=%lu tls_budget_s=%lu",
              json ? "metadata" : "image", host.c_str(), code, redirects,
              static_cast<unsigned long>(millis() - request_started),
              static_cast<unsigned long>(handshake_seconds));
        if (!active(job, started)) { http.end(); return -1; }
        if (artwork_tls_policy::use_archive_pem_retry(host.c_str(), code, tls_error,
                                                     using_archive_pem, configuration.archive_ca_pem != nullptr)) {
            // Some archive CDNs now send the same redundant G2/Class2 chain
            // as archive.org. Retry once with the existing trusted G2 anchor;
            // DNS hostname, issuer signatures and all peer dates still verify.
            http.end();
            retry_archive_pem = true;
            log_i("[artwork-tls] host=%s retry=verified-g2-pem", host.c_str());
            continue;
        }
        if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
            String next = http.header("Location");
            if (next.startsWith("/")) {
                const int slash = url.indexOf('/', 8);
                next = (slash < 0 ? url : url.substring(0, slash)) + next;
            }
            http.end();
            // A catalog's request may only be sent on within that catalog's
            // own hosts, and no other provider may redirect into them.
            if (redirects == 3 || !allowed_url(next, json) ||
                apple != apple_host(request_host(next))) return -1;
            url = next;
            retry_archive_pem = false;
            ++redirects;
            continue;
        }
        if (code != 200) {
            if (retry_after)
                *retry_after = artwork_network_budget::parse_retry_after(http.header("Retry-After").c_str());
            http.end();
            return code;
        }
        const int size = http.getSize();
        String type = http.header("Content-Type");
        type.toLowerCase();
        // Apple's search labels its JSON reply text/javascript.
        const bool type_ok = json ? (type.startsWith("application/json") ||
                                     (host == "itunes.apple.com" && type.startsWith("text/javascript")))
                                  : type.startsWith("image/jpeg");
        if (!type_ok || (size >= 0 && static_cast<size_t>(size) > capacity)) { http.end(); return -2; }
        BodySink sink(buffer, capacity, job, started);
        client.watch_body(job, started);
        const int copied = http.writeToStream(&sink);  // Handles chunked responses.
        // A body with no declared length that the watch cut reads as complete.
        const bool cut = client.end_body_watch();
        http.end();
        if (copied < 0 || cut || sink.failed || !active(job, started)) return -1;
        length = sink.size();
        return 200;
    }
    return -1;
}
class JsonBudget : public ArduinoJson::Allocator {
public:
    explicit JsonBudget(size_t limit = JSON_HEAP_MAX) : limit_(limit) {}
    void *allocate(size_t size) override {
        if (size > limit_ - used_) return nullptr;
        auto *memory = static_cast<Allocation *>(heap_caps_malloc(size + sizeof(Allocation),
            MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
        if (!memory) return nullptr;
        memory->size = size;
        used_ += size;
        return memory + 1;
    }
    void deallocate(void *pointer) override {
        if (!pointer) return;
        auto *memory = static_cast<Allocation *>(pointer) - 1;
        used_ -= memory->size;
        heap_caps_free(memory);
    }
    void *reallocate(void *pointer, size_t size) override {
        if (!pointer) return allocate(size);
        if (!size) { deallocate(pointer); return nullptr; }
        auto *old = static_cast<Allocation *>(pointer) - 1;
        if (size > limit_ - (used_ - old->size)) return nullptr;
        const size_t previous = old->size;
        auto *memory = static_cast<Allocation *>(heap_caps_realloc(old, size + sizeof(Allocation),
            MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
        if (!memory) return nullptr;
        memory->size = size;
        used_ = used_ - previous + size;
        return memory + 1;
    }
private:
    struct alignas(8) Allocation { size_t size; };
    size_t limit_, used_ = 0;
};
const char *text(JsonVariantConst value) {
    if (!value.is<const char *>()) return nullptr;
    const JsonString string = value.as<JsonString>();
    const char *data = string.c_str();
    return data && strlen(data) == string.size() ? data : nullptr;
}
unsigned score(JsonVariantConst value) {
    if (value.is<unsigned>()) {
        const unsigned number = value.as<unsigned>();
        return number <= 100 ? number : 0;
    }
    const char *digits = text(value);
    if (!digits || !*digits || strlen(digits) > 3) return 0;
    unsigned result = 0;
    for (; *digits; ++digits) {
        if (*digits < '0' || *digits > '9') return 0;
        result = result * 10 + (*digits - '0');
    }
    return result <= 100 ? result : 0;
}
// score() reads a missing or malformed score as 0, which keeps a candidate
// from being accepted. The cut-short-page rule needs the opposite caution:
// there a low last score proves that nothing acceptable was left out, so a
// score that cannot be read is given as 101, which that rule refuses.
unsigned page_score(JsonVariantConst value) {
    if (const unsigned known = score(value)) return known;
    if (value.is<unsigned>()) return value.as<unsigned>() == 0 ? 0 : 101;
    const char *digits = text(value);
    return digits && strcmp(digits, "0") == 0 ? 0 : 101;
}
const char *credited_artist(JsonArrayConst credit, const char *requested) {
    if (credit.size() != 1) return nullptr;
    const char *name = text(credit[0]["name"]);
    const JsonVariantConst artist = credit[0]["artist"];
    const char *canonical = text(artist["name"]);
    if (const char *direct = artist_aliases::direct_match(requested, name, canonical)) return direct;
    const char *owner_id = text(artist["id"]);
    if (!artist.is<JsonObjectConst>() || !artwork_matching::valid_mbid(owner_id)) return nullptr;
    // A canonical alternative to a different display credit needs the same
    // owning-artist proof as aliases, but does not require an alias array.
    if (const char *owned = artist_aliases::select(requested, name, canonical, owner_id, nullptr, 0)) return owned;
    if (!artist["aliases"].is<JsonArrayConst>()) return nullptr;
    const JsonArrayConst source = artist["aliases"].as<JsonArrayConst>();
    if (!source.size() || source.size() > artist_aliases::MAX_ALIASES) return nullptr;
    artist_aliases::Alias aliases[artist_aliases::MAX_ALIASES];
    size_t count = 0;
    for (JsonVariantConst alias : source) {
        if (!alias.is<JsonObjectConst>()) return nullptr;
        const char *type = text(alias["type"]);
        if (!alias["type"].isNull() && !type) return nullptr;
        aliases[count++] = {text(alias["name"]), type};
    }
    return artist_aliases::select(requested, name, canonical, owner_id, aliases, count);
}
bool compilation(JsonVariantConst group) {
    for (JsonVariantConst item : group["secondary-types"].as<JsonArrayConst>()) {
        const char *type = text(item);
        if (type && strcmp(type, "Compilation") == 0) return true;
    }
    return false;
}
bool nonstudio_group(JsonVariantConst group) {
    for (JsonVariantConst item : group["secondary-types"].as<JsonArrayConst>()) {
        const char *type = text(item);
        if (type && (strcmp(type, "Live") == 0 || strcmp(type, "Remix") == 0 || strcmp(type, "DJ-mix") == 0)) return true;
    }
    return false;
}
bool secondary_typed(JsonVariantConst group) {
    // Any secondary type at all: Live, Remix, Demo, Compilation, Soundtrack...
    return group["secondary-types"].as<JsonArrayConst>().size() != 0;
}
// MusicBrainz leaves "secondary-types" out of a search result whose group has
// none. Anything else there that is not a list cannot be read: the group may
// be a live set, a remix album or a compilation, so it is passed over, as
// the badge app does, instead of being read as a plain album.
bool types_unreadable(JsonVariantConst group) {
    const JsonVariantConst types = group["secondary-types"];
    return !types.isUnbound() && !types.is<JsonArrayConst>();
}
// Parse-time filters. Only the fields the selectors read are kept, so the
// alias, release and tag lists that fill a large reply never reach the heap.
// Array lengths are unchanged, which the credit and alias count rules need.
void keep_credit(JsonObject owner) {
    JsonObject credit = owner["artist-credit"].to<JsonArray>().add<JsonObject>();
    credit["name"] = true;
    JsonObject artist = credit["artist"].to<JsonObject>();
    artist["id"] = true;
    artist["name"] = true;
    JsonObject alias = artist["aliases"].to<JsonArray>().add<JsonObject>();
    alias["name"] = true;
    alias["type"] = true;
}
void keep_group(JsonObject group) {
    group["id"] = true;
    group["primary-type"] = true;
    group["secondary-types"] = true;
}
void musicbrainz_filter(JsonDocument &filter, bool album) {
    filter["count"] = true;
    JsonObject item = filter[album ? "release-groups" : "recordings"].to<JsonArray>().add<JsonObject>();
    item["title"] = true;
    item["score"] = true;
    keep_credit(item);
    if (album) {
        keep_group(item);
        return;
    }
    item["disambiguation"] = true;
    JsonObject release = item["releases"].to<JsonArray>().add<JsonObject>();
    release["title"] = true;
    keep_credit(release);
    keep_group(release["release-group"].to<JsonObject>());
}
String url_encode(const String &input) {
    static const char HEX_DIGITS[] = "0123456789ABCDEF";
    String output;
    output.reserve(input.length() * 3);
    for (size_t i = 0; i < input.length(); ++i) {
        const uint8_t c = input[i];
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~') output += static_cast<char>(c);
        else { output += '%'; output += HEX_DIGITS[c >> 4]; output += HEX_DIGITS[c & 15]; }
    }
    return output;
}
String quote(const char *input) {
    String output = "\"";
    for (; *input; ++input) {
        if (*input == '"' || *input == '\\') output += '\\';
        output += *input;
    }
    return output + '"';
}
ArtworkStatus resolve_search(const Job &job, uint32_t started, const String &search,
                             char group[37], bool &zero_results) {
    zero_results = false;
    const bool album = job.album[0] != 0;
    const artwork_matching::Query query = {job.artist, job.album, job.title};
    const String url = String("https://musicbrainz.org/ws/2/") + (album ? "release-group/" : "recording/") +
                       "?fmt=json&limit=8&query=" + url_encode(search);
    auto *body = static_cast<uint8_t *>(heap_caps_malloc(MUSICBRAINZ_JSON_MAX + 1, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    if (!body) return ArtworkStatus::NetworkError;
    size_t length;
    int code;
    for (unsigned attempt = 0;; ++attempt) {
        // A busy server answers 503 and names its own short delay. Repeating
        // this one request here keeps every earlier answer of the job; failing
        // the job would wait a minute and then ask for all of them again.
        int retry_after = -1;
        code = fetch(job, started, url, body, MUSICBRAINZ_JSON_MAX, length, true, &retry_after);
        const uint32_t wait = artwork_network_budget::retry_delay_ms(code, retry_after, attempt,
                                                                    started, millis(), JOB_MS);
        if (!wait) break;
        log_i("[artwork-fetch] metadata-busy retry=%u wait_ms=%lu", attempt + 1, static_cast<unsigned long>(wait));
        // The request gap counts from the start of a request, so it has
        // usually passed by now. This wait counts from the reply.
        for (const uint32_t since = millis(); static_cast<uint32_t>(millis() - since) < wait;) {
            if (!active(job, started)) { heap_caps_free(body); return ArtworkStatus::NetworkError; }
            vTaskDelay(pdMS_TO_TICKS(20));
        }
    }
    if (code != 200) { heap_caps_free(body); return ArtworkStatus::NetworkError; }
    body[length] = 0;
    JsonDocument filter;
    musicbrainz_filter(filter, album);
    JsonBudget allocator(MUSICBRAINZ_HEAP_MAX);
    JsonDocument document(&allocator);
    const DeserializationError error = deserializeJson(document, body, length,
        DeserializationOption::Filter(filter), DeserializationOption::NestingLimit(12));
    heap_caps_free(body);
    if (error || filter.overflowed() || document.overflowed()) return ArtworkStatus::NetworkError;
    if (!document["count"].is<unsigned>() ||
        !document[album ? "release-groups" : "recordings"].is<JsonArray>())
        return ArtworkStatus::NetworkError;
    const unsigned total = document["count"].as<unsigned>();
    const JsonArrayConst items = document[album ? "release-groups" : "recordings"].as<JsonArrayConst>();
    if (items.size() != (total > SEARCH_LIMIT ? SEARCH_LIMIT : total)) return ArtworkStatus::NetworkError;
    if (total > SEARCH_LIMIT) {
        // A page cut short at SEARCH_LIMIT still establishes uniqueness when
        // its last score is already below the acceptance floor: results come
        // in descending score, so no unseen one could be accepted either.
        unsigned scores[SEARCH_LIMIT];
        size_t seen = 0;
        for (JsonVariantConst item : items) scores[seen++] = page_score(item["score"]);
        if (!artwork_matching::truncated_list_is_decisive(scores, seen, SEARCH_LIMIT))
            return ArtworkStatus::NoMatch;
    }
    // Only an HTTP200, valid and complete empty result permits one fallback.
    // Selection failures, ambiguity, truncation and HTTP/parse errors do not.
    zero_results = total == 0;
    artwork_matching::Candidate candidates[artwork_matching::MAX_CANDIDATES];
    size_t count = 0;
    for (JsonVariantConst item : items) {
        const unsigned rank = score(item["score"]);
        if (album) {
            if (count == artwork_matching::MAX_CANDIDATES) return ArtworkStatus::NoMatch;
            if (types_unreadable(item)) continue;
            JsonArrayConst credits = item["artist-credit"].as<JsonArrayConst>();
            candidates[count++] = {credited_artist(credits, job.artist), text(item["title"]), nullptr, text(item["id"]),
                                    rank, static_cast<unsigned>(credits.size()), compilation(item),
                                    text(item["primary-type"]), secondary_typed(item)};
        } else {
            // Recording search embeds releases. Require their artist credit and
            // release-group identity too; absent fields keep the placeholder.
            JsonArrayConst recording_credit = item["artist-credit"].as<JsonArrayConst>();
            const char *recording_artist = credited_artist(recording_credit, job.artist);
            const char *disambiguation = text(item["disambiguation"]);
            if (disambiguation && *disambiguation) continue;
            if (!recording_artist || artwork_matching::normalized_key(recording_artist) !=
                                     artwork_matching::normalized_key(job.artist)) continue;
            for (JsonVariantConst release : item["releases"].as<JsonArrayConst>()) {
                if (count == artwork_matching::MAX_CANDIDATES) return ArtworkStatus::NoMatch;
                JsonArrayConst credit = release["artist-credit"].as<JsonArrayConst>();
                JsonVariantConst release_group = release["release-group"];
                if (nonstudio_group(release_group) || types_unreadable(release_group)) continue;
                candidates[count++] = {credited_artist(credit, job.artist), text(release["title"]), text(item["title"]),
                                        text(release_group["id"]), rank,
                                        static_cast<unsigned>(credit.size()), compilation(release_group),
                                        text(release_group["primary-type"]), secondary_typed(release_group)};
            }
        }
    }
    const auto selection = album ? artwork_matching::select_album(query, candidates, count)
                                 : artwork_matching::select_recording(query, candidates, count);
    if (selection.outcome != artwork_matching::Outcome::Matched) return ArtworkStatus::NoMatch;
    strncpy(group, candidates[selection.index].art_id, 36);
    group[36] = 0;
    return ArtworkStatus::Ready;
}
ArtworkStatus resolve(const Job &job, uint32_t started, char group[37]) {
    const bool album = job.album[0] != 0;
    const artwork_matching::Query query = {job.artist, job.album, job.title};
    const std::string target = artwork_matching::normalized_key(album ? job.album : job.title, true);
    if (target.empty()) return ArtworkStatus::NoMatch;
    const String strict = (album ? "releasegroup:" + quote(target.c_str()) : "recording:" + quote(target.c_str())) +
                          " AND artist:" + quote(job.artist);
    bool zero_results = false;
    const ArtworkStatus status = resolve_search(job, started, strict, group, zero_results);
    if (status != ArtworkStatus::NoMatch || !zero_results || !album) return status;
    std::string fallback;
    if (!artwork_matching::album_fallback_query(query, fallback)) return status;
    log_i("[artwork-fetch] metadata-fallback=album-punctuation");
    // Same count/score/artist/identity/unique-group validation and HTTP rate
    // limit as the strict search. There is no third search or recursive retry.
    return resolve_search(job, started, String(fallback.c_str()), group, zero_results);
}
ArtworkStatus resolve_album_fallback(const Job &job, uint32_t started,
                                    String &image, String &canonical_image) {
    const artwork_matching::Query query = {job.artist, job.album, job.title};
    std::string search;
    if (!album_fallback::search_query(query, search)) return ArtworkStatus::NoMatch;
    const String url = "https://api.deezer.com/search/album?limit=8&q=" + url_encode(search.c_str());
    auto *body = static_cast<uint8_t *>(heap_caps_malloc(JSON_MAX + 1, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    if (!body) return ArtworkStatus::NetworkError;
    size_t length;
    const int code = fetch(job, started, url, body, JSON_MAX, length, true);
    if (code != 200) { heap_caps_free(body); return ArtworkStatus::NetworkError; }
    body[length] = 0;
    JsonBudget allocator;
    JsonDocument document(&allocator);
    const DeserializationError error = deserializeJson(document, body, length, DeserializationOption::NestingLimit(12));
    heap_caps_free(body);
    if (error || document.overflowed() || !document["total"].is<unsigned>() ||
        !document["data"].is<JsonArray>()) return ArtworkStatus::NetworkError;
    const unsigned total = document["total"].as<unsigned>();
    if (total > album_fallback::MAX_CANDIDATES) return ArtworkStatus::NoMatch;
    JsonArrayConst data = document["data"].as<JsonArrayConst>();
    if (data.size() != total || !document["next"].isNull()) return ArtworkStatus::NetworkError;
    album_fallback::Candidate candidates[album_fallback::MAX_CANDIDATES];
    size_t count = 0;
    for (JsonVariantConst item : data) {
        if (!item.is<JsonObjectConst>() || !item["id"].is<uint64_t>() ||
            !item["artist"]["id"].is<uint64_t>()) return ArtworkStatus::NetworkError;
        const char *type = text(item["type"]);
        if (!type || strcmp(type, "album") != 0 || item["artist"]["id"].as<uint64_t>() == 0)
            return ArtworkStatus::NetworkError;
        const char *artist = text(item["artist"]["name"]), *album = text(item["title"]);
        const char *record_type = text(item["record_type"]), *cover = text(item["cover_medium"]);
        if (!artist || !*artist || !album || !*album || !record_type || !*record_type || !cover || !*cover)
            return ArtworkStatus::NetworkError;
        candidates[count++] = {artist, album, item["id"].as<uint64_t>(), record_type, cover};
    }
    const auto selection = album_fallback::select(query, candidates, count);
    if (selection.outcome != artwork_matching::Outcome::Matched) return ArtworkStatus::NoMatch;
    const auto &candidate = candidates[selection.index];
    image = candidate.image_url;
    // Use the provider's canonical endpoint for a smaller baseline thumbnail
    // if its medium JPEG is progressive (unsupported by this decoder).
    char id[21];
    snprintf(id, sizeof(id), "%llu", static_cast<unsigned long long>(candidate.id));
    canonical_image = String("https://api.deezer.com/album/") + id + "/image";
    return ArtworkStatus::Ready;
}
// Each cover source below answers with one of four statuses. Ready: 'result'
// holds the decoded cover and 'jpeg' its bytes. NoMatch: the source answered
// and has no cover for this album. InvalidImage: it has one this panel cannot
// decode. NetworkError: it could not answer, so nothing has been learned.
ArtworkStatus musicbrainz_cover(const Job &job, uint32_t started, uint8_t *jpeg,
                                size_t &length, ArtworkResult &result) {
    char group[37] = {};
    ArtworkStatus status = resolve(job, started, group);
    if (status != ArtworkStatus::Ready) return status;
    const String url = String("https://coverartarchive.org/release-group/") + group + "/front-250";
    int code = fetch(job, started, url, jpeg, JPEG_MAX, length, false);
    bool decoded = false;
    if (code == 404 && job.album[0]) {
        // Only a proven MusicBrainz album with absent CAA art reaches here.
        // The cache continues to store that real MB identity, not a provider ID.
        log_i("[artwork-fetch] image-fallback=deezer");
        String image, canonical_image;
        status = resolve_album_fallback(job, started, image, canonical_image);
        if (status != ArtworkStatus::Ready) return status;
        code = fetch(job, started, image, jpeg, JPEG_MAX, length, false);
        if (code == 200) {
            decoded = decode_jpeg(job, started, jpeg, length, result);
            if (!decoded && active(job, started)) {
                log_i("[artwork-fetch] image-fallback=deezer-canonical");
                code = fetch(job, started, canonical_image, jpeg, JPEG_MAX, length, false);
            }
        }
    }
    if (code == 404) return ArtworkStatus::NoMatch;
    if (code != 200) return ArtworkStatus::NetworkError;
    if (!decoded && !decode_jpeg(job, started, jpeg, length, result)) return ArtworkStatus::InvalidImage;
    memcpy(result.release_group, group, sizeof(group));
    return ArtworkStatus::Ready;
}
// What one lookup saw of the album's name in Apple's catalog. file_result()
// decides by it where the result is kept on the card.
struct Sighting {
    bool two_albums = false;   // A page showed two albums of this name.
    bool songs_alone = false;  // The album's songs, asked for without a title, showed the cover's album alone.
    uint64_t collection = 0;   // The catalog's album that the last match named.
    char year[5] = {};         // The first four characters of that result's release date.
};
#if ARTWORK_APPLE_CATALOG
artwork_network_budget::CallWindow apple_calls = {};
// Shut for APPLE_HOLD_MS once the search turns this client away or fails
// three calls running. lookup() then leaves the catalog out instead of failing.
artwork_backoff::Gate apple_gate = {};
// The code of a search in the running lookup that got no reply from the
// catalog at all, or 0. lookup() decides at its end whether that counts.
int apple_unreached = 0;

// Records for the gate how one search ended, and says so when that shuts it.
void apple_note(bool answered, int code) {
    const bool was_shut = apple_gate.shut;
    // Apple reports a client over its rate limit with 403.
    artwork_backoff::gate_note(apple_gate, answered, code == 403 || code == 429, millis());
    if (apple_gate.shut && !was_shut) log_i("[artwork-fetch] catalog-hold http=%d", code);
}
void apple_filter(JsonDocument &filter) {
    filter["resultCount"] = true;
    JsonObject item = filter["results"].to<JsonArray>().add<JsonObject>();
    item["artistName"] = true;
    item["collectionArtistName"] = true;
    item["collectionName"] = true;
    item["trackName"] = true;
    item["collectionId"] = true;
    item["releaseDate"] = true;
    item["artworkUrl100"] = true;
}
// One reply page of the catalog's search, in reply order. The rows point
// into the parsed reply and live as long as the page does.
struct ApplePage {
    JsonBudget allocator;
    JsonDocument document;
    apple_catalog::Candidate rows[apple_catalog::MAX_CANDIDATES];
    size_t count = 0;
    ApplePage() : document(&allocator) {}
};
// Asks for one page: the songs for these words, or with 'albums' the albums
// themselves. Ready leaves the page in 'page'. Everything else is a
// NetworkError: a page that could not be had, and a call that this minute's
// budget or the time left to the job rules out.
ArtworkStatus apple_page(const Job &job, uint32_t started, const std::string &words, bool albums,
                         ApplePage &page) {
    // With this minute's calls used up nothing is learned, and the worker's
    // own retry comes soon enough to ask again. A request that fetch() would
    // refuse for want of time is not sent, so it is neither a call nor a
    // failure of the catalog's.
    if (!artwork_network_budget::call_window_allows(apple_calls, millis()) ||
        !artwork_network_budget::handshake_seconds(started, millis(), JOB_MS)) return ArtworkStatus::NetworkError;
    artwork_network_budget::call_window_note(apple_calls, millis());
    const String url = String("https://itunes.apple.com/search?media=music&entity=") + (albums ? "album" : "song") +
                       "&country=US&limit=25&term=" + url_encode(words.c_str());
    auto *body = static_cast<uint8_t *>(heap_caps_malloc(APPLE_JSON_MAX + 1, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    if (!body) return ArtworkStatus::NetworkError;
    size_t length;
    apple_replied = false;
    const int code = fetch(job, started, url, body, APPLE_JSON_MAX, length, true);
    JsonDocument &document = page.document;
    bool answered = false;
    if (code == 200) {
        body[length] = 0;
        JsonDocument filter;
        apple_filter(filter);
        const DeserializationError error = deserializeJson(document, body, length,
            DeserializationOption::Filter(filter), DeserializationOption::NestingLimit(12));
        answered = !error && !filter.overflowed() && !document.overflowed() &&
                   document["resultCount"].is<unsigned>() && document["results"].is<JsonArray>() &&
                   document["results"].as<JsonArrayConst>().size() == document["resultCount"].as<unsigned>() &&
                   document["results"].as<JsonArrayConst>().size() <= apple_catalog::MAX_CANDIDATES;
    }
    heap_caps_free(body);
    // A call cut short from this side says nothing about the catalog. Nor
    // does one that got no reply of any kind while the way out may be down:
    // lookup() settles that one once the other hosts have been asked.
    if (active(job, started) && WiFi.status() == WL_CONNECTED) {
        if (apple_replied) apple_note(answered, code);
        else apple_unreached = code;
    }
    if (!answered) return ArtworkStatus::NetworkError;
    for (JsonVariantConst item : document["results"].as<JsonArrayConst>()) {
        // A result without these fields stays in the list as an empty
        // candidate, which the selector can never choose.
        page.rows[page.count++] = {text(item["artistName"]), text(item["collectionArtistName"]),
                                   text(item["collectionName"]), text(item["trackName"]),
                                   item["collectionId"].is<uint64_t>() ? item["collectionId"].as<uint64_t>() : 0,
                                   text(item["releaseDate"]), text(item["artworkUrl100"])};
    }
    return ArtworkStatus::Ready;
}
// One song search. Ready names the album's catalog identity and its 250 px
// cover address. A page that names no such album, or two different ones, is
// NoMatch. A page naming two different albums also clears 'stand_in': the
// catalog is then known to hold both, so in this job's later searches only
// the playing title may choose between them. 'seen' takes what the page
// showed of the album's name, and 'untitled' says that the words asked for
// the album's songs without a title.
ArtworkStatus apple_search(const Job &job, uint32_t started, const std::string &words, bool untitled,
                           bool &stand_in, Sighting &seen, char source[37], String &image) {
    ApplePage page;
    const ArtworkStatus status = apple_page(job, started, words, false, page);
    if (status != ArtworkStatus::Ready) return status;
    const artwork_matching::Query query = {job.artist, job.album, job.title};
    const auto selection = apple_catalog::select(query, page.rows, page.count, stand_in);
    if (selection.outcome == artwork_matching::Outcome::Ambiguous) {
        seen.two_albums = true;
        if (stand_in) log_i("[artwork-fetch] catalog-ambiguous");
        stand_in = false;
    }
    if (selection.outcome != artwork_matching::Outcome::Matched) return ArtworkStatus::NoMatch;
    const auto &candidate = page.rows[selection.index];
    std::string sized;
    if (!apple_catalog::source_id(candidate.collection_id, source) ||
        !apple_catalog::sized_artwork_url(candidate.artwork_url, sized)) return ArtworkStatus::NoMatch;
    image = sized.c_str();
    // The playing title chooses without a look at the rest of its page.
    seen.collection = candidate.collection_id;
    memset(seen.year, 0, sizeof(seen.year));
    if (candidate.release_date) strncpy(seen.year, candidate.release_date, sizeof(seen.year) - 1);
    const apple_catalog::Namesake other = apple_catalog::namesake(
        query, page.rows, page.count, candidate.collection_id, candidate.release_date);
    if (other == apple_catalog::Namesake::Seen) seen.two_albums = true;
    seen.songs_alone = untitled && other == apple_catalog::Namesake::None;
    return ArtworkStatus::Ready;
}
// Does the catalog hold a second album under the name its cover was taken
// for? The playing title chose that cover, and the tracks of another album of
// the name must not be shown it.
//
// The catalog's own list of albums is asked first. It names the second album
// where there is one, and where it lists the cover's album alone that settles
// it. For many albums it lists none of the name. Then the album's songs
// decide, as asked for without a title; the lookup has that page already when
// the cover came from it. Unknown is no answer: the minute's calls are used
// up, the catalog is being left alone or did not reply, the job was replaced,
// or neither page lists the album.
apple_catalog::Namesake apple_namesake(const Job &job, const Sighting &seen) {
    using apple_catalog::Namesake;
    const artwork_matching::Query query = {job.artist, job.album, job.title};
    std::string words;
    if (!apple_catalog::search_term(query, apple_catalog::Term::ArtistAlbum, words)) return Namesake::Unknown;
    const uint32_t started = millis();  // Asked after the lookup, with a window of its own.
    for (const bool albums : {true, false}) {
        if (!albums && seen.songs_alone) return Namesake::None;
        // The search that named the cover, or the list just read, was
        // answered a moment ago, so today the gate is never shut here. The
        // check stays for the day another caller puts this question.
        if (!artwork_backoff::gate_open(apple_gate, millis(), APPLE_HOLD_MS)) return Namesake::Unknown;
        ApplePage page;
        if (apple_page(job, started, words, albums, page) != ArtworkStatus::Ready) return Namesake::Unknown;
        const Namesake other = apple_catalog::namesake(query, page.rows, page.count, seen.collection, seen.year);
        if (other != Namesake::Unknown) return other;
    }
    return Namesake::Unknown;
}
ArtworkStatus apple_cover(const Job &job, uint32_t started, uint8_t *jpeg,
                          size_t &length, ArtworkResult &result, Sighting &seen) {
    // The titled words usually put the playing track first. The album words
    // alone serve a title the catalog spells differently or does not carry.
    const artwork_matching::Query query = {job.artist, job.album, job.title};
    const apple_catalog::Term terms[] = {apple_catalog::Term::ArtistTitleAlbum,
                                         apple_catalog::Term::ArtistAlbum};
    char source[37] = {};
    String image;
    std::string asked;
    bool stand_in = true;
    ArtworkStatus status = ArtworkStatus::NoMatch;
    for (size_t i = 0; i < sizeof(terms) / sizeof(terms[0]) && status == ArtworkStatus::NoMatch; ++i) {
        std::string words;
        if (!apple_catalog::search_term(query, terms[i], words) || words == asked) continue;
        asked = words;
        log_i("[artwork-fetch] catalog-search term=%u", static_cast<unsigned>(i));
        status = apple_search(job, started, words, terms[i] == apple_catalog::Term::ArtistAlbum,
                              stand_in, seen, source, image);
    }
    if (status != ArtworkStatus::Ready) return status;
    const int code = fetch(job, started, image, jpeg, JPEG_MAX, length, false);
    if (code == 404) return ArtworkStatus::NoMatch;
    if (code != 200) return ArtworkStatus::NetworkError;
    if (!decode_jpeg(job, started, jpeg, length, result)) return ArtworkStatus::InvalidImage;
    memcpy(result.release_group, source, sizeof(source));
    return ArtworkStatus::Ready;
}
#endif
// Asks the catalogs of this build in order until one supplies a cover.
// NoMatch is returned only when every catalog asked gave a definite answer:
// that is the one result the caller may remember. A catalog that could not
// answer makes the whole lookup a NetworkError, to be tried again. A catalog
// that is being left alone after turning this client away is not asked at
// all: the others still answer, and 'partial' tells the caller that a miss
// found this way is worth remembering only for a short while. 'seen' takes
// what Apple's pages showed of the album's name.
ArtworkStatus lookup(const Job &job, uint32_t started, uint8_t *jpeg, size_t &length, ArtworkResult &result,
                     bool &partial, Sighting &seen) {
    bool trouble = false, unusable = false;
    ArtworkStatus status = ArtworkStatus::NoMatch;
    partial = false;
    other_replied = false;
#if ARTWORK_APPLE_CATALOG
    apple_unreached = 0;
#else
    (void)seen;
#endif
    // 'a' is Apple's catalog and 'm' is MusicBrainz, in this build's order.
    for (const char *source = SOURCE_ORDER; *source && status != ArtworkStatus::Ready; ++source) {
        if (!active(job, started)) { trouble = true; break; }
#if ARTWORK_APPLE_CATALOG
        if (*source == 'a') {
            if (!artwork_backoff::gate_open(apple_gate, millis(), APPLE_HOLD_MS)) {
                log_i("[artwork-fetch] catalog-skip");
                partial = true;
                continue;
            }
            status = apple_cover(job, started, jpeg, length, result, seen);
        } else {
            status = musicbrainz_cover(job, started, jpeg, length, result);
        }
#else
        status = musicbrainz_cover(job, started, jpeg, length, result);
#endif
        trouble = trouble || status == ArtworkStatus::NetworkError;
        unusable = unusable || status == ArtworkStatus::InvalidImage;
    }
#if ARTWORK_APPLE_CATALOG
    // A search that got no reply counts against the catalog only when another
    // host replied in this lookup. With the way out down none of them does,
    // and the catalog is asked again as soon as it is back.
    if (apple_unreached && other_replied) apple_note(false, apple_unreached);
#endif
    if (status == ArtworkStatus::Ready) return status;
    if (trouble || !active(job, started)) return ArtworkStatus::NetworkError;
    return unusable ? ArtworkStatus::InvalidImage : ArtworkStatus::NoMatch;
}
// What process() leaves for the worker to write to the card once the result
// has been handed to the screen. The scan that makes room takes seconds.
struct Store {
    bool wanted = false, negative = false;
    uint32_t negative_seconds = NEGATIVE_SECONDS;  // How long a miss is kept.
    Sighting seen;
    char group[37] = {};
    uint8_t *jpeg = nullptr;  // PSRAM; the worker frees it.
    size_t length = 0;
};
ArtworkResult process(const Job &job, Store &store) {
    ArtworkResult result;
    result.request_id = job.id;
    uint32_t started = millis();
    mount_card();
    result.sd_ready = sd_ready;
    String hash, titled;
    if (!cache_hash(job, false, hash)) return result;
    // What is kept for this title alone, a cover or a miss, decides before
    // what is kept for the album's name: see file_result(). Only a build that
    // asks Apple's catalog writes such a record. One that does not may still
    // find a MusicBrainz cover there, which is its to show.
    if (cache_hash(job, true, titled) && cached(job, started, titled, result)) return result;
    if (cached(job, started, hash, result)) return result;
    if (WiFi.status() != WL_CONNECTED) { result.status = ArtworkStatus::Offline; return result; }
    if (!configuration.ca_pem && !configuration.ca_bundle) {
        result.status = ArtworkStatus::TrustUnavailable;
        return result;
    }
    if (!ntp_started) {
        configTime(0, 0, ntp_server);
        ntp_started = true;
    }
    if (!clock_ready()) { result.status = ArtworkStatus::ClockUnavailable; return result; }
    auto *jpeg = static_cast<uint8_t *>(heap_caps_malloc(JPEG_MAX, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    if (!jpeg) { result.status = ArtworkStatus::InvalidImage; return result; }
    // The first job after a start also mounts and tidies the card. The
    // network steps get their whole window from here.
    started = millis();
    size_t length = 0;
    bool partial = false;
    result.status = lookup(job, started, jpeg, length, result, partial, store.seen);
    if (result.status == ArtworkStatus::Ready) {
        store.wanted = true;
        memcpy(store.group, result.release_group, sizeof(store.group));
        store.jpeg = jpeg;
        store.length = length;
        return result;
    }
    heap_caps_free(jpeg);
    if (result.status == ArtworkStatus::NoMatch) {
        store.wanted = store.negative = true;
        if (partial) store.negative_seconds = PARTIAL_NEGATIVE_SECONDS;
    }
    return result;
}
// Writes a looked-up result to the card. A record is kept for the album's
// name, where every title of the album finds it, or for that name and the
// playing title, where only that title does. The second is for a name that
// may belong to two albums of the artist: the playing title chose between
// them, and the other album's titles must come to a lookup of their own.
//   - An Apple page of this lookup showed two albums of the name: for the
//     title, cover or miss, whichever catalog answered.
//   - Otherwise a cover from Apple's catalog: for the name once Apple shows
//     no second album of it, and for the title when it shows one or cannot
//     say. That question is put only now, with the cover already on screen.
//   - Otherwise for the name. MusicBrainz chooses an album without reading
//     the title.
// A job without a title has no record of the second kind, and what would
// belong there is not kept.
void file_result(const Job &job, const Store &store) {
    bool titled = store.seen.two_albums;
#if ARTWORK_APPLE_CATALOG
    // No question is put for a card that is not there to write to. A miss
    // names no album, so only a cover from Apple's catalog gets this far.
    if (!titled && sd_ready && apple_catalog::valid_source_id(store.group)) {
        const apple_catalog::Namesake other = apple_namesake(job, store.seen);
        titled = other != apple_catalog::Namesake::None;
        log_i("[artwork-fetch] catalog-confirm second-album=%s",
              other == apple_catalog::Namesake::None ? "no" :
              other == apple_catalog::Namesake::Seen ? "yes" : "unknown");
        // That took a moment. A newer track's lookup now comes first.
        if (!current(job.id)) return;
    }
#endif
    const uint32_t began = millis();
    String hash;
    const bool stored = cache_hash(job, titled, hash) &&
                        store_cache(hash, store.negative ? nullptr : store.group, store.jpeg, store.length,
                                    store.negative, store.negative_seconds);
    log_i("[artwork-cache] stored=%u miss=%u titled=%u keep_s=%lu ms=%lu stack_free=%u",
          static_cast<unsigned>(stored), static_cast<unsigned>(store.negative), static_cast<unsigned>(titled),
          static_cast<unsigned long>(store.negative ? store.negative_seconds : 0),
          static_cast<unsigned long>(millis() - began),
          static_cast<unsigned>(uxTaskGetStackHighWaterMark(nullptr)));
}
void worker(void *) {
    Job job = {};
    bool retry = false;
    uint32_t retry_at = 0;
    unsigned failures = 0;
    for (;;) {
        const bool received = xQueueReceive(jobs, &job, pdMS_TO_TICKS(500)) == pdTRUE;
        if (received) failures = 0;
        if (!received && (!retry || !current(job.id) ||
            static_cast<int32_t>(millis() - retry_at) < 0)) continue;
        portENTER_CRITICAL(&result_mux);
        if (suspended || job.id != current_id) {
            portEXIT_CRITICAL(&result_mux);
            retry = false;
            continue;
        }
        worker_busy = true;
        portEXIT_CRITICAL(&result_mux);
        Store store;
        const ArtworkResult result = process(job, store);
        const ArtworkStatus status = result.status;
        // Hand the result to the screen first. Filing it may put one more
        // question to Apple's catalog and then scans the cache folder, and
        // worker_busy stays set until that has ended.
        publish(result);
        if (store.wanted && current(job.id)) file_result(job, store);
        heap_caps_free(store.jpeg);
        portENTER_CRITICAL(&result_mux);
        worker_busy = false;
        portEXIT_CRITICAL(&result_mux);
        const bool waiting = status == ArtworkStatus::Offline || status == ArtworkStatus::ClockUnavailable;
        retry = waiting || status == ArtworkStatus::NetworkError;
        // A saved AP may still be joining when the first metadata arrives.
        // Poll local readiness promptly. A lookup that failed is repeated less
        // and less often, up to RETRY_MAX_MS, until another track arrives, so
        // a fault that never clears cannot keep asking every minute.
        uint32_t delay_ms = 5000;
        if (!waiting) {
            delay_ms = artwork_backoff::retry_wait_ms(failures, RETRY_MS, RETRY_MAX_MS);
            if (retry && failures < 3) ++failures;
        }
        retry_at = millis() + delay_ms;
    }
}
bool copy_text(char *out, const char *input) {
    if (!input) { out[0] = 0; return true; }
    const size_t length = strnlen(input, TEXT_MAX + 1);
    if (length > TEXT_MAX) { out[0] = 0; return false; }
    memcpy(out, input, length + 1);
    return true;
}
}  // namespace

bool artwork_begin(const ArtworkConfig &config) {
    if (jobs) return true;
    configuration = config;
    const char *server = config.ntp_server ? config.ntp_server : "pool.ntp.org";
    if (strlen(server) >= sizeof(ntp_server)) return false;
    strcpy(ntp_server, server);
    jobs = xQueueCreate(1, sizeof(Job));
    if (!jobs) return false;
    if (xTaskCreate(worker, "artwork", 16384, nullptr, 1, nullptr) != pdPASS) {
        vQueueDelete(jobs);
        jobs = nullptr;
        return false;
    }
    // Names the build in the serial log: which catalogs it asks, in order.
    log_i("[artwork] catalogs=%s cache=%.8s", SOURCE_ORDER, META_MAGIC);
    return true;
}
uint32_t artwork_request(const char *title, const char *artist, const char *album) {
    if (!jobs) return 0;
    Job job = {};
    const bool valid = copy_text(job.title, title) && copy_text(job.artist, artist) && copy_text(job.album, album);
    if (!valid) memset(&job, 0, sizeof(job));
    uint16_t *obsolete = nullptr;
    bool enqueue;
    portENTER_CRITICAL(&result_mux);
    if (have_job && strcmp(last_job.title, job.title) == 0 &&
        strcmp(last_job.artist, job.artist) == 0 && strcmp(last_job.album, job.album) == 0) {
        const uint32_t id = current_id;
        portEXIT_CRITICAL(&result_mux);
        return id;
    }
    if (++current_id == 0) ++current_id;
    job.id = current_id;
    last_job = job;
    have_job = true;
    enqueue = !suspended;
    if (has_result) { obsolete = pending.rgb565; has_result = false; pending.rgb565 = nullptr; }
    portEXIT_CRITICAL(&result_mux);
    artwork_release(obsolete);
    if (enqueue) xQueueOverwrite(jobs, &job);
    return job.id;
}
bool artwork_poll(ArtworkResult &out) {
    bool got = false;
    bool received = false;
    ArtworkResult result;
    portENTER_CRITICAL(&result_mux);
    if (has_result) {
        result = pending;
        pending.rgb565 = nullptr;
        has_result = false;
        received = true;
        got = result.request_id == current_id && !suspended;
    }
    portEXIT_CRITICAL(&result_mux);
    if (got) out = result;
    else if (received) artwork_release(result.rgb565);
    return got;
}
void artwork_release(uint16_t *pixels) { heap_caps_free(pixels); }

bool artwork_prepare_sleep() {
    if (!jobs) return true;
    uint16_t *obsolete = nullptr;
    portENTER_CRITICAL(&result_mux);
    suspended = true;
    const bool idle = !worker_busy;
    if (has_result) {
        obsolete = pending.rgb565;
        pending.rgb565 = nullptr;
        has_result = false;
    }
    portEXIT_CRITICAL(&result_mux);
    // A worker that already dequeued a job checks suspended under the same
    // lock before claiming it. No future job can begin while this is set.
    xQueueReset(jobs);
    artwork_release(obsolete);
    return idle;
}

void artwork_resume() {
    if (!jobs) return;
    portENTER_CRITICAL(&result_mux);
    suspended = false;
    if (++current_id == 0) ++current_id;  // Retire any pre-sleep retry job.
    have_job = false;  // Identical metadata must create a fresh request now.
    portEXIT_CRITICAL(&result_mux);
}
