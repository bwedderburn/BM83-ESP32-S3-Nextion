#include "apple_catalog.h"

#include <assert.h>
#include <iostream>
#include <string>

using apple_catalog::Candidate;
using apple_catalog::Term;
using artwork_matching::Outcome;
using artwork_matching::Query;
using artwork_matching::Selection;

// The named rows below are catalog rows from itunes.apple.com/search replies
// of 2026-12-07, or the provider contract's own examples: their artist, album,
// collection id, release year and artwork address belong together. Titles
// other than the playing one, and the month and day of a date, may be
// stand-ins: only a date's year matters here. A row that a test derives by
// changing one field (another artist, album, id, date or address) is
// deliberately made up.
static const char EXAMPLE_100[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music124/v4/3e/76/b0/"
    "3e76b0e3-762b-2286-a019-8afb19cee541/886445635829.jpg/100x100bb.jpg";
static const char EXAMPLE_250[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music124/v4/3e/76/b0/"
    "3e76b0e3-762b-2286-a019-8afb19cee541/886445635829.jpg/250x250bb.jpg";

static const uint64_t DIAMOND_EYES_ID = 1099846321;
static const char DIAMOND_EYES_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music124/v4/cd/bd/cb/"
    "cdbdcbfd-0b6e-93ff-61f7-04c9d5da7368/093624919759.jpg/100x100bb.jpg";
static const Query DIAMOND_EYES = {"Deftones", "Diamond Eyes (Deluxe)", "Prince"};

// Clean and explicit twins: two collections, one year, one cover.
static const char BEYONCE[] = "Beyonc\xC3\xA9";
static const uint64_t LEMONADE_CLEAN = 1460471924, LEMONADE_EXPLICIT = 1460473526;
static const char LEMONADE_CLEAN_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music221/v4/3b/3c/65/"
    "3b3c6590-55e0-9a55-2e1d-96af51343117/886447691168.jpg/100x100bb.jpg";
static const char LEMONADE_EXPLICIT_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music123/v4/1d/1f/f1/"
    "1d1ff1ea-1720-ae29-9886-0ea89720615c/886447691144.jpg/100x100bb.jpg";
static const Query LEMONADE = {BEYONCE, "Lemonade", "Love Drought"};

// Two different albums with one artist and one name, 32 years apart.
static const uint64_t WEEZER_1994 = 1890580956, WEEZER_2026 = 6772364953;
static const char WEEZER_1994_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music211/v4/98/f8/ab/"
    "98f8ab48-2bb6-ef63-4061-404459b02202/16UMGIM52971.rgb.jpg/100x100bb.jpg";
static const char WEEZER_2026_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music211/v4/7b/4f/c6/"
    "7b4fc6dc-bb2a-4b73-0c58-fb1bd3e21102/093624819394.jpg/100x100bb.jpg";

// Two more, 23 years apart, and another album of the same artist.
static const uint64_t KILLING_JOKE_1980 = 1698411208, KILLING_JOKE_2003 = 324126727;
static const char KILLING_JOKE_1980_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music126/v4/c9/44/d1/"
    "c944d1fb-ceff-9ce2-2a00-2b9e291e0972/5400863147006_cover.jpg/100x100bb.jpg";
static const char KILLING_JOKE_2003_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music/c3/fe/b6/mzi.owkgldxt.jpg/100x100bb.jpg";
static const char NIGHT_TIME_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music126/v4/6c/75/92/"
    "6c7592b4-0430-8593-227e-44fcd2b10810/5400863147068_cover.jpg/100x100bb.jpg";

// One collection whose tracks carry two release years.
static const uint64_t WHITE_PONY_ID = 1537631309;
static const char WHITE_PONY[] = "White Pony (20th Anniversary Deluxe Edition)";
static const char WHITE_PONY_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music125/v4/f2/74/8c/"
    "f2748c3d-ca8c-75ac-f9fc-32f333aed8bd/093624893097.jpg/100x100bb.jpg";

// A greatest-hits set: one collection, a release year for every single.
static const uint64_t QUEEN_HITS_ID = 6781080300;
static const char QUEEN_HITS_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music211/v4/b0/ca/05/"
    "b0ca05aa-29c9-4e01-5a16-f6fa06bce05c/602527594347.jpg/100x100bb.jpg";

// An album and a box set of it: the box is one collection whose every disc
// has its own name, release year and cover.
static const uint64_t APPETITE_ID = 1377813284, APPETITE_BOX_ID = 1377826053;
static const char APPETITE_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music125/v4/a0/4d/c4/"
    "a04dc484-03cc-02aa-fa82-5334fcb4bc16/18UMGIM24878.rgb.jpg/100x100bb.jpg";
static const char APPETITE_BOX_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music125/v4/56/47/b7/"
    "5647b700-6b9d-9e72-ec9f-51140b6d4492/00602567673781.rgb.jpg/100x100bb.jpg";
static const char SOUND_CITY_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music128/v4/55/d9/a5/"
    "55d9a5a3-98e6-76fd-85fc-1e8b1f1789c6/00602567673804.rgb.jpg/100x100bb.jpg";
static const char B_SIDES_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music115/v4/f9/47/6a/"
    "f9476a43-2ea4-2db1-bfa1-852d463f8421/00602567673798.rgb.jpg/100x100bb.jpg";

static const char GUARDIANS[] =
    "Guardians of the Galaxy, Vol. 2 (Original Motion Picture Soundtrack) [Awesome Mix, Vol. 2]";
static const char GUARDIANS_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music118/v4/cb/59/f4/"
    "cb59f4e3-69b5-f95c-cc5d-22637b29e139/00050087368777.rgb.jpg/100x100bb.jpg";
static const char RANDOM_ACCESS_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music115/v4/e8/43/5f/"
    "e8435ffa-b6b9-b171-40ab-4ff3959ab661/886443919266.jpg/100x100bb.jpg";
static const char CHEVELLE_ART[] =
    "https://is1-ssl.mzstatic.com/image/thumb/Music124/v4/5e/a4/00/"
    "5ea400c9-fba3-f453-c6b0-8572752263f8/mzi.jubchflz.jpg/100x100bb.jpg";

static Candidate track(const char *title, const char *artist = "Deftones",
                       const char *album = "Diamond Eyes (Deluxe)", const char *art = DIAMOND_EYES_ART) {
    return {artist, nullptr, album, title, DIAMOND_EYES_ID, "2010-05-04T07:00:00Z", art};
}

static Candidate lemonade(const char *title, uint64_t collection, const char *date = "2016-04-23T07:00:00Z") {
    return {BEYONCE, nullptr, "Lemonade", title, collection, date,
            collection == LEMONADE_CLEAN ? LEMONADE_CLEAN_ART : LEMONADE_EXPLICIT_ART};
}

static Candidate weezer(const char *title, uint64_t collection) {
    const bool first_album = collection == WEEZER_1994;
    return {"Weezer", nullptr, "Weezer", title, collection,
            first_album ? "1994-05-10T07:00:00Z" : "2026-01-01T08:00:00Z",
            first_album ? WEEZER_1994_ART : WEEZER_2026_ART};
}

static bool matched(const Selection &selection, int index) {
    return selection.outcome == Outcome::Matched && selection.index == index;
}

static bool refused(const Selection &selection, Outcome outcome) {
    return outcome != Outcome::Matched && selection.outcome == outcome && selection.index == -1;
}

static void limits_are_the_contract_ones() {
    // The panel's request (limit=25) and its buffers are written against these.
    assert(apple_catalog::MAX_CANDIDATES == 25);
    assert(apple_catalog::MAX_TERM_BYTES == 384);
    assert(apple_catalog::MAX_ARTWORK_URL_BYTES == 512);
    assert(apple_catalog::MAX_SEARCH_URL_BYTES == 1536);
}

static void real_catalog_row_supplies_the_cover() {
    const Candidate prince = {"Deftones", nullptr, "Diamond Eyes (Deluxe)", "Prince",
                              1099846321, "2010-05-04T07:00:00Z", DIAMOND_EYES_ART};
    assert(matched(apple_catalog::select(DIAMOND_EYES, &prince, 1), 0));
    std::string term;
    assert(apple_catalog::search_term(DIAMOND_EYES, Term::ArtistTitleAlbum, term));
    assert(term == "Deftones Prince Diamond Eyes (Deluxe)");
    std::string image;
    assert(apple_catalog::sized_artwork_url(prince.artwork_url, image));
    const std::string art = DIAMOND_EYES_ART;
    assert(image == art.substr(0, art.size() - 13) + "250x250bb.jpg");
    char id[37];
    assert(apple_catalog::source_id(prince.collection_id, id));
    assert(std::string(id) == "apple:1099846321" && apple_catalog::valid_source_id(id));
}

static void search_terms_keep_the_original_words_in_order() {
    std::string term = "old";
    assert(apple_catalog::search_term(DIAMOND_EYES, Term::ArtistTitleAlbum, term));
    assert(term == "Deftones Prince Diamond Eyes (Deluxe)");
    assert(apple_catalog::search_term(DIAMOND_EYES, Term::ArtistAlbum, term));
    assert(term == "Deftones Diamond Eyes (Deluxe)");
    // Not lower-cased, not re-punctuated and not percent-encoded.
    assert(apple_catalog::search_term({"LINKIN PARK", "Hybrid Theory", "By Myself"},
                                      Term::ArtistTitleAlbum, term));
    assert(term == "LINKIN PARK By Myself Hybrid Theory");
    const Query divide = {"Ed Sheeran", "\xC3\xB7 (Deluxe)", "Hearts Don\xE2\x80\x99t Break Around Here"};
    assert(apple_catalog::search_term(divide, Term::ArtistTitleAlbum, term));
    assert(term == "Ed Sheeran Hearts Don\xE2\x80\x99t Break Around Here \xC3\xB7 (Deluxe)");
    assert(apple_catalog::search_term(divide, Term::ArtistAlbum, term));
    assert(term == "Ed Sheeran \xC3\xB7 (Deluxe)");
    assert(apple_catalog::search_term({"Looking Glass", GUARDIANS, "Brandy (You're a Fine Girl)"},
                                      Term::ArtistTitleAlbum, term));
    assert(term == std::string("Looking Glass Brandy (You're a Fine Girl) ") + GUARDIANS);
    // The output may be the very string a query field points into.
    std::string shared = "Deftones";
    assert(apple_catalog::search_term({shared.c_str(), "Diamond Eyes (Deluxe)", "Prince"},
                                      Term::ArtistTitleAlbum, shared));
    assert(shared == "Deftones Prince Diamond Eyes (Deluxe)");
}

static void search_terms_refuse_unusable_text() {
    std::string term;
    const char *artists[] = {nullptr, "", " ", "Various Artists", " various  ARTISTS ", "Various",
                             "Unknown Artist", "[unknown]", "Deftones\n", "\tDeftones", "Deftones\x7F",
                             "Deftones\xC2\x85", "\xC0\xAF", "\xED\xA0\x80", "Deftones\xE2\x82"};
    for (const char *artist : artists)
        for (Term order : {Term::ArtistTitleAlbum, Term::ArtistAlbum}) {
            term = "old";
            assert(!apple_catalog::search_term({artist, "Diamond Eyes (Deluxe)", "Prince"}, order, term));
            assert(term.empty());
        }
    const char *albums[] = {nullptr, "", "  ", "\xE2\x80\x8B", "\nDiamond Eyes", "Diamond Eyes\t",
                            "Diamond\x1F" "Eyes", "Diamond Eyes\xC2\x80", "\xC0\xAF", "\xED\xA0\x80",
                            "\xF4\x90\x80\x80"};
    for (const char *album : albums)
        for (Term order : {Term::ArtistTitleAlbum, Term::ArtistAlbum}) {
            term = "old";
            assert(!apple_catalog::search_term({"Deftones", album, "Prince"}, order, term));
            assert(term.empty());
        }
    // Without a usable title only the titled term is refused: the caller then
    // asks for artist + album, which never reads the title and so sends none
    // of it, whatever it holds.
    const char *titles[] = {nullptr, "", " ", "\xE2\x80\x8B", "Prince\r", "\x01Prince", "Pri\x01nce", "\x7F",
                            "\xC2\x9F", "\xFF", "\xC3", "Prince\xE2\x82", "\xED\xA0\x80"};
    for (const char *title : titles) {
        term = "old";
        assert(!apple_catalog::search_term({"Deftones", "Diamond Eyes (Deluxe)", title},
                                           Term::ArtistTitleAlbum, term));
        assert(term.empty());
        assert(apple_catalog::search_term({"Deftones", "Diamond Eyes (Deluxe)", title},
                                          Term::ArtistAlbum, term));
        assert(term == "Deftones Diamond Eyes (Deluxe)");
    }
    term = "old";
    assert(!apple_catalog::search_term(DIAMOND_EYES, static_cast<Term>(2), term));
    assert(term.empty());
}

static void search_terms_are_bounded() {
    std::string term;
    // "Deftones " is 9 bytes and "Deftones Prince " is 16.
    const std::string album(apple_catalog::MAX_TERM_BYTES - 9, 'a');
    assert(apple_catalog::search_term({"Deftones", album.c_str(), ""}, Term::ArtistAlbum, term));
    assert(term.size() == apple_catalog::MAX_TERM_BYTES);
    assert(!apple_catalog::search_term({"Deftones", (album + "a").c_str(), ""}, Term::ArtistAlbum, term));
    assert(term.empty());
    const std::string titled(apple_catalog::MAX_TERM_BYTES - 16, 'a');
    assert(apple_catalog::search_term({"Deftones", titled.c_str(), "Prince"}, Term::ArtistTitleAlbum, term));
    assert(term.size() == apple_catalog::MAX_TERM_BYTES);
    assert(!apple_catalog::search_term({"Deftones", (titled + "a").c_str(), "Prince"},
                                       Term::ArtistTitleAlbum, term));
    assert(term.empty());
    // The same album still fits the shorter term.
    assert(apple_catalog::search_term({"Deftones", (titled + "a").c_str(), "Prince"}, Term::ArtistAlbum, term));
    // A single field longer than any name the panel compares is refused outright.
    const std::string long_text(artwork_matching::MAX_INPUT_BYTES + 1, 'a');
    for (Term order : {Term::ArtistTitleAlbum, Term::ArtistAlbum}) {
        assert(!apple_catalog::search_term({long_text.c_str(), "Album", "Title"}, order, term));
        assert(term.empty());
        assert(!apple_catalog::search_term({"Artist", long_text.c_str(), "Title"}, order, term));
        assert(term.empty());
    }
    assert(!apple_catalog::search_term({"Artist", "Album", long_text.c_str()}, Term::ArtistTitleAlbum, term));
    assert(term.empty());
    // The artist + album term does not read the title, however long it is.
    assert(apple_catalog::search_term({"Artist", "Album", long_text.c_str()}, Term::ArtistAlbum, term));
    assert(term == "Artist Album");
}

static void artist_and_album_are_exact() {
    const Candidate prince = track("Prince");
    assert(matched(apple_catalog::select(DIAMOND_EYES, &prince, 1), 0));
    // The playing title never rescues another artist or another album.
    const Candidate wrong[] = {
        track("Prince", "Deftones Tribute Band"), track("Prince", "Deftones & Friends"),
        track("Prince", "Deftone"), track("Prince", "The Deftones"),
        track("Prince", "Deftones", "Diamond Eyes"), track("Prince", "Deftones", "Diamond Eye (Deluxe)"),
        track("Prince", "Deftones", "Diamond Eyes (Deluxe Edition)"),
        track("Prince", "Deftones", "Diamond Eyes (Deluxe) [Live]"),
        track("Prince", "Deftones", "Diamond Eyes [Deluxe]"), track("Prince", "Deftones", "Diamond Eyes Deluxe")
    };
    for (const Candidate &item : wrong)
        assert(refused(apple_catalog::select(DIAMOND_EYES, &item, 1), Outcome::NoMatch));
    assert(refused(apple_catalog::select(DIAMOND_EYES, wrong, sizeof(wrong) / sizeof(wrong[0])),
                   Outcome::NoMatch));
    // "(Deluxe)" is identity in both directions.
    assert(refused(apple_catalog::select({"Deftones", "Diamond Eyes", "Prince"}, &prince, 1),
                   Outcome::NoMatch));
}

static void spelling_noise_still_matches() {
    const Candidate prince = track("Prince");
    assert(matched(apple_catalog::select({" DEFTONES ", "diamond  eyes\xC2\xA0(DELUXE)", " prince "},
                                         &prince, 1), 0));
    const Candidate forfeit = {"Chevelle", nullptr, "Wonder What's Next (Expanded Edition)", "Forfeit",
                               270139029, "2002-08-27T07:00:00Z", CHEVELLE_ART};
    for (const char *album : {"Wonder What's Next (Expanded Edition)",
                              "Wonder What\xE2\x80\x99s Next (Expanded Edition)",
                              "Wonder Whats Next (Expanded Edition)",
                              "WONDER  WHAT'S NEXT (expanded edition)"})
        assert(matched(apple_catalog::select({"Chevelle", album, "Forfeit"}, &forfeit, 1), 0));
    for (const char *album : {"Wonder What's Next", "Wonder What's Next (Deluxe Edition)",
                              "Wonder What's Next (Expanded)", "Wonder What's Next [Expanded Edition]",
                              "Wonder What's Next - Expanded Edition", "Wonder What Next (Expanded Edition)",
                              "Wonder What''s Next (Expanded Edition)"})
        assert(refused(apple_catalog::select({"Chevelle", album, "Forfeit"}, &forfeit, 1),
                       Outcome::NoMatch));
    // The playing title compares the same way. Here only the title can decide.
    const Candidate weezers[] = {weezer("Hoops", WEEZER_2026), weezer("Say It Ain't So", WEEZER_1994)};
    for (const char *title : {"Say It Ain't So", "Say It Ain\xE2\x80\x99t So", "Say It Aint So",
                              " SAY IT  AIN'T SO "})
        assert(matched(apple_catalog::select({"Weezer", "Weezer", title}, weezers, 2), 1));
    for (const char *title : {"Say It Ain't So (Live)", "Say It", "Say It Ain't", "Say It Ain''t So"})
        assert(refused(apple_catalog::select({"Weezer", "Weezer", title}, weezers, 2),
                       Outcome::Ambiguous));
    // An artist keeps its in-word apostrophe; only typography is forgiven.
    const Candidate roses = track("Prince", "Guns N' Roses");
    assert(matched(apple_catalog::select({"Guns N\xE2\x80\x99 Roses", "Diamond Eyes (Deluxe)", "Prince"},
                                         &roses, 1), 0));
    assert(refused(apple_catalog::select({"Guns N Roses", "Diamond Eyes (Deluxe)", "Prince"}, &roses, 1),
                   Outcome::NoMatch));
    const Candidate janes = track("Prince", "Jane's Addiction");
    assert(matched(apple_catalog::select({"Jane\xE2\x80\x99s Addiction", "Diamond Eyes (Deluxe)", "Prince"},
                                         &janes, 1), 0));
    assert(refused(apple_catalog::select({"Janes Addiction", "Diamond Eyes (Deluxe)", "Prince"}, &janes, 1),
                   Outcome::NoMatch));
    // The collection artist is compared in exactly the same way.
    Candidate guest = track("Prince", "Jane's Addiction & Guest");
    guest.collection_artist = "Jane's Addiction";
    assert(matched(apple_catalog::select({"Jane\xE2\x80\x99s Addiction", "Diamond Eyes (Deluxe)", "Prince"},
                                         &guest, 1), 0));
    assert(refused(apple_catalog::select({"Janes Addiction", "Diamond Eyes (Deluxe)", "Prince"}, &guest, 1),
                   Outcome::NoMatch));
}

static void only_a_remaster_label_is_looked_past() {
    // The inherited identity_key rule, on both sides and for the title too.
    Candidate page[] = {track("Something", "The Beatles", "Abbey Road (Remastered)"),
                        track("Come Together (Remastered 2009)", "The Beatles", "Abbey Road")};
    page[1].collection_id = DIAMOND_EYES_ID + 1;
    page[1].release_date = "2019-09-27T07:00:00Z";
    assert(matched(apple_catalog::select({"The Beatles", "Abbey Road", "Come Together"}, page, 2), 1));
    assert(matched(apple_catalog::select({"The Beatles", "Abbey Road (2019 Remaster)",
                                          "Come Together - Remastered"}, page, 2), 1));
    assert(matched(apple_catalog::select({"The Beatles", "Abbey Road", "Something"}, page, 2), 0));
    assert(refused(apple_catalog::select({"The Beatles", "Abbey Road", "Octopus's Garden"}, page, 2),
                   Outcome::Ambiguous));
    for (const char *album : {"Abbey Road (2019 Mix)", "Abbey Road (Super Deluxe Edition)",
                              "Abbey Road (Remastered) [Live]"})
        assert(refused(apple_catalog::select({"The Beatles", album, "Come Together"}, page, 2),
                       Outcome::NoMatch));
}

static void compilations_match_through_either_artist() {
    // The listener's artist is the track's; the album is a "Various Artists" one.
    const char *title = "Brandy (You're a Fine Girl)";
    const Candidate brandy = {"Looking Glass", "Various Artists", GUARDIANS, title,
                              1440629897, "2017-04-21T07:00:00Z", GUARDIANS_ART};
    assert(matched(apple_catalog::select({"Looking Glass", GUARDIANS, title}, &brandy, 1), 0));
    assert(matched(apple_catalog::select({"Looking Glass", GUARDIANS, ""}, &brandy, 1), 0));
    // A generic artist is never a usable query, whatever the catalog calls it.
    assert(refused(apple_catalog::select({"Various Artists", GUARDIANS, title}, &brandy, 1),
                   Outcome::NoMatch));
    // The reverse: the listener's artist is the album's and the track credits a guest.
    const Candidate touch = {"Daft Punk & Paul Williams", "Daft Punk", "Random Access Memories", "Touch",
                             617154241, "2013-05-17T07:00:00Z", RANDOM_ACCESS_ART};
    assert(matched(apple_catalog::select({"Daft Punk", "Random Access Memories", "Touch"}, &touch, 1), 0));
    assert(matched(apple_catalog::select({"daft  punk", "Random Access Memories", ""}, &touch, 1), 0));
    assert(matched(apple_catalog::select({"Daft Punk & Paul Williams", "Random Access Memories", "Touch"},
                                         &touch, 1), 0));
    // Either artist must be exact, and the album must still be the same one.
    for (const char *artist : {"Paul Williams", "Daft", "Daft Punk & Pharrell Williams"})
        assert(refused(apple_catalog::select({artist, "Random Access Memories", "Touch"}, &touch, 1),
                       Outcome::NoMatch));
    assert(refused(apple_catalog::select({"Daft Punk", "Discovery", "Touch"}, &touch, 1),
                   Outcome::NoMatch));
    Candidate uncredited = touch;
    uncredited.collection_artist = nullptr;
    assert(refused(apple_catalog::select({"Daft Punk", "Random Access Memories", "Touch"}, &uncredited, 1),
                   Outcome::NoMatch));
    uncredited.collection_artist = "";
    assert(refused(apple_catalog::select({"Daft Punk", "Random Access Memories", "Touch"}, &uncredited, 1),
                   Outcome::NoMatch));
}

static void first_title_match_wins_in_rank_order() {
    // As replied for the artist + album words: twelve tracks of the one
    // collection, the playing title among the last.
    const char *titles[] = {"Diamond Eyes", "Royal", "CMND/CTRL", "You've Seen the Butcher",
                            "Beauty School", "Rocket Skates", "Sextape", "Risk", "976-EVIL",
                            "This Place Is Death", "Prince", "Do You Believe"};
    Candidate page[12];
    for (size_t i = 0; i < 12; ++i) page[i] = track(titles[i]);
    assert(matched(apple_catalog::select(DIAMOND_EYES, page, 12), 10));
    assert(matched(apple_catalog::select({"Deftones", "Diamond Eyes (Deluxe)", "Sextape"}, page, 12), 6));
    // The playing track is not on the page: another track of the album stands in.
    assert(matched(apple_catalog::select({"Deftones", "Diamond Eyes (Deluxe)", "Ghosts"}, page, 12), 0));
    assert(matched(apple_catalog::select({"Deftones", "Diamond Eyes (Deluxe)", ""}, page, 12), 0));
    assert(matched(apple_catalog::select({"Deftones", "Diamond Eyes (Deluxe)", nullptr}, page, 12), 0));
    const Candidate moon[] = {
        {"Pink Floyd", nullptr, "The Dark Side of the Moon", "Time",
         1065973699, "1973-03-01T08:00:00Z", EXAMPLE_100},
        {"Pink Floyd", nullptr, "The Dark Side of the Moon", "Us and Them",
         1065973699, "1973-03-01T08:00:00Z", EXAMPLE_100}
    };
    assert(matched(apple_catalog::select({"Pink Floyd", "The Dark Side of the Moon", "Money"}, moon, 2), 0));
    // As replied for the artist + title + album words: rank 1 was some other
    // release, ranks 2 and 3 the clean and explicit twins. Rank order decides.
    const Candidate twins[] = {
        {BEYONCE, nullptr, "Some Other Album", "Love Drought", 1, "2016-04-23T07:00:00Z", LEMONADE_CLEAN_ART},
        lemonade("Love Drought", LEMONADE_CLEAN), lemonade("Love Drought", LEMONADE_EXPLICIT)
    };
    assert(matched(apple_catalog::select(LEMONADE, twins, 3), 1));
    assert(matched(apple_catalog::select(LEMONADE, twins + 2, 1), 0));
    // Without the playing title, the album's first result stands in: not rank 1 either.
    assert(matched(apple_catalog::select({BEYONCE, "Lemonade", "Sorry"}, twins, 3), 1));
    assert(matched(apple_catalog::select({BEYONCE, "Lemonade", ""}, twins, 3), 1));
}

static void same_named_albums_need_the_title_or_one_year() {
    // Twins share a year, so any of their tracks may stand in for the album.
    const Candidate twins[] = {lemonade("Hold Up", LEMONADE_CLEAN), lemonade("Hold Up", LEMONADE_EXPLICIT),
                               lemonade("Sorry", LEMONADE_EXPLICIT), lemonade("Sorry", LEMONADE_CLEAN)};
    assert(matched(apple_catalog::select(LEMONADE, twins, 4), 0));
    assert(matched(apple_catalog::select(LEMONADE, twins + 1, 3), 0));
    assert(matched(apple_catalog::select({BEYONCE, "Lemonade", ""}, twins, 4), 0));
    // Two albums of one name in different years: only the title can decide.
    const Candidate weezers[] = {weezer("Buddy Holly", WEEZER_1994), weezer("Hoops", WEEZER_2026)};
    const char *undecided[] = {"Say It Ain't So", "Buddy", "", " ", nullptr};
    for (const char *title : undecided)
        assert(refused(apple_catalog::select({"Weezer", "Weezer", title}, weezers, 2), Outcome::Ambiguous));
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Hoops"}, weezers, 2), 1));
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Buddy Holly"}, weezers, 2), 0));
    // The title decides wherever it stands, even after the years already disagreed.
    const Candidate late[] = {weezer("Buddy Holly", WEEZER_1994), weezer("Hoops", WEEZER_2026),
                              weezer("Say It Ain't So", WEEZER_1994), weezer("Holiday", WEEZER_1994)};
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Say It Ain't So"}, late, 4), 2));
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Holiday"}, late, 4), 3));
    assert(refused(apple_catalog::select({"Weezer", "Weezer", "Surf Wax America"}, late, 4),
                   Outcome::Ambiguous));
    // Either album alone is all the page can know.
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Say It Ain't So"}, weezers, 1), 0));
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Say It Ain't So"}, weezers + 1, 1), 0));
    // One stray year among agreeing twins is enough to refuse.
    const Candidate mixed[] = {lemonade("Hold Up", LEMONADE_CLEAN), lemonade("Hold Up", LEMONADE_EXPLICIT),
                               lemonade("Sorry", LEMONADE_EXPLICIT, "2019-04-23T07:00:00Z")};
    assert(refused(apple_catalog::select(LEMONADE, mixed, 3), Outcome::Ambiguous));
    assert(matched(apple_catalog::select({BEYONCE, "Lemonade", "Sorry"}, mixed, 3), 2));
    // Collection ids are 64-bit: 6772364953 and its low 32 bits are two albums.
    Candidate wide[] = {weezer("Buddy Holly", WEEZER_1994), weezer("Hoops", WEEZER_2026)};
    wide[0].collection_id = WEEZER_2026 & 0xFFFFFFFFu;
    assert(wide[0].collection_id == 2477397657u);
    assert(refused(apple_catalog::select({"Weezer", "Weezer", ""}, wide, 2), Outcome::Ambiguous));
}

static void without_a_stand_in_only_the_title_decides() {
    // What the caller asks for once an earlier page of the same search was
    // Ambiguous: a page showing one of the two albums is not the whole catalog.
    const Candidate one[] = {weezer("Buddy Holly", WEEZER_1994), weezer("Holiday", WEEZER_1994)};
    const Query absent = {"Weezer", "Weezer", "Say It Ain't So"};
    assert(matched(apple_catalog::select(absent, one, 2), 0));
    assert(matched(apple_catalog::select(absent, one, 2, true), 0));
    assert(refused(apple_catalog::select(absent, one, 2, false), Outcome::NoMatch));
    assert(refused(apple_catalog::select({"Weezer", "Weezer", ""}, one, 2, false), Outcome::NoMatch));
    assert(refused(apple_catalog::select({"Weezer", "Weezer", nullptr}, one, 2, false), Outcome::NoMatch));
    // The playing title still names its collection, wherever it stands.
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Buddy Holly"}, one, 2, false), 0));
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Holiday"}, one, 2, false), 1));
    // A page that is itself undecided is still reported as such.
    const Candidate two[] = {weezer("Buddy Holly", WEEZER_1994), weezer("Hoops", WEEZER_2026)};
    assert(refused(apple_catalog::select(absent, two, 2, false), Outcome::Ambiguous));
    assert(matched(apple_catalog::select({"Weezer", "Weezer", "Hoops"}, two, 2, false), 1));
    // Twins of one year are one album, and without a stand-in they do not decide either.
    const Candidate twins[] = {lemonade("Hold Up", LEMONADE_CLEAN), lemonade("Hold Up", LEMONADE_EXPLICIT)};
    assert(matched(apple_catalog::select(LEMONADE, twins, 2), 0));
    assert(refused(apple_catalog::select(LEMONADE, twins, 2, false), Outcome::NoMatch));
    assert(matched(apple_catalog::select({BEYONCE, "Lemonade", "Hold Up"}, twins, 2, false), 0));
    // Nothing eligible is NoMatch either way.
    assert(refused(apple_catalog::select({"Weezer", "Pinkerton", "Holiday"}, one, 2, false), Outcome::NoMatch));
}

static void a_namesake_is_another_album_of_the_name() {
    using apple_catalog::Namesake;
    using apple_catalog::namesake;
    const char early[] = "1994-05-10T07:00:00Z", late[] = "2026-08-21T07:00:00Z";
    const Query query = {"Weezer", "Weezer", "Hoops"};
    // A page holding both albums shows the namesake whichever of them the
    // cover came from, and although the playing title chose on that page.
    const Candidate both[] = {weezer("Buddy Holly", WEEZER_1994), weezer("Hoops", WEEZER_2026)};
    assert(matched(apple_catalog::select(query, both, 2), 1));
    assert(namesake(query, both, 2, WEEZER_2026, late) == Namesake::Seen);
    assert(namesake(query, both, 2, WEEZER_1994, early) == Namesake::Seen);
    assert(namesake({"Weezer", "Weezer", nullptr}, both, 2, WEEZER_2026, late) == Namesake::Seen);
    // The catalog names the first of them "Weezer (2024 Remaster)": one name still.
    Candidate renamed[] = {both[0], both[1]};
    renamed[0].album = "Weezer (2024 Remaster)";
    assert(namesake(query, renamed, 2, WEEZER_2026, late) == Namesake::Seen);
    // A page holding one album: the cover's own, or the other one.
    const Candidate first[] = {weezer("Buddy Holly", WEEZER_1994), weezer("Holiday", WEEZER_1994)};
    assert(namesake(query, first, 2, WEEZER_1994, early) == Namesake::None);
    assert(namesake(query, first, 2, WEEZER_2026, late) == Namesake::Seen);
    // The cover's own collection agrees whatever the dates say. On a page of
    // songs a date is the track's, and one collection shows several years.
    const char *any_date[] = {late, "1994", "", nullptr};
    for (const char *date : any_date) assert(namesake(query, first, 2, WEEZER_1994, date) == Namesake::None);
    const Query pony = {"Deftones", WHITE_PONY, ""};
    const Candidate years[] = {
        {"Deftones", nullptr, WHITE_PONY, "Change (In the House of Flies)", WHITE_PONY_ID,
         "2000-06-20T07:00:00Z", WHITE_PONY_ART},
        {"Deftones", nullptr, WHITE_PONY, "Feiticeira (Clams Casino Remix)", WHITE_PONY_ID,
         "2020-12-11T08:00:00Z", WHITE_PONY_ART}};
    assert(namesake(pony, years, 2, WHITE_PONY_ID, "2020-12-11T08:00:00Z") == Namesake::None);
    // Another collection agrees only through the year of the page's first
    // result of that name, as in select().
    assert(namesake(pony, years, 2, WHITE_PONY_ID + 1, "2000-01-01T08:00:00Z") == Namesake::None);
    assert(namesake(pony, years, 2, WHITE_PONY_ID + 1, "2020-12-11T08:00:00Z") == Namesake::Seen);
    // Clean and explicit twins are one album, so either answers for the other.
    const Candidate twin[] = {lemonade("Hold Up", LEMONADE_EXPLICIT)};
    assert(namesake(LEMONADE, twin, 1, LEMONADE_CLEAN, "2016-04-23T07:00:00Z") == Namesake::None);
    assert(namesake(LEMONADE, twin, 1, LEMONADE_CLEAN, "2016") == Namesake::None);
    // A date that shows no year, or another year, agrees with nothing on either side.
    const char *disagreeing[] = {nullptr, "", "201", "20x6-04-23T07:00:00Z", " 2016-04-23T07:00:00Z", "2017"};
    for (const char *date : disagreeing) {
        assert(namesake(LEMONADE, twin, 1, LEMONADE_CLEAN, date) == Namesake::Seen);
        const Candidate undated[] = {lemonade("Hold Up", LEMONADE_EXPLICIT, date)};
        assert(namesake(LEMONADE, undated, 1, LEMONADE_CLEAN, "2016-04-23T07:00:00Z") == Namesake::Seen);
        assert(namesake(LEMONADE, undated, 1, LEMONADE_EXPLICIT, date) == Namesake::None);
    }
}

static void a_list_of_albums_is_judged_like_a_page_of_songs() {
    using apple_catalog::Namesake;
    using apple_catalog::namesake;
    // As replied at ranks 1, 2 and 4 for the words "Killing Joke Killing Joke"
    // with entity=album: two albums of one name 23 years apart, then another
    // album of the artist. An album row has no track and no collection artist.
    const char first_date[] = "1980-10-05T07:00:00Z", second_date[] = "2003-07-28T07:00:00Z";
    const Candidate albums[] = {
        {"Killing Joke", nullptr, "Killing Joke", nullptr, KILLING_JOKE_2003, second_date, KILLING_JOKE_2003_ART},
        {"Killing Joke", nullptr, "Killing Joke", nullptr, KILLING_JOKE_1980, first_date, KILLING_JOKE_1980_ART},
        {"Killing Joke", nullptr, "Night Time", nullptr, 1698417124, "1985-03-01T00:00:00Z", NIGHT_TIME_ART}};
    const Query requiem = {"Killing Joke", "Killing Joke", "Requiem"};
    assert(refused(apple_catalog::select({"Killing Joke", "Killing Joke", ""}, albums, 3), Outcome::Ambiguous));
    assert(namesake(requiem, albums, 3, KILLING_JOKE_1980, first_date) == Namesake::Seen);
    assert(namesake(requiem, albums, 3, KILLING_JOKE_2003, second_date) == Namesake::Seen);
    // A list naming one of the two is that album's own, and the other's namesake.
    assert(namesake(requiem, albums + 1, 2, KILLING_JOKE_1980, first_date) == Namesake::None);
    assert(namesake(requiem, albums + 1, 2, KILLING_JOKE_2003, second_date) == Namesake::Seen);
    // A list without the album says nothing, like an empty or unusable one.
    assert(namesake(requiem, albums + 2, 1, KILLING_JOKE_1980, first_date) == Namesake::Unknown);
    assert(namesake(requiem, albums, 0, KILLING_JOKE_1980, first_date) == Namesake::Unknown);
    assert(namesake(requiem, nullptr, 3, KILLING_JOKE_1980, first_date) == Namesake::Unknown);
    Candidate page[apple_catalog::MAX_CANDIDATES + 1];
    for (Candidate &row : page) row = albums[1];
    assert(namesake(requiem, page, apple_catalog::MAX_CANDIDATES, KILLING_JOKE_1980, first_date) == Namesake::None);
    assert(namesake(requiem, page, apple_catalog::MAX_CANDIDATES + 1, KILLING_JOKE_1980, first_date) ==
           Namesake::Unknown);
    // A cover that names no collection can be confirmed by nothing.
    assert(namesake(requiem, albums + 1, 2, 0, first_date) == Namesake::Unknown);
    // Rows the selector could never choose are not seen: another artist,
    // another album name, no cover address, no collection.
    Candidate hidden[] = {albums[0], albums[0], albums[0], albums[0], albums[1]};
    hidden[0].artist = "Killing Joke Tribute";
    hidden[1].album = "Killing Joke (Live)";
    hidden[2].artwork_url = "http://is1-ssl.mzstatic.com/image/thumb/Music/c3/fe/b6/mzi.owkgldxt.jpg/100x100bb.jpg";
    hidden[3].collection_id = 0;
    assert(namesake(requiem, hidden, 5, KILLING_JOKE_1980, first_date) == Namesake::None);
    hidden[1].album = "Killing Joke";
    assert(namesake(requiem, hidden, 5, KILLING_JOKE_1980, first_date) == Namesake::Seen);
    // A query the selector refuses learns nothing.
    assert(namesake({"Various Artists", "Killing Joke", ""}, albums, 3, KILLING_JOKE_1980, first_date) ==
           Namesake::Unknown);
    assert(namesake({"Killing Joke", " ", ""}, albums, 3, KILLING_JOKE_1980, first_date) == Namesake::Unknown);
}

static void a_date_without_a_year_proves_nothing() {
    const char *unreadable[] = {nullptr, "", "201", "20x6-04-23T07:00:00Z", " 2016-04-23T07:00:00Z",
                                "16-04-2016", "April 2016", "+2016-04-23"};
    for (const char *date : unreadable) {
        // Alone, or beside its own collection, such a result is still that collection.
        const Candidate alone = lemonade("Hold Up", LEMONADE_CLEAN, date);
        assert(matched(apple_catalog::select(LEMONADE, &alone, 1), 0));
        const Candidate later[] = {lemonade("Hold Up", LEMONADE_CLEAN), lemonade("Sorry", LEMONADE_CLEAN, date)};
        assert(matched(apple_catalog::select(LEMONADE, later, 2), 0));
        const Candidate earlier[] = {lemonade("Hold Up", LEMONADE_CLEAN, date), lemonade("Sorry", LEMONADE_CLEAN)};
        assert(matched(apple_catalog::select(LEMONADE, earlier, 2), 0));
        const Candidate neither[] = {lemonade("Hold Up", LEMONADE_CLEAN, date),
                                     lemonade("Sorry", LEMONADE_CLEAN, date)};
        assert(matched(apple_catalog::select(LEMONADE, neither, 2), 0));
        // Beside another collection it cannot show that the two are one album.
        const Candidate second[] = {lemonade("Hold Up", LEMONADE_CLEAN),
                                    lemonade("Hold Up", LEMONADE_EXPLICIT, date)};
        assert(refused(apple_catalog::select(LEMONADE, second, 2), Outcome::Ambiguous));
        const Candidate first[] = {lemonade("Hold Up", LEMONADE_CLEAN, date),
                                   lemonade("Hold Up", LEMONADE_EXPLICIT)};
        assert(refused(apple_catalog::select(LEMONADE, first, 2), Outcome::Ambiguous));
        // The first result's own date is the only yardstick: a dated track of
        // its collection does not lend it a year.
        const Candidate lent[] = {lemonade("Hold Up", LEMONADE_CLEAN, date), lemonade("Sorry", LEMONADE_CLEAN),
                                  lemonade("Hold Up", LEMONADE_EXPLICIT)};
        assert(refused(apple_catalog::select(LEMONADE, lent, 3), Outcome::Ambiguous));
        // Not even another such date agrees with it.
        const Candidate both[] = {lemonade("Hold Up", LEMONADE_CLEAN, date),
                                  lemonade("Hold Up", LEMONADE_EXPLICIT, date)};
        assert(refused(apple_catalog::select(LEMONADE, both, 2), Outcome::Ambiguous));
        // A dated twin does not vouch for a dateless track of its own collection.
        const Candidate third[] = {lemonade("Hold Up", LEMONADE_CLEAN), lemonade("Hold Up", LEMONADE_EXPLICIT),
                                   lemonade("Sorry", LEMONADE_EXPLICIT, date)};
        assert(refused(apple_catalog::select(LEMONADE, third, 3), Outcome::Ambiguous));
        // Another collection is held to the first result, never to the one before it.
        const Candidate between[] = {lemonade("Hold Up", LEMONADE_CLEAN), lemonade("Sorry", LEMONADE_CLEAN, date),
                                     lemonade("Hold Up", LEMONADE_EXPLICIT)};
        assert(matched(apple_catalog::select(LEMONADE, between, 3), 0));
        // The playing title still decides.
        assert(matched(apple_catalog::select({BEYONCE, "Lemonade", "Hold Up"}, both, 2), 0));
        assert(matched(apple_catalog::select({BEYONCE, "Lemonade", "Sorry"}, third, 3), 2));
    }
    // Only the first four characters are read, and all four must be digits.
    const Candidate years[] = {lemonade("Hold Up", LEMONADE_CLEAN, "2016"),
                               lemonade("Hold Up", LEMONADE_EXPLICIT, "2016-12-31T23:59:59Z"),
                               lemonade("Sorry", LEMONADE_EXPLICIT, "20160423")};
    assert(matched(apple_catalog::select(LEMONADE, years, 3), 0));
    const Candidate next_year[] = {lemonade("Hold Up", LEMONADE_CLEAN, "2016-12-31T23:59:59Z"),
                                   lemonade("Hold Up", LEMONADE_EXPLICIT, "2017-01-01T00:00:00Z")};
    assert(refused(apple_catalog::select(LEMONADE, next_year, 2), Outcome::Ambiguous));
}

static void one_collection_never_disagrees_with_itself() {
    // The catalog dates tracks, not albums: this collection replied with tracks
    // of 2000 and of 2020. A greatest-hits set or an album with singles from
    // the year before does the same. It is still one collection and one cover.
    const Query query = {"Deftones", WHITE_PONY, "Knife Prty (Purity Ring Remix)"};
    const Candidate original = {"Deftones", nullptr, WHITE_PONY, "Change (In the House of Flies)",
                                WHITE_PONY_ID, "2000-06-20T07:00:00Z", WHITE_PONY_ART};
    const Candidate remix = {"Deftones", nullptr, WHITE_PONY, "Feiticeira (Clams Casino Remix)",
                             WHITE_PONY_ID, "2020-12-11T08:00:00Z", WHITE_PONY_ART};
    Candidate page[] = {original, remix, remix};
    assert(matched(apple_catalog::select(query, page, 2), 0));
    assert(matched(apple_catalog::select(query, page + 1, 2), 0));
    const Candidate later_year_first[] = {remix, original};
    assert(matched(apple_catalog::select(query, later_year_first, 2), 0));
    // Any other collection is still held to the first result's year.
    page[2].collection_id = WHITE_PONY_ID + 1;
    assert(refused(apple_catalog::select(query, page, 3), Outcome::Ambiguous));
    page[2].release_date = "2000-06-20T07:00:00Z";
    assert(matched(apple_catalog::select(query, page, 3), 0));
    page[0] = remix;
    assert(refused(apple_catalog::select(query, page, 3), Outcome::Ambiguous));
    // As replied at ranks 1, 13 and 20 for the words "Queen Crazy Little Thing
    // Called Love Greatest Hits": three years, one collection. Whenever the
    // playing title cannot decide, the album's first result still stands in.
    const Candidate hits[] = {
        {"Queen", nullptr, "Greatest Hits", "Crazy Little Thing Called Love",
         QUEEN_HITS_ID, "1979-01-01T12:00:00Z", QUEEN_HITS_ART},
        {"Queen", nullptr, "Greatest Hits", "Somebody To Love",
         QUEEN_HITS_ID, "1976-11-12T12:00:00Z", QUEEN_HITS_ART},
        {"Queen", nullptr, "Greatest Hits", "We Are the Champions",
         QUEEN_HITS_ID, "1977-10-07T12:00:00Z", QUEEN_HITS_ART}
    };
    const char *undecided[] = {"Bohemian Rhapsody", "We Are the Champions (Live)", "", nullptr};
    for (const char *title : undecided)
        assert(matched(apple_catalog::select({"Queen", "Greatest Hits", title}, hits, 3), 0));
    assert(matched(apple_catalog::select({"Queen", "Greatest Hits", "We Are the Champions"}, hits, 3), 2));
    assert(matched(apple_catalog::select({"Queen", "Greatest Hits", "Bohemian Rhapsody"}, hits + 1, 2), 0));
}

static void each_disc_of_a_box_set_is_its_own_album() {
    // As replied at ranks 1 to 5 for the words "Guns N' Roses My Michelle
    // Appetite For Destruction": the album, then a box set. One collection id
    // there holds three album names, years and covers, so only the results
    // that carry the playing album's name are that album.
    const char *artist = "Guns N' Roses", *album = "Appetite For Destruction";
    const Candidate page[] = {
        {artist, nullptr, "Appetite For Destruction", "My Michelle",
         APPETITE_ID, "1987-07-21T12:00:00Z", APPETITE_ART},
        {artist, nullptr, "Appetite for Destruction", "My Michelle",
         APPETITE_BOX_ID, "1987-07-21T07:00:00Z", APPETITE_BOX_ART},
        {artist, nullptr, "1986 Sound City Session", "My Michelle (1986 Sound City Session)",
         APPETITE_BOX_ID, "2018-06-29T07:00:00Z", SOUND_CITY_ART},
        {artist, nullptr, "Appetite for Destruction", "Rocket Queen",
         APPETITE_BOX_ID, "1987-07-21T07:00:00Z", APPETITE_BOX_ART},
        {artist, nullptr, "B-Sides N' EPs", "Patience", APPETITE_BOX_ID, "1988-11-29T08:00:00Z", B_SIDES_ART}
    };
    assert(matched(apple_catalog::select({artist, album, "My Michelle"}, page, 5), 0));
    assert(matched(apple_catalog::select({artist, album, "Rocket Queen"}, page, 5), 3));
    // Another disc's track is not the playing title, and its year is not this album's.
    assert(matched(apple_catalog::select({artist, album, "Patience"}, page, 5), 0));
    assert(matched(apple_catalog::select({artist, album, "Patience"}, page + 1, 4), 0));
    assert(refused(apple_catalog::select({artist, album, "Patience"}, page + 4, 1), Outcome::NoMatch));
    // Asked for by its own name, a disc supplies its own cover.
    assert(matched(apple_catalog::select({artist, "1986 Sound City Session", "Shadow Of Your Love"}, page, 5), 2));
    assert(matched(apple_catalog::select({artist, "B-Sides N' EPs", "Patience"}, page, 5), 4));
}

static void ineligible_results_are_invisible() {
    // An eligible title match in another year would decide the page.
    const Candidate decider = lemonade("Love Drought", LEMONADE_EXPLICIT, "1999-01-01T08:00:00Z");
    Candidate page[] = {lemonade("Hold Up", LEMONADE_CLEAN), decider};
    assert(matched(apple_catalog::select(LEMONADE, page, 2), 1));
    assert(refused(apple_catalog::select({BEYONCE, "Lemonade", "Sorry"}, page, 2), Outcome::Ambiguous));
    // Made ineligible, it neither wins by title nor makes the page ambiguous,
    // and alone it is no match at all.
    Candidate broken[] = {decider, decider, decider, decider, decider, decider, decider, decider};
    broken[0].collection_id = 0;
    broken[1].artwork_url = nullptr;
    broken[2].artwork_url = "";
    broken[3].artwork_url = "https://example.com/image/thumb/Music/a.jpg/100x100bb.jpg";
    broken[4].album = nullptr;
    broken[5].album = "Lemonade (Deluxe)";
    broken[6].artist = nullptr;
    broken[7].artist = "Beyonce";
    for (const Candidate &item : broken) {
        page[1] = item;
        assert(matched(apple_catalog::select(LEMONADE, page, 2), 0));
        assert(matched(apple_catalog::select({BEYONCE, "Lemonade", "Sorry"}, page, 2), 0));
        assert(refused(apple_catalog::select(LEMONADE, &item, 1), Outcome::NoMatch));
    }
    assert(refused(apple_catalog::select(LEMONADE, broken, sizeof(broken) / sizeof(broken[0])),
                   Outcome::NoMatch));
    // A missing title or date leaves a result eligible: it is still the album.
    Candidate bare = lemonade(nullptr, LEMONADE_CLEAN, nullptr);
    assert(matched(apple_catalog::select(LEMONADE, &bare, 1), 0));
    // Both artwork sizes of the allowed form are eligible.
    bare.artwork_url = EXAMPLE_250;
    assert(matched(apple_catalog::select(LEMONADE, &bare, 1), 0));
}

static void bounds_and_unusable_queries() {
    const Candidate prince = track("Prince");
    assert(refused(apple_catalog::select(DIAMOND_EYES, nullptr, 1), Outcome::NoMatch));
    assert(refused(apple_catalog::select(DIAMOND_EYES, &prince, 0), Outcome::NoMatch));
    // A full page is read to its last result; a longer list is refused outright.
    Candidate page[apple_catalog::MAX_CANDIDATES + 1];
    for (Candidate &item : page) item = track("Royal");
    const int last = static_cast<int>(apple_catalog::MAX_CANDIDATES) - 1;
    page[last] = prince;
    assert(matched(apple_catalog::select(DIAMOND_EYES, page, apple_catalog::MAX_CANDIDATES), last));
    assert(refused(apple_catalog::select(DIAMOND_EYES, page, apple_catalog::MAX_CANDIDATES + 1),
                   Outcome::NoMatch));
    const char *generic[] = {nullptr, "", " ", "Various Artists", "VARIOUS  ARTISTS", "Various",
                             "Unknown Artist", "[unknown]", "\xC0\xAF"};
    for (const char *artist : generic) {
        Candidate same = track("Prince", artist);
        same.collection_artist = artist;
        assert(refused(apple_catalog::select({artist, "Diamond Eyes (Deluxe)", "Prince"}, &same, 1),
                       Outcome::NoMatch));
    }
    const char *no_album[] = {nullptr, "", " ", "\xE2\x80\x8B", "\xED\xA0\x80"};
    for (const char *album : no_album) {
        const Candidate same = track("Prince", "Deftones", album);
        assert(refused(apple_catalog::select({"Deftones", album, "Prince"}, &same, 1), Outcome::NoMatch));
    }
    // Names are never compared truncated.
    const std::string long_text(artwork_matching::MAX_INPUT_BYTES + 1, 'a');
    const Candidate long_artist = track("Prince", long_text.c_str());
    assert(refused(apple_catalog::select({long_text.c_str(), "Diamond Eyes (Deluxe)", "Prince"},
                                         &long_artist, 1), Outcome::NoMatch));
    const Candidate long_album = track("Prince", "Deftones", long_text.c_str());
    assert(refused(apple_catalog::select({"Deftones", long_text.c_str(), "Prince"}, &long_album, 1),
                   Outcome::NoMatch));
    // An unusable title is only a missing title: the album still stands, and
    // a result with the same unusable title is not a title match.
    const Candidate weezers[] = {weezer(long_text.c_str(), WEEZER_1994), weezer("\xC0\xAF", WEEZER_2026)};
    for (const char *title : {long_text.c_str(), "\xC0\xAF"}) {
        assert(matched(apple_catalog::select({"Deftones", "Diamond Eyes (Deluxe)", title}, &prince, 1), 0));
        assert(refused(apple_catalog::select({"Weezer", "Weezer", title}, weezers, 2), Outcome::Ambiguous));
    }
}

static void blank_names_are_no_names() {
    // Emptiness is judged once normalized, in the term and in the choice
    // alike: spaces and zero-width characters alone name nothing. Taken as
    // text instead, a blank album or title would equal a result's missing one.
    const char *blanks[] = {" ", "   ", "\xC2\xA0", "\xE2\x80\x8B", "\xE2\x81\xA0", "\xEF\xBB\xBF",
                            " \xE2\x80\x8B\xC2\xA0 "};
    const char *missing[] = {nullptr, "", " ", "\xE2\x80\x8B"};
    std::string term;
    for (const char *blank : blanks) {
        // No album: nothing to search for, and no result is that album.
        for (Term order : {Term::ArtistTitleAlbum, Term::ArtistAlbum}) {
            term = "old";
            assert(!apple_catalog::search_term({"Deftones", blank, "Prince"}, order, term));
            assert(term.empty());
        }
        for (const char *album : missing) {
            const Candidate nameless = track("Prince", "Deftones", album);
            assert(refused(apple_catalog::select({"Deftones", blank, "Prince"}, &nameless, 1), Outcome::NoMatch));
        }
        // No title: only the titled term is refused, and a result without a
        // title is not the playing track.
        term = "old";
        assert(!apple_catalog::search_term({"Deftones", "Diamond Eyes (Deluxe)", blank},
                                           Term::ArtistTitleAlbum, term));
        assert(term.empty());
        assert(apple_catalog::search_term({"Deftones", "Diamond Eyes (Deluxe)", blank}, Term::ArtistAlbum, term));
        assert(term == "Deftones Diamond Eyes (Deluxe)");
        for (const char *title : missing) {
            const Candidate weezers[] = {weezer("Buddy Holly", WEEZER_1994), weezer(title, WEEZER_2026)};
            assert(refused(apple_catalog::select({"Weezer", "Weezer", blank}, weezers, 2), Outcome::Ambiguous));
        }
    }
}

static void artwork_urls_are_exact() {
    assert(apple_catalog::valid_artwork_url(EXAMPLE_100));
    assert(apple_catalog::valid_artwork_url(EXAMPLE_250));
    for (const char *url : {DIAMOND_EYES_ART, LEMONADE_CLEAN_ART, LEMONADE_EXPLICIT_ART, WEEZER_1994_ART,
                            WEEZER_2026_ART, WHITE_PONY_ART, GUARDIANS_ART, RANDOM_ACCESS_ART, CHEVELLE_ART})
        assert(apple_catalog::valid_artwork_url(url));
    const std::string thumb = "https://is1-ssl.mzstatic.com/image/thumb/";
    for (const char *path : {"a/100x100bb.jpg", "a/250x250bb.jpg", "A.b_c-d/0/e.rgb.jpg/250x250bb.jpg",
                             ".hidden/a./100x100bb.jpg", "600x600bb.jpg/100x100bb.jpg",
                             "Features115/v4/f0/31/b2/f031b2b2-bcf0-6102-426f-e0b2c7437415/dj.vrgpwamf.jpg"
                             "/100x100bb.jpg"})
        assert(apple_catalog::valid_artwork_url((thumb + path).c_str()));
    std::string shard = EXAMPLE_100;
    for (char digit = '1'; digit <= '5'; ++digit) {
        shard[10] = digit;
        assert(apple_catalog::valid_artwork_url(shard.c_str()));
    }
    for (char other : {'0', '6', '9', 'a', 'S', '-', '.'}) {
        shard[10] = other;
        assert(!apple_catalog::valid_artwork_url(shard.c_str()));
    }
    assert(!apple_catalog::valid_artwork_url(nullptr));
    assert(!apple_catalog::valid_artwork_url(""));
    assert(!apple_catalog::valid_artwork_url(thumb.c_str()));
    const char *bad[] = {
        // Scheme, credentials, port and host look-alikes.
        "http://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "HTTPS://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https:/is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "//is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        " https://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com.evil.example/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com@evil.example/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://user@is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://user:secret@is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com:443/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com./image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://IS1-SSL.MZSTATIC.COM/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.net/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is10-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://a1.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://evil.example/is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://evil.example/?https://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
        // Other trees of the image host.
        "https://is1-ssl.mzstatic.com/image/pf/us/r30/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com/image/Thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com/image/thumbs/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com//image/thumb/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com/Music/a.jpg/100x100bb.jpg",
        "https://is1-ssl.mzstatic.com/100x100bb.jpg"
    };
    for (const char *url : bad) {
        assert(!apple_catalog::valid_artwork_url(url));
        const Candidate candidate = track("Prince", "Deftones", "Diamond Eyes (Deluxe)", url);
        assert(refused(apple_catalog::select(DIAMOND_EYES, &candidate, 1), Outcome::NoMatch));
    }
    const char *bad_paths[] = {
        // No path, or a path that is not plain segments.
        "100x100bb.jpg", "/100x100bb.jpg", "/Music/a.jpg/100x100bb.jpg", "Music/a.jpg//100x100bb.jpg",
        "Music//a.jpg/100x100bb.jpg", "Music/../a.jpg/100x100bb.jpg", "../a.jpg/100x100bb.jpg",
        "Music/a.jpg/../100x100bb.jpg", "../../search/100x100bb.jpg", "Music/a..jpg/100x100bb.jpg",
        "../100x100bb.jpg", "Music/.../100x100bb.jpg",
        // Escapes, queries, fragments and every other character.
        "Music/a%2Fb.jpg/100x100bb.jpg", "Music/%2e%2e/a.jpg/100x100bb.jpg", "Music/a.jpg%00/100x100bb.jpg",
        "Music/a.jpg?x=1/100x100bb.jpg", "Music/a.jpg#x/100x100bb.jpg", "Music/a b.jpg/100x100bb.jpg",
        "Music\\a.jpg/100x100bb.jpg", "Music/a@b.jpg/100x100bb.jpg", "Music/a:b.jpg/100x100bb.jpg",
        "Music/a+b.jpg/100x100bb.jpg", "Music/a,b.jpg/100x100bb.jpg", "Music/a~b.jpg/100x100bb.jpg",
        "Music/a;b.jpg/100x100bb.jpg", "Music/a=b.jpg/100x100bb.jpg", "Music/a&b.jpg/100x100bb.jpg",
        "Music/a\nb.jpg/100x100bb.jpg", "Music/a\x7F.jpg/100x100bb.jpg", "Music/\xC3\xA9.jpg/100x100bb.jpg",
        // Other sizes and suffixes, or anything after the suffix.
        "Music/a.jpg/100x100bb.png", "Music/a.jpg/100x100cc.jpg", "Music/a.jpg/250x250bb-80.jpg",
        "Music/a.jpg/100x100bb-80.jpg", "Music/a.jpg/600x600bb.jpg", "Music/a.jpg/1000x1000bb.jpg",
        "Music/a.jpg/1100x100bb.jpg", "Music/a.jpg/100x250bb.jpg", "Music/a.jpg/250x100bb.jpg",
        "Music/a.jpg/100x100.jpg", "Music/a.jpg/100x100bb.jpeg", "Music/a.jpg/100x100bb.webp",
        "Music/a.jpg/100x100BB.jpg", "Music/a.jpg/100X100bb.jpg", "Music/a.jpg/100x100bb.JPG",
        "Music/a.jpg/100x100bb.jpg/", "Music/a.jpg/100x100bb.jpg?x=1", "Music/a.jpg/100x100bb.jpg#f",
        "Music/a.jpg/100x100bb.jpg%00", "Music/a.jpg/100x100bb.jpg\n", "Music/a.jpg/100x100bb.jpg ",
        "Music/a.jpg/", "Music/a.jpg", ""
    };
    for (const char *path : bad_paths) {
        const std::string url = thumb + path;
        assert(!apple_catalog::valid_artwork_url(url.c_str()));
        const Candidate candidate = track("Prince", "Deftones", "Diamond Eyes (Deluxe)", url.c_str());
        assert(refused(apple_catalog::select(DIAMOND_EYES, &candidate, 1), Outcome::NoMatch));
    }
    std::string longest = thumb + std::string(apple_catalog::MAX_ARTWORK_URL_BYTES - thumb.size() - 14, 'a') +
                          "/100x100bb.jpg";
    assert(longest.size() == apple_catalog::MAX_ARTWORK_URL_BYTES);
    assert(apple_catalog::valid_artwork_url(longest.c_str()));
    // A longer address is never read as its first 512 bytes, allowed or not.
    assert(!apple_catalog::valid_artwork_url((longest + "g").c_str()));
    assert(!apple_catalog::valid_artwork_url((longest + "/100x100bb.jpg").c_str()));
    assert(!apple_catalog::valid_artwork_url((longest + std::string(4096, 'a')).c_str()));
    longest.insert(thumb.size(), "a");
    assert(!apple_catalog::valid_artwork_url(longest.c_str()));
}

static void artwork_is_resized_only_from_the_returned_form() {
    std::string image = "old";
    assert(apple_catalog::sized_artwork_url(EXAMPLE_100, image));
    assert(image == EXAMPLE_250 && apple_catalog::valid_artwork_url(image.c_str()));
    // Already sized, or not an allowed address at all: nothing is produced.
    const char *refusals[] = {nullptr, "", "g", "100x100bb.jpg", "/100x100bb.jpg", EXAMPLE_250,
                              "https://is1-ssl.mzstatic.com/image/thumb//100x100bb.jpg",
                              "http://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                              "https://example.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                              "https://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/600x600bb.jpg",
                              "https://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg?x=1",
                              "https://is1-ssl.mzstatic.com/image/thumb/Music/../a.jpg/100x100bb.jpg"};
    for (const char *url : refusals) {
        image = "old";
        assert(!apple_catalog::sized_artwork_url(url, image));
        assert(image.empty());
    }
    // Only the final segment changes, whatever the path resembles.
    assert(apple_catalog::sized_artwork_url(
        "https://is5-ssl.mzstatic.com/image/thumb/100x100bb.jpg/100x100bb.jpg/100x100bb.jpg", image));
    assert(image == "https://is5-ssl.mzstatic.com/image/thumb/100x100bb.jpg/100x100bb.jpg/250x250bb.jpg");
    const std::string thumb = "https://is1-ssl.mzstatic.com/image/thumb/";
    const std::string longest = thumb + std::string(apple_catalog::MAX_ARTWORK_URL_BYTES - thumb.size() - 14, 'a');
    assert(apple_catalog::sized_artwork_url((longest + "/100x100bb.jpg").c_str(), image));
    assert(image == longest + "/250x250bb.jpg" && image.size() == apple_catalog::MAX_ARTWORK_URL_BYTES);
    assert(!apple_catalog::sized_artwork_url((longest + "a/100x100bb.jpg").c_str(), image));
    assert(image.empty());
    // The output may be the very string that holds the returned address.
    std::string shared = EXAMPLE_100;
    assert(apple_catalog::sized_artwork_url(shared.c_str(), shared));
    assert(shared == EXAMPLE_250);
    assert(!apple_catalog::sized_artwork_url(shared.c_str(), shared));
    assert(shared.empty());
}

static void search_urls_are_exact() {
    const std::string endpoint = "https://itunes.apple.com/search?";
    assert(apple_catalog::valid_search_url(
        "https://itunes.apple.com/search?media=music&entity=song&country=US&limit=25"
        "&term=Deftones%20Prince%20Diamond%20Eyes%20%28Deluxe%29"));
    assert(apple_catalog::valid_search_url((endpoint + "term=AZaz09-_.~%C3%B7&x=y").c_str()));
    // The endpoint alone is well-formed; which parameters follow is the caller's concern.
    assert(apple_catalog::valid_search_url(endpoint.c_str()));
    assert(!apple_catalog::valid_search_url(nullptr));
    assert(!apple_catalog::valid_search_url(""));
    for (const char *url : {
            "http://itunes.apple.com/search?term=a", "HTTPS://itunes.apple.com/search?term=a",
            "https://ITUNES.APPLE.COM/search?term=a", "https://itunes.apple.com/Search?term=a",
            "https://itunes.apple.com/search", "https://itunes.apple.com/search/?term=a",
            "https://itunes.apple.com/search#term=a", "https://itunes.apple.com/lookup?id=1099846321",
            "https://itunes.apple.com//search?term=a", "https://itunes.apple.com./search?term=a",
            "https://itunes.apple.com:443/search?term=a", "https://user@itunes.apple.com/search?term=a",
            "https://itunes.apple.com@evil.example/search?term=a",
            "https://itunes.apple.com.evil.example/search?term=a", "https://music.apple.com/search?term=a",
            "https://evil.example/https://itunes.apple.com/search?term=a",
            " https://itunes.apple.com/search?term=a", "itunes.apple.com/search?term=a"})
        assert(!apple_catalog::valid_search_url(url));
    // After the endpoint: unreserved characters, '%', '=' and '&' only.
    for (const char *text : {" ", "+", "#", "?", "/", "\\", "\"", "'", "(", ")", ",", ":", ";", "@", "!",
                             "$", "*", "<", ">", "[", "]", "{", "}", "|", "^", "`", "\n", "\r", "\t",
                             "\x7F", "\xC3\xA9"}) {
        assert(!apple_catalog::valid_search_url((endpoint + "term=a" + text).c_str()));
        assert(!apple_catalog::valid_search_url((endpoint + text + "term=a").c_str()));
        assert(!apple_catalog::valid_search_url((endpoint + "term=a" + text + "b&limit=25").c_str()));
    }
    std::string longest = endpoint + "term=" +
                          std::string(apple_catalog::MAX_SEARCH_URL_BYTES - endpoint.size() - 5, 'a');
    assert(longest.size() == 1536 && apple_catalog::valid_search_url(longest.c_str()));
    longest += 'a';
    assert(!apple_catalog::valid_search_url(longest.c_str()));
    longest += std::string(4096, 'a');
    assert(!apple_catalog::valid_search_url(longest.c_str()));
}

// As the panel's url_encode does: unreserved characters stay, any other byte is %XX.
static std::string encoded(const std::string &text) {
    const char hex[] = "0123456789ABCDEF";
    std::string out;
    for (size_t i = 0; i < text.size(); ++i) {
        const unsigned char c = static_cast<unsigned char>(text[i]);
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
            c == '-' || c == '_' || c == '.' || c == '~') out += static_cast<char>(c);
        else { out += '%'; out += hex[c >> 4]; out += hex[c & 15]; }
    }
    return out;
}

static void every_accepted_term_fits_a_search_url() {
    // The request the catalog measurement sent; the term is its last parameter.
    const std::string request =
        "https://itunes.apple.com/search?media=music&entity=song&country=US&limit=25&term=";
    std::string term;
    assert(apple_catalog::search_term(DIAMOND_EYES, Term::ArtistTitleAlbum, term));
    assert(request + encoded(term) ==
           "https://itunes.apple.com/search?media=music&entity=song&country=US&limit=25"
           "&term=Deftones%20Prince%20Diamond%20Eyes%20%28Deluxe%29");
    assert(apple_catalog::valid_search_url((request + encoded(term)).c_str()));
    // The words themselves are not a URL: they are refused until encoded.
    assert(!apple_catalog::valid_search_url((request + term).c_str()));
    // The longest term with every byte escaped is the longest request there can be.
    std::string album = "!";
    while (album.size() < apple_catalog::MAX_TERM_BYTES - 3) album += "\xC3\xA9";
    assert(apple_catalog::search_term({"\xC3\xA9", album.c_str(), nullptr}, Term::ArtistAlbum, term));
    assert(term.size() == apple_catalog::MAX_TERM_BYTES);
    const std::string longest = request + encoded(term);
    assert(longest.size() == request.size() + 3 * apple_catalog::MAX_TERM_BYTES);
    assert(longest.size() <= apple_catalog::MAX_SEARCH_URL_BYTES);
    assert(apple_catalog::valid_search_url(longest.c_str()));
}

static void source_ids_are_canonical() {
    for (const char *id : {"apple:1", "apple:9", "apple:10", "apple:1099846321", "apple:6772364953",
                           "apple:18446744073709551615", "apple:99999999999999999999"})
        assert(apple_catalog::valid_source_id(id));
    assert(!apple_catalog::valid_source_id(nullptr));
    for (const char *id : {
            "", "apple", "apple:", "apple:0", "apple:01", "apple:00", "apple:0123",
            "apple:184467440737095516150", "apple:100000000000000000000",
            "apple:1099846321 ", "apple:1099846321\n", "apple:1099846321x", "apple:1099846321:1",
            "apple:1099846321/", "apple:10998 46321", "apple:1,099", "apple:1.0", "apple:1e3",
            "apple:-1", "apple:+1", "apple: 1", "apple:x", "apple:0x10", "apple::1",
            "Apple:1099846321", "APPLE:1099846321", " apple:1099846321", "apple;1099846321",
            "apple1099846321", "apples:1099846321", "itunes:1099846321", "deezer:1099846321", "1099846321",
            "a1234567-1234-1234-1234-123456789abc"})
        assert(!apple_catalog::valid_source_id(id));
    char id[37];
    const struct { uint64_t collection; const char *text; } cases[] = {
        {1, "apple:1"}, {1099846321, "apple:1099846321"}, {6772364953, "apple:6772364953"},
        {10000000000000000000u, "apple:10000000000000000000"},
        {UINT64_MAX, "apple:18446744073709551615"}
    };
    for (const auto &item : cases) {
        memset(id, 'x', sizeof(id));
        assert(apple_catalog::source_id(item.collection, id));
        assert(std::string(id) == item.text);
        assert(apple_catalog::valid_source_id(id));
        // One identity can never pass as the other.
        assert(!artwork_matching::valid_mbid(id));
    }
    memset(id, 'x', sizeof(id));
    assert(!apple_catalog::source_id(0, id));
    assert(id[0] == '\0' && !apple_catalog::valid_source_id(id));
    assert(!apple_catalog::source_id(1099846321, nullptr));
}

int main() {
    limits_are_the_contract_ones();
    real_catalog_row_supplies_the_cover();
    search_terms_keep_the_original_words_in_order();
    search_terms_refuse_unusable_text();
    search_terms_are_bounded();
    artist_and_album_are_exact();
    spelling_noise_still_matches();
    only_a_remaster_label_is_looked_past();
    compilations_match_through_either_artist();
    first_title_match_wins_in_rank_order();
    same_named_albums_need_the_title_or_one_year();
    without_a_stand_in_only_the_title_decides();
    a_namesake_is_another_album_of_the_name();
    a_list_of_albums_is_judged_like_a_page_of_songs();
    a_date_without_a_year_proves_nothing();
    one_collection_never_disagrees_with_itself();
    each_disc_of_a_box_set_is_its_own_album();
    ineligible_results_are_invisible();
    bounds_and_unusable_queries();
    blank_names_are_no_names();
    artwork_urls_are_exact();
    artwork_is_resized_only_from_the_returned_form();
    search_urls_are_exact();
    every_accepted_term_fits_a_search_url();
    source_ids_are_canonical();
    std::cout << "apple catalog checks passed\n";
}
