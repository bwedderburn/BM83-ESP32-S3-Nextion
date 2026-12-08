"""Replay the CrowPanel artwork lookup, cut from artwork.cpp, on scripted replies.

Needs a native compiler and the ArduinoJson 7.4.3 headers PlatformIO fetched
for the panel (or ARDUINOJSON_ROOT pointing at that dependency). Skips without
them. No network: every reply a job receives is written here.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess  # nosec B404 - fixed local regression compiler harness
from urllib.parse import quote, unquote

import pytest

ROOT = Path(__file__).resolve().parents[1]
REMOTE = ROOT / "firmware/crowpanel-remote"
ARDUINOJSON_VERSION = "7.4.3"
SECTIONS = {
    "build": ("#ifndef ARTWORK_APPLE_CATALOG", "namespace {"),
    "constants": ("constexpr size_t TEXT_MAX", "QueueHandle_t jobs"),
    "client": ("class TimeCheckedClient", "void publish("),
    "card": ("String path_for(", "struct JpegSource {"),
    "cached": ("bool cached(", "String request_host("),
    "network": ("String request_host(", "ArtworkResult process("),
    "process": ("ArtworkResult process(", "void worker("),
}
MUSICBRAINZ = "https://musicbrainz.org/ws/2/"
APPLE = "https://itunes.apple.com/search?"


def declared_agent(name):
    """The client name the firmware source declares. A project made from the template has its own."""
    source = (REMOTE / "src/artwork.cpp").read_text()
    return re.search(r'^const char %s\[\] =\s*"([^"]+)";$' % name, source, re.M).group(1)


FULL_AGENT, SHORT_AGENT = declared_agent("USER_AGENT"), declared_agent("APPLE_USER_AGENT")


# A frame header is all the stand-in decoder reads: 8-bit, three components.
def jpeg(width=250, height=250, frame=0xC0):
    return (bytes([0xFF, 0xD8, 0xFF, frame, 0x00, 0x11, 0x08, height >> 8, height & 255, width >> 8, width & 255,
                   0x03, 0x01, 0x22, 0x00, 0x02, 0x11, 0x01, 0x03, 0x11, 0x01]) + b"\xFF\xD9")


def arduinojson_include():
    root = os.environ.get("ARDUINOJSON_ROOT")
    root = Path(root) if root else REMOTE / ".pio/libdeps/crowpanel_esp32s3_7in/ArduinoJson"
    include = root / "src"
    version = include / "ArduinoJson/version.hpp"
    if not (include / "ArduinoJson.h").is_file() or not version.is_file():
        return None
    found = re.search(r'^#define ARDUINOJSON_VERSION "([^"]+)"', version.read_text(), re.M)
    return include if found and found.group(1) == ARDUINOJSON_VERSION else None


def build(work, mode=None):
    """Compile the replay program into 'work'. mode None keeps the source's default catalogs."""
    compiler = shutil.which("clang++") or shutil.which("g++")
    include = arduinojson_include()
    if compiler is None or include is None:
        return None
    source = (REMOTE / "src/artwork.cpp").read_text()
    for name, (start, end) in SECTIONS.items():
        begin = source.index(start)
        (work / ("artwork_lookup_%s.inc" % name)).write_text(source[begin:source.index(end, begin)])
    binary = work / "artwork_lookup_replay"
    command = [compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-Wno-unused-const-variable",
               "-I" + str(include), "-I" + str(REMOTE / "include"), "-I" + str(work),
               str(ROOT / "tests/crowpanel_host/artwork_lookup_replay.cpp"), "-o", str(binary)]
    if mode is not None:
        command.insert(1, "-DARTWORK_APPLE_CATALOG=%d" % mode)
    if os.environ.get("RUN_ARTWORK_SANITIZERS") == "1":
        # Without the second flag an undefined-behaviour report is printed and the run still passes.
        command[1:1] = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer"]
    built = subprocess.run(command, capture_output=True, text=True)  # nosec B603 - fixed argv, no shell
    assert built.returncode == 0, built.stdout + built.stderr
    return binary


class Replies:
    """The exchanges one run may use, written as the replay program's index."""

    def __init__(self, directory):
        self.directory = directory
        self.lines = []

    def add(self, url, body=None, status=200, kind="application/json", retry_after=None, location=None,
            elapsed=300, flags=None):
        name = "-"
        if body is not None:
            name = "body%03d" % len(self.lines)
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            (self.directory / name).write_bytes(data)
        self.lines.append("\t".join([str(status), str(elapsed), flags or "-", kind if body is not None else "-",
                                     retry_after or "-", location or "-", name, url]))
        return self

    def index(self):
        path = self.directory / "index.tsv"
        path.write_text("\n".join(self.lines) + "\n")
        return path


class Outcome:
    def __init__(self, output):
        self.requests, self.logs, self.results, self.missing, self.filings = [], [], [], [], []
        for line in output.splitlines():
            part = line.split("\t")
            if part[0] == "REQUEST":
                self.requests.append({"at": int(part[2]), "status": int(part[3]), "trust": part[4],
                                      "agent": part[5], "url": part[6]})
            elif part[0] == "LOG":
                self.logs.append(part[2])
            elif part[0] == "MISSING":
                self.missing.append(part[1])
            elif part[0] == "RESULT":
                self.results.append(dict(item.split("=", 1) for item in part[1:]))
                self.filings.append(None)
            elif part[0] == "FILED":
                # What the job did about the card after its result: the requests that took, and
                # the firmware's own line about the write. A job replaced meanwhile logs no such line.
                filing = dict(item.split("=", 1) for item in part[1:])
                if self.logs and self.logs[-1].startswith("[artwork-cache] "):
                    filing.update(item.split("=", 1) for item in self.logs[-1].split()[1:])
                self.filings[-1] = filing
        self.result = self.results[-1] if self.results else None
        self.filing = self.filings[-1] if self.filings else None

    def hosts(self):
        return [request["url"].split("/")[2] for request in self.requests]


def replay(binary, replies, artist, album, title, *more):
    command = [str(binary), "--index", str(replies.index()), "--artist", artist, "--album", album,
               "--title", title] + list(more)
    if "--run" not in more:
        command.append("--run")
    ran = subprocess.run(command, capture_output=True, text=True)  # nosec B603 - just-built local binary
    assert ran.returncode == 0, ran.stdout + ran.stderr
    outcome = Outcome(ran.stdout)
    # A request no reply was written for fails like a dead link, which could
    # make a test pass for the wrong reason. Every exchange must be scripted.
    assert not outcome.missing, outcome.missing
    return outcome


@pytest.fixture(scope="module")
def binaries(tmp_path_factory):
    built = {}
    for mode in (0, 1, 2):
        work = tmp_path_factory.mktemp("lookup%d" % mode)
        built[mode] = build(work, mode)
        if built[mode] is None:
            pytest.skip("needs a C++ compiler and ArduinoJson %s headers" % ARDUINOJSON_VERSION)
    return built


# ---- Scripted catalogs -------------------------------------------------------
ARTIST, ALBUM, TITLE = "Deftones", "Diamond Eyes (Deluxe)", "Sextape"
ARTIST_ID = "7527f6c2-d762-4b88-b5e2-9244f1e34c46"
ALBUM_GROUP = "f21cec66-4e3a-42fc-b7e4-59b17bed0cca"
SINGLE_GROUP = "0c3f3a0e-7c1c-4b5e-9d3c-2f1f1a5b7c11"
COLLECTION = 1099846321
ART = "Music124/v4/cd/bd/cb/cdbdcbfd-0b6e-93ff-61f7-04c9d5da7368/093624919759.jpg"
APPLE_ANY, APPLE_IMAGES = APPLE + "*", "https://is1-ssl.mzstatic.com/*"
GROUPS_ANY = MUSICBRAINZ + "release-group/*"
ARCHIVE_ANY = "https://coverartarchive.org/*"
APPLE_JSON = "text/javascript; charset=utf-8"  # As the catalog labels it.
# Seconds a miss is kept: a day when every catalog answered, about a track when one was being left alone.
DAY_MISS, BRIEF_MISS = "86400", "300"


def group(mbid, title, artist=ARTIST, score=100, primary="Album", secondary=(), aliases=()):
    item = {"id": mbid, "type-id": "f529b476-6e62-324f-b0aa-1f3e33d313fc", "score": score, "count": 3,
            "title": title, "first-release-date": "2010-05-04", "primary-type": primary,
            "artist-credit": [{"name": artist, "artist": {
                "id": ARTIST_ID, "name": artist, "sort-name": artist,
                "aliases": [{"sort-name": alias, "name": alias, "locale": None, "type": "Artist name",
                             "primary": None, "begin-date": None, "end-date": None} for alias in aliases]}}],
            "releases": [{"id": mbid, "status-id": "4e304316-386d-3409-af2e-78857eec5cfe", "title": title,
                          "status": "Official"}],
            "tags": [{"count": 2, "name": "alternative metal"}]}
    if secondary:
        item["secondary-types"] = list(secondary)
    return item


def groups(*items, count=None):
    return {"created": "2026-12-07T00:00:00.000Z", "count": len(items) if count is None else count,
            "offset": 0, "release-groups": list(items)}


def song(album=ALBUM, title=TITLE, artist=ARTIST, collection=COLLECTION, year="2010", art=ART):
    return {"wrapperType": "track", "kind": "song", "artistId": 1092903, "collectionId": collection,
            "trackId": collection + 7, "artistName": artist, "collectionName": album, "trackName": title,
            "collectionCensoredName": album, "trackCensoredName": title,
            "artworkUrl30": "https://is1-ssl.mzstatic.com/image/thumb/%s/30x30bb.jpg" % art,
            "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/%s/100x100bb.jpg" % art,
            "releaseDate": "%s-05-04T07:00:00Z" % year, "country": "USA", "primaryGenreName": "Rock",
            "isStreamable": True}


def songs(*items):
    return {"resultCount": len(items), "results": list(items)}


def album_row(album=ALBUM, artist=ARTIST, collection=COLLECTION, year="2010", art=ART):
    """A row of the catalog's album list: the album itself, which names no track."""
    return {"wrapperType": "collection", "collectionType": "Album", "artistId": 1092903,
            "collectionId": collection, "artistName": artist, "collectionName": album,
            "collectionCensoredName": album,
            "artworkUrl60": "https://is1-ssl.mzstatic.com/image/thumb/%s/60x60bb.jpg" % art,
            "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/%s/100x100bb.jpg" % art,
            "trackCount": 14, "releaseDate": "%s-05-04T07:00:00Z" % year, "country": "USA",
            "primaryGenreName": "Rock"}


albums = songs  # A page of the album list has the same envelope as a page of songs.


def search(words, entity="song"):
    """The catalog request the panel makes for these words."""
    return APPLE + "media=music&entity=%s&country=US&limit=25&term=%s" % (entity, quote(words, safe=""))


def cover_archive(replies, mbid=ALBUM_GROUP):
    """The archive's real chain: its redirector, archive.org, then a storage node."""
    item = "mbid-8ffd66f0-03de-392e-9f9c-d197645aff53"
    replies.add("https://coverartarchive.org/release-group/%s/front-250" % mbid, status=307,
                location="https://archive.org/download/%s/%s-4766301624_thumb250.jpg" % (item, item))
    replies.add("https://archive.org/download/*", status=302,
                location="https://ia800100.us.archive.org/12/items/%s/%s-4766301624_thumb250.jpg" % (item, item))
    replies.add("https://ia800100.us.archive.org/*", jpeg(), kind="image/jpeg")
    return replies


def paced(outcome):
    """Every request outside Apple's hosts starts at least 1.1 s after the one before it."""
    starts = [request["at"] for request in outcome.requests
              if not request["url"].startswith((APPLE, "https://is"))]
    return all(later - earlier >= 1100 for earlier, later in zip(starts, starts[1:]))


def runs(outcome):
    """The hosts each job of one replay asked for its lookup, job by job."""
    hosts, at, split = outcome.hosts(), 0, []
    for result, filing in zip(outcome.results, outcome.filings):
        count = int(result["requests"])
        split.append(hosts[at:at + count])
        at += count + (int(filing["requests"]) if filing else 0)
    return split


def questions(outcome):
    """The requests each job of one replay made after its result, before filing it on the card."""
    at, split = 0, []
    for result, filing in zip(outcome.results, outcome.filings):
        at += int(result["requests"])
        count = int(filing["requests"]) if filing else 0
        split.append(outcome.requests[at:at + count])
        at += count
    return split


CONFIRM = "[artwork-fetch] catalog-confirm second-album="


def confirmed(outcome):
    """What each question came to, in order: no, yes or unknown."""
    return [text[len(CONFIRM):] for text in outcome.logs if text.startswith(CONFIRM)]


# ---- Apple's catalog first -----------------------------------------------------
def test_apple_names_the_edition_album_by_its_playing_title(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song("Diamond Eyes", collection=5), song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == "apple:%d" % COLLECTION
    assert outcome.result["store"] == "cover" and outcome.result["width"] == "250"
    assert outcome.result["keep_s"] == "0"
    assert outcome.hosts() == ["itunes.apple.com", "is1-ssl.mzstatic.com"]
    search, image = outcome.requests
    assert search["url"] == (APPLE + "media=music&entity=song&country=US&limit=25&term="
                             "Deftones%20Sextape%20Diamond%20Eyes%20%28Deluxe%29")
    assert image["url"] == "https://is1-ssl.mzstatic.com/image/thumb/%s/250x250bb.jpg" % ART
    # No contact address goes to Apple, and its hosts are not held to MusicBrainz's pace.
    assert search["agent"] == image["agent"] == SHORT_AGENT
    assert FULL_AGENT.startswith(SHORT_AGENT + " (https://") and not re.search(r"[(@: ]", SHORT_AGENT)
    assert image["at"] - search["at"] < 1100


def test_apple_album_words_serve_a_title_the_catalog_spells_differently(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song("Diamond Eyes", collection=5)), kind=APPLE_JSON)
    replies.add(APPLE_ANY, songs(song(title="Sextape (Album Version)")), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == "apple:%d" % COLLECTION
    assert outcome.hosts() == ["itunes.apple.com", "itunes.apple.com", "is1-ssl.mzstatic.com"]
    assert unquote(outcome.requests[1]["url"]).endswith("term=Deftones Diamond Eyes (Deluxe)")


def test_two_albums_of_one_name_and_no_title_to_decide_are_left_to_musicbrainz(binaries, tmp_path):
    replies = Replies(tmp_path)
    twins = songs(song(title="Other", year="2010"), song(title="Another", collection=77, year="2021"))
    replies.add(APPLE_ANY, twins, kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NoMatch" and outcome.result["store"] == "miss"
    assert "is1-ssl.mzstatic.com" not in outcome.hosts()


def test_after_two_albums_of_one_name_a_page_showing_one_of_them_cannot_stand_in(binaries, tmp_path):
    replies = Replies(tmp_path)
    twins = songs(song(title="Other", year="2010"), song(title="Another", collection=77, year="2021"))
    replies.add(APPLE_ANY, twins, kind=APPLE_JSON)
    # The album words bring back one of the two only. That is not the whole catalog.
    replies.add(APPLE_ANY, songs(song(title="Another", collection=77, year="2021"),
                                 song(title="A Third", collection=77, year="2021")), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NoMatch" and outcome.result["store"] == "miss"
    assert outcome.result["keep_s"] == DAY_MISS  # Every catalog answered.
    assert outcome.hosts() == ["itunes.apple.com", "itunes.apple.com", "musicbrainz.org", "musicbrainz.org"]
    assert [text for text in outcome.logs if "catalog-ambiguous" in text] == ["[artwork-fetch] catalog-ambiguous"]


def test_after_two_albums_of_one_name_the_playing_title_still_decides(binaries, tmp_path):
    replies = Replies(tmp_path)
    twins = songs(song(title="Other", year="2010"), song(title="Another", collection=77, year="2021"))
    replies.add(APPLE_ANY, twins, kind=APPLE_JSON)
    replies.add(APPLE_ANY, songs(song(title="Another", collection=77, year="2021"), song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == "apple:%d" % COLLECTION
    assert outcome.hosts() == ["itunes.apple.com", "itunes.apple.com", "is1-ssl.mzstatic.com"]


def test_one_album_on_the_first_page_may_stand_in_as_before(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song(title="Other"), song(title="Another")), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == "apple:%d" % COLLECTION
    assert outcome.hosts() == ["itunes.apple.com", "is1-ssl.mzstatic.com"]
    assert not [text for text in outcome.logs if "catalog-ambiguous" in text]


def test_musicbrainz_follows_when_apple_has_no_such_album(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups())  # The store's edition title is not MusicBrainz's.
    replies.add(GROUPS_ANY, groups(group(SINGLE_GROUP, "Diamond Eyes", primary="Single"),
                                   group(ALBUM_GROUP, "Diamond Eyes")))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    assert outcome.result["store"] == "cover"
    assert outcome.hosts() == ["itunes.apple.com", "itunes.apple.com", "musicbrainz.org", "musicbrainz.org",
                               "coverartarchive.org", "archive.org", "ia800100.us.archive.org"]
    strict, base = outcome.requests[2], outcome.requests[3]
    assert unquote(strict["url"]).endswith('query=releasegroup:"diamond eyes (deluxe)" AND artist:"Deftones"')
    assert unquote(base["url"]).endswith('query=releasegroup:"diamond eyes" AND artist:"Deftones"')
    assert strict["agent"] == FULL_AGENT
    assert any("metadata-fallback" in text for text in outcome.logs)
    # archive.org itself needs the pinned anchor; its storage nodes keep the bundle.
    assert [request["trust"] for request in outcome.requests[4:]] == ["bundle", "pem", "bundle"]
    assert paced(outcome)


def test_a_miss_in_every_catalog_is_remembered(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NoMatch" and outcome.result["store"] == "miss"
    assert outcome.hosts() == ["itunes.apple.com", "itunes.apple.com", "musicbrainz.org", "musicbrainz.org"]
    assert outcome.result["keep_s"] == DAY_MISS  # A day, when every catalog answered.


@pytest.mark.parametrize("status", [500, 404, -1])
def test_a_catalog_that_could_not_answer_is_never_a_remembered_miss(binaries, tmp_path, status):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, status=status)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    # The failed search is not repeated with other words, and MusicBrainz is still asked.
    assert outcome.hosts() == ["itunes.apple.com", "musicbrainz.org", "musicbrainz.org"]


def test_a_cover_from_musicbrainz_stands_even_when_apple_could_not_answer(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, status=500)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    assert outcome.result["store"] == "cover"


def test_an_image_the_panel_cannot_decode_falls_through_to_musicbrainz(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(frame=0xC2), kind="image/jpeg")  # Progressive.
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP

    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(frame=0xC2), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "InvalidImage" and outcome.result["store"] == "none"


def test_an_oversize_image_is_refused(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(width=600), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "InvalidImage" and outcome.result["store"] == "none"


# ---- Reply types, sizes and redirects -----------------------------------------
@pytest.mark.parametrize("kind", ["application/json", "text/html", "application/javascript"])
def test_only_apple_may_label_json_as_javascript(binaries, tmp_path, kind):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=kind)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups(), kind=APPLE_JSON)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    if kind == "application/json":
        assert outcome.result["status"] == "Ready"
        return
    # Neither Apple's mislabelled reply nor MusicBrainz's javascript one is parsed.
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert outcome.hosts() == ["itunes.apple.com", "musicbrainz.org"]


@pytest.mark.parametrize("flags", [None, "chunked"])
def test_an_oversize_catalog_reply_is_not_a_miss(binaries, tmp_path, flags):
    bulky = songs(*[song(title="Track %d %s" % (number, "x" * 4500)) for number in range(25)])
    assert len(json.dumps(bulky)) > 96 * 1024
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, bulky, kind=APPLE_JSON, flags=flags)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    # The reply was dropped for its size, not read: no album was taken from it.
    assert outcome.hosts() == ["itunes.apple.com", "musicbrainz.org", "musicbrainz.org"]


def test_a_reply_full_of_aliases_is_read_through_the_filter(binaries, tmp_path):
    aliases = ["%s alias %03d %s" % (ARTIST, number, "y" * 120) for number in range(60)]
    reply = groups(*[group(ALBUM_GROUP if number == 0 else "%08d-0000-4000-8000-000000000000" % number,
                           ALBUM if number == 0 else "Other %d" % number, aliases=aliases)
                     for number in range(8)])
    assert 48 * 1024 < len(json.dumps(reply)) < 256 * 1024  # Over the old whole-reply limit.
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, reply)
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP


def test_a_redirect_never_crosses_between_apple_and_the_other_hosts(binaries, tmp_path):
    elsewhere = "https://coverartarchive.org/release-group/%s/front-250" % ALBUM_GROUP
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, status=302, location=elsewhere)
    replies.add(GROUPS_ANY, groups())
    replies.add(ARCHIVE_ANY, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and "coverartarchive.org" not in outcome.hosts()

    for mode in (0, 2):  # Refused by the catalog rule, and by the host list of a build without Apple.
        replies = Replies(tmp_path)
        replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
        replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
        replies.add(ARCHIVE_ANY, status=307,
                    location="https://is1-ssl.mzstatic.com/image/thumb/%s/250x250bb.jpg" % ART)
        replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
        outcome = replay(binaries[mode], replies, ARTIST, ALBUM, TITLE)
        assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
        assert "is1-ssl.mzstatic.com" not in outcome.hosts()


def test_apple_images_may_move_between_their_own_hosts(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, status=301,
                location="https://is3-ssl.mzstatic.com/image/thumb/%s/250x250bb.jpg" % ART)
    replies.add("https://is3-ssl.mzstatic.com/*", jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready"
    assert outcome.hosts() == ["itunes.apple.com", "is1-ssl.mzstatic.com", "is3-ssl.mzstatic.com"]


# ---- MusicBrainz ---------------------------------------------------------------
def test_a_busy_musicbrainz_is_asked_again_within_the_job(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, status=503, retry_after="2")
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    first, second = outcome.requests[0], outcome.requests[1]
    assert first["url"] == second["url"] and first["status"] == 503
    assert second["at"] - first["at"] >= 300 + 2000  # Two seconds after the reply, as it asked.
    assert any("metadata-busy retry=1 wait_ms=2000" in text for text in outcome.logs)


def test_musicbrainz_busy_three_times_ends_the_job_without_a_miss(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, status=503, retry_after="1")
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert outcome.hosts() == ["musicbrainz.org"] * 3


def test_a_cut_short_page_decides_only_when_its_tail_is_below_the_floor(binaries, tmp_path):
    def page(tail):
        return groups(group(ALBUM_GROUP, ALBUM),
                      *[group("%08d-0000-4000-8000-000000000000" % number, "Unrelated %d" % number, score=tail)
                        for number in range(1, 8)], count=25)

    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, page(60))
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP

    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, page(100))  # An unseen result could be a second match.
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NoMatch" and outcome.hosts() == ["musicbrainz.org"]


MISSING_SCORE = object()


@pytest.mark.parametrize("tail, decides", [
    (60, True), ("60", True), (0, True), ("0", True), (94, True),
    (MISSING_SCORE, False), (None, False), ("", False), ("abc", False), ("6o", False), (250, False),
    (-1, False), ("00", False), (60.5, False), ([60], False), ({"value": 60}, False), (True, False),
])
def test_a_cut_short_page_whose_last_score_cannot_be_read_decides_nothing(binaries, tmp_path, tail, decides):
    others = [group("%08d-0000-4000-8000-000000000000" % number, "Unrelated %d" % number, score=94)
              for number in range(1, 8)]
    if tail is MISSING_SCORE:
        del others[-1]["score"]
    else:
        others[-1]["score"] = tail
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM), *others, count=25))
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    if decides:
        assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    else:
        # An unread score may hide a high one, and then an unseen result could be a second match.
        assert outcome.result["status"] == "NoMatch" and outcome.hosts() == ["musicbrainz.org"]


def test_an_album_and_its_single_of_one_name_resolve_to_the_album(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(group(SINGLE_GROUP, "Deftones", primary="Single"),
                                   group(ALBUM_GROUP, "Deftones")))
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, "Deftones", "Minerva")
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP


NO_TYPES = object()  # MusicBrainz leaves the list out when a group has no secondary type.
UNREADABLE_TYPES = ["Live", "", None, {}, {"0": "Live"}, 0, 1, True, False]


@pytest.mark.parametrize("types, kept", [(NO_TYPES, True), ([], True), (["Live"], True)] +
                         [(types, False) for types in UNREADABLE_TYPES])
def test_a_group_whose_types_cannot_be_read_is_passed_over(binaries, tmp_path, types, kept):
    item = group(ALBUM_GROUP, ALBUM)
    if types is not NO_TYPES:
        item["secondary-types"] = types
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(item))
    if kept:
        cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    if kept:
        # The full title stands for itself, whatever kind of album it is.
        assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    else:
        # It may be a live set, a remix album or a compilation: not read as a plain album.
        # The page had a result, so no looser search follows.
        assert outcome.result["status"] == "NoMatch" and outcome.hosts() == ["musicbrainz.org"]


def test_a_group_passed_over_leaves_the_others_to_decide(binaries, tmp_path):
    unreadable = group(SINGLE_GROUP, ALBUM)
    unreadable["secondary-types"] = "Live"
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(unreadable, group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP


RECORDING_ANY = MUSICBRAINZ + "recording/*"


def recording(types=NO_TYPES, mbid=ALBUM_GROUP, title=TITLE, album="Diamond Eyes", artist=ARTIST):
    """A recording search result: the song, and the release it is on with that release's group."""
    credit = [{"name": artist, "artist": {"id": ARTIST_ID, "name": artist, "sort-name": artist}}]
    release_group = {"id": mbid, "type-id": "f529b476-6e62-324f-b0aa-1f3e33d313fc", "primary-type": "Album"}
    if types is not NO_TYPES:
        release_group["secondary-types"] = types
    return {"id": "5b11f4ce-a62d-471e-81fc-a69a8278c7da", "score": 100, "title": title, "length": 241000,
            "artist-credit": credit,
            "releases": [{"id": "0f7a8c1e-2b3d-4e5f-8a9b-0c1d2e3f4a5b", "title": album, "status": "Official",
                          "artist-credit": credit, "release-group": release_group}]}


def recordings(*items):
    return {"created": "2026-12-07T00:00:00.000Z", "count": len(items), "offset": 0, "recordings": list(items)}


@pytest.mark.parametrize("types, kept", [(NO_TYPES, True), ([], True), (["Soundtrack"], True)] +
                         [(types, False) for types in UNREADABLE_TYPES])
def test_a_song_without_its_album_passes_over_a_group_whose_types_cannot_be_read(binaries, tmp_path,
                                                                                 types, kept):
    replies = Replies(tmp_path)
    replies.add(RECORDING_ANY, recordings(recording(types)))
    if kept:
        cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, "", TITLE)
    assert unquote(outcome.requests[0]["url"]).endswith('query=recording:"sextape" AND artist:"Deftones"')
    if kept:
        assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    else:
        assert outcome.result["status"] == "NoMatch" and outcome.hosts() == ["musicbrainz.org"]


def test_deezer_supplies_the_image_the_archive_lacks(binaries, tmp_path):
    cover = "https://cdn-images.dzcdn.net/images/cover/0123456789abcdef0123456789abcdef/250x250-000000-80-0-0.jpg"
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, "White Pony")))
    replies.add(ARCHIVE_ANY, status=404)
    replies.add("https://api.deezer.com/search/album?*", {"data": [{
        "id": 1234567, "title": "White Pony", "cover_medium": cover, "record_type": "album", "type": "album",
        "artist": {"id": 535, "name": ARTIST}}], "total": 1})
    replies.add(cover, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[0], replies, ARTIST, "White Pony", "Digital Bath")
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    assert outcome.hosts() == ["musicbrainz.org", "coverartarchive.org", "api.deezer.com", "cdn-images.dzcdn.net"]
    assert paced(outcome)


# ---- Which catalogs a build asks -----------------------------------------------
def test_a_build_without_apple_never_contacts_it(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NoMatch" and outcome.result["store"] == "miss"
    assert outcome.hosts() == ["musicbrainz.org", "musicbrainz.org"]
    assert outcome.result["keep_s"] == DAY_MISS


def test_apple_last_is_asked_only_after_musicbrainz_has_no_cover(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == "apple:%d" % COLLECTION
    assert outcome.hosts() == ["musicbrainz.org", "musicbrainz.org", "itunes.apple.com", "is1-ssl.mzstatic.com"]

    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    assert "itunes.apple.com" not in outcome.hosts()


def test_a_build_that_sets_nothing_leaves_apple_out(tmp_path_factory, tmp_path):
    """Asking Apple means accepting its terms of use. That is the builder's choice, so it is never the default."""
    source = (REMOTE / "src/artwork.cpp").read_text()
    default = re.search(r"^#ifndef ARTWORK_APPLE_CATALOG\n#define ARTWORK_APPLE_CATALOG (\d)\n#endif$", source, re.M)
    assert default and default.group(1) == "0"
    binary = build(tmp_path_factory.mktemp("lookup_default"))
    if binary is None:
        pytest.skip("needs a C++ compiler and ArduinoJson %s headers" % ARDUINOJSON_VERSION)
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binary, replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NoMatch" and outcome.result["keep_s"] == DAY_MISS
    assert outcome.hosts() == ["musicbrainz.org", "musicbrainz.org"]


# ---- Where a result is kept: for the album's name, or for one title of it ----------
# The playing title chooses a cover without a look at the rest of its page. A
# cover kept for the album's name is shown to every title of that name, so with
# a card in the panel asks Apple, once the cover is on screen, whether the
# artist has a second album of the name, and keeps the cover for the playing
# title alone unless the answer is no. These runs have a card (--card); in
# every run above there is none, and no such question is put.
SONGS_ANY, ALBUMS_ANY = APPLE + "media=music&entity=song*", APPLE + "media=music&entity=album*"
ALBUM_WORDS, TITLED_WORDS = "Deftones Diamond Eyes (Deluxe)", "Deftones Sextape Diamond Eyes (Deluxe)"
OTHER_TITLE = "Rocket Skates"
TWINS = songs(song(title="Other", year="2010"), song(title="Another", collection=77, year="2021"))


def test_a_cover_is_kept_for_the_album_once_apple_lists_no_second_album_of_the_name(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, albums(album_row(), album_row("Koi No Yokan", collection=9, year="2012")),
                kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--title", OTHER_TITLE, "--run")
    first, other = outcome.results
    # The cover is on screen after the two requests that found it. The question follows.
    assert first["status"] == "Ready" and first["store"] == "cover" and first["from_card"] == "0"
    assert runs(outcome)[0] == ["itunes.apple.com", "is1-ssl.mzstatic.com"]
    question, = questions(outcome)[0]
    assert question["url"] == search(ALBUM_WORDS, "album") and question["agent"] == SHORT_AGENT
    assert confirmed(outcome) == ["no"]
    filing = outcome.filings[0]
    assert filing["stored"] == "1" and filing["titled"] == "0" and filing["miss"] == "0"
    # Another title of the album is then served from the card.
    assert other["status"] == "Ready" and other["from_card"] == "1" and other["requests"] == "0"
    assert other["source"] == "apple:%d" % COLLECTION and other["width"] == "250"
    assert outcome.filings[1] is None and len(outcome.requests) == 3


KILLING_JOKE = "Killing Joke"
# The artist's albums of 1980 and of 2003 are both called "Killing Joke".
ALBUM_OF = {"Requiem": (1698411208, "1980", "Music116/v4/1a/2b/3c/1a2b3c4d-1980/0602455977281.jpg", 250),
            "Asteroid": (324126727, "2003", "Music124/v4/4d/5e/6f/4d5e6f7a-2003/0044006600421.jpg", 200)}


@pytest.mark.parametrize("order", [("Requiem", "Asteroid"), ("Asteroid", "Requiem")])
def test_two_albums_of_one_name_each_keep_their_own_cover(binaries, tmp_path, order):
    replies = Replies(tmp_path)
    for title, (collection, year, art, edge) in ALBUM_OF.items():
        page = songs(song(KILLING_JOKE, title, KILLING_JOKE, collection, year, art),
                     song(KILLING_JOKE, "Another Of Its Songs", KILLING_JOKE, collection, year, art))
        replies.add(search("%s %s %s" % (KILLING_JOKE, title, KILLING_JOKE)), page, kind=APPLE_JSON)
        replies.add("https://is1-ssl.mzstatic.com/image/thumb/%s/250x250bb.jpg" % art, jpeg(edge, edge),
                    kind="image/jpeg")
    # As the catalog lists them: the later album first, and another of the artist's albums after the two.
    listed = [album_row(KILLING_JOKE, KILLING_JOKE, *ALBUM_OF[title][:3]) for title in ("Asteroid", "Requiem")]
    replies.add(search("%s %s" % (KILLING_JOKE, KILLING_JOKE), "album"),
                albums(*listed, album_row("Night Time", KILLING_JOKE, 1698417124, "1985")), kind=APPLE_JSON)
    plays = []
    for title in order * 2:
        plays += ["--title", title, "--run"]
    outcome = replay(binaries[2], replies, KILLING_JOKE, KILLING_JOKE, "", "--card", *plays)
    for title, result in zip(order * 2, outcome.results):
        collection, _, _, edge = ALBUM_OF[title]
        assert result["status"] == "Ready" and result["source"] == "apple:%d" % collection
        assert result["width"] == str(edge)  # Its own image, not only its own name.
    # Each was looked up once and kept for its title. After that each is served from the card.
    assert [result["from_card"] for result in outcome.results] == ["0", "0", "1", "1"]
    assert confirmed(outcome) == ["yes", "yes"]
    assert [filing and (filing["stored"], filing["titled"]) for filing in outcome.filings] == [
        ("1", "1"), ("1", "1"), None, None]
    assert [len(asked) for asked in questions(outcome)] == [1, 1, 0, 0] and len(outcome.requests) == 6


@pytest.mark.parametrize("listed, answer, titled", [
    # An explicit and a clean edition are two collections of one year with one cover.
    (albums(album_row(collection=77), album_row()), "no", "0"),
    (albums(album_row(collection=77)), "no", "0"),
    # One album of the name, and neither the cover's own nor one of its year.
    (albums(album_row(collection=77, year="2021")), "yes", "1"),
    (albums(album_row(), album_row(collection=77, year="2021")), "yes", "1"),
])
def test_only_an_album_of_another_year_is_a_second_album(binaries, tmp_path, listed, answer, titled):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, listed, kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--title", OTHER_TITLE, "--run")
    assert confirmed(outcome)[0] == answer and outcome.filings[0]["titled"] == titled
    assert [len(asked) for asked in questions(outcome)] == [1, 0 if answer == "no" else 1]
    # Kept for the album, the cover serves the other title too. Kept for its title, it does not.
    assert outcome.results[1]["from_card"] == ("1" if answer == "no" else "0")


@pytest.mark.parametrize("silent", [albums(), albums(album_row("Koi No Yokan", collection=9, year="2012"))])
@pytest.mark.parametrize("page, answer, titled", [
    (songs(song(title="Other"), song(title="Another")), "no", "0"),
    (songs(song(title="Other"), song(title="Another", collection=77, year="2021")), "yes", "1"),
    (songs(song(title="Other", collection=77, year="2021")), "yes", "1"),
    (songs(), "unknown", "1"),
    (songs(song("Koi No Yokan", "Entombed", collection=9, year="2012")), "unknown", "1"),
])
def test_where_the_album_list_names_no_such_album_its_songs_decide(binaries, tmp_path, silent, page, answer, titled):
    """Apple's album list is silent for many albums that its song search finds."""
    replies = Replies(tmp_path)
    replies.add(search(TITLED_WORDS), songs(song()), kind=APPLE_JSON)
    replies.add(search(ALBUM_WORDS, "album"), silent, kind=APPLE_JSON)
    replies.add(search(ALBUM_WORDS), page, kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run")
    # The cover's own page was asked for with the title, so it cannot say what else has the name.
    assert [request["url"] for request in questions(outcome)[0]] == [search(ALBUM_WORDS, "album"), search(ALBUM_WORDS)]
    assert confirmed(outcome) == [answer]
    assert outcome.filing["titled"] == titled and outcome.filing["stored"] == "1"


def test_a_cover_taken_from_the_albums_own_songs_needs_no_second_look_at_them(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(search(TITLED_WORDS), songs(), kind=APPLE_JSON)
    replies.add(search(ALBUM_WORDS), songs(song(title="Sextape (Album Version)"), song(title="Other")),
                kind=APPLE_JSON)
    replies.add(search(ALBUM_WORDS, "album"), albums(), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run")
    assert outcome.result["status"] == "Ready" and outcome.result["requests"] == "3"
    # The album list is asked first all the same: it can name a second album that those songs do not show.
    assert [request["url"] for request in questions(outcome)[0]] == [search(ALBUM_WORDS, "album")]
    assert confirmed(outcome) == ["no"] and outcome.filing["titled"] == "0" and outcome.filing["stored"] == "1"


def test_a_second_album_on_the_covers_own_page_needs_no_question(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song(), song(title="Another", collection=77, year="2021")), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, albums(album_row()), kind=APPLE_JSON)  # Would answer no.
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--run",
                     "--title", "Another", "--run")
    first, again, other = outcome.results
    assert first["source"] == "apple:%d" % COLLECTION and outcome.filings[0]["titled"] == "1"
    assert again["from_card"] == "1" and again["source"] == first["source"]
    # The other album's title comes to a lookup of its own, and to its own album.
    assert other["from_card"] == "0" and other["source"] == "apple:77" and outcome.filings[2]["titled"] == "1"
    assert not confirmed(outcome) and "entity=album" not in "".join(request["url"] for request in outcome.requests)


def test_what_is_kept_for_a_title_is_read_before_what_is_kept_for_its_album(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(search(TITLED_WORDS), songs(song(collection=5)), kind=APPLE_JSON)
    replies.add(search("Deftones %s Diamond Eyes (Deluxe)" % OTHER_TITLE),
                songs(song(title=OTHER_TITLE, collection=77, year="2021")), kind=APPLE_JSON)
    # The catalog lists two albums of the name at first, and later the newer one alone.
    replies.add(ALBUMS_ANY, albums(album_row(collection=5), album_row(collection=77, year="2021")), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, albums(album_row(collection=77, year="2021")), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--title", OTHER_TITLE, "--run",
                     "--title", TITLE, "--run", "--title", "Royal", "--run")
    assert confirmed(outcome) == ["yes", "no"]
    assert [filing and filing["titled"] for filing in outcome.filings] == ["1", "0", None, None]
    assert [result["from_card"] for result in outcome.results] == ["0", "0", "1", "1"]
    # The first title keeps its own album's cover. Every title without a record of its own gets the album's.
    assert [result["source"] for result in outcome.results] == ["apple:5", "apple:77", "apple:5", "apple:77"]


def test_a_miss_among_two_albums_of_one_name_is_kept_for_its_title_only(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, TWINS, kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--run",
                     "--title", "Another", "--run")
    missed, again, other = outcome.results
    assert missed["status"] == "NoMatch" and missed["store"] == "miss" and missed["keep_s"] == DAY_MISS
    filing = outcome.filings[0]
    assert filing["stored"] == "1" and filing["titled"] == "1" and filing["miss"] == "1"
    assert again["status"] == "NoMatch" and again["from_card"] == "1" and again["requests"] == "0"
    # The miss was about one title. A title that the catalog does carry is still looked up, and found.
    assert other["status"] == "Ready" and other["source"] == "apple:77" and other["from_card"] == "0"
    assert outcome.filings[2]["titled"] == "1" and not confirmed(outcome)


def test_a_musicbrainz_cover_found_among_two_albums_of_one_name_is_kept_for_its_title_only(binaries, tmp_path):
    """MusicBrainz chooses an album without reading the title. Apple has just shown that the name has two."""
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, TWINS, kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--run",
                     "--title", OTHER_TITLE, "--run")
    found, again, other = outcome.results
    assert found["status"] == "Ready" and found["source"] == ALBUM_GROUP and found["from_card"] == "0"
    assert outcome.filings[0]["stored"] == "1" and outcome.filings[0]["titled"] == "1"
    assert again["from_card"] == "1" and again["source"] == ALBUM_GROUP
    assert other["from_card"] == "0" and other["source"] == ALBUM_GROUP and outcome.filings[2]["titled"] == "1"
    assert not confirmed(outcome) and questions(outcome) == [[], [], []]


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_a_musicbrainz_cover_is_kept_for_the_album_and_no_question_is_put(binaries, tmp_path, mode):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[mode], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--title", OTHER_TITLE, "--run")
    found, other = outcome.results
    assert found["status"] == "Ready" and found["source"] == ALBUM_GROUP
    assert outcome.filings[0]["stored"] == "1" and outcome.filings[0]["titled"] == "0"
    assert other["from_card"] == "1" and other["requests"] == "0" and other["source"] == ALBUM_GROUP
    assert not confirmed(outcome) and questions(outcome) == [[], []]
    # Only the build that asks Apple first has been to it at all.
    assert ("itunes.apple.com" in outcome.hosts()) == (mode == 2)


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_an_ordinary_miss_is_kept_for_the_album(binaries, tmp_path, mode):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[mode], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--title", OTHER_TITLE, "--run")
    missed, other = outcome.results
    assert missed["status"] == "NoMatch" and missed["store"] == "miss" and missed["keep_s"] == DAY_MISS
    filing = outcome.filings[0]
    assert filing["stored"] == "1" and filing["titled"] == "0" and filing["miss"] == "1"
    # No page showed two albums of the name, so the miss stands for the album's other titles as well.
    assert other["status"] == "NoMatch" and other["from_card"] == "1" and other["requests"] == "0"
    assert not confirmed(outcome) and outcome.filings[1] is None


def test_apple_asked_last_has_its_cover_checked_the_same_way(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, albums(album_row(), album_row(collection=77, year="2021")), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--run")
    assert runs(outcome)[0] == ["musicbrainz.org", "musicbrainz.org", "itunes.apple.com", "is1-ssl.mzstatic.com"]
    assert [request["url"] for request in questions(outcome)[0]] == [search(ALBUM_WORDS, "album")]
    assert confirmed(outcome) == ["yes"] and outcome.filings[0]["titled"] == "1"
    assert outcome.results[1]["from_card"] == "1" and outcome.results[1]["source"] == "apple:%d" % COLLECTION


def test_a_track_without_a_title_keeps_its_result_for_the_album_or_not_at_all(binaries, tmp_path):
    # Its album alone on the page of the album's songs: kept for the album.
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song(title="Other"), song(title="Another")), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, albums(), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, "", "--card", "--run", "--run")
    assert [request["url"] for request in outcome.requests] == [
        search(ALBUM_WORDS), "https://is1-ssl.mzstatic.com/image/thumb/%s/250x250bb.jpg" % ART,
        search(ALBUM_WORDS, "album")]
    assert confirmed(outcome) == ["no"] and outcome.filings[0]["titled"] == "0"
    assert outcome.results[1]["from_card"] == "1"

    # Two albums of the name, and no title to keep the result for: it is looked up each time.
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, TWINS, kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, "", "--card", "--run", "--run")
    assert len(outcome.results) == 2
    for result, filing in zip(outcome.results, outcome.filings):
        assert result["status"] == "Ready" and result["source"] == ALBUM_GROUP and result["from_card"] == "0"
        assert filing["stored"] == "0" and filing["titled"] == "1"


@pytest.mark.parametrize("status", [500, 404, -1])
def test_a_question_that_gets_no_answer_keeps_the_cover_for_its_title_only(binaries, tmp_path, status):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, status=status)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run", "--run",
                     "--title", OTHER_TITLE, "--run")
    first, again, other = outcome.results
    assert first["status"] == "Ready" and outcome.filings[0]["stored"] == "1" and outcome.filings[0]["titled"] == "1"
    assert again["from_card"] == "1" and other["from_card"] == "0"
    # One call each time: a catalog that fails its album list is not asked for the songs as well.
    assert [len(asked) for asked in questions(outcome)] == [1, 0, 1] and confirmed(outcome) == ["unknown"] * 2
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_a_refusal_of_the_question_shuts_apple_out_like_any_other(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, status=403)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run",
                     "--advance", "60000", "--title", OTHER_TITLE, "--run", "--title", TITLE, "--run")
    first, other, again = outcome.results
    assert first["status"] == "Ready" and outcome.filings[0]["titled"] == "1" and confirmed(outcome) == ["unknown"]
    assert sum("catalog-hold http=403" in text for text in outcome.logs) == 1
    # A minute on Apple is being left alone, and the other title has no record of its own.
    assert runs(outcome)[1] == ["musicbrainz.org", "musicbrainz.org"]
    assert other["status"] == "NoMatch" and other["keep_s"] == BRIEF_MISS
    assert outcome.filings[1]["titled"] == "0" and outcome.filings[1]["miss"] == "1"
    # That brief miss for the album does not stand in front of the cover kept for the first title.
    assert again["status"] == "Ready" and again["from_card"] == "1" and again["source"] == "apple:%d" % COLLECTION


def test_with_the_minutes_calls_used_up_no_question_is_put(binaries, tmp_path):
    replies = Replies(tmp_path)
    for _ in range(11):
        replies.add(SONGS_ANY, songs(), kind=APPLE_JSON)
    replies.add(SONGS_ANY, songs(song(title="Other")), kind=APPLE_JSON)  # The twelfth call of the minute.
    replies.add(ALBUMS_ANY, albums(album_row()), kind=APPLE_JSON)       # Would answer no.
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, *(["--run"] * 5 + ["--card", "--run"]))
    assert [hosts.count("itunes.apple.com") for hosts in runs(outcome)] == [2] * 6
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == "apple:%d" % COLLECTION
    # Its own songs showed the album alone, but the album list comes first and could not be asked.
    assert questions(outcome)[5] == [] and confirmed(outcome) == ["unknown"]
    assert outcome.filing["stored"] == "1" and outcome.filing["titled"] == "1"


def test_a_job_replaced_while_the_question_is_out_stores_nothing(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(ALBUMS_ANY, albums(album_row()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--cancel-after", "3", "--run", "--run")
    first, again = outcome.results
    assert first["status"] == "Ready" and first["store"] == "cover"
    # The third request is the question. The job is replaced while it is out, and nothing is written.
    assert len(questions(outcome)[0]) == 1 and "stored" not in outcome.filings[0]
    # So the track is looked up again when it next plays, and this time its answer files it.
    assert again["status"] == "Ready" and again["from_card"] == "0"
    assert outcome.filings[1]["stored"] == "1" and outcome.filings[1]["titled"] == "0"
    assert confirmed(outcome) == ["unknown", "no"]
    assert not any("catalog-hold" in text for text in outcome.logs)


def test_the_question_has_a_window_of_its_own(binaries, tmp_path):
    """A lookup may use most of its 45 seconds. The cover is on screen by then, and nothing waits on the question."""
    replies = Replies(tmp_path)
    replies.add(SONGS_ANY, songs(song()), kind=APPLE_JSON, elapsed=20000)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", elapsed=20000)
    replies.add(ALBUMS_ANY, albums(album_row()), kind=APPLE_JSON, elapsed=10000)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--card", "--run")
    assert outcome.result["status"] == "Ready" and int(outcome.result["ms"]) >= 40000
    assert confirmed(outcome) == ["no"] and outcome.filing["stored"] == "1" and outcome.filing["titled"] == "0"
    assert int(outcome.filing["filing_ms"]) >= 10000


# ---- Standing back from Apple ----------------------------------------------------
def test_a_refusal_shuts_apple_out_and_a_miss_found_meanwhile_is_kept_briefly(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, status=403)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--run", "--advance", "60000", "--run",
                     "--advance", "480000", "--run", "--advance", "120000", "--run")
    refused, skipped, held, back = outcome.results
    asked = runs(outcome)
    # The refused call is no miss, and MusicBrainz is still asked in the same job.
    assert refused["status"] == "NetworkError" and refused["store"] == "none"
    assert asked[0] == ["itunes.apple.com", "musicbrainz.org", "musicbrainz.org"]
    # A minute on Apple is left alone. The other catalog answers, and its miss is kept only briefly.
    assert skipped["status"] == "NoMatch" and skipped["store"] == "miss" and skipped["keep_s"] == BRIEF_MISS
    assert asked[1] == ["musicbrainz.org", "musicbrainz.org"]
    # Nine minutes after the refusal it is still left alone.
    assert held["status"] == "NoMatch" and held["keep_s"] == BRIEF_MISS and asked[2] == asked[1]
    # Past ten minutes one call finds the catalog answering again.
    assert back["status"] == "Ready" and back["source"] == "apple:%d" % COLLECTION
    assert asked[3] == ["itunes.apple.com", "is1-ssl.mzstatic.com"]
    assert sum("catalog-hold http=403" in text for text in outcome.logs) == 1
    assert sum("catalog-skip" in text for text in outcome.logs) == 2


def test_three_failed_calls_running_shut_apple_out_and_an_answer_clears_the_count(binaries, tmp_path):
    replies = Replies(tmp_path)
    for status in (500, 500):
        replies.add(APPLE_ANY, status=status)
    for _ in range(2):  # One job's two searches, both answered: no such album.
        replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    for status in (500, -1, 500):
        replies.add(APPLE_ANY, status=status)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--run", *(["--advance", "60000", "--run"] * 6))
    assert [result["status"] for result in outcome.results] == [
        "NetworkError", "NetworkError", "NoMatch", "NetworkError", "NetworkError", "NetworkError", "NoMatch"]
    assert [hosts.count("itunes.apple.com") for hosts in runs(outcome)] == [1, 1, 2, 1, 1, 1, 0]
    answered, skipped = outcome.results[2], outcome.results[6]
    assert answered["store"] == "miss" and answered["keep_s"] == DAY_MISS  # Both catalogs answered.
    assert skipped["store"] == "miss" and skipped["keep_s"] == BRIEF_MISS
    assert sum("catalog-hold http=500" in text for text in outcome.logs) == 1


def test_a_call_cut_short_from_this_side_is_not_held_against_apple(binaries, tmp_path):
    replies = Replies(tmp_path)
    for _ in range(3):
        replies.add(APPLE_ANY, status=500)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    cut = ["--cancel-after", "1", "--run"]
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, *(cut * 3 + ["--run"]))
    assert [result["status"] for result in outcome.results] == ["NetworkError"] * 3 + ["Ready"]
    assert runs(outcome) == [["itunes.apple.com"]] * 3 + [["itunes.apple.com", "is1-ssl.mzstatic.com"]]
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_a_spent_minute_of_apple_calls_is_tried_again_soon_and_never_remembered(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, *(["--run"] * 7 + ["--advance", "60000", "--run"]))
    # Twelve searches in six jobs use up the minute. The seventh job asks none.
    assert [hosts.count("itunes.apple.com") for hosts in runs(outcome)] == [2] * 6 + [0, 2]
    spent, later = outcome.results[6], outcome.results[7]
    assert spent["status"] == "NetworkError" and spent["store"] == "none"
    assert later["status"] == "NoMatch" and later["keep_s"] == DAY_MISS
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_apple_asked_last_is_left_alone_after_a_refusal_too(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, status=429)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE, "--run", "--advance", "60000", "--run")
    first, second = outcome.results
    assert first["status"] == "NetworkError" and first["store"] == "none"
    assert second["status"] == "NoMatch" and second["store"] == "miss" and second["keep_s"] == BRIEF_MISS
    assert [hosts.count("itunes.apple.com") for hosts in runs(outcome)] == [1, 0]


def test_a_cover_found_while_apple_is_left_alone_is_kept_like_any_other(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, status=403)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--run", "--advance", "60000", "--run")
    for result in outcome.results:
        assert result["status"] == "Ready" and result["source"] == ALBUM_GROUP and result["store"] == "cover"
    assert [hosts.count("itunes.apple.com") for hosts in runs(outcome)] == [1, 0]


@pytest.mark.parametrize("others_reply", [False, True])
def test_a_search_without_any_reply_counts_against_apple_only_when_another_host_replied(binaries, tmp_path,
                                                                                         others_reply):
    """With the way out of the house down no host replies, and that says nothing about Apple."""
    replies = Replies(tmp_path)
    for _ in range(3):
        replies.add(APPLE_ANY, status=-1)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    if not others_reply:
        for _ in range(3):
            replies.add(GROUPS_ANY, status=-1)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--run", *(["--advance", "60000", "--run"] * 3))
    asked, last = runs(outcome), outcome.results[3]
    assert [result["status"] for result in outcome.results[:3]] == ["NetworkError"] * 3
    if others_reply:
        # MusicBrainz answered each time, so it was Apple that could not be reached: three running shut it out.
        assert asked == [["itunes.apple.com", "musicbrainz.org", "musicbrainz.org"]] * 3 + [["musicbrainz.org"] * 2]
        assert last["status"] == "NoMatch" and last["keep_s"] == BRIEF_MISS
        assert sum("catalog-hold http=-1" in text for text in outcome.logs) == 1
        assert sum("catalog-skip" in text for text in outcome.logs) == 1
    else:
        # Nothing answered. Apple is asked again as soon as the way out is back.
        assert asked == [["itunes.apple.com", "musicbrainz.org"]] * 3 + [["itunes.apple.com", "is1-ssl.mzstatic.com"]]
        assert last["status"] == "Ready" and last["source"] == "apple:%d" % COLLECTION
        assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_a_dead_way_out_is_not_held_against_apple_when_it_is_asked_last_either(binaries, tmp_path):
    replies = Replies(tmp_path)
    for _ in range(3):
        replies.add(APPLE_ANY, status=-1)
        replies.add(GROUPS_ANY, status=-1)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE, "--run", *(["--advance", "60000", "--run"] * 3))
    assert [result["status"] for result in outcome.results] == ["NetworkError"] * 3 + ["Ready"]
    assert runs(outcome) == [["musicbrainz.org", "itunes.apple.com"]] * 3 + [
        ["musicbrainz.org", "musicbrainz.org", "itunes.apple.com", "is1-ssl.mzstatic.com"]]
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_a_way_out_that_dies_after_a_lookup_that_worked_is_not_held_against_apple(binaries, tmp_path):
    """What the hosts did in one lookup says nothing about the next: a router restart comes after working hours."""
    replies = Replies(tmp_path)
    for _ in range(2):  # The first job: both catalogs answer, neither has the album.
        replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
        replies.add(GROUPS_ANY, groups())
    for _ in range(3):
        replies.add(APPLE_ANY, status=-1)
        replies.add(GROUPS_ANY, status=-1)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--run", *(["--advance", "60000", "--run"] * 4))
    assert [result["status"] for result in outcome.results] == ["NoMatch"] + ["NetworkError"] * 3 + ["Ready"]
    assert runs(outcome) == [["itunes.apple.com"] * 2 + ["musicbrainz.org"] * 2] + [
        ["itunes.apple.com", "musicbrainz.org"]] * 3 + [["itunes.apple.com", "is1-ssl.mzstatic.com"]]
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_a_search_left_without_reply_is_not_carried_into_later_lookups(binaries, tmp_path):
    """Asked last, Apple is not asked at all while MusicBrainz has the cover. Nothing may count against it then."""
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, status=-1)
    replies.add(APPLE_ANY, status=-1)
    for _ in range(3):
        replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    replies.add(GROUPS_ANY, groups())
    cover_archive(replies)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE, "--run", *(["--advance", "60000", "--run"] * 4))
    assert [result["status"] for result in outcome.results] == ["NetworkError"] + ["Ready"] * 4
    assert [result["source"] for result in outcome.results[1:]] == [ALBUM_GROUP] * 3 + ["apple:%d" % COLLECTION]
    assert [hosts.count("itunes.apple.com") for hosts in runs(outcome)] == [1, 0, 0, 0, 1]
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_wifi_lost_while_a_search_is_out_is_not_held_against_apple(binaries, tmp_path):
    """MusicBrainz replied a moment before, but it was the panel's own link that went, not Apple."""
    replies = Replies(tmp_path)
    for _ in range(3):
        replies.add(APPLE_ANY, status=-1, flags="offline")
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE, "--run",
                     *(["--online", "--advance", "60000", "--run"] * 3))
    assert [result["status"] for result in outcome.results] == ["NetworkError"] * 3 + ["Ready"]
    assert runs(outcome) == [["musicbrainz.org", "musicbrainz.org", "itunes.apple.com"]] * 3 + [
        ["musicbrainz.org", "musicbrainz.org", "itunes.apple.com", "is1-ssl.mzstatic.com"]]
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_an_answer_from_apple_itself_does_not_stand_for_another_host(binaries, tmp_path):
    """Apple answers one search, then neither it nor MusicBrainz replies: the way out went down mid-lookup."""
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    for _ in range(3):
        replies.add(APPLE_ANY, status=-1)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg")
    replies.add(GROUPS_ANY, status=-1)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--run", *(["--advance", "60000", "--run"] * 3))
    # Two later searches fail with MusicBrainz answering. Had the first job's lost search been counted
    # as a third, Apple would now be left alone.
    assert [result["status"] for result in outcome.results] == ["NetworkError"] * 3 + ["Ready"]
    assert runs(outcome) == [["itunes.apple.com", "itunes.apple.com", "musicbrainz.org"]] + [
        ["itunes.apple.com", "musicbrainz.org", "musicbrainz.org"]] * 2 + [
        ["itunes.apple.com", "is1-ssl.mzstatic.com"]]
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


def test_a_reply_that_apple_began_and_did_not_finish_counts_at_once(binaries, tmp_path):
    """A status came back, so the way out is up and the fault is at the catalog, whatever the other hosts do."""
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON, flags="close=40")
    replies.add(GROUPS_ANY, status=-1)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--run", *(["--advance", "60000", "--run"] * 3))
    assert [result["status"] for result in outcome.results] == ["NetworkError"] * 4
    assert runs(outcome) == [["itunes.apple.com", "musicbrainz.org"]] * 3 + [["musicbrainz.org"]]
    assert sum("catalog-hold http=-1" in text for text in outcome.logs) == 1
    assert sum("catalog-skip" in text for text in outcome.logs) == 1


@pytest.mark.parametrize("slow_jobs", [1, 3])
def test_a_search_there_was_no_time_left_to_send_is_neither_a_call_nor_a_failure(binaries, tmp_path, slow_jobs):
    """Asked last, Apple's turn can come with under a second of the job left. Nothing is sent then."""
    replies = Replies(tmp_path)
    for _ in range(slow_jobs * 2):
        replies.add(GROUPS_ANY, groups(), elapsed=22200)
    replies.add(GROUPS_ANY, groups())
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    slow = (["--run", "--advance", "60000"] * slow_jobs)[:-2]
    outcome = replay(binaries[1], replies, ARTIST, ALBUM, TITLE, *(slow + ["--run"] * 6))
    assert [result["status"] for result in outcome.results] == ["NetworkError"] * slow_jobs + ["NoMatch"] * 6
    for result in outcome.results[:slow_jobs]:
        assert 44400 <= int(result["ms"]) < 45000  # Still inside the job's window, with no time for a handshake.
    # The six jobs that follow at once make twelve searches, a whole minute's allowance. A search
    # counted for a slow job would leave the last of them unsent, and three failures would have
    # shut Apple out before the first.
    assert [hosts.count("itunes.apple.com") for hosts in runs(outcome)] == [0] * slow_jobs + [2] * 6
    assert not any("catalog-hold" in text or "catalog-skip" in text for text in outcome.logs)


# ---- A reply body that stops arriving ----------------------------------------------
# The panel's HTTP client copies a body by polling the socket and has no clock:
# on an open, silent connection it would poll for ever. The replay's copy loop
# is the same, and reports a run as hung (exit 4) rather than wait it out.
def test_a_stalled_catalog_reply_is_closed_and_the_lookup_goes_on(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON, flags="stall=40")
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP
    assert outcome.hosts()[:2] == ["itunes.apple.com", "musicbrainz.org"]
    # Ten seconds after the last byte the connection is closed, and the next catalog is asked at once.
    assert [text for text in outcome.logs if "body-cut" in text] == [
        "[artwork-fetch] body-cut reason=quiet quiet_ms=10000"]
    assert outcome.requests[1]["at"] - outcome.requests[0]["at"] == 300 + 10000


def test_a_stalled_musicbrainz_reply_ends_the_job_without_a_miss(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)), flags="stall=100,chunked")
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert outcome.hosts() == ["musicbrainz.org"] and outcome.result["ms"] == "10300"


# With a declared length, or inside a chunk, the client itself reports the short
# body once the socket is closed. Without either it reports whatever came as the
# whole body, and a cut image would be judged as an image the panel cannot decode.
@pytest.mark.parametrize("flags", ["stall=9", "stall=9,chunked", "stall=9,nolength"])
def test_a_stalled_image_is_closed_and_is_no_verdict_on_the_image(binaries, tmp_path, flags):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", flags=flags)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert sum("body-cut reason=quiet" in text for text in outcome.logs) == 1
    assert outcome.hosts() == ["itunes.apple.com", "is1-ssl.mzstatic.com", "musicbrainz.org", "musicbrainz.org"]


def test_a_slow_download_that_keeps_coming_is_left_to_finish(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", flags="pace=6/9000")  # Four pieces, nine seconds apart.
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["store"] == "cover"
    assert outcome.result["ms"] == str(300 + 300 + 3 * 9000)
    assert not any("body-cut" in text for text in outcome.logs)


def test_a_download_that_outlasts_the_job_is_closed_when_the_job_ends(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", flags="pace=2/9000")  # Ninety-nine seconds in all.
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    # Closed in the first quiet moment past the 45 s, not at the next piece or the last.
    assert outcome.result["ms"] == "45000"
    assert sum("body-cut reason=job-over" in text for text in outcome.logs) == 1
    assert outcome.hosts() == ["itunes.apple.com", "is1-ssl.mzstatic.com"]


def test_a_replaced_job_lets_go_of_a_stalled_download_at_once(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", flags="stall=9")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--cancel-in", "3000", "--run")
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert outcome.result["ms"] == "3000"
    assert sum("body-cut reason=job-over" in text for text in outcome.logs) == 1
    assert outcome.hosts() == ["itunes.apple.com", "is1-ssl.mzstatic.com"]


def test_a_download_the_far_end_cuts_short_is_not_a_cover(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", flags="close=9")
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert outcome.result["ms"] == str(300 + 300 + 1100 + 300)  # No waiting: the socket itself said so.
    assert not any("body-cut" in text for text in outcome.logs)


def test_a_body_sent_without_a_length_ends_when_the_far_end_closes(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON, flags="nolength")
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", flags="nolength,pace=8/2000")
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "Ready" and outcome.result["bytes"] == str(len(jpeg()))
    assert outcome.result["ms"] == str(300 + 300 + 2 * 2000)
    assert not any("body-cut" in text for text in outcome.logs)


# ---- The connection itself ----------------------------------------------------------
# The replay connects through the firmware's own client class, so its checks run here too.
def test_a_certificate_past_its_date_gets_no_request(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(song()), kind=APPLE_JSON, flags="expired")
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    cover_archive(replies)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.requests[0]["status"] == -1
    assert "[artwork-tls] host=itunes.apple.com error=certificate-date" in outcome.logs
    assert outcome.result["status"] == "Ready" and outcome.result["source"] == ALBUM_GROUP


@pytest.mark.parametrize("error, trusts, status", [
    (-0x3000, ["bundle", "pem"], "Ready"),      # The verifier's fatal error: once more, with the pinned anchor.
    (-0x2700, ["bundle"], "NetworkError"),      # Any other failure is final.
    (0, ["bundle"], "NetworkError"),
])
def test_only_a_fatal_verify_error_at_an_archive_node_is_tried_with_the_pinned_anchor(binaries, tmp_path, error,
                                                                                       trusts, status):
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    replies.add("https://ia800100.us.archive.org/*", status=-1, flags="tls=%d" % error if error else None)
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == status
    assert [request["trust"] for request in outcome.requests[3:]] == trusts
    assert any("retry=verified-g2-pem" in text for text in outcome.logs) == (len(trusts) == 2)


def test_the_pinned_anchor_is_tried_once(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(GROUPS_ANY, groups(group(ALBUM_GROUP, ALBUM)))
    for _ in range(3):
        replies.add("https://ia800100.us.archive.org/*", status=-1, flags="tls=%d" % -0x3000)
    cover_archive(replies)
    outcome = replay(binaries[0], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert [request["trust"] for request in outcome.requests[3:]] == ["bundle", "pem"]


# ---- A job that ends early -------------------------------------------------------
def test_a_job_replaced_mid_lookup_stores_nothing(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON)
    replies.add(GROUPS_ANY, groups())
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE, "--cancel-after", "1", "--run")
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"
    assert outcome.hosts() == ["itunes.apple.com"]


def test_a_job_that_runs_out_of_time_stores_nothing(binaries, tmp_path):
    replies = Replies(tmp_path)
    replies.add(APPLE_ANY, songs(), kind=APPLE_JSON, elapsed=20000)
    replies.add(APPLE_ANY, songs(song(title="Other")), kind=APPLE_JSON, elapsed=20000)
    replies.add(APPLE_IMAGES, jpeg(), kind="image/jpeg", elapsed=20000)
    outcome = replay(binaries[2], replies, ARTIST, ALBUM, TITLE)
    assert outcome.result["status"] == "NetworkError" and outcome.result["store"] == "none"


def test_no_network_is_reported_as_offline(binaries, tmp_path):
    outcome = replay(binaries[2], Replies(tmp_path), ARTIST, ALBUM, TITLE, "--offline", "--run")
    assert outcome.result["status"] == "Offline" and not outcome.requests
