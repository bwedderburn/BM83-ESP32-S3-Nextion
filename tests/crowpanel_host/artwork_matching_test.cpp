#include "matching.h"

#include <assert.h>
#include <cstdlib>
#include <iostream>
#include <string>

using artwork_matching::Candidate;
using artwork_matching::Outcome;
using artwork_matching::Query;

static const char *GROUP_A = "a1234567-1234-1234-1234-123456789abc";
static const char *GROUP_B = "b1234567-1234-1234-1234-123456789abc";
static const char *GROUP_C = "c1234567-1234-1234-1234-123456789abc";
static const char *GROUP_D = "d1234567-1234-1234-1234-123456789abc";

static Candidate match(const char *artist = "Artist", const char *album = "Album",
                       const char *title = "Song", const char *group = GROUP_A) {
    return {artist, album, title, group, 100, 1, false, nullptr, false};
}

// A release-group search hit: exact primary type, any-secondary-type flag and
// no recording title, as the album lookup fills it in.
static Candidate group(const char *artist, const char *album, const char *id, const char *type,
                       bool secondary = false, unsigned score = 100) {
    return {artist, album, nullptr, id, score, 1, false, type, secondary};
}

static void exact_album() {
    const Query query = {"Artist", "Album", "Song"};
    const Candidate candidates[] = {match("Someone Else"), match()};
    const auto result = artwork_matching::select_album(query, candidates, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
}

static void normalized_identity() {
    const Query query = {"  ARTIST  ", "Album\xC2\xA0Name", "Song"};
    const Candidate candidate = match("artist", "album  name");
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::normalized_key("Guns N\xE2\x80\x99 Roses") == "guns n' roses");
    assert(artwork_matching::normalized_key("AC/DC") != artwork_matching::normalized_key("ACDC"));
    assert(artwork_matching::normalized_key("P!nk") != artwork_matching::normalized_key("Pink"));
}

static void missing_album_recording_fallback() {
    const Candidate candidate = match();
    assert(artwork_matching::select_album({"Artist", "", "Song"}, &candidate, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording({"Artist", nullptr, " Song "}, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording({"Artist", "", ""}, &candidate, 1).outcome == Outcome::NoMatch);
}

static void conservative_remasters() {
    assert(artwork_matching::normalized_key("Album (2011 Remaster)", true) == "album");
    assert(artwork_matching::normalized_key("Album [Remastered 2009]", true) == "album");
    assert(artwork_matching::normalized_key("Album - Remastered", true) == "album");
    assert(artwork_matching::normalized_key("Album (Live)", true) == "album (live)");
    assert(artwork_matching::normalized_key("Album (Deluxe)", true) == "album (deluxe)");
    assert(artwork_matching::normalized_key("Album (2011 Remastered Live)", true) == "album (2011 remastered live)");
    assert(artwork_matching::normalized_key("Album (1800 Remaster)", true) == "album (1800 remaster)");
    const Candidate remaster = match("Artist", "Album (2011 Remaster)", "Song (Remastered 2011)");
    assert(artwork_matching::select_album({"Artist", "Album", "Song"}, &remaster, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, &remaster, 1).outcome == Outcome::Matched);
    const Candidate live = match("Artist", "Album (Live)", "Song (Live)");
    assert(artwork_matching::select_album({"Artist", "Album", "Song"}, &live, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, &live, 1).outcome == Outcome::NoMatch);
}

static void duplicate_editions_same_group() {
    Candidate candidates[] = {match(), match("Artist", "Album (Remastered)")};
    candidates[0].score = 98;
    assert(artwork_matching::select_album({"Artist", "Album", ""}, candidates, 2).index == 1);
    candidates[1].art_id = "A1234567-1234-1234-1234-123456789ABC";
    assert(artwork_matching::select_album({"Artist", "Album", ""}, candidates, 2).outcome == Outcome::Matched);
}

static void multiple_groups_ambiguous() {
    const Candidate candidates[] = {match(), match("Artist", "Other Album", "Song", GROUP_B)};
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, candidates, 2).outcome == Outcome::Ambiguous);
    assert(artwork_matching::select_recording({"Artist", "Album", "Song"}, candidates, 2).outcome == Outcome::Matched);
    const Candidate albums[] = {match(), match("Artist", "Album", "Song", GROUP_B)};
    assert(artwork_matching::select_album({"Artist", "Album", ""}, albums, 2).outcome == Outcome::Ambiguous);
}

static void generic_compilation_and_multiartist() {
    Candidate candidate = match();
    candidate.compilation = true;
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate = match("Various Artists");
    assert(artwork_matching::select_album({"Various Artists", "Album", "Song"}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate = match();
    candidate.artist_credit_count = 2;
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.artist_credit_count = 0;
    assert(artwork_matching::select_album({"Artist", "Album", "Song"}, &candidate, 1).outcome == Outcome::NoMatch);
}

static void no_fuzzy_substrings_or_score_guess() {
    Candidate candidate = match("Artist", "Album", "Song Extended");
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate = match("Artist Tribute");
    assert(artwork_matching::select_album({"Artist", "Album", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate = match();
    candidate.score = 94;
    assert(artwork_matching::select_album({"Artist", "Album", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.score = 101;
    assert(artwork_matching::select_album({"Artist", "Album", ""}, &candidate, 1).outcome == Outcome::NoMatch);
}

static void unicode_preservation() {
    const char *artist = "Bj\xC3\xB6rk";
    const char *album = "\xE6\x9D\xB1\xE4\xBA\xAC";
    const char *song = "J\xC3\xB3ga";
    const Candidate candidate = match(artist, album, song);
    assert(artwork_matching::select_album({artist, album, song}, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording({artist, "", song}, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording({"Bjork", "", song}, &candidate, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::normalized_key(artist) == "bj\xC3\xB6rk");
    assert(artwork_matching::normalized_key("\xC0\xAF").empty());
    assert(artwork_matching::normalized_key("\xED\xA0\x80").empty());
    assert(artwork_matching::normalized_key("\xE2\x82").empty());
}

static void bounds_and_ids() {
    assert(artwork_matching::valid_mbid(GROUP_A));
    assert(!artwork_matching::valid_mbid(nullptr));
    assert(!artwork_matching::valid_mbid(""));
    assert(!artwork_matching::valid_mbid("../../../../etc/passwd"));
    assert(!artwork_matching::valid_mbid("00000000-0000-0000-0000-000000000000"));
    assert(!artwork_matching::valid_mbid("a1234567-1234-1234-1234-123456789abc?"));
    assert(!artwork_matching::valid_mbid("x1234567-1234-1234-1234-123456789abc"));
    const std::string overlong(artwork_matching::MAX_INPUT_BYTES + 1, 'a');
    assert(artwork_matching::normalized_key(overlong.c_str()).empty());
    const Candidate candidate = match();
    assert(artwork_matching::select_album({overlong.c_str(), "Album", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_album({"Artist", "Album", ""}, nullptr, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_album({"Artist", "Album", ""}, &candidate, 0).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_album({"Artist", "Album", ""}, &candidate,
                                         artwork_matching::MAX_CANDIDATES + 1).outcome == Outcome::NoMatch);
}

static void album_and_title_apostrophe_equivalence_keeps_cache_keys_stable() {
    const Query query = {"Chimp Spanner", "At the Dreams Edge", "Dreams"};
    Candidate candidate = match("Chimp Spanner", "At the Dream's Edge", "Dream's");
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording(query, &candidate, 1).outcome == Outcome::Matched);
    candidate.album = "At the Dream\xE2\x80\x99s Edge";
    candidate.title = "Dream\xE2\x80\x99s";
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording(query, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::normalized_key("At the Dream's Edge", true) == "at the dream's edge");
    assert(artwork_matching::normalized_key("At the Dreams Edge", true) == "at the dreams edge");
    assert(artwork_matching::identity_key("At the Dream's Edge", true) == "at the dreams edge");
    assert(artwork_matching::identity_key("'Dreams'") != artwork_matching::identity_key("Dreams"));
    assert(artwork_matching::identity_key("Dreams'") != artwork_matching::identity_key("Dreams"));
    assert(artwork_matching::identity_key("Dream''s") != artwork_matching::identity_key("Dreams"));
}

static void apostrophe_equivalence_does_not_relax_artist_or_other_identity_rules() {
    Candidate candidate = match("O'Connor", "At the Dream's Edge", "Dream's");
    assert(artwork_matching::select_album({"OConnor", "At the Dreams Edge", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_recording({"OConnor", "", "Dreams"}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate = match("Chimp Spanner", "At the Dream's Edge", "Dream's");
    assert(artwork_matching::select_album({"Chimp Spanner", "At the Drams Edge", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.score = 94;
    assert(artwork_matching::select_album({"Chimp Spanner", "At the Dreams Edge", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.score = 100;
    candidate.artist_credit_count = 2;
    assert(artwork_matching::select_album({"Chimp Spanner", "At the Dreams Edge", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.artist_credit_count = 1;
    candidate.compilation = true;
    assert(artwork_matching::select_album({"Chimp Spanner", "At the Dreams Edge", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    const Candidate ambiguous[] = {
        match("Chimp Spanner", "At the Dream's Edge", "Dream's", GROUP_A),
        match("Chimp Spanner", "At the Dreams Edge", "Dreams", GROUP_B)
    };
    assert(artwork_matching::select_album({"Chimp Spanner", "At the Dreams Edge", ""}, ambiguous, 2).outcome == Outcome::Ambiguous);
}

static void bounded_fallback_query_emission() {
    std::string query;
    assert(artwork_matching::album_fallback_query({"Chimp Spanner", "At the Dreams Edge", ""}, query));
    assert(query == "releasegroup:(at AND the AND dreams~1 AND edge~1) AND artist:\"Chimp Spanner\"");
    assert(artwork_matching::album_fallback_query({"Chimp Spanner", "At the Dream\xE2\x80\x99s Edge", ""}, query));
    assert(query == "releasegroup:(at AND the AND dreams~1 AND edge~1) AND artist:\"Chimp Spanner\"");
    assert(artwork_matching::album_fallback_query({"A \"Quoted\" \\ Artist", "Some Album", ""}, query));
    assert(query == "releasegroup:(some~1 AND album~1) AND artist:\"A \\\"Quoted\\\" \\\\ Artist\"");
    assert(artwork_matching::album_fallback_query({"Artist", "a b c d e f g h", ""}, query));
    assert(query.size() <= artwork_matching::MAX_FALLBACK_QUERY_BYTES);
}

static void unsafe_or_overlong_fallback_is_not_emitted() {
    // "Album (Deluxe)" left this list: a packaging label now has a strict
    // base-title query (edition_fallback_query_is_strict_escaped_and_bounded).
    const char *albums[] = {"", "a b c d e f g h i", "AC/DC", "At-the-Dreams", "Album (Live)",
                            "Album OR artist:Other", "'Album'", "Album'", "Alb''um", "\xE6\x9D\xB1\xE4\xBA\xAC"};
    for (const char *album : albums) {
        std::string output = "must be cleared";
        assert(!artwork_matching::album_fallback_query({"Artist", album, ""}, output));
        assert(output.empty());
    }
    std::string output = "must be cleared";
    assert(!artwork_matching::album_fallback_query({"Various Artists", "Album", ""}, output));
    assert(output.empty());
    assert(!artwork_matching::album_fallback_query({"Artist\nOther", "Album", ""}, output));
    assert(output.empty());
    const std::string long_album(artwork_matching::MAX_INPUT_BYTES + 1, 'a');
    assert(!artwork_matching::album_fallback_query({"Artist", long_album.c_str(), ""}, output));
    assert(output.empty());
    const std::string long_artist(370, 'a');
    assert(!artwork_matching::album_fallback_query({long_artist.c_str(), "Album", ""}, output));
    assert(output.empty());
}

static void typed_source_album_labels() {
    Candidate ep = match("Plini", "Sunhead", "Kind");
    ep.primary_type = "EP";
    const Query query = {"Plini", "Sunhead - EP", "Kind"};
    assert(artwork_matching::select_album(query, &ep, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording(query, &ep, 1).outcome == Outcome::Matched);
    Candidate single = match("Artist", "Song", "Song");
    single.primary_type = "Single";
    assert(artwork_matching::select_album({"Artist", "Song - Single", ""}, &single, 1).outcome == Outcome::Matched);
    // Existing punctuation/whitespace normalization applies before identifying
    // the exact trailing label, without altering the stored cache key.
    assert(artwork_matching::select_album({"Plini", " SUNHEAD \xE2\x80\x93 EP ", ""}, &ep, 1).outcome == Outcome::Matched);
    const Candidate apostrophe = {"Artist", "Dream's", "Song", GROUP_A, 100, 1, false, "EP", false};
    assert(artwork_matching::select_album({"Artist", "Dreams - EP", ""}, &apostrophe, 1).outcome == Outcome::Matched);
    assert(artwork_matching::normalized_key("Sunhead - EP", true) == "sunhead - ep");
    assert(artwork_matching::normalized_key("Song - Single", true) == "song - single");
    assert(artwork_matching::normalized_key("Dream's - EP", true) == "dream's - ep");
    assert(artwork_matching::identity_key("Sunhead - EP", true) == "sunhead - ep");
}

static void typed_labels_require_exact_primary_type_only_when_needed() {
    Candidate candidate = match("Plini", "Sunhead", "Kind");
    const Query query = {"Plini", "Sunhead - EP", "Kind"};
    const char *types[] = {nullptr, "", "Album", "Single", "ep", "EP ", "EP/Single"};
    for (const char *type : types) {
        candidate.primary_type = type;
        assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::NoMatch);
        assert(artwork_matching::select_recording(query, &candidate, 1).outcome == Outcome::NoMatch);
    }
    candidate.primary_type = "EP";
    assert(artwork_matching::select_album({"Plini", "Sunhead - Single", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.primary_type = "Single";
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::NoMatch);
    const char *wrong_single_types[] = {nullptr, "", "Album", "EP", "single", "Single "};
    for (const char *type : wrong_single_types) {
        candidate.primary_type = type;
        assert(artwork_matching::select_album({"Plini", "Sunhead - Single", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    }
    candidate.album = "Sunhead - EP";
    // A literal title ending in EP was accepted before typed compatibility;
    // it still matches with no type or even a different primary type.
    for (const char *type : types) {
        candidate.primary_type = type;
        assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::Matched);
    }
    candidate.album = "Sunhead - Single";
    candidate.primary_type = nullptr;
    assert(artwork_matching::select_album({"Plini", "Sunhead - Single", ""}, &candidate, 1).outcome == Outcome::Matched);
    candidate.album = "Sunhead - EP";
    candidate.primary_type = "EP";
    // Only source-label removal is supported, not stripping candidate titles.
    assert(artwork_matching::select_album({"Plini", "Sunhead", ""}, &candidate, 1).outcome == Outcome::NoMatch);
}

static void typed_labels_preserve_other_identity_and_ambiguity_rules() {
    Candidate candidate = match("Artist", "Left - Right", "Song - EP");
    candidate.primary_type = "EP";
    assert(artwork_matching::select_album({"Artist", "Left - Right - EP", ""}, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_album({"Artist", "Left Right - EP", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.album = "Album";
    const char *unchanged[] = {"Album - Live", "Album - Remix", "Album - Deluxe", "Album EP", "Album-Single", "Album (EP)"};
    for (const char *album : unchanged)
        assert(artwork_matching::select_album({"Artist", album, ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.primary_type = "EP";
    candidate.score = 94;
    assert(artwork_matching::select_album({"Artist", "Album - EP", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.score = 100;
    candidate.artist_credit_count = 2;
    assert(artwork_matching::select_album({"Artist", "Album - EP", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.artist_credit_count = 1;
    candidate.compilation = true;
    assert(artwork_matching::select_album({"Artist", "Album - EP", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.compilation = false;
    assert(artwork_matching::select_album({"Artist!", "Album - EP", ""}, &candidate, 1).outcome == Outcome::NoMatch);
    Candidate ambiguous[] = {candidate, match("Artist", "Album", "Song", GROUP_B)};
    ambiguous[1].primary_type = "EP";
    assert(artwork_matching::select_album({"Artist", "Album - EP", ""}, ambiguous, 2).outcome == Outcome::Ambiguous);
    ambiguous[1].album = "Album - EP";
    ambiguous[1].primary_type = nullptr;
    // This was Ambiguous while any second group ended the search. An untyped
    // group literally titled "Album - EP" no longer hides the one plain EP the
    // label names; a second plain EP still does.
    const auto labelled = artwork_matching::select_album({"Artist", "Album - EP", ""}, ambiguous, 2);
    assert(labelled.outcome == Outcome::Matched && labelled.index == 0);
    ambiguous[1].primary_type = "EP";
    assert(artwork_matching::select_album({"Artist", "Album - EP", ""}, ambiguous, 2).outcome == Outcome::Ambiguous);
}

static void typed_label_candidate_query_is_bounded_and_escaped() {
    std::string output;
    assert(artwork_matching::album_fallback_query({"Plini", "Sunhead - EP", ""}, output));
    assert(output == "releasegroup:(sunhead~1) AND artist:\"Plini\"");
    assert(artwork_matching::album_fallback_query({"Artist", "Dream's - Single", ""}, output));
    assert(output == "releasegroup:(dreams~1) AND artist:\"Artist\"");
    assert(artwork_matching::album_fallback_query({"Artist", "\xE6\x9D\xB1\xE4\xBA\xAC - EP", ""}, output));
    assert(output == "releasegroup:\"\xE6\x9D\xB1\xE4\xBA\xAC\" AND artist:\"Artist\"");
    assert(artwork_matching::album_fallback_query({"A \"Quoted\" \\ Artist", "\xE6\x9D\xB1\"\\\xE4\xBA\xAC - Single", ""}, output));
    assert(output == "releasegroup:\"\xE6\x9D\xB1\\\"\\\\\xE4\xBA\xAC\" AND artist:\"A \\\"Quoted\\\" \\\\ Artist\"");
    assert(artwork_matching::album_fallback_query({"Artist", "a b c d e f g h - EP", ""}, output));
    // "Album (Deluxe) - Single" left this list: its packaging label is removed
    // and the base title is searched strictly quoted.
    const char *invalid[] = {"a b c d e f g h i - EP", "AC/DC - EP", "Album (Live) - Single",
                             "\xE6\x9D\xB1\xE4\xBA\xAC - Album", " - EP", " - Single"};
    for (const char *album : invalid) {
        output = "clear me";
        assert(!artwork_matching::album_fallback_query({"Artist", album, ""}, output));
        assert(output.empty());
    }
    const std::string long_artist(370, 'a');
    assert(!artwork_matching::album_fallback_query({long_artist.c_str(), "\xE6\x9D\xB1\xE4\xBA\xAC - EP", ""}, output));
    assert(output.empty());
}

static void encore_source_album_annotations() {
    Candidate candidate = match("Artist", "Album", "Song");
    candidate.primary_type = "Album";
    for (const char *album : {"Album (Encore Edition)", "Album [Encore Edition]",
                              "Album - Encore Edition", " ALBUM (ENCORE EDITION) ",
                              "Album \xE2\x80\x93 Encore Edition"}) {
        assert(artwork_matching::select_album({"Artist", album, ""}, &candidate, 1).outcome == Outcome::Matched);
        assert(artwork_matching::select_recording({"Artist", album, "Song"}, &candidate, 1).outcome == Outcome::Matched);
    }
    // Edition compatibility is album-only; stable cache and song keys do not change.
    assert(artwork_matching::normalized_key("Album (Encore Edition)", true) == "album (encore edition)");
    assert(artwork_matching::identity_key("Album (Encore Edition)", true) == "album (encore edition)");
    assert(artwork_matching::select_recording({"Artist", "", "Song (Encore Edition)"},
                                             &candidate, 1).outcome == Outcome::NoMatch);
}

static void encore_requires_exact_album_type_and_known_annotation() {
    Candidate candidate = match("Artist", "Album", "Song");
    const Query query = {"Artist", "Album (Encore Edition)", "Song"};
    const char *wrong_types[] = {nullptr, "", "EP", "Single", "album", "Album "};
    for (const char *type : wrong_types) {
        candidate.primary_type = type;
        assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::NoMatch);
    }
    candidate.primary_type = "Album";
    // "Album (Deluxe)" left this list: a plain Album is now accepted for the
    // base title of a packaging label (edition_base_requires_plain_album_or_ep).
    for (const char *album : {"Album (Encore)", "Album Encore Edition", "Album(Encore Edition)",
                              "Album (Encore Edition Live)", "Album (Encore Edition Remix)",
                              "Album (Live) (Encore Edition)", "Album (Remix) [Encore Edition]",
                              "Album (Live)", "Album (Remix)", "Album (Deluxe Live)", "Album (Acoustic)"})
        assert(artwork_matching::select_album({"Artist", album, ""}, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.album = "Album (Encore Edition)";
    candidate.primary_type = "EP";
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_album({"Artist", "Album", ""}, &candidate, 1).outcome == Outcome::NoMatch);
}

static void encore_preserves_artist_score_credit_and_unique_group_guards() {
    const Query query = {"Artist", "Album (Encore Edition)", "Song"};
    Candidate candidate = match("Artist", "Album", "Song");
    candidate.primary_type = "Album";
    candidate.artist = "Artist (Encore Edition)";
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.artist = "Artist";
    candidate.score = 94;
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.score = 100;
    candidate.artist_credit_count = 2;
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.artist_credit_count = 1;
    candidate.compilation = true;
    assert(artwork_matching::select_album(query, &candidate, 1).outcome == Outcome::NoMatch);
    candidate.compilation = false;
    Candidate ambiguous[] = {candidate, candidate};
    ambiguous[1].art_id = GROUP_B;
    assert(artwork_matching::select_album(query, ambiguous, 2).outcome == Outcome::Ambiguous);
    ambiguous[1].art_id = GROUP_A;
    assert(artwork_matching::select_album(query, ambiguous, 2).outcome == Outcome::Matched);
}

static void encore_fallback_query_is_strict_escaped_and_bounded() {
    std::string output;
    assert(artwork_matching::album_fallback_query(
        {"Animals As Leaders", "Animals As Leaders (Encore Edition)", ""}, output));
    assert(output == "releasegroup:\"animals as leaders\" AND artist:\"Animals As Leaders\"");
    assert(artwork_matching::album_fallback_query(
        {"A \"Quoted\" \\ Artist", "AC/DC [Encore Edition]", ""}, output));
    assert(output == "releasegroup:\"ac/dc\" AND artist:\"A \\\"Quoted\\\" \\\\ Artist\"");
    assert(artwork_matching::album_fallback_query({"Artist", "\xE6\x9D\xB1\xE4\xBA\xAC - Encore Edition", ""}, output));
    assert(output == "releasegroup:\"\xE6\x9D\xB1\xE4\xBA\xAC\" AND artist:\"Artist\"");
    const std::string escaped(180, '\\');
    assert(!artwork_matching::album_fallback_query(
        {escaped.c_str(), "Album (Encore Edition)", ""}, output));
    assert(output.empty());
}

static void encore_actual_catalog_candidate(int argc, char *argv[]) {
    assert(argc == 7);
    const Candidate candidate = {argv[1], argv[2], "", argv[3],
        static_cast<unsigned>(std::strtoul(argv[4], nullptr, 10)),
        static_cast<unsigned>(std::strtoul(argv[5], nullptr, 10)), false, argv[6], false};
    const auto result = artwork_matching::select_album(
        {"Animals As Leaders", "Animals As Leaders (Encore Edition)", ""}, &candidate, 1);
    assert(result.outcome == Outcome::Matched && result.index == 0);
}

static void prefers_unique_plain_album_over_single_ep_demo_remix() {
    // Deftones: the self-titled Album shares its name with a demo EP.
    const Candidate deftones[] = {group("Deftones", "Deftones", GROUP_A, "EP", true),
                                  group("Deftones", "Deftones", GROUP_B, "Album")};
    auto result = artwork_matching::select_album({"Deftones", "Deftones", ""}, deftones, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);

    // Rage Against the Machine: plain EP, Album+Demo, Album+Live, plain Album.
    const char *rage = "Rage Against the Machine";
    const Candidate machine[] = {group(rage, rage, GROUP_A, "EP"), group(rage, rage, GROUP_B, "Album", true),
                                 group(rage, rage, GROUP_C, "Album", true), group(rage, rage, GROUP_D, "Album")};
    result = artwork_matching::select_album({rage, rage, ""}, machine, 4);
    assert(result.outcome == Outcome::Matched && result.index == 3);

    // Linkin Park: the remix album and the studio album both score 100.
    const Candidate hybrid[] = {group("Linkin Park", "Hybrid Theory", GROUP_A, "Album", true),
                                group("Linkin Park", "Hybrid Theory", GROUP_B, "Album")};
    result = artwork_matching::select_album({"Linkin Park", "Hybrid Theory", ""}, hybrid, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);

    // TOOL and AC/DC: the title track's Single carries the Album's name. The
    // order of the hits does not matter.
    const Candidate lateralus[] = {group("TOOL", "Lateralus", GROUP_A, "Single"),
                                   group("TOOL", "Lateralus", GROUP_B, "Album")};
    result = artwork_matching::select_album({"TOOL", "Lateralus", ""}, lateralus, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    const Candidate black[] = {group("AC/DC", "Back in Black", GROUP_A, "Album"),
                               group("AC/DC", "Back in Black", GROUP_B, "Single")};
    result = artwork_matching::select_album({"AC/DC", "Back In Black", ""}, black, 2);
    assert(result.outcome == Outcome::Matched && result.index == 0);

    // Among the plain Album's own hits the highest score wins, earliest on a
    // tie; a higher score in another group does not.
    const Candidate scored[] = {group("Artist", "Album", GROUP_A, "Single"),
                                group("Artist", "Album", GROUP_B, "Album", false, 96),
                                group("Artist", "Album", GROUP_B, "Album", false, 99),
                                group("Artist", "Album", GROUP_B, "Album", false, 99)};
    result = artwork_matching::select_album({"Artist", "Album", ""}, scored, 4);
    assert(result.outcome == Outcome::Matched && result.index == 2);
    // One group needs no preference at all: its highest score wins as before,
    // whatever type and flags each of its hits carries.
    const Candidate one_group[] = {group("Artist", "Album", GROUP_A, nullptr, true),
                                   group("Artist", "Album", GROUP_A, "Album", false, 98)};
    result = artwork_matching::select_album({"Artist", "Album", ""}, one_group, 2);
    assert(result.outcome == Outcome::Matched && result.index == 0);

    // The preference needs MusicBrainz's exact "Album" and no secondary type.
    const Query query = {"Artist", "Album", ""};
    Candidate pair[] = {group("Artist", "Album", GROUP_A, "Single"), group("Artist", "Album", GROUP_B, "Album")};
    const char *other_types[] = {nullptr, "", "album", "Album ", "EP", "Other"};
    for (const char *type : other_types) {
        pair[1].primary_type = type;
        result = artwork_matching::select_album(query, pair, 2);
        assert(result.outcome == Outcome::Ambiguous && result.index == -1);
    }
    pair[1].primary_type = "Album";
    pair[1].secondary = true;
    assert(artwork_matching::select_album(query, pair, 2).outcome == Outcome::Ambiguous);
    // A lone accepted group needs no preference: full title identity accepts
    // it whatever its type or secondary types, as before.
    assert(artwork_matching::select_album(query, &pair[0], 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_album(query, &pair[1], 1).outcome == Outcome::Matched);
    // A plain Album that fails the score filter was never accepted, so it
    // cannot be preferred over the Single that was.
    pair[1].secondary = false;
    pair[1].score = 94;
    result = artwork_matching::select_album(query, pair, 2);
    assert(result.outcome == Outcome::Matched && result.index == 0);
}

static void two_plain_albums_stay_ambiguous() {
    // Weezer: several self-titled studio Albums. Nothing in the text picks one.
    Candidate weezer[] = {group("Weezer", "Weezer", GROUP_A, "Album"), group("Weezer", "Weezer", GROUP_B, "Album"),
                          group("Weezer", "Weezer", GROUP_C, "Album"), group("Weezer", "Weezer", GROUP_D, "EP")};
    const Query query = {"Weezer", "Weezer", ""};
    for (size_t count = 2; count <= 4; ++count) {
        const auto result = artwork_matching::select_album(query, weezer, count);
        assert(result.outcome == Outcome::Ambiguous && result.index == -1);
    }
    // A better score does not pick between two plain Albums.
    weezer[1].score = 95;
    assert(artwork_matching::select_album(query, weezer, 2).outcome == Outcome::Ambiguous);
    // Repeated hits for one plain Album are still one group.
    const Candidate repeated[] = {group("Weezer", "Weezer", GROUP_A, "Album", false, 97),
                                  group("Weezer", "Weezer", GROUP_B, "Album", true),
                                  group("Weezer", "Weezer", GROUP_A, "Album")};
    const auto result = artwork_matching::select_album(query, repeated, 3);
    assert(result.outcome == Outcome::Matched && result.index == 2);
}

static void label_type_beats_album_preference() {
    // "X - Single" names the Single although an Album is also called X. With
    // no label the same two hits resolve to the Album.
    const Candidate named[] = {group("Artist", "X", GROUP_A, "Album"), group("Artist", "X", GROUP_B, "Single")};
    auto result = artwork_matching::select_album({"Artist", "X - Single", ""}, named, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    result = artwork_matching::select_album({"Artist", "X", ""}, named, 2);
    assert(result.outcome == Outcome::Matched && result.index == 0);

    // When a second group is accepted as well, the wanted type is the label's
    // and not Album: here an Album literally titled "X - Single".
    const Candidate literal[] = {group("Artist", "X - Single", GROUP_A, "Album"),
                                 group("Artist", "X", GROUP_B, "Single")};
    result = artwork_matching::select_album({"Artist", "X - Single", ""}, literal, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    const Candidate ep[] = {group("Artist", "X - EP", GROUP_A, "Album"), group("Artist", "X", GROUP_B, "EP")};
    result = artwork_matching::select_album({"Artist", "X - EP", ""}, ep, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    // An Encore Edition label names an Album.
    const Candidate encore[] = {group("Artist", "X (Encore Edition)", GROUP_A, "EP"),
                                group("Artist", "X", GROUP_B, "Album")};
    result = artwork_matching::select_album({"Artist", "X (Encore Edition)", ""}, encore, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);

    // Two groups of the label's type stay ambiguous unless only one is plain.
    Candidate singles[] = {group("Artist", "X", GROUP_A, "Single"), group("Artist", "X", GROUP_B, "Single")};
    assert(artwork_matching::select_album({"Artist", "X - Single", ""}, singles, 2).outcome == Outcome::Ambiguous);
    singles[0].secondary = true;
    result = artwork_matching::select_album({"Artist", "X - Single", ""}, singles, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
}

static void recording_selection_unchanged() {
    // A recording lookup has no preferred type: a second accepted group is
    // ambiguous whatever the types, secondary flags, scores or order.
    Candidate pair[] = {match("Artist", "Album", "Song", GROUP_A), match("Artist", "Album", "Song", GROUP_B)};
    pair[0].primary_type = "Album";
    pair[1].primary_type = "Single";
    pair[1].secondary = true;
    pair[1].score = 95;
    const Candidate reversed[] = {pair[1], pair[0]};
    const Candidate revisited[] = {pair[0], pair[1], pair[0]};
    const char *albums[] = {"", "Album"};
    for (const char *album : albums) {
        const Query query = {"Artist", album, "Song"};
        auto result = artwork_matching::select_recording(query, pair, 2);
        assert(result.outcome == Outcome::Ambiguous && result.index == -1);
        result = artwork_matching::select_recording(query, reversed, 2);
        assert(result.outcome == Outcome::Ambiguous && result.index == -1);
        result = artwork_matching::select_recording(query, revisited, 3);
        assert(result.outcome == Outcome::Ambiguous && result.index == -1);
    }
    // The album lookup resolves the same two hits to the plain Album.
    auto result = artwork_matching::select_album({"Artist", "Album", "Song"}, pair, 2);
    assert(result.outcome == Outcome::Matched && result.index == 0);
    result = artwork_matching::select_album({"Artist", "Album", "Song"}, reversed, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);

    // One group: highest score, earliest on a tie. A secondary type alone
    // rejects nothing.
    Candidate same[] = {pair[1], pair[0], pair[0]};
    same[0].art_id = GROUP_A;
    result = artwork_matching::select_recording({"Artist", "", "Song"}, same, 3);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, same, 1).outcome == Outcome::Matched);

    // Packaging labels are looked past by the album lookup only.
    Candidate base = match("Artist", "Album", "Song");
    base.primary_type = "Album";
    assert(artwork_matching::select_album({"Artist", "Album (Deluxe)", "Song"}, &base, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_recording({"Artist", "Album (Deluxe)", "Song"},
                                             &base, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_recording({"Artist", "", "Song (Deluxe)"},
                                             &base, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_recording({"Artist", "Album", "Song"}, &base, 1).outcome == Outcome::Matched);
}

static void truncated_list_needs_sorted_scores_and_low_tail() {
    using artwork_matching::truncated_list_is_decisive;
    // Nirvana "Nevermind": 9 hits reported, 8 on the page.
    const unsigned nevermind[] = {100, 91, 91, 85, 81, 81, 81, 81};
    assert(truncated_list_is_decisive(nevermind, 8, 8));
    // Weezer "Weezer": 19 reported. The page holds every acceptable hit, and
    // selection then decides (see two_plain_albums_stay_ambiguous).
    const unsigned weezer[] = {100, 100, 100, 100, 100, 100, 100, 92};
    assert(truncated_list_is_decisive(weezer, 8, 8));

    // An unseen ninth hit could still pass the score filter.
    unsigned tail[] = {100, 100, 100, 100, 100, 100, 100, 100};
    assert(!truncated_list_is_decisive(tail, 8, 8));
    tail[7] = 96;
    assert(!truncated_list_is_decisive(tail, 8, 8));
    tail[7] = artwork_matching::MIN_SCORE;
    assert(!truncated_list_is_decisive(tail, 8, 8));
    tail[7] = artwork_matching::MIN_SCORE - 1;
    assert(truncated_list_is_decisive(tail, 8, 8));

    // Fail closed: no page, no limit, a short page or more hits than asked for.
    assert(!truncated_list_is_decisive(nullptr, 8, 8));
    assert(!truncated_list_is_decisive(nevermind, 0, 0));
    assert(!truncated_list_is_decisive(nevermind, 0, 8));
    assert(!truncated_list_is_decisive(nevermind, 7, 8));
    assert(!truncated_list_is_decisive(nevermind, 8, 7));

    // Scores must be valid and in MusicBrainz's descending order.
    const unsigned invalid[] = {101, 91, 91, 85, 81, 81, 81, 81};
    assert(!truncated_list_is_decisive(invalid, 8, 8));
    const unsigned unsorted[] = {100, 91, 85, 91, 81, 81, 81, 81};
    assert(!truncated_list_is_decisive(unsorted, 8, 8));
    const unsigned rising_tail[] = {100, 91, 91, 85, 81, 81, 80, 81};
    assert(!truncated_list_is_decisive(rising_tail, 8, 8));
    const unsigned rising_head[] = {91, 100, 91, 85, 81, 81, 81, 81};
    assert(!truncated_list_is_decisive(rising_head, 8, 8));

    // Equal scores are in order, and any positive limit works.
    const unsigned flat[] = {90, 90};
    assert(truncated_list_is_decisive(flat, 2, 2));
    const unsigned low = 94, high = 95;
    assert(truncated_list_is_decisive(&low, 1, 1));
    assert(!truncated_list_is_decisive(&high, 1, 1));

    // 0 is a valid score and a low tail like any other. A caller that turns a
    // malformed or out-of-range score into 0 is therefore told "decisive",
    // where the score as received fails closed.
    const unsigned zero_tail[] = {100, 100, 100, 100, 100, 100, 100, 0};
    assert(truncated_list_is_decisive(zero_tail, 8, 8));
    const unsigned zeros[] = {0, 0};
    assert(truncated_list_is_decisive(zeros, 2, 2));
    const unsigned as_received[] = {100, 100, 100, 100, 100, 100, 100, 250};
    assert(!truncated_list_is_decisive(as_received, 8, 8));
}

static void edition_strip_only_known_vocabulary() {
    using artwork_matching::detail::edition_word;
    using artwork_matching::detail::strip_edition_annotation;
    for (const char *word : {"deluxe", "edition", "version", "expanded", "bonus", "track", "tracks",
                             "anniversary", "reissue", "special", "super", "standard", "legacy",
                             "collector's", "collectors", "explicit", "clean", "remaster", "remastered",
                             "1st", "2nd", "3rd", "4th", "20th", "25th", "100th",
                             "1900", "1999", "2011", "2099"})
        assert(edition_word(word));
    // Different releases, names and near misses are never packaging.
    for (const char *word : {"live", "acoustic", "remix", "demo", "instrumental", "mono", "stereo",
                             "soundtrack", "taylor's", "taylors", "encore", "ep", "single", "sessions",
                             "unplugged", "", "Deluxe", "DELUXE", "deluxe,", "deluxe-edition", "editions",
                             "remasters", "th", "st", "20", "20t", "20thh", "1000th", "x0th", "-1st",
                             "1899", "2100", "199", "19999", "20x1"})
        assert(!edition_word(word));
    // An ordinal is digits all the way to its suffix, and every digit counts.
    for (const char *word : {"6th", "7th", "8th", "9th", "19th", "90th", "99th", "999th"})
        assert(edition_word(word));
    // A letter before the suffix would make "and" and "end" packaging words;
    // '/' and ':' are the digits' ASCII neighbours.
    for (const char *word : {"and", "end", "nth", "xth", "1xth", "12xth", "x1th", "1/th", "1:th", "/th", ":th"})
        assert(!edition_word(word));

    const struct { const char *input, *output; } stripped[] = {
        {"diamond eyes (deluxe)", "diamond eyes"},
        {"white pony (20th anniversary deluxe edition)", "white pony"},
        {"x (99th anniversary edition)", "x"},
        {"x [deluxe edition]", "x"},
        {"x (collector's edition)", "x"},
        {"x (collectors edition)", "x"},
        {"x (super deluxe)", "x"},
        {"x (bonus track version)", "x"},
        {"x (expanded edition)", "x"},
        {"x (2011 remaster)", "x"},
        {"x [explicit]", "x"},
        // Only the group is examined; the base title may hold anything.
        {"ac/dc: live, 'again' (special edition)", "ac/dc: live, 'again'"},
        {"x (live) [deluxe]", "x (live)"},
    };
    for (const auto &item : stripped) {
        std::string album = item.input;
        assert(strip_edition_annotation(album) && album == item.output);
    }

    for (const char *input : {
            // Not packaging, or packaging mixed with something else.
            "mtv unplugged in new york (live acoustic)", "x (deluxe live)", "x (live deluxe)",
            "x (taylor's version)", "x (deluxe, remastered)", "x (deluxe/remastered)", "x (Deluxe)",
            "x (deluxe and remastered)", "x (deluxe end)",
            // No base title, no separating space, or not a trailing group.
            "(deluxe)", " (deluxe)", "x(deluxe)", "xy(deluxe)", "xy[deluxe]", "x (deluxe) y", "x deluxe",
            "x - deluxe",
            // A group ends in its closing bracket, whichever kind opened it.
            "x [deluxex", "x [deluxe edition!", "x (deluxex", "x (deluxe edition!",
            // Unbalanced, mismatched, empty or nested brackets and stray spaces.
            "x (deluxe", "x deluxe)", "x [deluxe)", "x (deluxe]", "x ()", "x []", "x ( deluxe)",
            "x (deluxe )", "x (deluxe  edition)", "x (deluxe (remastered))", "x (deluxe [remastered])",
            "x [deluxe (2011)]", "x ((deluxe))", "", ")", "]", "()", "x)", " )", "x ("}) {
        std::string album = input;
        assert(!strip_edition_annotation(album) && album == input);
    }
}

static void edition_strip_one_group_per_level() {
    using artwork_matching::detail::strip_edition_annotation;
    using artwork_matching::detail::strip_edition_annotations;
    // One call removes one group.
    std::string album = "supernatural (remastered) [bonus track version]";
    assert(strip_edition_annotation(album) && album == "supernatural (remastered)");
    assert(strip_edition_annotation(album) && album == "supernatural");
    assert(!strip_edition_annotation(album) && album == "supernatural");

    // The repeated form stops at the first group that is not packaging, and
    // after two groups in any case.
    const struct { const char *input, *output; unsigned removed; } cases[] = {
        {"diamond eyes (deluxe)", "diamond eyes", 1},
        {"1989 (taylor's version) [deluxe]", "1989 (taylor's version)", 1},
        {"1989 (taylors version) [deluxe]", "1989 (taylors version)", 1},
        {"supernatural (remastered) [bonus track version]", "supernatural", 2},
        {"x (deluxe) (deluxe) (deluxe)", "x (deluxe)", 2},
        {"x (live) (deluxe)", "x (live)", 1},
        {"x (deluxe) (live)", "x (deluxe) (live)", 0},
        {"mtv unplugged in new york (live acoustic)", "mtv unplugged in new york (live acoustic)", 0},
        {"(deluxe)", "(deluxe)", 0},
        {"(deluxe) [remastered]", "(deluxe)", 1},
        {"diamond eyes", "diamond eyes", 0},
        {"", "", 0},
    };
    for (const auto &item : cases) {
        album = item.input;
        assert(strip_edition_annotations(album) == item.removed && album == item.output);
    }

    // Taylor Swift: only [Deluxe] is packaging, so the base is "1989 (Taylor's
    // Version)". The 2014 album "1989" scores 100 and is still not accepted.
    const Query query = {"Taylor Swift", "1989 (Taylor's Version) [Deluxe]", ""};
    const Candidate swift[] = {
        group("Taylor Swift", "1989", GROUP_A, "Album"),
        group("Taylor Swift", "1989 (Taylor\xE2\x80\x99s version)", GROUP_B, "Album", false, 96)};
    const auto result = artwork_matching::select_album(query, swift, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    assert(artwork_matching::select_album(query, swift, 1).outcome == Outcome::NoMatch);
    // The store's typographic apostrophe makes no difference.
    assert(artwork_matching::select_album({"Taylor Swift", "1989 (Taylor\xE2\x80\x99s Version) [Deluxe]", ""},
                                         swift, 2).index == 1);

    // Two levels reach the base title; a third does not.
    const Candidate santana = group("Santana", "Supernatural", GROUP_A, "Album");
    assert(artwork_matching::select_album({"Santana", "Supernatural (Remastered) [Bonus Track Version]", ""},
                                         &santana, 1).outcome == Outcome::Matched);
    const Candidate base = group("Artist", "X", GROUP_A, "Album");
    assert(artwork_matching::select_album({"Artist", "X (Deluxe) [Expanded]", ""},
                                         &base, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_album({"Artist", "X (Deluxe) [Expanded] (Reissue)", ""},
                                         &base, 1).outcome == Outcome::NoMatch);
}

static void edition_base_requires_plain_album_or_ep() {
    // Deftones: the store's "(Deluxe)" names the Album. The title track's
    // Single has the base title too, but is not acceptable for an edition.
    const Query query = {"Deftones", "Diamond Eyes (Deluxe)", ""};
    Candidate hits[] = {group("Deftones", "Diamond Eyes", GROUP_A, "Single"),
                        group("Deftones", "Diamond Eyes", GROUP_B, "Album")};
    auto result = artwork_matching::select_album(query, hits, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    assert(artwork_matching::select_album(query, hits, 1).outcome == Outcome::NoMatch);

    // MusicBrainz's exact "Album" or "EP", and no secondary type.
    const char *refused[] = {nullptr, "", "Single", "Broadcast", "Other", "album", "Album ", "ep"};
    for (const char *type : refused) {
        hits[1].primary_type = type;
        assert(artwork_matching::select_album(query, hits, 2).outcome == Outcome::NoMatch);
    }
    const char *accepted[] = {"Album", "EP"};
    for (const char *type : accepted) {
        hits[1].primary_type = type;
        hits[1].secondary = false;
        assert(artwork_matching::select_album(query, &hits[1], 1).outcome == Outcome::Matched);
        hits[1].secondary = true;  // Live, Remix, Demo, Soundtrack, ...
        assert(artwork_matching::select_album(query, &hits[1], 1).outcome == Outcome::NoMatch);
    }

    // An Album and an EP both pass, and the Album is the wanted type. Two
    // plain Albums stay ambiguous.
    Candidate both[] = {group("Deftones", "Diamond Eyes", GROUP_A, "EP"),
                        group("Deftones", "Diamond Eyes", GROUP_B, "Album")};
    result = artwork_matching::select_album(query, both, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    both[0].primary_type = "Album";
    assert(artwork_matching::select_album(query, both, 2).outcome == Outcome::Ambiguous);

    // A source label narrows the edition base to the label's own type.
    Candidate base = group("Artist", "X", GROUP_A, "Single");
    const Query single = {"Artist", "X (Deluxe) - Single", ""};
    const Query ep = {"Artist", "X (Deluxe) - EP", ""};
    const Query encore = {"Artist", "X (Deluxe Edition) (Encore Edition)", ""};
    assert(artwork_matching::select_album(single, &base, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_album(ep, &base, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_album(encore, &base, 1).outcome == Outcome::NoMatch);
    base.primary_type = "EP";
    assert(artwork_matching::select_album(single, &base, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_album(ep, &base, 1).outcome == Outcome::Matched);
    assert(artwork_matching::select_album(encore, &base, 1).outcome == Outcome::NoMatch);
    base.primary_type = "Album";
    assert(artwork_matching::select_album(single, &base, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_album(ep, &base, 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_album(encore, &base, 1).outcome == Outcome::Matched);
    base.secondary = true;
    assert(artwork_matching::select_album(encore, &base, 1).outcome == Outcome::NoMatch);

    // Artist, score, credit-count and compilation guards are unchanged.
    Candidate guarded = group("Deftones", "Diamond Eyes", GROUP_B, "Album");
    assert(artwork_matching::select_album(query, &guarded, 1).outcome == Outcome::Matched);
    guarded.score = 94;
    assert(artwork_matching::select_album(query, &guarded, 1).outcome == Outcome::NoMatch);
    guarded.score = 100;
    guarded.artist_credit_count = 2;
    assert(artwork_matching::select_album(query, &guarded, 1).outcome == Outcome::NoMatch);
    guarded.artist_credit_count = 1;
    guarded.compilation = true;
    assert(artwork_matching::select_album(query, &guarded, 1).outcome == Outcome::NoMatch);
    guarded.compilation = false;
    guarded.artist = "Deftones Tribute";
    assert(artwork_matching::select_album(query, &guarded, 1).outcome == Outcome::NoMatch);
    guarded.artist = "Deftones";

    // Only packaging is looked past, and only in the query: a candidate's
    // own title is never stripped.
    for (const char *album : {"Diamond Eyes (Live)", "Diamond Eyes (Deluxe Live)", "Diamond Eyes (Acoustic Version)",
                              "Diamond Eyes (Remix)", "Diamond Eyes (Demo)", "Diamond Eyes (Instrumental)",
                              "Diamond Eyes (Mono)", "Diamond Eyes (Stereo)", "Diamond Eyes (Soundtrack)",
                              "Diamond Eyes (Taylor's Version)", "Diamond Eyes - Deluxe", "Diamond Eyes Deluxe",
                              "Diamond Eyes(Deluxe)", "(Deluxe)"})
        assert(artwork_matching::select_album({"Deftones", album, ""}, &guarded, 1).outcome == Outcome::NoMatch);
    guarded.album = "Diamond Eyes (Deluxe)";
    assert(artwork_matching::select_album({"Deftones", "Diamond Eyes", ""}, &guarded, 1).outcome == Outcome::NoMatch);
    // Full title identity keeps its previous acceptance, whatever the type.
    guarded.primary_type = nullptr;
    guarded.secondary = true;
    assert(artwork_matching::select_album(query, &guarded, 1).outcome == Outcome::Matched);
    // Without a packaging label nothing changed: the Single alone still
    // matches its own full title.
    assert(artwork_matching::select_album({"Deftones", "Diamond Eyes", ""}, hits, 1).outcome == Outcome::Matched);
    // The stable cache and identity keys keep the label.
    assert(artwork_matching::normalized_key("Diamond Eyes (Deluxe)", true) == "diamond eyes (deluxe)");
    assert(artwork_matching::identity_key("Diamond Eyes (Deluxe)", true) == "diamond eyes (deluxe)");
}

static void edition_fallback_query_is_strict_escaped_and_bounded() {
    std::string output;
    assert(artwork_matching::album_fallback_query({"Deftones", "Diamond Eyes (Deluxe)", ""}, output));
    assert(output == "releasegroup:\"diamond eyes\" AND artist:\"Deftones\"");
    assert(artwork_matching::album_fallback_query(
        {"Deftones", "White Pony (20th Anniversary Deluxe Edition)", ""}, output));
    assert(output == "releasegroup:\"white pony\" AND artist:\"Deftones\"");
    // Taylor's Version is a different recording, not packaging: it stays.
    assert(artwork_matching::album_fallback_query(
        {"Taylor Swift", "1989 (Taylor\xE2\x80\x99s Version) [Deluxe]", ""}, output));
    assert(output == "releasegroup:\"1989 (taylor's version)\" AND artist:\"Taylor Swift\"");
    assert(artwork_matching::album_fallback_query(
        {"Santana", "Supernatural (Remastered) [Bonus Track Version]", ""}, output));
    assert(output == "releasegroup:\"supernatural\" AND artist:\"Santana\"");

    // The base title is quoted, never tokenized: punctuation, Lucene syntax
    // and non-ASCII text stay inert, and quotes and backslashes are escaped.
    assert(artwork_matching::album_fallback_query(
        {"A \"Quoted\" \\ Artist", "Hello, \"World\" \\ OR artist:Other (Deluxe Edition)", ""}, output));
    assert(output == "releasegroup:\"hello, \\\"world\\\" \\\\ or artist:other\" AND "
                     "artist:\"A \\\"Quoted\\\" \\\\ Artist\"");
    assert(artwork_matching::album_fallback_query({"AC/DC", "AC/DC (Collector's Edition)", ""}, output));
    assert(output == "releasegroup:\"ac/dc\" AND artist:\"AC/DC\"");
    assert(artwork_matching::album_fallback_query({"Artist", "\xE6\x9D\xB1\xE4\xBA\xAC [Deluxe]", ""}, output));
    assert(output == "releasegroup:\"\xE6\x9D\xB1\xE4\xBA\xAC\" AND artist:\"Artist\"");

    // The source label is removed first and the packaging label after it.
    assert(artwork_matching::album_fallback_query({"Artist", "Album (Deluxe) - Single", ""}, output));
    assert(output == "releasegroup:\"album\" AND artist:\"Artist\"");
    assert(artwork_matching::album_fallback_query(
        {"Artist", "Album (Deluxe Edition) (Encore Edition)", ""}, output));
    assert(output == "releasegroup:\"album\" AND artist:\"Artist\"");

    // A title without a packaging label keeps its previous tokenized query.
    assert(artwork_matching::album_fallback_query({"Deftones", "Diamond Eyes", ""}, output));
    assert(output == "releasegroup:(diamond~1 AND eyes~1) AND artist:\"Deftones\"");

    // Anything else in brackets is not removed, and '(' still stops the tokenizer.
    for (const char *album : {"MTV Unplugged in New York (Live Acoustic)", "Album (Live)", "Album (Deluxe Live)",
                              "Album (Taylor's Version)", "Album (Deluxe) (Live)", "Album(Deluxe)",
                              "Album (Deluxe", "(Deluxe)"}) {
        output = "clear me";
        assert(!artwork_matching::album_fallback_query({"Artist", album, ""}, output));
        assert(output.empty());
    }
    // Artist rules are unchanged.
    for (const char *artist : {"", "Various Artists", "Artist\nOther"}) {
        output = "clear me";
        assert(!artwork_matching::album_fallback_query({artist, "Album (Deluxe)", ""}, output));
        assert(output.empty());
    }

    // The size bound applies to the quoted, escaped query.
    const std::string fits = std::string(349, 'a') + " (Deluxe)";
    assert(artwork_matching::album_fallback_query({"Artist", fits.c_str(), ""}, output));
    assert(output.size() == artwork_matching::MAX_FALLBACK_QUERY_BYTES);
    const std::string overlong = std::string(350, 'a') + " (Deluxe)";
    assert(!artwork_matching::album_fallback_query({"Artist", overlong.c_str(), ""}, output));
    assert(output.empty());
    const std::string escaped(180, '\\');
    assert(!artwork_matching::album_fallback_query({escaped.c_str(), "Album (Deluxe)", ""}, output));
    assert(output.empty());
    const std::string escaped_album = escaped + " (Deluxe)";
    assert(!artwork_matching::album_fallback_query({"Artist", escaped_album.c_str(), ""}, output));
    assert(output.empty());
}

static void edition_boundaries_reach_selection_and_query() {
    // The helper boundaries decide real lookups. A conjunction is not
    // packaging, a group needs its closing bracket and the space before it,
    // and an ordinal may hold any digit.
    const Candidate base = group("Artist", "X", GROUP_A, "Album");
    std::string output;
    for (const char *album : {"X (Deluxe and Remastered)", "X (Deluxe End)", "X (Nth Anniversary Edition)",
                              "X [Deluxex", "X [Deluxe Edition!", "X (Deluxex", "XY(Deluxe)", "XY[Deluxe]"}) {
        assert(artwork_matching::select_album({"Artist", album, ""}, &base, 1).outcome == Outcome::NoMatch);
        output = "clear me";
        assert(!artwork_matching::album_fallback_query({"Artist", album, ""}, output));
        assert(output.empty());
    }
    for (const char *album : {"X (9th Anniversary Edition)", "X (49th Anniversary Edition)",
                              "X [99th Anniversary Deluxe Edition]"}) {
        assert(artwork_matching::select_album({"Artist", album, ""}, &base, 1).outcome == Outcome::Matched);
        assert(artwork_matching::album_fallback_query({"Artist", album, ""}, output));
        assert(output == "releasegroup:\"x\" AND artist:\"Artist\"");
    }
}

static void full_candidate_page_is_examined_to_its_last_hit() {
    // Exactly MAX_CANDIDATES hits are a valid page and all of them are
    // examined; one more is refused outright.
    const size_t full = artwork_matching::MAX_CANDIDATES;
    const int last = static_cast<int>(full) - 1;
    Candidate page[artwork_matching::MAX_CANDIDATES + 1];
    for (Candidate &item : page) item = match("Someone Else");
    page[last] = match();
    auto result = artwork_matching::select_album({"Artist", "Album", ""}, page, full);
    assert(result.outcome == Outcome::Matched && result.index == last);
    result = artwork_matching::select_recording({"Artist", "", "Song"}, page, full);
    assert(result.outcome == Outcome::Matched && result.index == last);
    page[full] = match();
    assert(artwork_matching::select_album({"Artist", "Album", ""}, page, full + 1).outcome == Outcome::NoMatch);
    assert(artwork_matching::select_recording({"Artist", "", "Song"}, page, full + 1).outcome == Outcome::NoMatch);

    // The album preference waits for the whole page: a plain Album in the
    // last slot beats the Singles before it, and it still makes the page
    // ambiguous when an earlier slot holds a different plain Album.
    for (Candidate &item : page) item = group("Artist", "Album", GROUP_A, "Single");
    page[last] = group("Artist", "Album", GROUP_B, "Album");
    result = artwork_matching::select_album({"Artist", "Album", ""}, page, full);
    assert(result.outcome == Outcome::Matched && result.index == last);
    page[1] = group("Artist", "Album", GROUP_C, "Album");
    assert(artwork_matching::select_album({"Artist", "Album", ""}, page, full).outcome == Outcome::Ambiguous);
}

static void secondary_flag_left_false_is_permissive() {
    // A studio Album and a live one carry the same primary type, so both
    // album rules rest on the flag the caller fills in from "secondary-types".
    // Set, it keeps the live album from winning the type preference and from
    // standing in for a packaging label's base title.
    Candidate pair[] = {group("Artist", "X", GROUP_A, "Single"), group("Artist", "X", GROUP_B, "Album", true)};
    const Query plain = {"Artist", "X", ""};
    assert(artwork_matching::select_album(plain, pair, 2).outcome == Outcome::Ambiguous);
    Candidate live = group("Deftones", "Diamond Eyes", GROUP_B, "Album", true);
    const Query deluxe = {"Deftones", "Diamond Eyes (Deluxe)", ""};
    assert(artwork_matching::select_album(deluxe, &live, 1).outcome == Outcome::NoMatch);
    // Left false, which is what an initializer that stops at primary_type
    // does, the same hits select the live album in both rules. The header
    // cannot see the difference: the caller has to set the flag.
    pair[1].secondary = false;
    live.secondary = false;
    const auto result = artwork_matching::select_album(plain, pair, 2);
    assert(result.outcome == Outcome::Matched && result.index == 1);
    assert(artwork_matching::select_album(deluxe, &live, 1).outcome == Outcome::Matched);
}

int main(int argc, char *argv[]) {
    exact_album();
    normalized_identity();
    missing_album_recording_fallback();
    conservative_remasters();
    duplicate_editions_same_group();
    multiple_groups_ambiguous();
    generic_compilation_and_multiartist();
    no_fuzzy_substrings_or_score_guess();
    unicode_preservation();
    bounds_and_ids();
    album_and_title_apostrophe_equivalence_keeps_cache_keys_stable();
    apostrophe_equivalence_does_not_relax_artist_or_other_identity_rules();
    bounded_fallback_query_emission();
    unsafe_or_overlong_fallback_is_not_emitted();
    typed_source_album_labels();
    typed_labels_require_exact_primary_type_only_when_needed();
    typed_labels_preserve_other_identity_and_ambiguity_rules();
    typed_label_candidate_query_is_bounded_and_escaped();
    encore_source_album_annotations();
    encore_requires_exact_album_type_and_known_annotation();
    encore_preserves_artist_score_credit_and_unique_group_guards();
    encore_fallback_query_is_strict_escaped_and_bounded();
    encore_actual_catalog_candidate(argc, argv);
    prefers_unique_plain_album_over_single_ep_demo_remix();
    two_plain_albums_stay_ambiguous();
    label_type_beats_album_preference();
    recording_selection_unchanged();
    truncated_list_needs_sorted_scores_and_low_tail();
    edition_strip_only_known_vocabulary();
    edition_strip_one_group_per_level();
    edition_base_requires_plain_album_or_ep();
    edition_fallback_query_is_strict_escaped_and_bounded();
    edition_boundaries_reach_selection_and_query();
    full_candidate_page_is_examined_to_its_last_hit();
    secondary_flag_left_false_is_permissive();
    std::cout << "35 matching scenarios passed\n";
}
