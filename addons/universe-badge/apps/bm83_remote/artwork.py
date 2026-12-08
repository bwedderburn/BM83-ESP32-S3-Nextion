"""Asynchronous album-cover lookup and bounded JPEG cache.

Covers come from Apple's catalog search and from MusicBrainz with the Cover
Art Archive, and from Deezer where that archive holds no image. The matching
rules restate the CrowPanel firmware's for MicroPython; that firmware's
include/matching.h and include/apple_catalog.h explain each of them.
"""

import binascii
import gc
import hashlib
import json
import os

try:
    import fetch
except ImportError:
    fetch = None

try:
    from verified_fetch import (ClockRecovery, clock_ready,
                                create as verified_factory, release_context)
except ImportError:
    verified_factory = None
    release_context = None
    ClockRecovery = clock_ready = None

USER_AGENT = "BM83-Badge-Remote/1.0 (https://github.com/badger/home)"
# MusicBrainz asks clients for a contact address. Apple's search does not.
APPLE_USER_AGENT = "BM83-Badge-Remote/1.0"
# Which catalogs a lookup asks, and in what order:
#   0  MusicBrainz and the Cover Art Archive only; Apple's hosts are never contacted
#   1  those first, then Apple's catalog search
#   2  Apple's catalog search first, then those
# Apple's catalog lists store editions such as "(Deluxe)" under the names the
# player reports, which MusicBrainz leaves out of an album's title. Its search
# has terms of use that are the badge owner's to accept:
# https://performance-partners.apple.com/search-api
APPLE_CATALOG = 2
MAX_JSON = 32768
# Largest replies recorded for 53 albums: 85,546 bytes from MusicBrainz (a page
# of release groups with their artists' aliases) and 42,621 from Apple (a page
# of 25 songs). 131072 is the most the verified fetch will buffer.
MAX_MB_JSON = 131072
MAX_APPLE_JSON = 98304
MAX_JPEG = 131072
MAX_URL = 1536
MAX_TEXT = 384
# A catalog reply that holds 2 * LONG_NUMBER digits in a row is refused
# unparsed. The badge's JSON parser converts a number of any length, in time
# that grows with the square of its digits: one second for 16,000 of them on
# the badge. No catalog sends a number of more than about 20.
LONG_NUMBER = 64
CACHE_COUNT = 4
HTTP_GAP_MS = 1100
MAX_REDIRECTS = 3
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
# MusicBrainz sheds load with 503 ("web server is currently busy") even when the
# request rate is well within its limits; about 40% of searches hit it on site Wi-Fi.
BUSY_STATUSES = (429, 502, 503, 504)
MB_RETRIES = 3
MB_LIMIT = 8
FALLBACK_WORDS = 8
MIN_SCORE = 95
FETCH_TIMEOUT_SECONDS = 10
HOSTS = ("musicbrainz.org", "coverartarchive.org", "api.deezer.com",
         "cdn-images.dzcdn.net", "archive.org")
MBID_CHARS = "0123456789abcdef-"
JSON_STAGES = ("mb", "mb-fallback", "deezer-search", "apple-search")
IMAGE_STAGES = ("caa", "apple-image", "deezer-image", "deezer-canonical")
APPLE_SEARCH = "https://itunes.apple.com/search?"
APPLE_ART_HOST = "-ssl.mzstatic.com/image/thumb/"
APPLE_RETURNED = "/100x100bb.jpg"
APPLE_SHOWN = "/250x250bb.jpg"
APPLE_PAGE = 25
# Apple is left alone for APPLE_HOLD_MS once it turns this badge away (HTTP 403
# or 429) or fails APPLE_FAILURES searches running. No search is started while
# APPLE_CALLS requests to its search address lie within the last
# APPLE_CALL_WINDOW_MS. A search that Apple redirects is sent again, at most
# MAX_REDIRECTS times, and those requests count against later searches.
APPLE_HOLD_MS = 600000
APPLE_FAILURES = 3
APPLE_CALLS = 12
APPLE_CALL_WINDOW_MS = 60000
AMBIGUOUS = -1
GENERIC_ARTISTS = ("", "various artists", "various", "unknown artist", "[unknown]")
MAX_ALIASES = 16
ALIAS_TYPES = ("Artist name", "Legal name", "Search hint")
SOURCE_LABELS = ((" - ep", "EP"), (" - single", "Single"),
                 (" (encore edition)", "Album"), (" [encore edition]", "Album"),
                 (" - encore edition", "Album"))
# Packaging labels a store appends and MusicBrainz keeps out of the title. The
# list is closed: live, acoustic, remix, demo, instrumental, mono, stereo and
# soundtrack name different releases with different covers.
EDITION_WORDS = ("deluxe", "edition", "version", "expanded", "bonus", "track", "tracks",
                 "anniversary", "reissue", "special", "super", "standard", "legacy",
                 "collector's", "collectors", "explicit", "clean", "remaster", "remastered")


class BoundedRequest:
    """Pump a size-limited response in memory, then hand it over complete.

    A cover is written to 'destination' in one piece. A catalog's reply has
    no destination and stays in memory as 'body': it is read once, and the
    badge's storage takes over a second to write a large one.

    Upstream Badgeware AsyncFetch limits buffered responses with max_bytes;
    its .to(file) path bypasses that bound. reset() stops cooperative I/O and
    closes the socket, so an unfinished request cannot outlive cancellation.
    https://github.com/pimoroni/tufty2350/blob/ee84772fb7f7d5424e9593029caba815c6f89c80/modules/common/fetch.py
    """

    def __init__(self, url, headers, destination, limit):
        if (not callable(getattr(fetch, "AsyncFetch", None))
                or not callable(verified_factory)):
            raise ValueError("verified bounded fetch support required")
        host, _, path = url[8:].partition("/")
        try:
            core = verified_factory(host, use_tls=True, max_bytes=limit,
                                    timeout=FETCH_TIMEOUT_SECONDS)
        except TypeError:
            raise ValueError("bounded fetch support required")
        if not all(callable(getattr(core, name, None))
                   for name in ("fetch", "update", "reset")):
            raise ValueError("bounded fetch support required")
        self._fetch = core
        self.destination = destination
        self.limit = limit
        self.body = None
        self.error = None
        self._finished = False
        self._cancelled = False
        # fetch() only configures the cooperative operation; update() does I/O.
        try:
            core.fetch("/" + path, headers=headers)
        except Exception:
            core.reset()
            raise

    @property
    def done(self):
        return self._finished

    def __bool__(self):
        if self._cancelled:
            return False
        if not self._finished:
            try:
                self._fetch.update()
                if not self._fetch.done:
                    return False
                body = self._fetch.body
                if len(body) > self.limit:
                    raise ValueError("Artwork response too large")
                if self.destination is None:
                    # A copy of its own, since the fetch keeps its buffer.
                    self.body = bytes(body)
                else:
                    with open(self.destination, "wb") as target:
                        target.write(body)
            except Exception as error:
                self.error = error
            self._finished = True
            try:
                self._fetch.reset()
            except Exception as error:
                self.error = error
        return self.error is None

    def cancel(self):
        self._cancelled = True
        self._finished = True
        self._fetch.reset()


def _host(url):
    return url[8:].split("/", 1)[0].lower()


def _apple_host(host):
    return host == "itunes.apple.com" or host.endswith(".mzstatic.com")


def _allowed_url(url, wants_json=None):
    if (not isinstance(url, str) or not url.startswith("https://") or len(url) > MAX_URL
            or any(ord(char) <= 32 or ord(char) >= 127 for char in url)):
        return False
    host = _host(url)
    if not host or any(not (_ascii_alnum(char) or char in ".-") for char in host):
        return False
    if _apple_host(host):
        # Apple's hosts are asked only when this app is set to use the catalog,
        # and then only for its one search and the covers that search names.
        if "a" not in _source_order():
            return False
        return ((wants_json is not False and _apple_search_url(url))
                or (wants_json is not True and _apple_art_url(url)))
    return host in HOSTS or host.endswith(".archive.org")


def _redirect_url(request):
    # fetch never follows redirects and only exposes Location on its core object.
    core = getattr(request, "_fetch", None)
    if getattr(core, "http_status", None) not in REDIRECT_STATUSES:
        return None
    headers = getattr(core, "http_response_headers", None)
    if isinstance(headers, dict):
        for name in headers:
            if isinstance(name, str) and name.lower() == "location":
                value = headers[name]
                return value if isinstance(value, str) else None
    return None


def _quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _url_encode(value):
    safe = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.~"
    out = []
    for byte in value.encode("utf-8"):
        out.append(chr(byte) if byte in safe else "%%%02X" % byte)
    return "".join(out)


def _space(code):
    return (code <= 32 or 0x7F <= code <= 0x9F or code == 0xA0 or code == 0x1680
            or 0x2000 <= code <= 0x200A or code == 0x2028 or code == 0x2029
            or code == 0x202F or code == 0x205F or code == 0x3000)


def _normal(value, remaster=False):
    # Spelled out character by character. MicroPython's str.lower() and
    # str.split() stop at ASCII where CPython's go on, so the built-in methods
    # would make a test on a PC mean something else on the badge. Only ASCII
    # letters change case; other letters are kept exactly, with no accent
    # removal or fuzzy matching.
    out = []
    space = False
    for char in value:
        code = ord(char)
        if _space(code):
            space = bool(out)
            continue
        if code == 0x200B or code == 0x2060 or code == 0xFEFF:
            continue
        if space:
            out.append(" ")
            space = False
        if 65 <= code <= 90:
            char = chr(code + 32)
        elif code == 0x2018 or code == 0x2019:
            char = "'"
        elif code == 0x201C or code == 0x201D:
            char = '"'
        elif 0x2010 <= code <= 0x2014 or code == 0x2212:
            char = "-"
        elif code == 0x2026:
            char = "..."
        out.append(char)
    value = "".join(out)
    return _strip_remaster(value) if remaster else value


def _year(word):
    return (len(word) == 4 and word[:2] in ("19", "20")
            and "0" <= word[2] <= "9" and "0" <= word[3] <= "9")


def _remaster_note(note):
    words = note.split(" ")
    if len(words) == 1:
        return note in ("remaster", "remastered")
    if len(words) != 2:
        return False
    first, second = words
    return ((_year(first) and second in ("remaster", "remastered"))
            or (first in ("remaster", "remastered") and _year(second)))


def _strip_remaster(value):
    # Only a trailing remaster note, with or without a year, is removed:
    # " (2009 remaster)", " [remastered]" or " - remastered 2011".
    if not value:
        return value
    start = -1
    note = ""
    if value[-1] in ")]":
        bracket = value.rfind("(" if value[-1] == ")" else "[")
        if bracket > 0 and value[bracket - 1] == " ":
            start = bracket - 1
            note = value[bracket + 1:-1]
    else:
        dash = value.rfind(" - ")
        if dash >= 0:
            start = dash
            note = value[dash + 3:]
    return value[:start] if start > 0 and _remaster_note(note) else value


def _identity(value, remaster=False):
    value = _normal(value, remaster)
    out = []
    for index, char in enumerate(value):
        if (char == "'" and index > 0 and index + 1 < len(value)
                and _ascii_alnum(value[index - 1]) and _ascii_alnum(value[index + 1])):
            continue
        out.append(char)
    return "".join(out)


def _ascii_alnum(value):
    return ("a" <= value <= "z" or "A" <= value <= "Z" or "0" <= value <= "9")


def _text(value):
    # A name of another type, or longer than is ever compared, names nothing.
    return value if isinstance(value, str) and len(value) <= MAX_TEXT else ""


def _safe_text(value):
    # Text that may be sent as search words: bounded and free of control codes.
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        return False
    for char in value:
        code = ord(char)
        if code < 32 or 0x7F <= code <= 0x9F or 0xD800 <= code <= 0xDFFF:
            return False
    return True


def _generic_artist(artist):
    return artist in GENERIC_ARTISTS


def _valid_mbid(value):
    return (isinstance(value, str) and len(value) == 36
            and all(c in MBID_CHARS for c in value.lower())
            and all(value[i] == "-" for i in (8, 13, 18, 23))
            and any(c != "0" and c != "-" for c in value))


def _artist_key(name):
    # A name as it is compared, or None for one that names no single artist.
    if not _safe_text(name):
        return None
    key = _normal(name)
    return None if _generic_artist(key) else key


def _artist_credit_matches(credit, artist):
    """True when a credit of exactly one artist names the requested artist.

    The credited name decides where it is given, and the artist's own name
    where it is not; neither needs anything more. Any other name of that
    artist counts only with the artist's MusicBrainz id beside it: the
    artist's own name under a different credit, or one of at most
    MAX_ALIASES aliases, every one of them well formed. The alias list is
    not read at all for a name that already matches, so an artist with many
    aliases is matched like any other.
    """
    if not isinstance(credit, list) or len(credit) != 1 or not isinstance(credit[0], dict):
        return False
    target = _artist_key(artist)
    if target is None:
        return False
    credited = credit[0].get("name")
    obj = credit[0].get("artist")
    canonical = obj.get("name") if isinstance(obj, dict) else None
    if isinstance(credited, str):
        if _artist_key(credited) == target:
            return True
    else:
        credited = None
        if _artist_key(canonical) == target:
            return True
    if not isinstance(obj, dict) or not _valid_mbid(obj.get("id")):
        return False
    own = _artist_key(canonical)
    if own is None or (credited is not None and _artist_key(credited) is None):
        return False
    if own == target:
        return True
    aliases = obj.get("aliases")
    if not isinstance(aliases, list) or not 0 < len(aliases) <= MAX_ALIASES:
        return False
    matched = False
    for alias in aliases:
        # Every entry is checked, also after a match: a malformed entry must
        # not leave the rest of its list standing as proof.
        if not isinstance(alias, dict):
            return False
        kind = alias.get("type")
        if kind is not None and (not isinstance(kind, str) or kind not in ALIAS_TYPES):
            return False
        key = _artist_key(alias.get("name"))
        if key is None:
            return False
        if key == target:
            matched = True
    return matched


def _strip_label(album):
    # A store's own label, with the release type it names. Input is normalized.
    for suffix, kind in SOURCE_LABELS:
        if album.endswith(suffix) and len(album) > len(suffix):
            return album[:-len(suffix)], kind
    return album, None


def _source_album(album):
    return _strip_label(_normal(album, True))


def _edition_word(word):
    if word in EDITION_WORDS or _year(word):
        return True
    # An ordinal, as in "20th anniversary": 1 to 3 digits, then st, nd, rd or th.
    size = len(word)
    if size < 3 or size > 5 or word[-2:] not in ("st", "nd", "rd", "th"):
        return False
    return all("0" <= char <= "9" for char in word[:-2])


def _strip_edition(album):
    # One trailing " (...)" or " [...]" group, and only when every word in it
    # is an edition word. A missing base title, nested or mismatched brackets
    # and any other word leave the album as it is: None.
    size = len(album)
    if size < 2 or album[-1] not in ")]":
        return None
    opening = "(" if album[-1] == ")" else "["
    # The nearest earlier bracket of either kind must be this group's opener.
    bracket = -1
    for char in "()[]":
        bracket = max(bracket, album.rfind(char, 0, size - 1))
    if bracket < 2 or album[bracket] != opening or album[bracket - 1] != " ":
        return None
    for word in album[bracket + 1:size - 1].split(" "):
        if not _edition_word(word):
            return None
    return album[:bracket - 1]


def _strip_editions(album):
    # Stores stack at most two such groups: "(remastered) [bonus track version]".
    removed = 0
    while removed < 2:
        base = _strip_edition(album)
        if base is None:
            break
        album = base
        removed += 1
    return album, removed


def _fallback_query(artist, album):
    """Lucene text of the one extra MusicBrainz search, or None.

    It only retrieves candidates, after a complete strict search found nothing.
    Each candidate must still pass _select_group.
    """
    if _generic_artist(_normal(artist)) or not _safe_text(artist):
        return None
    base = _normal(album, True)
    if not base:
        return None
    base, kind = _strip_label(base)
    base, removed = _strip_editions(base)
    if kind == "Album" or removed or (kind and any(ord(char) >= 128 for char in base)):
        # A label was removed: search the base title exactly, in quotes, so
        # that its own punctuation never reaches the word search below.
        query = "releasegroup:" + _quote(base) + " AND artist:" + _quote(artist)
    else:
        words = []
        in_word = False
        for index, char in enumerate(base):
            if char == " ":
                in_word = False
            elif char == "'":
                # "dream's" is searched as "dreams"; any other quote mark is refused.
                if (index == 0 or index + 1 >= len(base) or not _ascii_alnum(base[index - 1])
                        or not _ascii_alnum(base[index + 1])):
                    return None
            elif not _ascii_alnum(char):
                return None
            elif in_word:
                words[-1] += char
            elif len(words) == FALLBACK_WORDS:
                return None
            else:
                words.append(char)
                in_word = True
        if not words:
            return None
        terms = [word + ("~1" if len(word) >= 4 else "") for word in words]
        query = "releasegroup:(" + " AND ".join(terms) + ") AND artist:" + _quote(artist)
    return query if len(query.encode("utf-8")) <= MAX_TEXT else None


def _score(value):
    """MusicBrainz's search score, 0 to 100, or None when it cannot be read."""
    if (type(value) is str and 0 < len(value) <= 3 and (value == "0" or value[0] != "0")
            and all("0" <= char <= "9" for char in value)):
        value = int(value)
    if type(value) is not int or not 0 <= value <= 100:
        return None
    return value


def _mb_groups(data):
    """The page's release groups, or None when the page cannot settle the search.

    Raises ValueError for a reply that is not one complete page. MusicBrainz
    reports how many groups matched and returns the best MB_LIMIT of them in
    descending score. A page cut short at that limit still holds every
    acceptable group when its last score is already below MIN_SCORE; any
    other cut-short page could hide a second acceptable group, so it names none.
    """
    if not isinstance(data, dict):
        raise ValueError("Invalid MusicBrainz response")
    count, groups = data.get("count"), data.get("release-groups")
    if (type(count) is not int or count < 0 or not isinstance(groups, list)
            or len(groups) != min(count, MB_LIMIT)):
        raise ValueError("Incomplete MusicBrainz search")
    if count > MB_LIMIT:
        last = 100
        for group in groups:
            score = _score(group.get("score")) if isinstance(group, dict) else None
            if score is None or score > last:
                return None
            last = score
        if last >= MIN_SCORE:
            return None
    return groups


def _select_group(groups, artist, album):
    """The one release group these candidates name for the album, or None.

    The search score only filters. A candidate must carry exactly the artist
    and the album title, or the title without a store label and then with the
    release type that label names. When several groups pass, a single one of
    the wanted type with no secondary type decides: an Album often shares its
    title with its own Single, EP, live set or remix album.
    """
    target_artist = _normal(artist)
    target = _identity(album, True)
    if _generic_artist(target_artist) or not target:
        return None
    base, kind = _strip_label(target)
    edition, removed = _strip_editions(base)
    wanted = kind or "Album"
    every, plain = [], []
    for group in groups:
        if not isinstance(group, dict):
            continue
        score = _score(group.get("score"))
        ident = group.get("id")
        if score is None or score < MIN_SCORE or not _valid_mbid(ident):
            continue
        secondary = group.get("secondary-types", [])
        if not isinstance(secondary, list) or "Compilation" in secondary:
            continue
        if not _artist_credit_matches(group.get("artist-credit"), target_artist):
            continue
        title = _identity(_text(group.get("title")), True)
        primary = group.get("primary-type")
        # The full title always counts. Without a store label it needs that
        # label's type. Without a packaging label it also needs to be free of
        # secondary types, and an Album or EP when no store label named a type:
        # one group covers every edition of an album, but a Single, live set or
        # remix album that shares the base title has a different cover.
        accepted = title == target or (kind is not None and title == base and primary == kind)
        if not accepted and removed and title == edition and not secondary:
            accepted = primary == kind if kind else primary in ("Album", "EP")
        if not accepted:
            continue
        ident = ident.lower()
        if ident not in every:
            every.append(ident)
        if not secondary and primary == wanted and ident not in plain:
            plain.append(ident)
    if len(every) == 1:
        return every[0]
    if len(every) > 1 and len(plain) == 1:
        return plain[0]
    return None


def _match_group(data, artist, album):
    try:
        groups = _mb_groups(data)
    except ValueError:
        return None
    return None if groups is None else _select_group(groups, artist, album)


def _apple_term(artist, album, title=None):
    """Plain search words in the player's own spelling, or None.

    The spelling is the catalog's own, so it is sent as it came. A title that
    is missing or unusable refuses only the titled words.
    """
    if (not _safe_text(artist) or not _safe_text(album)
            or _generic_artist(_normal(artist)) or not _normal(album)):
        return None
    words = artist + " "
    if title is not None:
        if not _safe_text(title) or not _normal(title):
            return None
        words += title + " "
    words += album
    return words if len(words.encode("utf-8")) <= MAX_TEXT else None


def _apple_search_url(url):
    # After the fixed endpoint only percent-encoded parameter text may follow.
    if not isinstance(url, str) or len(url) > MAX_URL or not url.startswith(APPLE_SEARCH):
        return False
    for char in url[len(APPLE_SEARCH):]:
        if not (_ascii_alnum(char) or char in "-_.~%=&"):
            return False
    return True


def _apple_art_url(url):
    # Only the image CDN's thumbnail form: https, a host of is1..is5-ssl.mzstatic.com,
    # plain path segments below /image/thumb/ and the square 100 px (as returned)
    # or 250 px (as shown) JPEG. No credentials, port, query, fragment, escape,
    # empty or dot-dot segment can name another host or leave that tree.
    if not isinstance(url, str) or len(url) > 512 or not url.startswith("https://is"):
        return False
    start = 11 + len(APPLE_ART_HOST)
    end = len(url) - len(APPLE_RETURNED)
    if (end <= start or url[10] not in "12345" or url[11:start] != APPLE_ART_HOST
            or url[end:] not in (APPLE_RETURNED, APPLE_SHOWN)
            or url[start] == "/" or url[end - 1] == "/"):
        return False
    previous = ""
    for char in url[start:end]:
        if not (_ascii_alnum(char) or char in "._-/") or (char in "./" and char == previous):
            return False
        previous = char
    return True


def _apple_sized(url):
    # The reply names the 100 px image; the same image is shown at 250 px.
    if not _apple_art_url(url) or not url.endswith(APPLE_RETURNED):
        return None
    url = url[:-len(APPLE_RETURNED)] + APPLE_SHOWN
    return url if _apple_art_url(url) else None


def _same_year(first, second):
    # A missing or malformed date proves nothing, not even against another.
    if (not isinstance(first, str) or not isinstance(second, str)
            or len(first) < 4 or len(second) < 4):
        return False
    for index in range(4):
        if not "0" <= first[index] <= "9" or first[index] != second[index]:
            return False
    return True


def _apple_results(data):
    """The reply's results when it is one complete page; ValueError otherwise."""
    if not isinstance(data, dict):
        raise ValueError("Invalid catalog response")
    count, results = data.get("resultCount"), data.get("results")
    if (type(count) is not int or count < 0 or count > APPLE_PAGE
            or not isinstance(results, list) or len(results) != count):
        raise ValueError("Incomplete catalog response")
    return results


def _apple_select(results, artist, album, title, stand_in=True):
    """Index of the result that supplies the cover, None, or AMBIGUOUS.

    Eligible: a collection id, an allowed artwork address, exactly the album,
    and exactly the artist as the track artist or as the collection artist.
    1. The first eligible result that is also the playing title wins: the
       track itself names its collection, whatever else shares the album's name.
    2. Otherwise another track of the album stands in, but only while every
       eligible result of another collection shows the first one's release
       year. Explicit and clean twins share a year and a cover.
    3. Otherwise the page may hold two albums of one name: AMBIGUOUS.
    Once a page of a lookup was AMBIGUOUS its later pages pass stand_in=False,
    so only the playing title can choose.
    """
    if not isinstance(results, list) or not results or len(results) > APPLE_PAGE:
        return None
    target_artist = _normal(artist)
    target_album = _identity(album, True)
    if _generic_artist(target_artist) or not target_album:
        return None
    target_title = _identity(_text(title), True)
    first = None
    one_album = True
    for index, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        collection = item.get("collectionId")
        # The short names are compared before the long artwork address is read.
        if (type(collection) is not int or not 0 < collection < 1 << 64
                or _identity(_text(item.get("collectionName")), True) != target_album
                or (_normal(_text(item.get("artistName"))) != target_artist
                    and _normal(_text(item.get("collectionArtistName"))) != target_artist)
                or not _apple_art_url(item.get("artworkUrl100"))):
            continue
        if target_title and _identity(_text(item.get("trackName")), True) == target_title:
            return index
        if first is None:
            first = (index, collection, item.get("releaseDate"))
        elif collection != first[1] and not _same_year(first[2], item.get("releaseDate")):
            one_album = False
    if first is None:
        return None
    if not one_album:
        return AMBIGUOUS
    return first[0] if stand_in else None


def _source_order():
    # "a" is Apple's catalog and "m" is MusicBrainz, in this app's order.
    return "am" if APPLE_CATALOG == 2 else "ma" if APPLE_CATALOG == 1 else "m"


def _long_number(body):
    # True when the reply's bytes hold 2 * LONG_NUMBER digits in a row, inside
    # a text or not. Such a run covers a multiple of LONG_NUMBER, so only
    # those bytes are looked at; around one that is a digit the run is measured.
    size = len(body)
    for start in range(0, size, LONG_NUMBER):
        if 48 <= body[start] <= 57:
            first = last = start
            while first > 0 and 48 <= body[first - 1] <= 57 and start - first < LONG_NUMBER:
                first -= 1
            while (last + 1 < size and 48 <= body[last + 1] <= 57
                    and last - first < 2 * LONG_NUMBER):
                last += 1
            if last - first + 1 >= 2 * LONG_NUMBER:
                return True
    return False


def _jpeg_size(path):
    try:
        return os.stat(path)[6]
    except OSError:
        return -1


def _jpeg_dimensions(data):
    if len(data) < 4 or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
        raise ValueError("Incomplete JPEG")
    offset = 2
    while offset + 4 <= len(data):
        if data[offset] != 255:
            raise ValueError("Invalid JPEG marker")
        marker = data[offset + 1]
        while marker == 255 and offset + 2 < len(data):
            offset += 1
            marker = data[offset + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            offset += 2
            continue
        length = (data[offset + 2] << 8) | data[offset + 3]
        if length < 2 or offset + 2 + length > len(data):
            raise ValueError("Invalid JPEG segment")
        if marker == 0xC2:
            raise ValueError("Progressive JPEG")
        if marker == 0xC0:
            if length < 8:
                raise ValueError("Invalid JPEG dimensions")
            height = (data[offset + 5] << 8) | data[offset + 6]
            width = (data[offset + 7] << 8) | data[offset + 8]
            if not (0 < width <= 320 and 0 < height <= 320):
                raise ValueError("JPEG dimensions out of range")
            return width, height, True
        if marker == 0xDA:
            break
        offset += length + 2
    raise ValueError("Expected baseline JPEG")


class Artwork:
    def __init__(self, directory="/state/bm83_art"):
        self.directory = directory
        self.request = None
        self.temp = None
        self.stage = ""
        self.key = None
        self.artist = self.album = self.title = ""
        self.path = None
        self.image = None
        self.message = "No cover"
        self.next_http = 0
        self.last_mb_at = None
        self.started = 0
        self._resume_after_connect = False
        self.group = None
        self.fallback_used = False
        self.wait_fallback = False
        self.busy = 0
        self.deezer_id = None
        self.hops = 0
        self.limit = 0
        # One lookup's way through the catalogs.
        self.sources = ""  # Catalogs still to ask: "a" Apple, "m" MusicBrainz.
        self.source = ""
        self._advance = False
        self.trouble = False
        self.reason = None
        self.apple_term = 0
        self.stand_in = True
        self.apple_bound = False
        self.apple_unreached = False
        self.apple_unreached_at = 0
        self.other_answered = False
        # Kept from one lookup to the next while the app runs.
        self.by_title = None
        self.follows = None  # Key of the album whose cover follows the playing title.
        self.apple_failures = 0
        self.apple_shut = False
        self.apple_shut_at = 0
        self.apple_calls = []
        self.clock_recovery = ClockRecovery() if callable(ClockRecovery) else None
        self.clock_request = None
        self._make_dir()

    def _make_dir(self):
        try:
            os.mkdir(self.directory)
        except OSError:
            pass
        apple = "a" in _source_order()
        try:
            for name in os.listdir(self.directory):
                # Unfinished downloads, and covers from a catalog this app no longer asks.
                if name.endswith(".tmp") or (not apple and name.endswith(".apple.jpg")):
                    self._remove_temp(self.directory + "/" + name)
        except OSError as error:
            if not error.args or error.args[0] not in (2, 3):
                print("BM83 artwork cache cleanup:", str(error)[:64])

    def _remove_temp(self, path):
        if not path:
            return
        try:
            os.remove(path)
        except OSError as error:
            if not error.args or error.args[0] != 2:
                print("BM83 artwork temp cleanup:", str(error)[:64])

    def _dispose_request(self):
        request, self.request = self.request, None
        path, self.temp = self.temp, None
        if request is not None:
            try:
                request.cancel()
            except Exception as error:
                print("BM83 artwork request cleanup:", str(error)[:64])
        self._remove_temp(path)

    def close(self):
        self.cancel()
        if callable(release_context):
            release_context()

    def _cache_key(self, artist, album):
        value = (_normal(artist) + "\0" + _normal(album, True)).encode("utf-8")
        return binascii.hexlify(hashlib.sha256(value).digest()[:8]).decode()

    def _path(self, key, suffix):
        return self.directory + "/" + key + suffix

    def _refuse(self, message):
        self.cancel()
        self.key = None
        self.artist = self.album = self.title = ""
        self.message = message

    def start(self, artist, album, now, title=""):
        if not isinstance(artist, str) or not isinstance(album, str) or not artist or not album:
            self._refuse("No album artwork")
            return
        if len(artist) > 96 or len(album) > 96:
            self._refuse("Artwork metadata too long")
            return
        if not _normal(album):
            # Spaces alone name no album.
            self._refuse("No album artwork")
            return
        if not isinstance(title, str) or len(title) > 96:
            title = ""
        key = self._cache_key(artist, album)
        if (key == self.key and (self.image is not None or self.stage)
                and not self.title_changed(title)):
            return
        # The lookup that this one replaces may have been cut short.
        self._apple_settle(now)
        self.cancel()
        self.key, self.artist, self.album, self.title = key, artist, album, title
        order = _source_order()
        # A cover kept from either catalog is this album's, whichever is asked first.
        for suffix in ((".apple.jpg", ".jpg") if order == "am"
                       else (".jpg", ".apple.jpg") if order == "ma" else (".jpg",)):
            cached = self._path(key, suffix)
            size = _jpeg_size(cached)
            if 4 <= size <= MAX_JPEG:
                try:
                    self.image = self._decode(cached)
                    self.path = cached
                    self.message = ""
                    return
                except Exception:
                    try:
                        os.remove(cached)
                    except OSError:
                        pass
        if _generic_artist(_normal(artist)):
            # "Various Artists" names no artist: no catalog can prove the album.
            self.message = "No matching cover"
            return
        self.started = now
        self.fallback_used = False
        self.busy = 0
        self.trouble = False
        self.reason = None
        self.stand_in = True
        self.apple_bound = False
        self.other_answered = False
        self.message = "Looking for cover..."
        self.sources = order
        self._advance = True
        self._drive(now)

    def title_changed(self, title):
        """True when the playing title chose the cover (or found none among two
        albums of one name) and a different title is playing now."""
        if self.by_title is None or self.stage or self._resume_after_connect:
            return False
        if not isinstance(title, str) or len(title) > 96:
            title = ""
        return title != self.title and _identity(title, True) != self.by_title

    def _drive(self, now):
        # Catalogs are started from here, one after another and never from
        # inside each other, so a lookup's call depth stays flat on the badge.
        while self._advance:
            self._advance = False
            self._next_source(now)

    def _source_over(self, trouble=False, reason=None):
        """This catalog supplies no cover; _drive() goes on to the next one.

        'trouble' means it could not answer, so nothing was learned from it.
        'reason' is the text of a request that could not even be set up.
        """
        self._dispose_request()
        self.stage = ""
        self.group = None
        if trouble:
            self.trouble = True
        self.reason = reason
        self._advance = True

    def _next_source(self, now):
        if not self.sources:
            self._finish(now)
            return
        self.source, self.sources = self.sources[0], self.sources[1:]
        self.message = "Looking for cover..."
        if self.source != "a":
            self._begin_mb(now, False)
        elif self._apple_open(now):
            self.apple_term = 0
            self._apple_next(now)
        else:
            # Apple turned this badge away a little while ago. The other
            # catalog still answers; a miss found this way may not be final.
            print("BM83 artwork: Apple is on hold")
            self._source_over(True)

    def _finish(self, now):
        """Every catalog of this lookup was asked and none supplied a cover."""
        self.stage = ""
        self.source = ""
        self._apple_settle(now)
        self._unresolved()
        self.message = self.reason or (
            "Artwork unavailable" if self.trouble else "No matching cover")

    def _unresolved(self):
        # A lookup has ended without a cover. Where Apple named two albums of
        # this name and the playing title chose neither, or where this album's
        # cover already followed the playing title, another track of the album
        # may still choose: a different title starts a new lookup.
        if not self.stand_in or self.follows == self.key:
            self.by_title = _identity(self.title, True)
            self.follows = self.key

    def _apple_open(self, now):
        # A shut gate opens APPLE_HOLD_MS after it shut. The first search after
        # that is a trial: the failure count stays until a search succeeds, so
        # one more failure shuts the gate again at once.
        if self.apple_shut and ((now - self.apple_shut_at) & 0xffffffff) >= APPLE_HOLD_MS:
            self.apple_shut = False
        return not self.apple_shut

    def _apple_note(self, answered, refused, now, status=None):
        """Record how one search ended. 'answered' is a page this app could
        read, with or without the album on it. 'refused' is Apple turning this
        client away, which shuts the gate without waiting for more failures."""
        if answered:
            self.apple_failures = 0
            self.apple_shut = False
            return
        if refused:
            self.apple_failures = APPLE_FAILURES
        elif self.apple_failures < APPLE_FAILURES:
            self.apple_failures += 1
        if self.apple_failures >= APPLE_FAILURES:
            if not self.apple_shut:
                print("BM83 artwork: Apple put on hold" + (", HTTP %d" % status if status else ""))
            self.apple_shut = True
            self.apple_shut_at = now

    def _apple_settle(self, now):
        # A search that never reached Apple counts against Apple only when
        # another host answered in the same lookup. With nothing answering,
        # the fault is this badge's connection and says nothing about Apple.
        if self.apple_unreached and self.other_answered:
            # Dated from the search that failed: the next start() may settle it
            # long after a lookup was cut short, and a deadline may be seen late.
            self._apple_note(False, False, self.apple_unreached_at)
        self.apple_unreached = False

    def _apple_next(self, now):
        """Ask Apple's next search of this lookup; with none left, Apple has no match."""
        # The titled words usually put the playing track first. The album
        # words alone serve a title the catalog spells differently or lacks.
        while self.apple_term < 2:
            term = self.apple_term
            self.apple_term += 1
            words = _apple_term(self.artist, self.album, self.title if term == 0 else None)
            if not words:
                continue
            calls = self.apple_calls
            if (len(calls) >= APPLE_CALLS
                    and ((now - calls[0]) & 0xffffffff) < APPLE_CALL_WINDOW_MS):
                # This minute's searches are used up, so nothing is learned.
                print("BM83 artwork: Apple search budget used up")
                self._source_over(True)
                return
            print("BM83 artwork: Apple search", term)
            self._ask(APPLE_SEARCH + "media=music&entity=song&country=US&limit=25&term="
                      + _url_encode(words), "apple-search", MAX_APPLE_JSON, now)
            return
        self._source_over()

    def _use_apple(self, data, now):
        results = _apple_results(data)
        # A complete page is an answer, whether or not the album is on it.
        self._apple_note(True, False, now)
        pick = _apple_select(results, self.artist, self.album, self.title, self.stand_in)
        if pick == AMBIGUOUS:
            if self.stand_in:
                self.stand_in = False
                print("BM83 artwork: Apple shows two albums of this name")
            pick = None
        url = None if pick is None else _apple_sized(results[pick].get("artworkUrl100"))
        if url is None:
            self._apple_next(now)
            return
        # The cover belongs to the playing track alone when only its title
        # could choose between two albums of one name.
        self.apple_bound = (not self.stand_in or _apple_select(
            results, self.artist, self.album, "", True) == AMBIGUOUS)
        self._ask(url, "apple-image", MAX_JPEG, now)

    def _begin_mb(self, now, fallback):
        if fetch is None:
            self._source_over(True, "Artwork needs internet")
            return
        if fallback:
            query = _fallback_query(self.artist, self.album)
            if not query:
                self._source_over()
                return
        else:
            query = ('releasegroup:' + _quote(_normal(self.album, True))
                     + ' AND artist:' + _quote(self.artist))
        if (self.last_mb_at is not None
                and ((now - self.last_mb_at) & 0xffffffff) < HTTP_GAP_MS):
            self.stage = "mb-wait"
            self.wait_fallback = fallback
            return
        url = ("https://musicbrainz.org/ws/2/release-group/?fmt=json&limit=%d&query=" % MB_LIMIT
               + _url_encode(query))
        self._ask(url, "mb-fallback" if fallback else "mb", MAX_MB_JSON, now)

    def _use_musicbrainz(self, data, stage, now):
        groups = _mb_groups(data)
        self.group = None if groups is None else _select_group(groups, self.artist, self.album)
        if self.group:
            self._ask("https://coverartarchive.org/release-group/" + self.group + "/front-250",
                      "caa", MAX_JPEG, now)
        elif data["count"] == 0 and stage == "mb" and not self.fallback_used:
            # Only a complete, empty strict search permits the one fallback
            # search. Ambiguity, a cut-short page and errors do not.
            self.fallback_used = True
            self._begin_mb(now, True)
        else:
            self._source_over()

    def _ask(self, url, stage, limit, now, hops=0):
        # A request that cannot be set up ends its catalog, not the lookup.
        if not self._request_url(url, stage, limit, now, hops):
            self._source_over(True, self.message)

    def _request_url(self, url, stage, limit, now, hops=0):
        """Set up one request. False, with the reason in 'message', when it cannot be."""
        json_stage = stage in JSON_STAGES
        if not _allowed_url(url, json_stage):
            self.message, self.stage = "Artwork source rejected", ""
            return False
        if fetch is None:
            self.message, self.stage = "Artwork needs internet", ""
            return False
        if not callable(getattr(fetch, "AsyncFetch", None)):
            self.message, self.stage = "Artwork needs bounded fetch support", ""
            return False
        if self.clock_recovery is not None and not clock_ready():
            # Configuration only. The authenticated-idle pump services NTP on
            # another frame, preserving control/release ordering and cache hits.
            self.clock_request = (url, stage, limit, hops)
            self.stage = "clock-wait"
            self.message = self.clock_recovery.message
            return True
        # Release previous response buffers before allocating another response.
        gc.collect()
        # Only a cover is written to storage as it arrives.
        self.temp = None if json_stage else self._path(self.key, ".tmp")
        try:
            if stage.startswith("mb"):
                self.last_mb_at = now
            self.request = BoundedRequest(
                url, {"User-Agent": APPLE_USER_AGENT if _apple_host(_host(url)) else USER_AGENT,
                      "Accept": "application/json" if json_stage else "image/jpeg"},
                self.temp, limit)
        except Exception as error:
            self.request = None
            self._remove_temp(self.temp)
            self.temp = None
            self.message = "Artwork: " + str(error)[:48]
            self.stage = ""
            return False
        if stage == "apple-search":
            # Counted when the search is set up, whatever becomes of it.
            self.apple_calls.append(now)
            if len(self.apple_calls) > APPLE_CALLS:
                del self.apple_calls[0]
        self.stage = stage
        self.limit = limit
        self.hops = hops
        self.next_http = now
        return True

    def _follow_redirect(self, now):
        if not getattr(self.request, "error", None):
            return False
        url = _redirect_url(self.request)
        if url is None:
            return False
        stage, limit, hops = self.stage, self.limit, self.hops + 1
        # A redirect stays within its catalog: Apple's hosts never hand a
        # request to another service, nor another service to Apple's.
        if (hops > MAX_REDIRECTS or not _allowed_url(url, stage in JSON_STAGES)
                or _apple_host(_host(url)) != stage.startswith("apple")):
            raise ValueError("Artwork redirect rejected")
        self._dispose_request()
        self._ask(url, stage, limit, now, hops)
        return True

    def _retry_busy(self, now):
        stage = self.stage
        status = getattr(getattr(self.request, "_fetch", None), "http_status", None)
        if (stage not in ("mb", "mb-fallback") or self.busy >= MB_RETRIES
                or not getattr(self.request, "error", None)
                or status not in BUSY_STATUSES):
            return False
        self.busy += 1
        print("BM83 artwork: MusicBrainz busy (%d), retry %d" % (status, self.busy))
        self._dispose_request()
        self.last_mb_at = now
        self._begin_mb(now, stage == "mb-fallback")
        return True

    def cancel(self):
        self._resume_after_connect = False
        self._dispose_request()
        self.stage = ""
        self.group = None
        self.image = None
        self.path = None
        self.clock_request = None
        self.sources = self.source = ""
        self._advance = False
        self.by_title = None

    def rearm_clock(self):
        if self.clock_recovery is not None:
            self.clock_recovery.rearm()

    def retry(self, now):
        if self.artist and self.album:
            self.key = None
            self.start(self.artist, self.album, now, self.title)

    def _decode(self, path):
        size = _jpeg_size(path)
        if not (4 <= size <= MAX_JPEG):
            raise ValueError("Invalid cached JPEG size")
        with open(path, "rb") as file:
            data = file.read(MAX_JPEG + 1)
        if len(data) != size or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
            raise ValueError("Invalid JPEG")
        width, height, baseline = _jpeg_dimensions(data)
        if not baseline:
            raise ValueError("Progressive JPEG")
        return image.load(data, width, height)  # noqa: F821 - image is supplied by badge firmware

    def _complete_file(self, now):
        request = self.request
        if request is None:
            return None
        error = getattr(request, "error", None)
        if error:
            raise ValueError(str(error)[:64])
        stage = self.stage
        if stage in JSON_STAGES:
            self.request = None
            # The request has already held the reply to its limit. Only the
            # reply is kept: with the request let go, the fetch and its own
            # buffer can be collected when the parser needs room.
            body, request.body = request.body, None
            request = None
            if _long_number(body):
                raise ValueError("Artwork JSON number too long")
            body = body.decode("utf-8")
            return json.loads(body)
        size = _jpeg_size(self.temp)
        if size < 0:
            return None
        if size > self.limit:
            raise ValueError("Artwork response too large")
        self.request = None
        if stage == "caa" or stage == "apple-image":
            self._show_cover(stage, now)
            return None
        if stage in ("deezer-image", "deezer-canonical"):
            try:
                self._show_cover(stage, now)
            except Exception:
                if self.deezer_id and stage == "deezer-image":
                    self._ask("https://api.deezer.com/album/%d/image" % self.deezer_id,
                              "deezer-canonical", MAX_JPEG, now)
                    return None
                raise
            return None
        raise ValueError("Unknown artwork stage")

    def _show_cover(self, stage, now):
        """Decode the downloaded cover, show it and keep it for next time."""
        try:
            decoded = self._decode(self.temp)
        except Exception:
            self._remove_temp(self.temp)
            raise
        apple = stage == "apple-image"
        # A cover that only the playing title could choose belongs to that
        # track, not to every album of this name: it is shown but not kept.
        bound = apple and self.apple_bound
        path = None
        if not bound:
            path = self._keep(self._path(self.key, ".apple.jpg" if apple else ".jpg"))
        self._remove_temp(self.temp)
        self.temp = None
        self.path = path
        self.image = decoded
        self.message = ""
        self.stage = ""
        self.sources = self.source = ""
        self.by_title = _identity(self.title, True) if bound else None
        # A cover that is the whole album's ends the following of that album.
        if bound:
            self.follows = self.key
        elif self.follows == self.key:
            self.follows = None
        self._apple_settle(now)
        print("BM83 artwork: cover from",
              "Apple" if apple else "the Cover Art Archive" if stage == "caa" else "Deezer")
        if path:
            self._trim_cache()

    def _keep(self, path):
        """Move the finished download into the cache; None when it cannot be kept.

        The cover is already decoded, so a cache that is full or cannot be
        written costs only the next lookup, never the cover on the screen.
        """
        try:
            try:
                os.rename(self.temp, path)
            except OSError:
                with open(self.temp, "rb") as source:
                    data = source.read(self.limit + 1)
                with open(path, "wb") as target:
                    target.write(data)
            return path
        except (OSError, MemoryError) as error:
            print("BM83 artwork: cover not kept:", str(error)[:48])
            self._remove_temp(path)
            return None

    def _start_deezer(self, now):
        # Deezer's fielded artist:/album: album search returns nothing; plain text
        # works and _use_deezer then requires an exact artist and title match.
        query = self.artist + " " + _source_album(self.album)[0]
        url = "https://api.deezer.com/search/album?limit=8&q=" + _url_encode(query)
        self._ask(url, "deezer-search", MAX_JSON, now)

    def _trim_cache(self):
        try:
            names = [name for name in os.listdir(self.directory) if name.endswith(".jpg")]
            extra = len(names) - CACHE_COUNT
            if extra <= 0:
                return
            # The oldest covers go first, by the time each was written and then
            # by name. The cover being shown is never among them.
            shown = self.key + "." if self.key else None
            old = []
            for name in names:
                if shown and name.startswith(shown):
                    continue
                try:
                    written = os.stat(self.directory + "/" + name)[8]
                except (OSError, IndexError):
                    written = 0
                old.append((written, name))
            old.sort()
            for _, name in old[:extra]:
                os.remove(self.directory + "/" + name)
        except OSError:
            return

    def step(self, now, connected):
        self._pump(now, connected)
        self._drive(now)

    def _pump(self, now, connected):
        if self._resume_after_connect:
            if connected:
                self._resume_after_connect = False
                self.start(self.artist, self.album, now, self.title)
            return
        if not self.stage:
            return
        if not connected:
            resume = bool(self.artist and self.album)
            self.message = "Artwork needs internet"
            self.cancel()
            self._resume_after_connect = resume
            return
        if self.stage == "clock-wait":
            if self.clock_recovery.step(now):
                url, stage, limit, hops = self.clock_request
                self.clock_request = None
                self.started = now
                self._ask(url, stage, limit, now, hops)
            else:
                self.message = self.clock_recovery.message
            return
        if ((now - self.started) & 0xffffffff) > 45000:
            self.message = "Artwork lookup timed out"
            # The lookup ends between two of its steps. What _finish does for
            # one that ran out of catalogs is done here as well.
            self._apple_settle(now)
            self.cancel()
            self._unresolved()
            return
        if self.stage == "mb-wait":
            if (self.last_mb_at is None
                    or ((now - self.last_mb_at) & 0xffffffff) >= HTTP_GAP_MS):
                self.stage = ""
                self._begin_mb(now, self.wait_fallback)
            return
        if self.request is not None:
            if self.temp and _jpeg_size(self.temp) > self.limit:
                self.message = "Artwork response too large"
                self.cancel()
                return
            # The adapter pumps one cooperative step and latches success/error.
            # Otherwise the cooperative fetch advances again on the next frame.
            if self.request or getattr(self.request, "error", None):
                self._request_done(now)

    def _request_done(self, now):
        """One request has ended, well or badly: act on it for its stage."""
        stage = self.stage
        # None until the reply's status line and headers have arrived.
        status = getattr(getattr(self.request, "_fetch", None), "http_status", None)
        if type(status) is int and not stage.startswith("apple"):
            self.other_answered = True
        try:
            if self._follow_redirect(now) or self._retry_busy(now):
                return
            result = self._complete_file(now)
            if stage == "apple-search":
                self._use_apple(result, now)
            elif stage in ("mb", "mb-fallback"):
                self._use_musicbrainz(result, stage, now)
            elif stage == "deezer-search":
                self._use_deezer(result, now)
        except Exception as error:
            print("BM83 artwork:", str(error)[:80])
            self._request_failed(stage, status, now)

    def _request_failed(self, stage, status, now):
        if stage == "caa" and self.group:
            # A proven MusicBrainz album whose Cover Art Archive image is
            # missing or unusable: Deezer may hold the same album's cover.
            if status != 404:
                self.trouble = True
            self._dispose_request()
            self._remove_temp(self.path)
            self.path = None
            self._start_deezer(now)
            return
        if stage == "apple-search":
            if type(status) is int:
                # Apple replied, but not with a page this app can use. It
                # reports a client over its rate limit with 403.
                self._apple_note(False, status in (403, 429), now, status)
            else:
                self.apple_unreached = True
                self.apple_unreached_at = now
        # A cover address that answers 404 is a definite "no image".
        self._source_over(not (stage in IMAGE_STAGES and status == 404))

    def _use_deezer(self, data, now):
        if not isinstance(data, dict) or type(data.get("total")) is not int:
            raise ValueError("Invalid Deezer response")
        entries = data.get("data")
        if not isinstance(entries, list) or data["total"] != len(entries) or len(entries) > 8:
            raise ValueError("Incomplete Deezer response")
        found = []
        artist_key, album_key = _normal(self.artist), _identity(self.album, True)
        for item in entries:
            if not isinstance(item, dict) or item.get("type") != "album":
                continue
            title, artist = item.get("title"), item.get("artist")
            if not isinstance(title, str) or not isinstance(artist, dict) or not isinstance(artist.get("name"), str):
                continue
            base, kind = _source_album(self.album)
            album_match = _identity(title, True) == album_key
            if kind:
                album_match = album_match or (
                    _identity(title, True) == _identity(base, True)
                    and item.get("record_type") == kind.lower())
            cover = item.get("cover_medium")
            if (_normal(artist["name"]) == artist_key and album_match
                    and type(item.get("id")) is int and item["id"] > 0
                    and isinstance(cover, str)
                    and cover.startswith("https://cdn-images.dzcdn.net/images/cover/")):
                found.append((item["id"], cover))
        if len(found) != 1:
            self._source_over()
            return
        self.deezer_id, url = found[0]
        self._ask(url, "deezer-image", MAX_JPEG, now)

    def set_result(self, value):
        """Test seam for deterministic simulator sample-state injection."""
        self.cancel()
        self.artist = value.get("artist", "")
        self.album = value.get("album", "")
        self.message = "No cover"
