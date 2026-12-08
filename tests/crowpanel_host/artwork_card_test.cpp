// The panel's cover cache as it writes the SD card: storing, making room,
// tidying at mount, and what it leaves alone. The cache functions are cut
// unchanged from artwork.cpp by the driver (tests/test_artwork_card.py) and
// run here on a card held in memory. artwork_cache_test.cpp covers the reader
// against records of earlier formats.
#include "apple_catalog.h"
#include "artwork.h"
#include "matching.h"
#include "memory_card.h"

#include <algorithm>
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#ifndef ARTWORK_APPLE_CATALOG
#error "The driver names the build's catalogs: -DARTWORK_APPLE_CATALOG=0, 1 or 2"
#endif
#ifdef NDEBUG
#error "These tests are their assertions, and the assertions make the calls: build without NDEBUG"
#endif

using Bytes = std::vector<uint8_t>;

// Production constants and the Job, Meta and Entry types.
#include "artwork_card_types.inc"

static const int MALLOC_CAP_SPIRAM = 0, MALLOC_CAP_8BIT = 0;
static const char GROUP[] = "7d901f1e-090c-437f-8e70-fdade71ba1bb";
static const char CATALOG[] = "apple:1099846321";
static bool sd_ready = true;
static uint64_t now = 0;
static Bytes shown;  // The image the decoder was last given.

uint64_t epoch() { return now; }
void *heap_caps_malloc(size_t size, int) { return std::malloc(size); }
void heap_caps_free(void *memory) { std::free(memory); }
// Tells keys apart, which is all these tests ask of the digest.
int mbedtls_sha256_ret(const unsigned char *input, size_t length, unsigned char output[32], int) {
    uint64_t state = 1469598103934665603ULL;
    for (size_t i = 0; i < length; ++i) state = (state ^ input[i]) * 1099511628211ULL;
    for (size_t i = 0; i < 32; ++i) {
        state = (state ^ (state >> 29)) * 1099511628211ULL;
        output[i] = static_cast<unsigned char>(state >> 32);
    }
    return 0;
}
bool decode_jpeg(const Job &, uint32_t, const uint8_t *data, size_t size, ArtworkResult &result) {
    if (size < 4 || data[0] != 0xFF || data[1] != 0xD8) return false;
    shown.assign(data, data + size);
    result.width = result.height = 1;
    return true;
}

// path_for() to store_cache(), then cached(): the production code.
#include "artwork_card_code.inc"

// ---- Helpers ---------------------------------------------------------------
static String name(unsigned index) {
    char text[65];
    snprintf(text, sizeof(text), "%064x", index);
    return String(text);
}
// An image of 'size' bytes that names its album in its third byte.
static Bytes image(unsigned index, size_t size = 24) {
    Bytes bytes(size, static_cast<uint8_t>(index));
    bytes[0] = 0xFF;
    bytes[1] = 0xD8;
    return bytes;
}
static void blank_card() {
    memory_card::blank();
    SD.mkdir(CACHE_DIR);
    sd_ready = true;
    now = 1800000000;  // The clock is set.
    shown.clear();
}
// What a miss of the other kind of build says was asked: one that leaves
// Apple's catalog out where this build asks it, or the reverse.
static const char *const OTHER_ASKED = ARTWORK_APPLE_CATALOG ? "asked:m" : "asked:am";

// A record as some build left it: 'magic' names the format it was written in.
// Without 'group' it carries what a build of that format put there: a cover
// its MusicBrainz album, a miss of the present format the catalogs that were
// asked, and an older miss nothing.
static void leave(const String &hash, const char magic[8], uint64_t used, bool miss, const Bytes &jpeg,
                  const char *group = nullptr) {
    Meta meta = {};
    memcpy(meta.magic, magic, 8);
    meta.used = used;
    meta.negative = miss;
    meta.negative_until = miss ? used + NEGATIVE_SECONDS : 0;
    if (!group) group = !miss ? GROUP : !memcmp(magic, META_MAGIC, 8) ? MISS_ASKED : "";
    strncpy(meta.group, group, 36);
    const auto *bytes = reinterpret_cast<const uint8_t *>(&meta);
    memory_card::put(path_for(hash, ".meta"), Bytes(bytes, bytes + sizeof(meta)));
    if (!miss) memory_card::put(path_for(hash, ".jpg"), jpeg);
}
static bool keep(unsigned index, size_t size = 24) {
    const Bytes jpeg = image(index, size);
    return store_cache(name(index), GROUP, jpeg.data(), jpeg.size(), false);
}
static bool on_card(unsigned index) { return memory_card::has(path_for(name(index), ".meta")); }
static bool has_image(unsigned index) { return memory_card::has(path_for(name(index), ".jpg")); }
static ArtworkResult read_back(unsigned index, bool &hit) {
    const Job job = {};
    ArtworkResult result = {};
    shown.clear();
    hit = cached(job, 0, name(index), result);
    return result;
}
static bool shows(unsigned index, size_t size = 24) {
    bool hit;
    const ArtworkResult result = read_back(index, hit);
    return hit && result.status == ArtworkStatus::Ready && result.from_cache && shown == image(index, size);
}
static size_t image_bytes() {
    size_t total = 0;
    for (const auto &slot : memory_card::slots)
        if (slot.used && slot.leaf.size() > 4 && slot.leaf.compare(slot.leaf.size() - 4, 4, ".jpg") == 0)
            total += slot.data.size();
    return total;
}

// ---- Storing and reading back ----------------------------------------------
static void a_stored_cover_is_read_back() {
    blank_card();
    assert(keep(7));
    assert(memory_card::count() == 2 && has_image(7) && on_card(7));
    bool hit;
    const ArtworkResult result = read_back(7, hit);
    assert(hit && result.status == ArtworkStatus::Ready && result.from_cache);
    assert(shown == image(7) && !strcmp(result.release_group, GROUP));
    Meta meta;
    assert(read_meta(name(7), meta) && !memcmp(meta.magic, META_MAGIC, 8) && !meta.negative);
    // Refused without a card, without an image, and for an image over the limit.
    const Bytes large = image(8, JPEG_MAX + 1);
    assert(!store_cache(name(8), GROUP, nullptr, 24, false) && !store_cache(name(8), GROUP, large.data(), 0, false));
    assert(!store_cache(name(8), GROUP, large.data(), large.size(), false));
    sd_ready = false;
    assert(!keep(8) && !shows(7));
    sd_ready = true;
    assert(memory_card::count() == 2 && shows(7));
}

static void a_cover_from_the_catalog_is_shown_only_by_a_build_that_asks_it() {
    blank_card();
    const Bytes jpeg = image(3);
    assert(store_cache(name(3), CATALOG, jpeg.data(), jpeg.size(), false));
    bool hit;
    const ArtworkResult result = read_back(3, hit);
    assert(hit == (ARTWORK_APPLE_CATALOG != 0));
    if (hit) assert(!strcmp(result.release_group, CATALOG) && shown == jpeg);
    assert(has_image(3) && on_card(3));  // Kept either way: it is this cache's to evict.
}

static void a_second_store_for_an_album_replaces_the_first() {
    blank_card();
    assert(keep(1) && keep(2) && shows(1));
    const Bytes other = image(99, 40);
    assert(store_cache(name(1), GROUP, other.data(), other.size(), false));
    bool hit;
    read_back(1, hit);
    assert(hit && shown == other && shows(2) && memory_card::count() == 4);
}

static void a_miss_takes_the_place_of_a_cover_and_ends_on_time() {
    blank_card();
    assert(keep(1));
    assert(store_cache(name(1), nullptr, nullptr, 0, true));
    assert(on_card(1) && !has_image(1) && memory_card::count() == 1);
    bool hit;
    ArtworkResult result = read_back(1, hit);
    assert(hit && result.status == ArtworkStatus::NoMatch && result.from_cache && shown.empty());
    now += NEGATIVE_SECONDS - 1;
    read_back(1, hit);
    assert(hit);
    now += 1;
    read_back(1, hit);
    assert(!hit);  // Looked up again from here on.
    // A miss can be asked to end sooner.
    assert(store_cache(name(2), nullptr, nullptr, 0, true, 300));
    now += 299;
    read_back(2, hit);
    assert(hit);
    now += 1;
    read_back(2, hit);
    assert(!hit);
    // A cover takes the place of a miss again.
    assert(keep(1) && shows(1));
}

static void a_miss_needs_a_clock_to_be_honoured() {
    blank_card();
    now = 0;  // Not set yet.
    assert(store_cache(name(1), nullptr, nullptr, 0, true));
    bool hit;
    read_back(1, hit);
    assert(!hit);
    now = 1800000000;
    read_back(1, hit);
    assert(!hit);  // It was stored without an end, so it never counts.
    assert(store_cache(name(1), nullptr, nullptr, 0, true));
    read_back(1, hit);
    assert(hit);
    now = 0;
    read_back(1, hit);
    assert(!hit);
}

// ---- Records another build left --------------------------------------------
static void a_miss_counts_only_where_the_same_catalogs_were_asked() {
    blank_card();
    // This build's own miss says what was asked, whatever the caller hands over.
    assert(store_cache(name(1), nullptr, nullptr, 0, true) && store_cache(name(2), GROUP, nullptr, 0, true));
    Meta meta;
    bool hit;
    for (unsigned index : {1U, 2U}) {
        assert(read_meta(name(index), meta) && meta.negative && !strcmp(meta.group, MISS_ASKED));
        assert(read_back(index, hit).status == ArtworkStatus::NoMatch && hit);
    }
    // Not yet ended, each of them, so only what they say was asked can count
    // against them: the miss of a build that asked other catalogs, one that
    // names none, and one of the format before, which never did.
    leave(name(3), META_MAGIC, now, true, Bytes(), OTHER_ASKED);
    leave(name(4), META_MAGIC, now, true, Bytes(), "");
    leave(name(5), META_MAGIC_V7, now, true, Bytes());
    leave(name(6), META_MAGIC_V7, now, true, Bytes(), MISS_ASKED);
    for (unsigned index : {3U, 4U, 5U, 6U}) {
        read_back(index, hit);
        assert(!hit && on_card(index));  // Looked up again; the record stays the cache's to replace or evict.
    }
    // What this build then finds takes the record's place.
    assert(store_cache(name(3), nullptr, nullptr, 0, true) && keep(5));
    read_back(3, hit);
    assert(hit && shows(5) && memory_card::count(".meta") == 6 && memory_card::count(".jpg") == 1);
}

// The format before kept a cover from Apple's catalog for every album of its
// name without a check for a second one, so such a cover is looked up once more.
static void a_catalog_cover_of_the_format_before_is_looked_up_again() {
    blank_card();
    leave(name(3), META_MAGIC_V7, 1000, false, image(3), CATALOG);
    leave(name(4), META_MAGIC_V7, 1001, false, image(4));  // From MusicBrainz: nothing about it has changed.
    clean_incomplete_cache();
    assert(!shows(3) && shows(4));
    // Still the cache's own: left whole by the tidy, and not marked as used by being passed over.
    Meta meta;
    assert(on_card(3) && has_image(3) && read_meta(name(3), meta) && meta.used == 1000);
    // The result of that lookup replaces it, in the present format.
    const Bytes jpeg = image(3);
    assert(store_cache(name(3), CATALOG, jpeg.data(), jpeg.size(), false));
    assert(shows(3) == (ARTWORK_APPLE_CATALOG != 0));
    assert(read_meta(name(3), meta) && !memcmp(meta.magic, META_MAGIC, 8) && memory_card::count() == 4);
}

// ---- Making room -----------------------------------------------------------
static void the_sixty_fifth_album_takes_the_place_of_the_one_unused_longest() {
    blank_card();
    for (unsigned i = 0; i < CACHE_ENTRIES; ++i, ++now) assert(keep(i));
    assert(memory_card::count(".meta") == CACHE_ENTRIES);
    ++now;
    assert(shows(0));  // Showing a cover counts as using it, so album 1 is now the oldest.
    ++now;
    assert(keep(500));
    assert(memory_card::count(".meta") == CACHE_ENTRIES && memory_card::count(".jpg") == CACHE_ENTRIES);
    assert(!on_card(1) && !has_image(1) && on_card(0) && on_card(2) && shows(500) && shows(0));
    // A store for an album that is on the card needs nobody's place: neither
    // the oldest album's, which is 2 now, nor its own.
    ++now;
    assert(keep(40) && memory_card::count(".meta") == CACHE_ENTRIES && on_card(2) && shows(40));
    ++now;
    assert(keep(2) && memory_card::count(".meta") == CACHE_ENTRIES && on_card(3));
    // A miss counts as a record like any other.
    ++now;
    assert(store_cache(name(501), nullptr, nullptr, 0, true));
    assert(memory_card::count(".meta") == CACHE_ENTRIES && !on_card(3) && on_card(4));
}

static void covers_of_the_largest_size_fill_the_cache_exactly() {
    blank_card();
    for (unsigned i = 0; i < CACHE_ENTRIES; ++i, ++now) assert(keep(i, JPEG_MAX));
    assert(image_bytes() == CACHE_BYTES && memory_card::removed == 0);  // Nothing had to go.
    assert(keep(500, JPEG_MAX));
    assert(image_bytes() == CACHE_BYTES && memory_card::removed == 2);  // One album: its image and its record.
    assert(!on_card(0) && on_card(1) && shows(500, JPEG_MAX));
}

// Another build can leave more records than this one keeps: one that does not
// know this format does not count its records and adds its own beside them.
static void a_card_left_over_full_is_brought_back_by_the_first_store() {
    const unsigned sizes[] = {65, 66, 67, 68, 103, 128};
    for (const unsigned records : sizes) {
        blank_card();
        // Listed oldest first, newest first and mixed, by turns.
        for (unsigned i = 0; i < records; ++i) {
            const unsigned age = records % 3 == 0 ? i : records % 3 == 1 ? records - 1 - i : (i * 37) % records;
            leave(name(age), age % 4 == 0 ? META_MAGIC_V6 : META_MAGIC, 1000 + age, age % 3 == 0, image(age));
        }
        assert(memory_card::count(".meta") == records);
        assert(keep(900));
        assert(memory_card::count(".meta") == CACHE_ENTRIES);
        // The most recently used stay, each cover with its image; the rest are gone whole.
        for (unsigned age = 0; age < records; ++age) {
            const bool stays = age >= records - (CACHE_ENTRIES - 1);
            assert(on_card(age) == stays && has_image(age) == (stays && age % 3 != 0));
        }
        assert(shows(900));
        for (unsigned i = 0; i < 20; ++i) {
            ++now;
            assert(keep(901 + i) && memory_card::count(".meta") == CACHE_ENTRIES);
        }
    }
}

static void an_image_over_the_limit_goes_at_the_next_store() {
    blank_card();
    leave(name(1), META_MAGIC, 1000, false, image(1, JPEG_MAX + 1));
    leave(name(2), META_MAGIC, 1001, false, image(2));
    assert(!shows(1, JPEG_MAX + 1) && shows(2));
    assert(keep(3));
    assert(!on_card(1) && !has_image(1) && on_card(2) && on_card(3));
}

// ---- What is not the cache's -----------------------------------------------
static void other_files_are_left_alone() {
    blank_card();
    const Bytes photo = {9, 8, 7};
    const std::string hex63(63, 'a'), upper = std::string(63, 'a') + "B";
    const char *others[] = {"/holiday-photo.jpg", "/bm83-artwork/holiday-photo.jpg", "/bm83-artwork/notes.txt"};
    std::vector<std::string> kept(others, others + 3);
    kept.push_back("/bm83-artwork/aw-" + hex63 + ".meta");           // One digit short.
    kept.push_back("/bm83-artwork/aw-" + upper + ".meta");           // Not lower case.
    kept.push_back("/bm83-artwork/AW-" + hex63 + "a.meta");
    kept.push_back("/bm83-artwork/aw-" + hex63 + "a.meta.bak");
    kept.push_back("/bm83-artwork/aw-" + hex63 + "c.meta");          // The name fits, the content is no record.
    for (const auto &path : kept) memory_card::put(path, photo);
    SD.mkdir("/bm83-artwork/aw-" + hex63 + "d.meta");                // A folder under a record's name.
    clean_incomplete_cache();
    for (unsigned i = 0; i < CACHE_ENTRIES + 6; ++i, ++now) assert(keep(i));
    assert(store_cache(name(700), nullptr, nullptr, 0, true));
    for (const auto &path : kept) assert(memory_card::get(path) == photo);
    assert(memory_card::is_folder("/bm83-artwork/aw-" + hex63 + "d.meta"));
    assert(memory_card::count(".meta") == CACHE_ENTRIES + 4);
}

static void a_folder_longer_than_the_scan_is_not_touched() {
    blank_card();
    assert(keep(1));
    for (unsigned i = 0; i + 2 < DIRECTORY_SCAN_MAX; ++i) {
        char path[48];
        snprintf(path, sizeof(path), "/bm83-artwork/track-%03u.mp3", i);
        memory_card::put(path, Bytes(3, 1));
    }
    assert(memory_card::count() == DIRECTORY_SCAN_MAX);
    // A store adds a file before it renames it, which is one entry too many for the next.
    assert(keep(2) && memory_card::count() == DIRECTORY_SCAN_MAX + 2);
    const unsigned long removed = memory_card::removed, created = memory_card::created;
    assert(!keep(3) && !store_cache(name(4), nullptr, nullptr, 0, true));
    assert(memory_card::removed == removed && memory_card::created == created);
    assert(shows(1) && shows(2));  // What is on the card is still read by name.
}

// ---- Tidying at mount ------------------------------------------------------
static void the_tidy_at_mount_removes_unfinished_and_orphaned_files_only() {
    blank_card();
    const Bytes scrap = {1, 2, 3};
    leave(name(1), META_MAGIC, 1000, false, image(1));
    leave(name(2), META_MAGIC, 1000, true, Bytes());
    leave(name(3), META_MAGIC_V6, 1000, false, image(3));
    memory_card::put(path_for(name(2), ".jpg"), scrap);        // An image beside a miss.
    memory_card::put(path_for(name(4), ".jpg"), scrap);        // An image without a record.
    memory_card::put(path_for(name(5), ".jpg"), scrap);        // An image beside an unreadable record.
    memory_card::put(path_for(name(5), ".meta"), scrap);
    memory_card::put(path_for(name(6), ".jpg.part"), scrap);   // Writes that never finished.
    memory_card::put(path_for(name(6), ".meta.part"), scrap);
    memory_card::put("/bm83-artwork/holiday-photo.jpg", scrap);
    memory_card::put("/bm83-artwork/notes.jpg.part", scrap);
    clean_incomplete_cache();
    assert(shows(1) && shows(3) && on_card(2) && !has_image(2) && !has_image(4) && !has_image(5));
    assert(on_card(5));  // An unreadable record is not proof that the name is ours to clear.
    assert(!memory_card::has(path_for(name(6), ".jpg.part")) && !memory_card::has(path_for(name(6), ".meta.part")));
    assert(memory_card::has("/bm83-artwork/holiday-photo.jpg") && memory_card::has("/bm83-artwork/notes.jpg.part"));
}

// ---- A card that fails -----------------------------------------------------
static void a_failed_write_leaves_the_card_as_it_was() {
    blank_card();
    assert(keep(1) && keep(2));
    const size_t files = memory_card::count();
    const Bytes other = image(99, 40);
    memory_card::refuse_new_files = true;
    assert(!keep(3) && !store_cache(name(1), GROUP, other.data(), other.size(), false));
    memory_card::refuse_new_files = false;
    assert(memory_card::count() == files && shows(1) && shows(2));
    // A write the card cuts short, as a full card does.
    memory_card::cut_writes_short = true;
    assert(!keep(3) && !store_cache(name(1), GROUP, other.data(), other.size(), false));
    memory_card::cut_writes_short = false;
    assert(memory_card::count() == files && memory_card::count(".part") == 0 && shows(1) && shows(2));
    // A rename the card refuses: the finished part stays for the next mount to clear.
    memory_card::refuse_renames = true;
    assert(!keep(3));
    memory_card::refuse_renames = false;
    assert(memory_card::count(".part") == 1 && !on_card(3) && shows(1) && shows(2));
    clean_incomplete_cache();
    assert(memory_card::count() == files && memory_card::count(".part") == 0);
    assert(keep(3) && shows(3));
}

// ---- Naming ----------------------------------------------------------------
static String key_of(const char *artist, const char *album, const char *title, bool expect = true,
                     bool titled = false) {
    Job job = {};
    snprintf(job.artist, sizeof(job.artist), "%s", artist);
    snprintf(job.album, sizeof(job.album), "%s", album);
    snprintf(job.title, sizeof(job.title), "%s", title);
    String hash;
    const bool okay = cache_hash(job, titled, hash);
    assert(okay == expect && (!okay || hash.length() == 64));
    return okay ? hash : String();
}
// The name of what is kept for one title of an album.
static String title_key_of(const char *artist, const char *album, const char *title, bool expect = true) {
    return key_of(artist, album, title, expect, true);
}
static void an_album_is_named_by_its_artist_and_name_without_edition_labels() {
    const String weezer = key_of("Weezer", "Weezer", "Hoops");
    assert(weezer == key_of("Weezer", "Weezer", "Buddy Holly"));
    assert(weezer == key_of("weezer", "Weezer (2024 Remaster)", "Hoops"));
    assert(weezer != key_of("Weezer", "Pinkerton", "Hoops") && weezer != key_of("Wheezer", "Weezer", "Hoops"));
    // Without an album name the track stands in, and without an artist nothing does.
    const String single = key_of("Weezer", "", "Hoops");
    assert(single != weezer && single != key_of("Weezer", "", "Buddy Holly") && single != key_of("Weezer", "Hoops", ""));
    key_of("", "Weezer", "Hoops", false);
    key_of("Weezer", "", "", false);
}

// A cover that may belong to one of two albums of a name is kept for the
// playing title instead; see file_result() in artwork.cpp.
static void a_title_of_an_album_has_a_name_of_its_own() {
    const String album = key_of("Killing Joke", "Killing Joke", "Requiem");
    const String requiem = title_key_of("Killing Joke", "Killing Joke", "Requiem");
    const String asteroid = title_key_of("Killing Joke", "Killing Joke", "Asteroid");
    assert(requiem != album && asteroid != album && requiem != asteroid);
    // The same title of the same album however a source writes the two.
    assert(requiem == title_key_of("killing joke", "Killing Joke (2005 Remaster)", "Requiem (2005 Remaster)"));
    assert(requiem != title_key_of("Killing Joke", "Night Time", "Requiem"));
    assert(requiem != title_key_of("Joke Killing", "Killing Joke", "Requiem"));
    // Only a track that names its artist, its album and its title has one.
    title_key_of("Killing Joke", "", "Requiem", false);
    title_key_of("Killing Joke", "Killing Joke", "", false);
    title_key_of("", "Killing Joke", "Requiem", false);
    // No album's name can pass for an album with a title, nor a lone track's for either.
    assert(requiem != key_of("Killing Joke", "Killing Joke title:Requiem", "Requiem"));
    assert(requiem != key_of("Killing Joke", "", "Requiem") && album != key_of("Killing Joke", "", "Killing Joke"));
}

int main() {
    a_stored_cover_is_read_back();
    a_cover_from_the_catalog_is_shown_only_by_a_build_that_asks_it();
    a_second_store_for_an_album_replaces_the_first();
    a_miss_takes_the_place_of_a_cover_and_ends_on_time();
    a_miss_needs_a_clock_to_be_honoured();
    a_miss_counts_only_where_the_same_catalogs_were_asked();
    a_catalog_cover_of_the_format_before_is_looked_up_again();
    the_sixty_fifth_album_takes_the_place_of_the_one_unused_longest();
    covers_of_the_largest_size_fill_the_cache_exactly();
    a_card_left_over_full_is_brought_back_by_the_first_store();
    an_image_over_the_limit_goes_at_the_next_store();
    other_files_are_left_alone();
    a_folder_longer_than_the_scan_is_not_touched();
    the_tidy_at_mount_removes_unfinished_and_orphaned_files_only();
    a_failed_write_leaves_the_card_as_it_was();
    an_album_is_named_by_its_artist_and_name_without_edition_labels();
    a_title_of_an_album_has_a_name_of_its_own();
    std::cout << "artwork card tests passed\n";
    return 0;
}
