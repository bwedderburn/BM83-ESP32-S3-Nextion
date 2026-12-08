// Exact album-cover match in Apple's public catalog search
// (itunes.apple.com/search: entity=song chooses the cover, entity=album helps
// to tell whether the artist has another album of that name). No network,
// JSON, storage or hardware dependency.
//
// An Apple Music listener's artist / album / title text is this catalog's
// own, so names are compared exactly, forgiving only the spelling noise that
// matching.h's keys already forgive. An edition label such as "(Deluxe)"
// stays part of the album's identity and is never removed or guessed.
// Callers copy artistName, collectionArtistName, collectionName, trackName,
// collectionId, releaseDate and artworkUrl100 from each result, in reply
// (rank) order, and must still verify TLS and validate every redirect.
#pragma once

#include "matching.h"

namespace apple_catalog {

static const size_t MAX_CANDIDATES = 25;  // One reply page: limit=25.
static const size_t MAX_TERM_BYTES = 384;  // Tripled by percent-encoding, it still fits a search URL.
static const size_t MAX_ARTWORK_URL_BYTES = 512;
static const size_t MAX_SEARCH_URL_BYTES = 1536;  // Same bound as the panel's fetch allowlist.

struct Candidate {
    const char *artist;             // artistName: the track's artist.
    const char *collection_artist;  // collectionArtistName, or nullptr.
    const char *album;              // collectionName.
    const char *title;              // trackName.
    uint64_t collection_id;         // collectionId; 0 = absent.
    const char *release_date;       // releaseDate "1973-03-01T08:00:00Z", or nullptr.
    const char *artwork_url;        // artworkUrl100.
};

// Word order of the search term. The titled form is asked first: it ranks the
// playing track's own collection. ArtistAlbum serves a track whose title is
// missing or unusable.
enum class Term { ArtistTitleAlbum, ArtistAlbum };

namespace detail {

inline bool digit(char value) { return value >= '0' && value <= '9'; }

inline bool letter_or_digit(char value) {
    return digit(value) || (value >= 'a' && value <= 'z') || (value >= 'A' && value <= 'Z');
}

// Length of a NUL-terminated string; 0 when it is null or longer than limit.
// matching.h's bounded_text stops at MAX_INPUT_BYTES, too short for a URL.
inline size_t bounded_size(const char *text, size_t limit) {
    if (!text) return 0;
    size_t size = 0;
    while (size <= limit && text[size]) ++size;
    return size > limit ? 0 : size;
}

// Same gate as the Deezer query text: bounded, well-formed UTF-8 and free of
// C0/C1 control characters. A null field is empty, not unsafe.
inline bool safe_text(const char *input, std::string &value) {
    if (!artwork_matching::detail::bounded_text(input, value)) return false;
    for (size_t i = 0; i < value.size();) {
        uint32_t code;
        if (!artwork_matching::detail::next_codepoint(value, i, code) ||
            code < 32 || (code >= 0x7F && code <= 0x9F)) return false;
    }
    return true;
}

// True only when both dates begin with the same four digits. A missing or
// malformed date proves nothing, not even against another missing date.
inline bool same_year(const char *a, const char *b) {
    if (!a || !b) return false;
    for (size_t i = 0; i < 4; ++i)
        if (!digit(a[i]) || a[i] != b[i]) return false;
    return true;
}

}  // namespace detail

// Plain search words, NOT URL-encoded: the caller percent-encodes them. The
// original spelling is sent because it is the catalog's own. Text must be
// bounded, well-formed UTF-8 and free of control characters, but only the
// fields a term sends are checked: a missing or damaged title refuses just
// the titled term, the caller then asks for ArtistAlbum, and no byte of that
// title reaches the request. A generic artist or an empty album can never be
// matched, so neither is searched. Empty means empty once normalized, as in
// select(): spaces or zero-width characters alone name nothing. A term
// outside the enum is refused. False always leaves output empty.
inline bool search_term(const artwork_matching::Query &query, Term term, std::string &output) {
    const bool titled = term == Term::ArtistTitleAlbum;
    std::string artist, title, album, result;
    bool okay = (titled || term == Term::ArtistAlbum) &&
                detail::safe_text(query.artist, artist) && detail::safe_text(query.album, album) &&
                !artwork_matching::detail::generic_artist(artwork_matching::normalized_key(query.artist)) &&
                !artwork_matching::normalized_key(query.album).empty();
    if (okay && titled)
        okay = detail::safe_text(query.title, title) && !artwork_matching::normalized_key(query.title).empty();
    if (okay) {
        result = artist + ' ';
        if (titled) result += title + ' ';
        result += album;
        okay = result.size() <= MAX_TERM_BYTES;
    }
    if (!okay) result.clear();
    output.swap(result);  // Inputs are copied first: output may alias a query field.
    return okay;
}

// Only the image CDN's thumbnail form is fetched: https, a host of
// is1..is5-ssl.mzstatic.com, plain path segments below /image/thumb/ and the
// square 100px (as returned) or 250px (as the panel asks) "bb" JPEG. No
// credentials, port, query, fragment, escape, empty or dot-dot segment can
// name another host or leave that tree.
inline bool valid_artwork_url(const char *url) {
    const char scheme[] = "https://is", host[] = "-ssl.mzstatic.com/image/thumb/";
    const char returned[] = "/100x100bb.jpg", panel[] = "/250x250bb.jpg";
    static_assert(sizeof(returned) == sizeof(panel), "either size is compared in place");
    const size_t shard = sizeof(scheme) - 1, start = shard + 1 + sizeof(host) - 1;
    const size_t tail = sizeof(returned) - 1;
    const size_t size = detail::bounded_size(url, MAX_ARTWORK_URL_BYTES);
    if (size <= start + tail || memcmp(url, scheme, shard) != 0 ||
        url[shard] < '1' || url[shard] > '5' ||
        memcmp(url + shard + 1, host, sizeof(host) - 1) != 0) return false;
    const size_t end = size - tail;  // PATH is url[start, end).
    if ((memcmp(url + end, returned, tail) != 0 && memcmp(url + end, panel, tail) != 0) ||
        url[start] == '/' || url[end - 1] == '/') return false;
    for (size_t i = start; i < end; ++i) {
        const char c = url[i];
        if (!(detail::letter_or_digit(c) || c == '.' || c == '_' || c == '-' || c == '/') ||
            ((c == '.' || c == '/') && url[i + 1] == c)) return false;
    }
    return true;
}

// The reply carries the 100px address; the panel shows the same image at
// 250px. Only that final segment is rewritten, and the result must pass the
// same gate. False always leaves output empty.
inline bool sized_artwork_url(const char *url100, std::string &output) {
    const char returned[] = "/100x100bb.jpg", panel[] = "/250x250bb.jpg";
    const size_t tail = sizeof(returned) - 1;
    std::string value;
    if (valid_artwork_url(url100)) value = url100;
    bool okay = !value.empty() && value.compare(value.size() - tail, tail, returned) == 0;
    if (okay) {
        value.replace(value.size() - tail, tail, panel);
        okay = valid_artwork_url(value.c_str());
    }
    if (!okay) value.clear();
    output.swap(value);  // The address is copied first: output may alias it.
    return okay;
}

// The provider's one JSON request. After the fixed endpoint only already
// percent-encoded parameter text may follow: unreserved characters, '%' and
// the '=' / '&' separators. Nothing else can redirect the request elsewhere.
inline bool valid_search_url(const char *url) {
    const char endpoint[] = "https://itunes.apple.com/search?";
    const size_t start = sizeof(endpoint) - 1;
    if (!url || strncmp(url, endpoint, start) != 0) return false;
    for (size_t i = start; url[i]; ++i) {
        const char c = url[i];
        if (i >= MAX_SEARCH_URL_BYTES ||
            !(detail::letter_or_digit(c) || c == '-' || c == '_' || c == '.' || c == '~' ||
              c == '%' || c == '=' || c == '&')) return false;
    }
    return true;
}

// Cache identity of a cover taken from this catalog: "apple:" and the
// canonical decimal collectionId, at most 20 digits. An MBID is 36 characters
// of hexadecimal digits and dashes, so neither can ever pass as the other.
inline bool valid_source_id(const char *id) {
    const char prefix[] = "apple:";
    const size_t start = sizeof(prefix) - 1, limit = start + 20;
    if (!id || strncmp(id, prefix, start) != 0 || id[start] < '1' || id[start] > '9') return false;
    size_t size = start;
    while (size <= limit && detail::digit(id[size])) ++size;
    return size <= limit && id[size] == '\0';
}

// Writes only the text and its NUL into the caller's 37-byte identity field
// (the size of an MBID string). An absent collection writes an empty string.
inline bool source_id(uint64_t collection_id, char out[37]) {
    if (!out) return false;
    out[0] = '\0';
    if (!collection_id) return false;
    char digits[20];
    size_t count = 0;
    for (; collection_id; collection_id /= 10) digits[count++] = static_cast<char>('0' + collection_id % 10);
    memcpy(out, "apple:", 6);
    size_t size = 6;
    while (count) out[size++] = digits[--count];
    out[size] = '\0';
    return true;
}

// Chooses which result supplies the cover. No fuzzy or substring matching.
//
// A generic artist or an empty album matches nothing. A name is judged once
// normalized: over-long or malformed text, or only spaces or zero-width
// characters, is empty, so it can never equal a result's missing name.
// Eligible: a collection id, an allowed artwork address, exactly the query's
// album, and exactly the query's artist as the track artist or (compilations
// and guest credits) as the collection artist.
// 1. The first eligible result that is also the playing title wins. The track
//    itself names its collection, whatever else shares the album's name.
// 2. Otherwise another track of the album stands in, but only while the
//    eligible results do not look like two different albums. Explicit/clean
//    twins and duplicate catalog entries share a release year and show the
//    same cover, so every result of another collection must show the first
//    eligible result's year: the first four characters of releaseDate, all
//    digits. A date that is missing or malformed on either side shows no year
//    and never agrees. Results of the first eligible result's own collection
//    always agree, whatever their dates: the catalog dates tracks, not
//    albums, and under one album name a collection shows one cover.
// 3. Otherwise the page may hold two albums of one name and no title decides
//    between them: Ambiguous. A wrong cover is worse than none.
// Only this page is judged. A same-named album that is not on it cannot be
// seen, which is why the titled term is asked first.
//
// One search may ask more than one page. Once a page of it was Ambiguous the
// catalog is known to hold two albums of this name, and a later page that
// happens to show only one of them proves nothing. The caller then passes
// stand_in = false: rule 2 is off and only the playing title can match.
inline artwork_matching::Selection select(const artwork_matching::Query &query,
                                          const Candidate *candidates, size_t count,
                                          bool stand_in = true) {
    using artwork_matching::Outcome;
    const artwork_matching::Selection none = {Outcome::NoMatch, -1};
    if (!candidates || !count || count > MAX_CANDIDATES) return none;
    const std::string artist = artwork_matching::normalized_key(query.artist);
    const std::string album = artwork_matching::identity_key(query.album, true);
    if (artwork_matching::detail::generic_artist(artist) || album.empty()) return none;
    const std::string title = artwork_matching::identity_key(query.title, true);
    int first = -1;
    bool one_album = true;
    for (size_t i = 0; i < count; ++i) {
        const Candidate &candidate = candidates[i];
        if (!candidate.collection_id || !valid_artwork_url(candidate.artwork_url) ||
            artwork_matching::identity_key(candidate.album, true) != album ||
            (artwork_matching::normalized_key(candidate.artist) != artist &&
             (!candidate.collection_artist ||
              artwork_matching::normalized_key(candidate.collection_artist) != artist))) continue;
        if (!title.empty() && artwork_matching::identity_key(candidate.title, true) == title)
            return {Outcome::Matched, static_cast<int>(i)};
        if (first < 0) first = static_cast<int>(i);
        else if (candidate.collection_id != candidates[first].collection_id &&
                 !detail::same_year(candidates[first].release_date, candidate.release_date)) one_album = false;
    }
    if (first < 0) return none;
    if (!one_album) return {Outcome::Ambiguous, -1};
    if (!stand_in) return none;
    return {Outcome::Matched, first};
}

// Whether a page shows another album under the name a cover was taken for.
// select() lets the playing title choose a collection without looking at the
// rest of its page, so that cover may be kept for the whole album name only
// while the catalog holds no second album of the name.
//
// 'candidates' is one reply page, of songs (entity=song) or of the albums
// themselves (entity=album; such a row has no track or collection artist).
// The page is judged as select() judges one without a title: the query's own
// title is not read. 'collection_id' and 'release_date' are those of the
// result the cover came from; of the date only the year counts, as above.
//   Seen     The page holds two albums of this name, or one that is neither
//            the cover's collection nor an album of its year.
//   None     The page's album of this name is the cover's own, or its twin
//            of the same year.
//   Unknown  The page lists no album of this name, or the cover names no
//            collection. Nothing is learned.
// None is one page's view. One album's songs can fill a page of songs and a
// list of albums can leave an album out, so the caller decides which pages
// it takes together.
enum class Namesake { Unknown, None, Seen };
inline Namesake namesake(const artwork_matching::Query &query, const Candidate *candidates, size_t count,
                         uint64_t collection_id, const char *release_date) {
    if (!collection_id) return Namesake::Unknown;
    const artwork_matching::Query untitled = {query.artist, query.album, ""};
    const artwork_matching::Selection selection = select(untitled, candidates, count);
    if (selection.outcome == artwork_matching::Outcome::Ambiguous) return Namesake::Seen;
    if (selection.outcome != artwork_matching::Outcome::Matched) return Namesake::Unknown;
    const Candidate &found = candidates[selection.index];
    return found.collection_id == collection_id || detail::same_year(found.release_date, release_date)
               ? Namesake::None : Namesake::Seen;
}

}  // namespace apple_catalog
