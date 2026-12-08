#include "apple_catalog.h"
#include "artwork.h"
#include "matching.h"

#include <algorithm>
#include <cassert>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <map>
#include <string>
#include <vector>

#ifndef ARTWORK_APPLE_CATALOG
#error "The driver names the build's catalogs: -DARTWORK_APPLE_CATALOG=0, 1 or 2"
#endif

using String = std::string;
using Bytes = std::vector<uint8_t>;

// The generated includes contain the actual production types, constants,
// path builder and reader. Only SD, time, allocation and JPEG decoding are
// substituted; this test concerns cache compatibility rather than codecs.
#include "artwork_cache_types.inc"

static const int FILE_READ = 0, MALLOC_CAP_SPIRAM = 0, MALLOC_CAP_8BIT = 0;
static const char HASH[] = "bd14ed114fffe365b2baf8225d8d33c4db106065f4d70bcc5c591157fdc0b3ca9";
static const char GROUP[] = "7d901f1e-090c-437f-8e70-fdade71ba1bb";
// How a cover is named when Apple's catalog supplied it.
static const char CATALOG[] = "apple:1099846321";
static const Bytes JPEG = {0xff, 0xd8, 0xff, 0xd9};
static std::map<String, Bytes> files;
static std::map<String, size_t> read_limits;
static std::vector<String> opened;
static unsigned decoded = 0, allocations = 0, releases = 0;
static bool allocation_fails = false, decode_fails = false, sd_ready = true;
static uint64_t now = 100;

struct File {
    Bytes bytes;
    size_t offset = 0, limit = static_cast<size_t>(-1);
    bool exists = false;
    explicit operator bool() const { return exists; }
    size_t size() const { return bytes.size(); }
    size_t read(uint8_t *out, size_t length) {
        length = std::min(length, std::min(limit, bytes.size() - offset));
        if (length) std::memcpy(out, bytes.data() + offset, length);
        offset += length;
        return length;
    }
    void close() {}
};
struct SDClass {
    File open(const String &path, int) {
        opened.push_back(path);
        File file;
        const auto found = files.find(path);
        if (found != files.end()) {
            file.bytes = found->second;
            file.exists = true;
        }
        if (read_limits.count(path)) file.limit = read_limits[path];
        return file;
    }
} SD;

uint64_t epoch() { return now; }
void *heap_caps_malloc(size_t size, int) {
    if (allocation_fails) return nullptr;
    ++allocations;
    return std::malloc(size);
}
void heap_caps_free(void *memory) {
    if (memory) ++releases;
    std::free(memory);
}
bool decode_jpeg(const Job &, uint32_t, const uint8_t *data, size_t size, ArtworkResult &result) {
    ++decoded;
    if (decode_fails || size != JPEG.size() || std::memcmp(data, JPEG.data(), size)) return false;
    result.width = result.height = 1;
    return true;
}
bool write_meta(const String &hash, const Meta &meta) {
    const auto *bytes = reinterpret_cast<const uint8_t *>(&meta);
    files[path_for(hash, ".meta")] = Bytes(bytes, bytes + sizeof(meta));
    return true;
}

#include "artwork_cache_runtime.inc"

// What a miss of the other kind of build says was asked: one that leaves
// Apple's catalog out where this build asks it, or the reverse.
static const char *const OTHER_ASKED = ARTWORK_APPLE_CATALOG ? "asked:m" : "asked:am";

// One record as a card would hold it. 'asked' is what a miss carries in the
// place of a cover's identity; formats before the present one left it empty.
static Meta seed(unsigned version, bool negative, const char *asked = "") {
    files.clear();
    read_limits.clear();
    opened.clear();
    now = 100;
    decoded = allocations = releases = 0;
    allocation_fails = decode_fails = false;
    sd_ready = true;
    Meta meta = {};
    // These are historical on-card bytes, independently of today's magic.
    const char prefix[] = "BMART00";
    std::memcpy(meta.magic, prefix, 7);
    meta.magic[7] = static_cast<char>('0' + version);
    meta.used = 50;
    meta.negative_until = 500;
    meta.negative = negative;
    if (negative) std::strncpy(meta.group, asked, 36);
    else std::strcpy(meta.group, GROUP);
    write_meta(HASH, meta);
    if (!negative) files[path_for(HASH, ".jpg")] = JPEG;
    files["/holiday-photo.jpg"] = {9, 8, 7};
    files["/bm83-artwork/holiday-photo.jpg"] = {6, 5, 4};
    files["/bm83-artwork/notes.txt"] = {3, 2, 1};
    return meta;
}

static bool load(ArtworkResult &result) {
    const Job job = {};
    const bool hit = cached(job, 0, HASH, result);
    assert(allocations == releases);
    return hit;
}

static void negative_migration() {
    ArtworkResult result;
    Meta meta;
    // A miss of an earlier format never counts, whatever it carries: none of
    // those formats recorded which catalogs had been asked.
    for (unsigned version : {1U, 2U, 3U, 4U, 5U, 6U, 7U}) {
        for (const char *asked : {"", MISS_ASKED}) {
            seed(version, true, asked);
            const auto before = files;
            now = 499;
            assert(read_meta(HASH, meta));  // Still managed for cleanup/eviction.
            assert(!load(result));          // An old miss must meet today's rules and catalogs.
            assert(files == before && decoded == 0);
        }
    }
    seed(8, true, MISS_ASKED);
    const auto before = files;
    now = 499;
    assert(load(result) && result.from_cache && result.status == ArtworkStatus::NoMatch);
    assert(files == before && decoded == 0);
    assert(opened.size() == 1 && opened[0] == path_for(HASH, ".meta"));
    now = 500;
    assert(!load(result));  // Exact expiry is no longer a hit.
    now = 0;
    assert(!load(result));  // Unsynchronized time must not hide fresh artwork.

    // The miss of a build that asked other catalogs says nothing about what
    // this build's own would find. Nor does one that names none, or names them
    // in a way this build does not write. Each stays managed and is no hit.
    const String longer = String(MISS_ASKED) + "x";
    const String shorter = String(MISS_ASKED).substr(0, std::strlen(MISS_ASKED) - 1);
    const String padded = String(MISS_ASKED) + String(36 - std::strlen(MISS_ASKED), ' ');
    for (const char *asked : {OTHER_ASKED, "", "asked:", longer.c_str(), shorter.c_str(), padded.c_str(), GROUP, CATALOG}) {
        assert(std::strcmp(asked, MISS_ASKED) != 0);
        seed(8, true, asked);
        const auto untouched = files;
        now = 499;
        assert(read_meta(HASH, meta) && std::strcmp(meta.group, asked) == 0);
        assert(!load(result));
        assert(files == untouched && decoded == 0);
    }
}

static void positive_migration() {
    const String meta_path = String("/bm83-artwork/aw-") + HASH + ".meta";
    const String image_path = String("/bm83-artwork/aw-") + HASH + ".jpg";
    // A MusicBrainz cover of any format stays in use: its identity and its key
    // have not changed since the first.
    for (unsigned version : {1U, 2U, 3U, 4U, 5U, 6U, 7U, 8U}) {
        seed(version, false);
        const auto before = files;
        now = 0;  // Positive covers must remain usable without network time.
        ArtworkResult result;
        assert(load(result));
        assert(result.from_cache && result.status == ArtworkStatus::Ready);
        assert(std::strcmp(result.release_group, GROUP) == 0);
        assert(result.width == 1 && result.height == 1 && decoded == 1);
        assert(files == before);
        assert(opened.size() == 2 && opened[0] == meta_path && opened[1] == image_path);

        now = 101;
        assert(load(result));
        Meta updated;
        assert(read_meta(HASH, updated));
        assert(updated.used == 101 && updated.magic[7] == static_cast<char>('0' + version));
        assert(std::strcmp(updated.group, GROUP) == 0 && !updated.negative);
        // Only access time may rewrite the existing metadata file. Its key,
        // image and every unrelated file, including inside CACHE_DIR, survive.
        auto unchanged = files;
        unchanged[meta_path] = before.at(meta_path);
        assert(unchanged == before);
    }
}

static void damaged_metadata() {
    for (size_t size : {sizeof(Meta) - 1, sizeof(Meta) + 1}) {
        seed(5, false);
        files[path_for(HASH, ".meta")].resize(size);
        const auto before = files;
        Meta meta;
        ArtworkResult result;
        assert(!read_meta(HASH, meta) && !load(result));
        assert(files == before && decoded == 0);
    }
    seed(5, false);
    read_limits[path_for(HASH, ".meta")] = sizeof(Meta) - 1;
    ArtworkResult result;
    assert(!load(result) && decoded == 0);

    for (unsigned damage = 0; damage < 5; ++damage) {
        Meta meta = seed(5, false);
        if (damage == 0) meta.magic[7] = '9';  // A format this build does not know.
        if (damage == 1) meta.negative = 2;
        if (damage == 2) meta.group[0] = 'z';
        if (damage == 3) meta.group[36] = 'x';
        if (damage == 4) std::memset(meta.group, '0', 36);
        write_meta(HASH, meta);
        const auto before = files;
        assert(!read_meta(HASH, meta) && !load(result));
        assert(files == before && decoded == 0);
    }
    Meta meta = seed(5, false);
    std::strcpy(meta.group, "00000000-0000-0000-0000-000000000000");
    write_meta(HASH, meta);
    assert(!read_meta(HASH, meta) && !load(result));
}

// Stores one cover under the given format and identity, as a card would hold it.
static void seed_identity(unsigned version, const char *identity) {
    Meta meta = seed(version, false);
    std::memset(meta.group, 0, sizeof(meta.group));
    std::strcpy(meta.group, identity);
    write_meta(HASH, meta);
}

// Still this cache's own entry, for cleanup and eviction, but not a hit: the
// album is looked up again and that result replaces the entry. The image is
// not even opened, and the entry's last use is left as it was.
static void managed_but_no_hit(const char *identity) {
    const auto untouched = files;
    ArtworkResult result;
    Meta meta;
    assert(read_meta(HASH, meta) && std::strcmp(meta.group, identity) == 0);
    for (uint64_t time : {uint64_t(0), uint64_t(101)}) {
        now = time;
        opened.clear();
        assert(!load(result) && files == untouched && decoded == 0);
        assert(opened.size() == 1 && opened[0] == path_for(HASH, ".meta"));
    }
}

// A cover from Apple's catalog is stored under "apple:<collectionId>". Only
// the two formats that know that identity may carry one. Only a build that
// asks that catalog shows it, and only from the present format: the one
// before kept such a cover for every album of its name without a check.
static void catalog_identity() {
    static const char LARGEST[] = "apple:18446744073709551615";  // The largest collection id.
    ArtworkResult result;
    Meta meta;
    for (const char *identity : {CATALOG, LARGEST}) {
        seed_identity(8, identity);
#if ARTWORK_APPLE_CATALOG
        now = 0;  // Usable without network time, like any other cover.
        assert(load(result) && result.from_cache && result.status == ArtworkStatus::Ready);
        assert(std::strcmp(result.release_group, identity) == 0 && decoded == 1);
        now = 101;  // And its use is noted like any other cover's.
        assert(load(result) && read_meta(HASH, meta) && meta.used == 101 && meta.magic[7] == '8');
#else
        managed_but_no_hit(identity);
#endif
        seed_identity(7, identity);
        managed_but_no_hit(identity);
    }

    for (unsigned version : {1U, 2U, 3U, 4U, 5U, 6U}) {
        seed_identity(version, CATALOG);
        const auto before = files;
        assert(!read_meta(HASH, meta) && !load(result));
        assert(files == before && decoded == 0);
    }
    for (unsigned version : {7U, 8U}) {
        for (const char *damaged : {"apple:", "apple:0", "apple:012", "apple:12a", "apple:-12", "Apple:12",
                                    "apple:12 ", "apple:123456789012345678901", "asked:am", "asked:m"}) {
            seed_identity(version, damaged);
            const auto before = files;
            assert(!read_meta(HASH, meta) && !load(result));
            assert(files == before && decoded == 0);
        }
    }
}

static void damaged_images_and_io() {
    ArtworkResult result;
    for (size_t size : {size_t(0), JPEG_MAX + 1}) {
        seed(5, false);
        files[path_for(HASH, ".jpg")].resize(size);
        const auto before = files;
        assert(!load(result) && files == before && decoded == 0);
    }
    seed(5, false);
    files.erase(path_for(HASH, ".jpg"));
    assert(!load(result) && decoded == 0);
    seed(5, false);
    read_limits[path_for(HASH, ".jpg")] = JPEG.size() - 1;
    assert(!load(result) && decoded == 0);
    seed(5, false);
    allocation_fails = true;
    assert(!load(result) && decoded == 0);
    seed(5, false);
    decode_fails = true;
    assert(!load(result) && decoded == 1);
    seed(5, false);
    sd_ready = false;
    assert(!load(result) && opened.empty());
}

int main() {
    static_assert(sizeof(Meta) == 64, "Existing on-card metadata layout changed");
    assert(std::memcmp(META_MAGIC, "BMART008", sizeof(META_MAGIC)) == 0);
    // What a miss says was asked differs between the two kinds of build.
    assert(std::strcmp(MISS_ASKED, ARTWORK_APPLE_CATALOG ? "asked:am" : "asked:m") == 0);
    negative_migration();
    positive_migration();
    damaged_metadata();
    catalog_identity();
    damaged_images_and_io();
    std::cout << "PASS: cache migration, misses by the catalogs asked, offline covers, both identities "
                 "and damaged-record rejection\n";
}
