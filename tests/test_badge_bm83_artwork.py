"""Offline resource-lifecycle tests for badge artwork's bounded fetch adapter.

CatalogLookupTests then drives whole lookups through Apple's catalog,
MusicBrainz, the Cover Art Archive and Deezer against scripted replies.
"""

import importlib.util
import json
import os
from pathlib import Path
import random
import re
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import weakref


ROOT = Path(__file__).resolve().parents[1]
APP = next(path for path in (
    ROOT / "addons/universe-badge/apps/bm83_remote",
    ROOT / "badge/apps/bm83_remote",
) if path.is_dir())
SPEC = importlib.util.spec_from_file_location("badge_artwork_bounds", APP / "artwork.py")
artwork = importlib.util.module_from_spec(SPEC)
with patch.dict(sys.modules, {"fetch": None}):
    SPEC.loader.exec_module(artwork)


class FakeCore:
    instances = []

    def __init__(self, host, use_tls, max_bytes, timeout):
        self.host = host
        self.use_tls = use_tls
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.body = b""
        self.done = False
        self.updates = 0
        self.resets = 0
        self.actions = []
        self.http_status = 200
        self.http_response_headers = {}
        self.__class__.instances.append(self)

    def fetch(self, path, headers):
        self.path, self.headers = path, headers

    def update(self):
        self.updates += 1
        if not self.actions:
            return
        action = self.actions.pop(0)
        if isinstance(action, Exception):
            raise action
        self.body = action
        self.done = True

    def reset(self):
        self.resets += 1
        self.done = False


# A complete baseline JPEG header for a 250 x 250 image, and one for 100 x 100.
JPEG = b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\xfa\x00\xfa\x01\x01\x11\x00\xff\xd9"
SMALL_JPEG = b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x64\x00\x64\x01\x01\x11\x00\xff\xd9"
GROUP_A = "a1234567-1234-1234-1234-123456789abc"
GROUP_B = "b1234567-1234-1234-1234-123456789abc"
APPLE = "itunes.apple.com"
APPLE_IMAGES = "is1-ssl.mzstatic.com"
MUSICBRAINZ = "musicbrainz.org"
ARCHIVE = "coverartarchive.org"
DEEZER = "api.deezer.com"
APPLE_SEARCH = "/search?media=music&entity=song&country=US&limit=25&term="
MB_SEARCH = "/ws/2/release-group/?fmt=json&limit=8&query="
# The address a catalog reply names, and the path the same cover is asked at.
ART = "https://is1-ssl.mzstatic.com/image/thumb/Music/v4/aa/bb/%s.jpg/100x100bb.jpg"
SHOWN = "/image/thumb/Music/v4/aa/bb/%s.jpg/250x250bb.jpg"
DEEZER_COVER = "https://cdn-images.dzcdn.net/images/cover/abc/250x250-000000-80-0-0.jpg"


def song(collection=11, title="Song", album="Album", artist="Artist", year="2010", art="cover"):
    """One track of an Apple catalog reply."""
    return {"collectionId": collection, "trackName": title, "collectionName": album,
            "artistName": artist, "releaseDate": year + "-01-01T08:00:00Z",
            "artworkUrl100": ART % art}


def songs(*items):
    return {"resultCount": len(items), "results": list(items)}


def group(ident=GROUP_A, title="Album", artist="Artist", score=100, primary="Album",
          secondary=None):
    """One release group of a MusicBrainz search reply."""
    item = {"id": ident, "title": title, "score": score, "primary-type": primary,
            "artist-credit": [{"name": artist, "artist": {"name": artist}}]}
    if secondary is not None:
        item["secondary-types"] = secondary
    return item


def groups(*items, count=None):
    return {"count": len(items) if count is None else count, "release-groups": list(items)}


def scored_page(scores, count):
    """The wanted album with the first score, then other albums with the rest."""
    items = [group(score=scores[0])]
    for number, score in enumerate(scores[1:], 1):
        items.append(group("%08d-1234-1234-1234-123456789abc" % number,
                           "Other %d" % number, score=score))
    return groups(*items, count=count)


def deezer_album(title="Album", artist="Artist", ident=7, kind="album"):
    return {"type": "album", "id": ident, "title": title, "artist": {"name": artist},
            "record_type": kind, "cover_medium": DEEZER_COVER}


def deezer(*items):
    return {"total": len(items), "data": list(items)}


class ArtworkBoundsTests(unittest.TestCase):
    def setUp(self):
        FakeCore.instances = []
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.destination = Path(self.directory.name) / "cover.tmp"
        self.fetch_patch = patch.object(artwork, "fetch", SimpleNamespace(AsyncFetch=FakeCore))
        self.fetch_patch.start()
        self.addCleanup(self.fetch_patch.stop)
        # Explicit host-only seam: never instantiate badge TLS or real sockets.
        factory_patch = patch.object(
            artwork, "verified_factory",
            lambda *args, **kwargs: artwork.fetch.AsyncFetch(*args, **kwargs))
        factory_patch.start()
        self.addCleanup(factory_patch.stop)
        # These tests pin one request's lifecycle, through MusicBrainz alone.
        # CatalogLookupTests covers the lookups that also ask Apple's catalog.
        catalog_patch = patch.object(artwork, "APPLE_CATALOG", 0)
        catalog_patch.start()
        self.addCleanup(catalog_patch.stop)

    def request(self, limit=16):
        return artwork.BoundedRequest("https://musicbrainz.org/path?q=1", {},
                                      str(self.destination), limit)

    def active_lookup(self, stage="mb", limit=None):
        app = artwork.Artwork(self.directory.name)
        app.key = "test"
        app._request_url("https://musicbrainz.org/path", stage,
                         artwork.MAX_JSON if limit is None else limit, 0)
        return app, FakeCore.instances[-1]

    def test_unbounded_only_fetch_api_is_never_dispatched(self):
        unbounded_url = Mock(side_effect=AssertionError("unbounded fetch must not start"))
        with patch.object(artwork, "fetch", SimpleNamespace(url=unbounded_url)):
            app = artwork.Artwork(self.directory.name)
            app.key = "test"
            app._request_url("https://musicbrainz.org/path", "mb", artwork.MAX_JSON, 0)
        unbounded_url.assert_not_called()
        self.assertIsNone(app.request)
        self.assertIsNone(app.temp)
        self.assertEqual(app.stage, "")
        self.assertIn("bounded fetch", app.message)

    def test_clock_wait_defers_https_and_ntp_does_not_share_a_fetch_turn(self):
        clock_ok = [False]
        recovery = SimpleNamespace(message="Artwork needs a valid UTC clock",
                                   step=Mock(return_value=False), rearm=Mock())
        with patch.object(artwork, "ClockRecovery", return_value=recovery), \
                patch.object(artwork, "clock_ready", side_effect=lambda: clock_ok[0]):
            app = artwork.Artwork(self.directory.name)
            app.start("Artist", "Album", 0)
            self.assertEqual(app.stage, "clock-wait")
            self.assertEqual(FakeCore.instances, [])
            recovery.step.assert_not_called()
            app.step(1, True)
            recovery.step.assert_called_once_with(1)
            self.assertEqual(FakeCore.instances, [])
            # A later frame sees the now-valid UTC clock and only configures I/O.
            clock_ok[0] = True
            recovery.step.return_value = True
            app.step(2, True)
            self.assertEqual(app.stage, "mb")
            self.assertEqual(len(FakeCore.instances), 1)
            self.assertEqual(FakeCore.instances[0].updates, 0)

    def test_clock_wait_cancel_rearm_and_cached_cover_preserve_no_io(self):
        recovery = SimpleNamespace(message="Artwork needs a valid UTC clock",
                                   step=Mock(return_value=False), rearm=Mock())
        with patch.object(artwork, "ClockRecovery", return_value=recovery), \
                patch.object(artwork, "clock_ready", return_value=False):
            app = artwork.Artwork(self.directory.name)
            app.start("Artist", "Album", 0)
            app.step(1, False)
            self.assertIsNone(app.clock_request)
            recovery.step.assert_not_called()

            app.rearm_clock()
            recovery.rearm.assert_called_once_with()
            recovery.step.assert_not_called()
            app.step(2, True)
            self.assertEqual(app.stage, "clock-wait")
            recovery.step.assert_not_called()
            # Cached artwork remains useful even if the clock cannot sync.
            app.cancel()
            key = app._cache_key("Artist", "Album")
            Path(app._path(key, ".jpg")).write_bytes(b"cache")
            decoded = object()
            with patch.object(app, "_decode", return_value=decoded):
                app.start("Artist", "Album", 3)
            self.assertIs(app.image, decoded)
            self.assertEqual(app.stage, "")
            self.assertEqual(FakeCore.instances, [])
            recovery.step.assert_not_called()

    def test_app_exit_closes_request_before_releasing_cached_tls_context(self):
        app, core = self.active_lookup()
        def release():
            self.assertIsNone(app.request)
            self.assertEqual(core.resets, 1)
        with patch.object(artwork, "release_context", side_effect=release) as drop:
            app.close()
        drop.assert_called_once_with()

    def test_constructor_without_size_controls_is_rejected_before_fetch(self):
        class LegacyCore:
            calls = 0

            def __init__(self, host, use_tls):
                LegacyCore.calls += 1

        with patch.object(artwork, "fetch", SimpleNamespace(AsyncFetch=LegacyCore)):
            with self.assertRaisesRegex(ValueError, "bounded fetch"):
                self.request()
        self.assertEqual(LegacyCore.calls, 0)
        self.assertFalse(self.destination.exists())

    def test_missing_reset_api_is_rejected_without_dispatch(self):
        core = SimpleNamespace(fetch=Mock(), update=Mock())
        factory = Mock(return_value=core)
        with patch.object(artwork, "fetch", SimpleNamespace(AsyncFetch=factory)):
            with self.assertRaisesRegex(ValueError, "bounded fetch"):
                self.request()
        core.fetch.assert_not_called()
        core.update.assert_not_called()

    def test_stage_limit_and_inactivity_timeout_are_set_before_io(self):
        for stage, limit in (("mb", artwork.MAX_JSON), ("caa", artwork.MAX_JPEG)):
            with self.subTest(stage=stage):
                app, core = self.active_lookup(stage, limit)
                self.assertEqual(core.max_bytes, limit)
                self.assertEqual(core.timeout, artwork.FETCH_TIMEOUT_SECONDS)
                self.assertTrue(core.use_tls)
                self.assertEqual(core.updates, 0)
                if stage == "mb":
                    # A catalog's reply has no file of its own: it stays in memory.
                    self.assertIsNone(app.temp)
                else:
                    self.assertFalse(Path(app.temp).exists())
                app.cancel()
                self.assertEqual(core.resets, 1)

    def test_setup_failure_resets_before_propagating(self):
        class FailingSetupCore(FakeCore):
            def fetch(self, path, headers):
                raise ValueError("setup failed")

        with patch.object(artwork, "fetch", SimpleNamespace(AsyncFetch=FailingSetupCore)):
            with self.assertRaisesRegex(ValueError, "setup failed"):
                self.request()
        self.assertEqual(FailingSetupCore.instances[-1].resets, 1)
        self.assertEqual(FailingSetupCore.instances[-1].updates, 0)

    def test_finished_response_writes_once_and_truthiness_does_not_repump(self):
        request = self.request()
        core = FakeCore.instances[-1]
        core.actions = [b"cover"]
        self.assertFalse(request.done)
        self.assertTrue(bool(request))
        self.assertTrue(request.done)
        self.assertTrue(bool(request))
        self.assertEqual(self.destination.read_bytes(), b"cover")
        self.assertEqual(core.updates, 1)
        self.assertEqual(core.resets, 1)

    def test_error_is_stable_and_resets_the_active_operation(self):
        request = self.request()
        core = FakeCore.instances[-1]
        error = OSError("network failed")
        core.actions = [error]
        self.assertFalse(bool(request))
        self.assertFalse(bool(request))
        self.assertTrue(request.done)
        self.assertIs(request.error, error)
        self.assertEqual(core.updates, 1)
        self.assertEqual(core.resets, 1)
        self.assertFalse(self.destination.exists())

    def test_completed_overlimit_body_is_not_written(self):
        request = self.request(limit=4)
        core = FakeCore.instances[-1]
        core.actions = [b"oversized"]
        self.assertFalse(bool(request))
        self.assertIsInstance(request.error, ValueError)
        self.assertEqual(core.resets, 1)
        self.assertFalse(self.destination.exists())

    def test_a_reply_without_a_destination_is_kept_in_memory_as_a_copy(self):
        request = artwork.BoundedRequest("https://musicbrainz.org/path?q=1", {}, None, 16)
        core = FakeCore.instances[-1]
        # The firmware hands over a view of a buffer that it goes on owning.
        buffer = bytearray(b'{"count": 0}')
        core.actions = [memoryview(buffer)]
        self.assertIsNone(request.body)
        self.assertTrue(bool(request))
        self.assertTrue(request.done)
        buffer[:] = b"x" * len(buffer)
        self.assertEqual(request.body, b'{"count": 0}')
        self.assertIs(type(request.body), bytes)
        self.assertTrue(bool(request))
        self.assertEqual(core.updates, 1)
        self.assertEqual(core.resets, 1)
        self.assertEqual(os.listdir(self.directory.name), [])

    def test_an_overlimit_reply_is_not_kept_in_memory(self):
        request = artwork.BoundedRequest("https://musicbrainz.org/path?q=1", {}, None, 4)
        core = FakeCore.instances[-1]
        core.actions = [b"oversized"]
        self.assertFalse(bool(request))
        self.assertIsInstance(request.error, ValueError)
        self.assertIsNone(request.body)
        self.assertEqual(core.resets, 1)

    def test_a_reply_of_exactly_its_limit_is_kept_and_one_byte_more_is_not(self):
        for size, kept in ((16, True), (17, False)):
            request = artwork.BoundedRequest("https://musicbrainz.org/path?q=1", {}, None, 16)
            FakeCore.instances[-1].actions = [b" " * size]
            self.assertEqual(bool(request), kept, size)
            self.assertEqual(request.body, b" " * 16 if kept else None, size)

    def test_reset_failure_is_latched_as_error_without_repumping(self):
        request = self.request()
        core = FakeCore.instances[-1]
        core.actions = [b"cover"]
        with patch.object(core, "reset", side_effect=OSError("reset failed")):
            self.assertFalse(bool(request))
            self.assertFalse(bool(request))
        self.assertIsInstance(request.error, OSError)
        self.assertEqual(core.updates, 1)

    def test_unfinished_overlimit_error_cancels_without_abandoned_transfer(self):
        app, core = self.active_lookup("caa", artwork.MAX_JPEG)
        core.actions = [ValueError("Response exceeds max_bytes")]
        app.step(1, True)
        self.assertIsNone(app.request)
        self.assertEqual(app.stage, "")
        self.assertFalse(hasattr(app, "abandoned"))
        self.assertGreaterEqual(core.resets, 1)
        self.assertFalse((Path(self.directory.name) / "test.tmp").exists())
        app._request_url("https://musicbrainz.org/new", "mb", artwork.MAX_JSON, 2)
        self.assertIsNotNone(app.request)
        self.assertEqual(len(FakeCore.instances), 2)

    def test_total_deadline_stops_an_unfinished_operation(self):
        app, core = self.active_lookup()
        app.step(1, True)
        self.assertEqual(core.updates, 1)
        app.step(45001, True)
        self.assertEqual(app.message, "Artwork lookup timed out")
        self.assertIsNone(app.request)
        self.assertEqual(app.stage, "")
        self.assertEqual(core.resets, 1)
        app.step(100000, True)
        self.assertEqual(core.updates, 1)

    def test_explicit_cancel_never_pumps_the_request_again(self):
        request = self.request()
        core = FakeCore.instances[-1]
        request.cancel()
        self.assertFalse(bool(request))
        self.assertTrue(request.done)
        self.assertEqual(core.updates, 0)
        self.assertEqual(core.resets, 1)

    def test_total_deadline_survives_tick_wrap(self):
        app, core = self.active_lookup()
        app.started = 0xfffffff0
        app.step((app.started + 45001) & 0xffffffff, True)
        self.assertEqual(app.message, "Artwork lookup timed out")
        self.assertIsNone(app.request)
        self.assertEqual(core.updates, 0)
        self.assertEqual(core.resets, 1)

    def test_musicbrainz_wait_preserves_gap_across_tick_wrap(self):
        app = artwork.Artwork(self.directory.name)
        app.key, app.artist, app.album = "test", "Artist", "Album"
        app.started = app.last_mb_at = 0xfffffff0
        app._begin_mb((app.started + 500) & 0xffffffff, False)
        self.assertEqual(app.stage, "mb-wait")
        app.step((app.started + 1000) & 0xffffffff, True)
        self.assertEqual(app.stage, "mb-wait")
        self.assertEqual(FakeCore.instances, [])
        app.step((app.started + artwork.HTTP_GAP_MS) & 0xffffffff, True)
        self.assertEqual(app.stage, "mb")
        self.assertIsNotNone(app.request)
        self.assertEqual(len(FakeCore.instances), 1)

    def test_musicbrainz_wait_obeys_total_deadline_after_tick_wrap(self):
        app = artwork.Artwork(self.directory.name)
        app.started = app.last_mb_at = 0xfffffff0
        app.stage, app.wait_fallback = "mb-wait", False
        app.step((app.started + 45001) & 0xffffffff, True)
        self.assertEqual(app.message, "Artwork lookup timed out")
        self.assertEqual(app.stage, "")
        self.assertEqual(FakeCore.instances, [])

    def test_musicbrainz_wait_stops_when_disconnected(self):
        app = artwork.Artwork(self.directory.name)
        app.stage, app.wait_fallback = "mb-wait", False
        app.step(1, False)
        self.assertEqual(app.message, "Artwork needs internet")
        self.assertEqual(app.stage, "")
        self.assertEqual(FakeCore.instances, [])

    def test_redirect_status_and_headers_survive_socket_reset(self):
        request = self.request()
        core = FakeCore.instances[-1]
        core.http_status = 302
        core.http_response_headers = {"Location": "https://archive.org/cover.jpg"}
        core.actions = [ValueError("HTTP 302")]
        self.assertFalse(bool(request))
        self.assertEqual(artwork._redirect_url(request), "https://archive.org/cover.jpg")
        self.assertEqual(core.resets, 1)

    def test_valid_cached_artwork_does_not_require_fetch_support(self):
        app = artwork.Artwork(self.directory.name)
        key = app._cache_key("Artist", "Album")
        cached = Path(app._path(key, ".jpg"))
        cached.write_bytes(b"cached image")
        decoded = object()
        url = Mock(side_effect=AssertionError("cached art must not fetch"))
        with patch.object(artwork, "fetch", SimpleNamespace(url=url)):
            with patch.object(app, "_decode", return_value=decoded):
                app.start("Artist", "Album", 0)
        self.assertIs(app.image, decoded)
        self.assertEqual(app.path, str(cached))
        self.assertEqual(app.message, "")
        url.assert_not_called()

    def test_invalid_metadata_clears_identity_so_retry_cannot_restore_old_cover(self):
        for artist, album in (("", "Album"), ("Artist", ""), (None, "Album"),
                              ("Artist", 5), ("x" * 97, "Album"), ("Artist", "x" * 97)):
            with self.subTest(artist=artist, album=album):
                FakeCore.instances = []
                app = artwork.Artwork(self.directory.name)
                app.start("Previous artist", "Previous album", 0)
                previous = FakeCore.instances[-1]
                app.image, app.path = object(), "previous.jpg"
                app.start(artist, album, 1)
                app.retry(2)
                self.assertIsNone(app.key)
                self.assertEqual(app.artist, "")
                self.assertEqual(app.album, "")
                self.assertIsNone(app.image)
                self.assertIsNone(app.path)
                self.assertIsNone(app.request)
                self.assertEqual(app.stage, "")
                self.assertEqual(len(FakeCore.instances), 1)
                self.assertEqual(previous.resets, 1)

    def test_interrupted_lookup_resumes_same_identity_exactly_once(self):
        app = artwork.Artwork(self.directory.name)
        app.start("Artist", "Album", 0)
        original_key = app.key
        previous = FakeCore.instances[-1]
        app.step(100, False)
        self.assertTrue(app._resume_after_connect)
        self.assertIsNone(app.request)
        self.assertEqual(previous.resets, 1)
        app.step(1000, False)
        self.assertEqual(len(FakeCore.instances), 1)
        app.step(2000, True)
        self.assertFalse(app._resume_after_connect)
        self.assertEqual((app.artist, app.album, app.key), ("Artist", "Album", original_key))
        self.assertEqual(app.started, 2000)
        self.assertIsNotNone(app.request)
        self.assertEqual(len(FakeCore.instances), 2)
        resumed = FakeCore.instances[-1]
        app.step(2001, True)
        app.step(2002, True)
        self.assertEqual(len(FakeCore.instances), 2)
        self.assertEqual(resumed.updates, 2)

    def test_long_outage_resumes_with_a_fresh_lookup_budget(self):
        app = artwork.Artwork(self.directory.name)
        app.start("Artist", "Album", 0)
        app.step(100, False)
        app.step(100000, True)
        resumed = FakeCore.instances[-1]
        app.step(100001, True)
        self.assertEqual(app.started, 100000)
        self.assertEqual(app.stage, "mb")
        self.assertEqual(resumed.updates, 1)
        self.assertEqual(resumed.resets, 0)

    def test_explicit_cancel_and_close_prevent_connectivity_resume(self):
        for action in ("cancel", "close"):
            with self.subTest(action=action):
                FakeCore.instances = []
                app = artwork.Artwork(self.directory.name)
                app.start("Artist", "Album", 0)
                app.step(100, False)
                getattr(app, action)()
                app.step(2000, True)
                self.assertFalse(app._resume_after_connect)
                self.assertIsNone(app.request)
                self.assertEqual(len(FakeCore.instances), 1)

    def test_invalid_metadata_clears_an_interrupted_lookup_resume(self):
        app = artwork.Artwork(self.directory.name)
        app.start("Artist", "Album", 0)
        app.step(100, False)
        app.start("", "", 200)
        app.step(2000, True)
        self.assertFalse(app._resume_after_connect)
        self.assertEqual((app.artist, app.album), ("", ""))
        self.assertIsNone(app.request)
        self.assertEqual(len(FakeCore.instances), 1)

    def test_completed_cached_cover_is_not_refetched_after_connectivity_change(self):
        app = artwork.Artwork(self.directory.name)
        key = app._cache_key("Artist", "Album")
        Path(app._path(key, ".jpg")).write_bytes(b"cached image")
        decoded = object()
        with patch.object(app, "_decode", return_value=decoded):
            app.start("Artist", "Album", 0)
        app.step(100, False)
        app.step(2000, True)
        self.assertIs(app.image, decoded)
        self.assertFalse(app._resume_after_connect)
        self.assertEqual(FakeCore.instances, [])

    def test_unsupported_fetch_is_stable_across_reconnects(self):
        unbounded_url = Mock(side_effect=AssertionError("unbounded fetch must not start"))
        with patch.object(artwork, "fetch", SimpleNamespace(url=unbounded_url)):
            app = artwork.Artwork(self.directory.name)
            app.start("Artist", "Album", 0)
            original_message = app.message
            for now, connected in ((100, False), (2000, True), (2100, True),
                                   (3000, False), (4000, True)):
                app.step(now, connected)
        self.assertFalse(app._resume_after_connect)
        self.assertIsNone(app.request)
        self.assertEqual(app.message, original_message)
        self.assertIn("bounded fetch", app.message)
        unbounded_url.assert_not_called()

    def test_non_connectivity_failure_does_not_arm_reconnect_resume(self):
        app = artwork.Artwork(self.directory.name)
        app.start("Artist", "Album", 0)
        FakeCore.instances[-1].actions = [OSError("request failed")]
        app.step(1, True)
        for now, connected in ((2, True), (100, False), (2000, True)):
            app.step(now, connected)
        self.assertFalse(app._resume_after_connect)
        self.assertIsNone(app.request)
        self.assertEqual(len(FakeCore.instances), 1)


class CatalogLookupTests(unittest.TestCase):
    """Whole lookups through their catalogs, one scripted reply at a time."""

    # Ways a catalog can fail to answer. None of them says the album has no cover.
    FAILURES = (("refused", {"status": 403}), ("server error", {"status": 500}),
                ("unreached", {"reached": False}), ("damaged page", {"body": b"{"}),
                ("incomplete page", {"body": {"resultCount": 2, "results": []}}),
                ("oversized page", {"body": b" " * (artwork.MAX_APPLE_JSON + 1)}),
                # A whole, empty page followed by one byte that is no text.
                ("page that is not text", {"body": b'{"resultCount": 0, "results": []}\xff'}))

    def setUp(self):
        FakeCore.instances = []
        self.now = 0
        self.log = []
        for name, value in (
                ("fetch", SimpleNamespace(AsyncFetch=FakeCore)),
                # Explicit host-only seam: never instantiate badge TLS or real sockets.
                ("verified_factory", lambda *args, **kwargs: FakeCore(*args, **kwargs)),
                # The badge firmware's decoder; here it reports what it was given.
                ("image", SimpleNamespace(load=lambda data, width, height: (len(data), width, height))),
                ("print", lambda *words: self.log.append(" ".join(str(word) for word in words)))):
            patcher = patch.object(artwork, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def catalog(self, setting):
        """Run the rest of the test under one APPLE_CATALOG setting."""
        patcher = patch.object(artwork, "APPLE_CATALOG", setting)
        patcher.start()
        self.addCleanup(patcher.stop)

    def new_app(self):
        """A lookup object with an empty cache of its own and no requests yet."""
        FakeCore.instances = []
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return artwork.Artwork(directory.name)

    def start(self, artist="Artist", album="Album", title="Song", app=None):
        if app is None:
            app = self.new_app()
        app.start(artist, album, self.now, title)
        self.settle(app)
        return app

    def settle(self, app):
        # MusicBrainz searches are spaced HTTP_GAP_MS apart.
        if app.stage == "mb-wait":
            self.now += artwork.HTTP_GAP_MS
            app.step(self.now, True)

    def reply(self, app, body=None, status=200, location=None, reached=True):
        """End the lookup's current request with one reply, then run a frame."""
        self.assertIsNotNone(app.request, "no request is waiting for a reply")
        core = FakeCore.instances[-1]
        self.assertIs(app.request._fetch, core)
        if not reached:
            # No status line ever arrived.
            core.http_status = None
            core.actions = [OSError("connection failed")]
        elif status != 200:
            core.http_status = status
            if location is not None:
                core.http_response_headers = {"Location": location}
            core.actions = [ValueError("HTTP error %d" % status)]
        else:
            core.actions = [body if isinstance(body, bytes) else json.dumps(body).encode()]
        self.now += 10
        app.step(self.now, True)
        self.settle(app)

    def miss(self, app):
        """Both MusicBrainz searches, the strict one and the looser one, find nothing."""
        self.reply(app, groups())
        self.reply(app, groups())

    def asked(self):
        return [core.host for core in FakeCore.instances]

    def test_apple_first_shows_and_keeps_its_cover_without_asking_musicbrainz(self):
        self.catalog(2)
        app = self.start()
        search = FakeCore.instances[-1]
        self.assertEqual(app.stage, "apple-search")
        self.assertEqual(app.message, "Looking for cover...")
        self.assertEqual((search.host, search.path),
                         (APPLE, APPLE_SEARCH + "Artist%20Song%20Album"))
        self.assertEqual(search.headers, {"User-Agent": artwork.APPLE_USER_AGENT,
                                          "Accept": "application/json"})
        self.assertNotIn("github", artwork.APPLE_USER_AGENT)
        self.assertEqual(search.max_bytes, artwork.MAX_APPLE_JSON)
        self.assertTrue(search.use_tls)
        self.reply(app, songs(song()))
        cover = FakeCore.instances[-1]
        self.assertEqual(app.stage, "apple-image")
        self.assertEqual((cover.host, cover.path), (APPLE_IMAGES, SHOWN % "cover"))
        self.assertEqual(cover.headers, {"User-Agent": artwork.APPLE_USER_AGENT,
                                         "Accept": "image/jpeg"})
        self.assertEqual(cover.max_bytes, artwork.MAX_JPEG)
        self.reply(app, JPEG)
        self.assertEqual(app.image, (len(JPEG), 250, 250))
        self.assertEqual((app.message, app.stage), ("", ""))
        self.assertIsNone(app.request)
        self.assertEqual(os.listdir(app.directory), [app.key + ".apple.jpg"])
        self.assertEqual(Path(app.path).read_bytes(), JPEG)
        self.assertEqual(self.asked(), [APPLE, APPLE_IMAGES])
        # The kept cover serves the album again without any request.
        again = artwork.Artwork(app.directory)
        again.start("Artist", "Album", self.now, "Another song")
        self.assertEqual(again.image, (len(JPEG), 250, 250))
        self.assertEqual(self.asked(), [APPLE, APPLE_IMAGES])

    def test_album_words_are_searched_when_the_titled_page_has_no_match(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(album="Another album"), song(artist="Another artist")))
        second = FakeCore.instances[-1]
        self.assertEqual(app.stage, "apple-search")
        self.assertEqual(second.path, APPLE_SEARCH + "Artist%20Album")
        # Another track of the album stands in for the playing one.
        self.reply(app, songs(song(title="Opening")))
        self.assertEqual(FakeCore.instances[-1].path, SHOWN % "cover")
        self.reply(app, JPEG)
        self.assertIsNotNone(app.image)
        self.assertTrue(app.path.endswith(".apple.jpg"))
        self.assertEqual(self.asked(), [APPLE, APPLE, APPLE_IMAGES])

    def test_a_track_without_a_usable_title_is_searched_by_album_alone(self):
        self.catalog(2)
        for title in ("", "   ", "So\x07ng", "x" * 97, None, 5):
            with self.subTest(title=title):
                app = self.start(title=title)
                self.assertEqual(FakeCore.instances[-1].path, APPLE_SEARCH + "Artist%20Album")
                self.reply(app, songs())
                # There is no second search to make: MusicBrainz is next.
                self.assertEqual(app.stage, "mb")
                self.assertEqual(self.asked(), [APPLE, MUSICBRAINZ])

    def test_a_miss_in_both_catalogs_is_a_definite_miss(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs())
        self.reply(app, songs())
        strict = FakeCore.instances[-1]
        self.assertEqual(app.stage, "mb")
        self.assertEqual((strict.host, strict.path), (
            MUSICBRAINZ, MB_SEARCH + "releasegroup%3A%22album%22%20AND%20artist%3A%22Artist%22"))
        self.assertEqual(strict.headers, {"User-Agent": artwork.USER_AGENT,
                                          "Accept": "application/json"})
        self.assertEqual(strict.max_bytes, artwork.MAX_MB_JSON)
        self.reply(app, groups())
        looser = FakeCore.instances[-1]
        self.assertEqual(app.stage, "mb-fallback")
        self.assertEqual(looser.path, MB_SEARCH
                         + "releasegroup%3A%28album~1%29%20AND%20artist%3A%22Artist%22")
        self.reply(app, groups())
        self.assertEqual((app.stage, app.message), ("", "No matching cover"))
        self.assertIsNone(app.image)
        self.assertIsNone(app.request)
        self.assertEqual(self.asked(), [APPLE, APPLE, MUSICBRAINZ, MUSICBRAINZ])
        self.assertEqual(os.listdir(app.directory), [])
        # An ordinary miss is the album's: the next track starts no new lookup.
        self.assertFalse(app.title_changed("Another song"))

    def test_musicbrainz_supplies_the_cover_apple_lacks(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs())
        self.reply(app, songs())
        self.reply(app, groups(group()))
        archive = FakeCore.instances[-1]
        self.assertEqual(app.stage, "caa")
        self.assertEqual((archive.host, archive.path),
                         (ARCHIVE, "/release-group/" + GROUP_A + "/front-250"))
        self.assertEqual(archive.headers, {"User-Agent": artwork.USER_AGENT,
                                           "Accept": "image/jpeg"})
        # The archive hands every cover on to a storage host.
        self.reply(app, status=307, location="https://archive.org/download/x/cover.jpg")
        self.assertEqual(app.stage, "caa")
        stored = FakeCore.instances[-1]
        self.assertEqual((stored.host, stored.path), ("archive.org", "/download/x/cover.jpg"))
        self.reply(app, status=302, location="https://ia800.us.archive.org/1/items/x/cover.jpg")
        self.assertEqual(FakeCore.instances[-1].host, "ia800.us.archive.org")
        self.reply(app, JPEG)
        self.assertEqual(app.image, (len(JPEG), 250, 250))
        self.assertEqual(app.message, "")
        self.assertEqual(os.listdir(app.directory), [app.key + ".jpg"])

    def test_a_catalog_that_cannot_answer_leaves_the_other_one_to_answer(self):
        self.catalog(2)
        for name, failure in self.FAILURES:
            with self.subTest(failure=name):
                app = self.start()
                self.reply(app, **failure)
                # The album words are not tried after a failure: MusicBrainz is next.
                self.assertEqual(app.stage, "mb")
                self.reply(app, groups(group()))
                self.reply(app, JPEG)
                self.assertEqual(app.image, (len(JPEG), 250, 250))
                self.assertEqual(app.message, "")
                self.assertEqual(self.asked(), [APPLE, MUSICBRAINZ, ARCHIVE])

    def test_a_miss_is_not_final_when_a_catalog_could_not_answer(self):
        self.catalog(2)
        for name, failure in self.FAILURES:
            with self.subTest(failure=name):
                app = self.start()
                self.reply(app, **failure)
                self.miss(app)
                self.assertEqual((app.stage, app.message), ("", "Artwork unavailable"))
                self.assertIsNone(app.image)
        # The same holds the other way round, when MusicBrainz is the one that fails.
        app = self.start()
        self.reply(app, songs())
        self.reply(app, songs())
        self.reply(app, status=500)
        self.assertEqual((app.stage, app.message), ("", "Artwork unavailable"))

    def test_musicbrainz_first_asks_apple_only_after_its_own_miss(self):
        self.catalog(1)
        app = self.start()
        self.assertEqual(app.stage, "mb")
        self.reply(app, groups(group()))
        self.reply(app, JPEG)
        self.assertTrue(app.path.endswith(app.key + ".jpg"))
        self.assertEqual(self.asked(), [MUSICBRAINZ, ARCHIVE])

        app = self.start()
        self.miss(app)
        self.assertEqual(app.stage, "apple-search")
        self.assertEqual(FakeCore.instances[-1].path, APPLE_SEARCH + "Artist%20Song%20Album")
        self.reply(app, songs(song()))
        self.reply(app, JPEG)
        self.assertTrue(app.path.endswith(app.key + ".apple.jpg"))
        self.assertEqual(self.asked(), [MUSICBRAINZ, MUSICBRAINZ, APPLE, APPLE_IMAGES])

        # A MusicBrainz that cannot answer still leaves Apple to answer.
        app = self.start()
        self.reply(app, status=500)
        self.assertEqual(app.stage, "apple-search")
        self.reply(app, songs())
        self.reply(app, songs())
        self.assertEqual((app.stage, app.message), ("", "Artwork unavailable"))

    def test_any_setting_but_1_and_2_never_contacts_apple_and_drops_its_stored_covers(self):
        # 0 is the setting for it. A value that is no setting at all counts the same.
        for setting in (0, 3, None, "2"):
            with self.subTest(setting=setting):
                self.catalog(setting)
                app = self.new_app()
                key = app._cache_key("Artist", "Album")
                stored = Path(app._path(key, ".apple.jpg"))
                other = Path(app._path("0123456789abcdef", ".jpg"))
                unfinished = Path(app._path("0123456789abcdef", ".tmp"))
                for path in (stored, other, unfinished):
                    path.write_bytes(JPEG)
                # As when the app opens after a build that asked Apple.
                app = artwork.Artwork(app.directory)
                self.assertEqual(os.listdir(app.directory), [other.name])
                self.start(app=app)
                self.assertEqual(app.stage, "mb")
                self.miss(app)
                self.assertEqual(app.message, "No matching cover")
                self.assertEqual(self.asked(), [MUSICBRAINZ, MUSICBRAINZ])
                # No request to one of Apple's hosts can even be set up.
                for url, stage in (("https://" + APPLE + APPLE_SEARCH + "Artist%20Album", "apple-search"),
                                   (ART % "cover", "apple-image")):
                    self.assertFalse(artwork._allowed_url(url))
                    self.assertFalse(app._request_url(url, stage, artwork.MAX_JPEG, self.now))
                    self.assertEqual(app.message, "Artwork source rejected")
                self.assertEqual(self.asked(), [MUSICBRAINZ, MUSICBRAINZ])

    def test_a_kept_cover_from_either_catalog_is_shown_without_a_request(self):
        for setting, first in ((2, ".apple.jpg"), (1, ".jpg")):
            with self.subTest(setting=setting):
                self.catalog(setting)
                app = self.new_app()
                key = app._cache_key("Artist", "Album")
                Path(app._path(key, ".apple.jpg")).write_bytes(JPEG)
                Path(app._path(key, ".jpg")).write_bytes(SMALL_JPEG)
                # The catalog that is asked first is also looked for first.
                self.start(app=app)
                self.assertTrue(app.path.endswith(key + first))
                self.assertEqual(app.image[1], 250 if first == ".apple.jpg" else 100)
                # With that one gone, the other catalog's cover is still the album's.
                os.remove(app.path)
                app.cancel()
                app.key = None
                self.start(app=app)
                self.assertIsNotNone(app.image)
                self.assertFalse(app.path.endswith(key + first))
                self.assertEqual(FakeCore.instances, [])

    def test_a_refusal_puts_apple_on_hold_and_a_trial_search_ends_it(self):
        self.catalog(2)
        app = self.start(album="One")
        self.reply(app, status=403)
        shut = app.apple_shut_at
        self.assertTrue(app.apple_shut)
        self.assertEqual(shut, self.now)
        self.assertEqual(app.stage, "mb")
        self.miss(app)
        # Nothing was learned from Apple, so the miss is not final.
        self.assertEqual(app.message, "Artwork unavailable")

        # Until the hold ends, a lookup goes straight to MusicBrainz.
        self.now = shut + artwork.APPLE_HOLD_MS - 1
        self.start(album="Two", app=app)
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked().count(APPLE), 1)
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")

        # The first search after the hold is a trial: one failure renews the hold.
        self.assertGreaterEqual(self.now, shut + artwork.APPLE_HOLD_MS)
        self.start(album="Three", app=app)
        self.assertEqual(app.stage, "apple-search")
        self.reply(app, status=500)
        self.assertTrue(app.apple_shut)
        renewed = app.apple_shut_at
        self.assertGreater(renewed, shut)
        self.start(album="Four", app=app)
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked().count(APPLE), 2)

        # A trial that is answered opens Apple again, even without the album.
        self.now = renewed + artwork.APPLE_HOLD_MS
        self.start(album="Five", app=app)
        self.assertEqual(app.stage, "apple-search")
        self.reply(app, songs())
        self.assertFalse(app.apple_shut)
        self.start(album="Six", app=app)
        self.reply(app, status=500)
        self.assertFalse(app.apple_shut)
        self.start(album="Seven", app=app)
        self.assertEqual(app.stage, "apple-search")

        # Either refusal status shuts the gate at once.
        for status in (403, 429):
            refused = self.start()
            self.reply(refused, status=status)
            self.assertTrue(refused.apple_shut, status)
            self.assertEqual(refused.apple_failures, artwork.APPLE_FAILURES, status)

    def test_three_failed_searches_running_put_apple_on_hold(self):
        self.catalog(2)
        app = self.new_app()
        for album in ("One", "Two"):
            self.start(album=album, app=app)
            self.reply(app, status=500)
        self.assertFalse(app.apple_shut)
        # An answer in between starts the count again.
        self.start(album="Three", app=app)
        self.reply(app, songs())
        for album in ("Four", "Five"):
            self.start(album=album, app=app)
            self.reply(app, body=b"not a catalog page")
            self.assertFalse(app.apple_shut)
        self.start(album="Six", app=app)
        self.reply(app, status=503)
        self.assertTrue(app.apple_shut)
        self.start(album="Seven", app=app)
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked().count(APPLE), 7)

    def test_an_unreached_apple_counts_only_when_another_host_answered(self):
        self.catalog(2)
        app = self.new_app()
        # Nothing answers at all: the badge's own connection is at fault.
        for album in ("One", "Two", "Three", "Four"):
            self.start(album=album, app=app)
            self.reply(app, reached=False)
            self.reply(app, reached=False)
            self.assertEqual(app.message, "Artwork unavailable")
        self.assertEqual(app.apple_failures, 0)
        self.assertFalse(app.apple_shut)
        # Apple's own answer to an earlier search is not another host answering.
        self.start(album="Four more", app=app)
        self.reply(app, songs())
        self.reply(app, reached=False)
        self.assertEqual(app.stage, "mb")
        self.reply(app, reached=False)
        self.assertEqual(app.message, "Artwork unavailable")
        self.assertEqual(app.apple_failures, 0)
        # MusicBrainz answers while Apple cannot be reached: that is Apple's fault.
        self.start(album="Five", app=app)
        self.reply(app, reached=False)
        self.reply(app, groups(group(title="Five")))
        self.reply(app, JPEG)
        self.assertIsNotNone(app.image)
        self.assertEqual(app.apple_failures, 1)
        for album in ("Six", "Seven"):
            self.assertFalse(app.apple_shut)
            self.start(album=album, app=app)
            self.reply(app, reached=False)
            self.miss(app)
            self.assertEqual(app.message, "Artwork unavailable")
        self.assertTrue(app.apple_shut)

    def test_apple_is_searched_at_most_twelve_times_a_minute(self):
        self.catalog(2)
        app = self.new_app()
        for number in range(6):
            self.start(album="Album %d" % number, app=app)
            self.reply(app, songs())
            self.reply(app, songs())
        self.assertEqual(self.asked().count(APPLE), artwork.APPLE_CALLS)
        first = app.apple_calls[0]
        self.assertLess(self.now - first, artwork.APPLE_CALL_WINDOW_MS)
        # The thirteenth search is not made, and so nothing is learned from Apple.
        self.start(album="Album 6", app=app)
        self.assertEqual(app.stage, "mb")
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")
        self.now = first + artwork.APPLE_CALL_WINDOW_MS - 1
        self.start(album="Album 7", app=app)
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked().count(APPLE), artwork.APPLE_CALLS)
        self.assertFalse(app.apple_shut)
        # A minute after the first of the twelve, there is room for one more.
        self.now = first + artwork.APPLE_CALL_WINDOW_MS
        self.start(album="Album 8", app=app)
        self.assertEqual(app.stage, "apple-search")
        self.assertEqual(self.asked().count(APPLE), artwork.APPLE_CALLS + 1)
        self.assertEqual(len(app.apple_calls), artwork.APPLE_CALLS)
        # The minute slides: the oldest time made room for the newest.
        self.assertEqual(app.apple_calls[-1], self.now)
        self.assertGreater(app.apple_calls[0], first)

    def test_the_minute_of_twelve_searches_slides(self):
        self.catalog(2)
        app = self.new_app()
        for number in range(6):
            self.start(album="Album %d" % number, app=app)
            self.reply(app, songs())
            self.reply(app, songs())
        # A minute after the first, each of the twelve makes room in its turn.
        self.now = app.apple_calls[0] + artwork.APPLE_CALL_WINDOW_MS
        for number in range(6, 12):
            self.start(album="Album %d" % number, app=app)
            self.reply(app, songs())
            self.reply(app, songs())
        self.assertEqual(self.asked().count(APPLE), 2 * artwork.APPLE_CALLS)
        self.start(album="Album 12", app=app)
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked().count(APPLE), 2 * artwork.APPLE_CALLS)
        # In its turn only: one more search makes room for itself, not for the next.
        self.now = app.apple_calls[0] + artwork.APPLE_CALL_WINDOW_MS
        self.start(album="Album 13", app=app)
        self.assertEqual(app.stage, "apple-search")
        self.start(album="Album 14", app=app)
        self.assertEqual(app.stage, "mb")

    def test_the_hold_and_the_minute_of_searches_survive_the_tick_counters_wrap(self):
        self.catalog(2)
        self.now = (1 << 32) - 5000
        app = self.start(album="One")
        self.reply(app, status=403)
        self.assertTrue(app.apple_shut)
        shut = app.apple_shut_at
        # Just after the wrap the hold still runs ...
        self.now = 3000
        self.start(album="Two", app=app)
        self.assertEqual(app.stage, "mb")
        # ... and it ends APPLE_HOLD_MS after it began.
        self.now = (shut + artwork.APPLE_HOLD_MS) & 0xffffffff
        self.start(album="Three", app=app)
        self.assertEqual(app.stage, "apple-search")

        self.now = (1 << 32) - 30000
        app = self.new_app()
        for number in range(6):
            self.start(album="Album %d" % number, app=app)
            self.reply(app, songs())
            self.reply(app, songs())
        self.assertLess(self.now, 1 << 32)
        first = app.apple_calls[0]
        self.now = (first + artwork.APPLE_CALL_WINDOW_MS - 1) & 0xffffffff
        self.start(album="Album 6", app=app)
        self.assertEqual(app.stage, "mb")
        self.now = (first + artwork.APPLE_CALL_WINDOW_MS) & 0xffffffff
        self.start(album="Album 7", app=app)
        self.assertEqual(app.stage, "apple-search")

    def test_a_search_that_waits_for_the_clock_is_counted_once(self):
        self.catalog(2)
        clock_ok = [False]
        recovery = SimpleNamespace(message="Artwork needs a valid UTC clock",
                                   step=Mock(side_effect=lambda now: clock_ok[0]), rearm=Mock())
        with patch.object(artwork, "ClockRecovery", return_value=recovery), \
                patch.object(artwork, "clock_ready", side_effect=lambda: clock_ok[0]):
            app = self.start()
            self.assertEqual((app.stage, app.message),
                             ("clock-wait", "Artwork needs a valid UTC clock"))
            self.assertEqual((app.apple_calls, FakeCore.instances), ([], []))
            clock_ok[0] = True
            self.now += 500
            app.step(self.now, True)
            self.assertEqual(app.stage, "apple-search")
            self.assertEqual(app.apple_calls, [self.now])
            self.assertEqual(self.asked(), [APPLE])

    def test_two_albums_of_one_name_follow_the_playing_title(self):
        self.catalog(2)
        page = songs(song(11, "Opening", year="1994", art="blue"),
                     song(22, "Song", year="2026", art="teal"))
        app = self.start()
        self.reply(app, page)
        self.assertEqual(FakeCore.instances[-1].path, SHOWN % "teal")
        # While the cover is on its way, nothing has been decided yet.
        self.assertFalse(app.title_changed("Opening"))
        requests = len(FakeCore.instances)
        self.start(title="Opening", app=app)
        self.assertEqual(len(FakeCore.instances), requests)
        self.reply(app, JPEG)
        # The cover is the playing track's. It is shown, and kept for no album.
        self.assertEqual(app.image, (len(JPEG), 250, 250))
        self.assertIsNone(app.path)
        self.assertEqual(os.listdir(app.directory), [])
        for same in ("Song", " SONG ", "song"):
            self.assertFalse(app.title_changed(same), same)
        for other in ("Opening", "", None, "x" * 97):
            self.assertTrue(app.title_changed(other), other)
        # The same track again changes nothing. Another title is looked up afresh.
        self.start(app=app)
        self.assertEqual(len(FakeCore.instances), requests)
        self.assertIsNotNone(app.image)
        self.start(title="Opening", app=app)
        self.assertIsNone(app.image)
        self.assertEqual(FakeCore.instances[-1].path, APPLE_SEARCH + "Artist%20Opening%20Album")
        self.reply(app, page)
        self.assertEqual(FakeCore.instances[-1].path, SHOWN % "blue")
        self.reply(app, JPEG)
        self.assertIsNone(app.path)
        self.assertFalse(app.title_changed("Opening"))
        self.assertTrue(app.title_changed("Song"))

    def test_two_albums_of_one_name_and_neither_holds_the_playing_title(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Closing", year="2026", art="teal")))
        self.assertEqual(app.stage, "apple-search")
        # One album alone on the second page proves nothing after two on the first.
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue")))
        self.assertEqual(app.stage, "mb")
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")
        self.assertEqual(self.asked(), [APPLE, APPLE, MUSICBRAINZ, MUSICBRAINZ])
        # Another track of the album may still choose between the two.
        self.assertFalse(app.title_changed("Song"))
        self.assertTrue(app.title_changed("Opening"))
        # Two albums of one name say nothing about the album played next.
        self.start(album="Next", app=app)
        self.reply(app, songs(song(33, "Opening", album="Next")))
        self.assertEqual(app.stage, "apple-image")
        self.reply(app, JPEG)
        self.assertEqual(os.listdir(app.directory), [app.key + ".apple.jpg"])
        self.assertFalse(app.title_changed("Another song"))

    def test_a_title_found_after_a_page_of_two_albums_still_binds_the_cover(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Closing", year="2026", art="teal")))
        self.assertEqual(app.stage, "apple-search")
        # The album's own page holds the playing title, and one album alone.
        self.reply(app, songs(song(22, "Song", year="2026", art="teal")))
        self.assertEqual(FakeCore.instances[-1].path, SHOWN % "teal")
        self.reply(app, JPEG)
        self.assertIsNotNone(app.image)
        self.assertIsNone(app.path)
        self.assertEqual(os.listdir(app.directory), [])
        self.assertTrue(app.title_changed("Opening"))

    def test_a_title_chosen_cover_says_nothing_about_the_next_album(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Song", year="2026", art="teal")))
        self.reply(app, JPEG)
        self.assertTrue(app.title_changed("Opening"))
        self.start(album="Next", title="First", app=app)
        self.reply(app, songs())
        self.reply(app, songs())
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")
        self.assertFalse(app.title_changed("Second"))

    def test_an_album_that_follows_the_title_is_looked_up_again_after_a_failed_lookup(self):
        self.catalog(2)
        page = songs(song(11, "Opening", year="1994", art="blue"),
                     song(22, "Song", year="2026", art="teal"))
        app = self.start()
        self.reply(app, page)
        self.reply(app, JPEG)
        self.assertTrue(app.title_changed("Opening"))
        # Apple turns the next track's search away and MusicBrainz names no
        # single album. The cover is gone, and the track after it tries again.
        self.start(title="Opening", app=app)
        self.reply(app, status=403)
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")
        self.assertIsNone(app.image)
        self.assertFalse(app.title_changed("Opening"))
        self.assertTrue(app.title_changed("Closing"))
        # A retry from Settings that fails as well changes nothing in that.
        app.retry(self.now)
        self.settle(app)
        self.assertEqual(app.stage, "mb")
        self.miss(app)
        self.assertTrue(app.title_changed("Closing"))
        # Nor does a moment without any track text, nor another album in
        # between, which itself is followed by no new lookup.
        app.start("", "", self.now, "")
        self.assertFalse(app.title_changed("Closing"))
        self.start(album="Next", title="First", app=app)
        self.miss(app)
        self.assertFalse(app.title_changed("Second"))
        self.start(title="Closing", app=app)
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")
        self.assertFalse(app.title_changed("Closing"))
        self.assertTrue(app.title_changed("Song"))
        self.assertEqual(self.asked().count(APPLE), 2)

    def test_another_albums_downloaded_cover_does_not_end_the_following(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Song", year="2026", art="teal")))
        self.reply(app, JPEG)
        self.assertTrue(app.title_changed("Opening"))
        # Another album in between, whose cover is downloaded and kept.
        self.start(album="Next", title="First", app=app)
        self.reply(app, songs(song(33, "First", album="Next")))
        self.reply(app, JPEG)
        self.assertEqual(os.listdir(app.directory), [app.key + ".apple.jpg"])
        self.assertFalse(app.title_changed("Second"))
        # Back on the first album no catalog supplies a cover. It still follows.
        self.start(title="Opening", app=app)
        self.reply(app, status=403)
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")
        self.assertFalse(app.title_changed("Opening"))
        self.assertTrue(app.title_changed("Closing"))

    def test_only_the_last_album_that_followed_is_remembered(self):
        self.catalog(2)

        def two(album):
            return songs(song(11, "Opening", album=album, year="1994", art="blue"),
                         song(22, "Song", album=album, year="2026", art="teal"))

        app = self.start()
        self.reply(app, two("Album"))
        self.reply(app, JPEG)
        self.start(album="Other", app=app)
        self.reply(app, two("Other"))
        self.reply(app, JPEG)
        self.assertTrue(app.title_changed("Opening"))
        # The first album again, without a cover: it is an ordinary album now.
        self.start(title="Opening", app=app)
        self.reply(app, status=403)
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")
        self.assertFalse(app.title_changed("Closing"))
        # The album that followed last is the one remembered.
        self.start(album="Other", title="Opening", app=app)
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")
        self.assertTrue(app.title_changed("Closing"))

    def test_following_survives_a_plain_miss_a_download_that_is_no_cover_and_a_late_first_page(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Song", year="2026", art="teal")))
        self.reply(app, JPEG)
        self.assertTrue(app.title_changed("Opening"))
        # Every catalog answers and none names the album: it still follows.
        self.start(title="Opening", app=app)
        self.reply(app, songs())
        self.reply(app, songs())
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")
        self.assertTrue(app.title_changed("Closing"))
        # MusicBrainz names one album, but the archive's image of it is a
        # progressive JPEG and Deezer has none: no cover was shown.
        self.start(title="Closing", app=app)
        self.reply(app, songs())
        self.reply(app, songs())
        self.reply(app, groups(group()))
        self.assertEqual(app.stage, "caa")
        self.reply(app, JPEG.replace(b"\xff\xc0", b"\xff\xc2"))
        self.assertEqual(app.stage, "deezer-search")
        self.reply(app, deezer())
        self.assertIsNone(app.image)
        self.assertTrue(app.title_changed("Song"))
        # Two albums first seen in a lookup that then runs into its deadline.
        late = self.start()
        self.reply(late, songs(song(11, "Opening", year="1994", art="blue"),
                               song(22, "Closing", year="2026", art="teal")))
        self.assertEqual(late.stage, "apple-search")
        self.now += 45001
        late.step(self.now, True)
        self.assertEqual(late.message, "Artwork lookup timed out")
        self.assertTrue(late.title_changed("Opening"))

    def test_two_albums_the_title_could_not_tell_apart_are_looked_up_again(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Closing", year="2026", art="teal")))
        self.reply(app, songs())
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")
        self.assertTrue(app.title_changed("Opening"))
        # The next track's lookup gets no page from Apple at all.
        self.start(title="Opening", app=app)
        self.reply(app, status=403)
        self.miss(app)
        self.assertEqual(app.message, "Artwork unavailable")
        self.assertTrue(app.title_changed("Closing"))

    def test_a_cover_for_the_whole_album_ends_the_following(self):
        self.catalog(2)
        page = songs(song(11, "Opening", year="1994", art="blue"),
                     song(22, "Song", year="2026", art="teal"))
        app = self.start()
        self.reply(app, page)
        self.reply(app, JPEG)
        self.assertTrue(app.title_changed("Opening"))
        # The next track's cover cannot be had from Apple. MusicBrainz proves
        # one album of this name, so its cover is the album's and is kept.
        self.start(title="Opening", app=app)
        self.reply(app, page)
        self.assertEqual(FakeCore.instances[-1].path, SHOWN % "blue")
        self.reply(app, status=404)
        self.assertEqual(app.stage, "mb")
        self.reply(app, groups(group()))
        self.reply(app, JPEG)
        kept = app.path
        self.assertEqual(os.listdir(app.directory), [app.key + ".jpg"])
        self.assertFalse(app.title_changed("Closing"))
        # With that cover lost and none found again, the album is an ordinary
        # one: another title starts no new lookup.
        os.remove(kept)
        app.retry(self.now)
        self.reply(app, songs())
        self.reply(app, songs())
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")
        self.assertFalse(app.title_changed("Closing"))

    def test_a_musicbrainz_cover_is_kept_after_a_title_chosen_apple_cover_failed(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Song", year="2026", art="teal")))
        self.assertEqual(app.stage, "apple-image")
        self.reply(app, status=404)
        self.assertEqual(app.stage, "mb")
        self.reply(app, groups(group()))
        self.reply(app, JPEG)
        self.assertEqual(os.listdir(app.directory), [app.key + ".jpg"])
        self.assertFalse(app.title_changed("Opening"))

    def test_tracks_of_one_collection_may_show_different_years(self):
        self.catalog(2)
        # Another track stands in, or the playing one is on the page: either
        # way it is one album, and its cover is kept.
        for first in ("Opening", "Song"):
            with self.subTest(first=first):
                app = self.start()
                self.reply(app, songs(song(11, first, year="1994"),
                                      song(11, "Closing", year="1995")))
                self.assertEqual(FakeCore.instances[-1].path, SHOWN % "cover")
                self.reply(app, JPEG)
                self.assertEqual(os.listdir(app.directory), [app.key + ".apple.jpg"])
                self.assertFalse(app.title_changed("Closing"))

    def test_musicbrainz_may_name_the_one_album_where_apple_shows_two(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Closing", year="2026", art="teal")))
        self.reply(app, songs())
        self.reply(app, groups(group()))
        self.reply(app, JPEG)
        # MusicBrainz proved a single album of this name, so its cover is the album's.
        self.assertEqual(os.listdir(app.directory), [app.key + ".jpg"])
        self.assertFalse(app.title_changed("Opening"))

    def test_twins_of_one_year_are_one_album_and_its_cover_is_kept(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="2016", art="clean"),
                              song(22, "Closing", year="2016", art="explicit")))
        self.assertEqual(FakeCore.instances[-1].path, SHOWN % "clean")
        self.reply(app, JPEG)
        self.assertEqual(os.listdir(app.directory), [app.key + ".apple.jpg"])
        self.assertFalse(app.title_changed("Opening"))

    def test_a_cover_that_cannot_be_kept_is_still_shown(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song()))
        # Something the cache cannot replace sits where the cover would go.
        blocked = Path(app._path(app.key, ".apple.jpg"))
        blocked.mkdir()
        (blocked / "in the way").write_bytes(b"x")
        self.reply(app, JPEG)
        self.assertEqual(app.image, (len(JPEG), 250, 250))
        self.assertEqual((app.message, app.stage), ("", ""))
        self.assertIsNone(app.path)
        self.assertEqual(os.listdir(app.directory), [blocked.name])
        self.assertTrue(any("cover not kept" in line for line in self.log), self.log)

    def test_the_oldest_covers_make_room_and_never_the_one_on_screen(self):
        self.catalog(2)
        app = self.new_app()
        written = 1700000000
        # Covers of four earlier albums. Their names say nothing about their age.
        ages = {"ffffffffffffffff.jpg": 1000, "aaaaaaaaaaaaaaaa.apple.jpg": 4000,
                "cccccccccccccccc.jpg": 2000, "bbbbbbbbbbbbbbbb.apple.jpg": 3000}
        for name, age in ages.items():
            path = Path(app.directory) / name
            path.write_bytes(JPEG)
            os.utime(path, (written + age, written + age))
        self.start(app=app)
        self.reply(app, songs(song()))
        self.reply(app, JPEG)
        shown = app.key + ".apple.jpg"
        self.assertEqual(sorted(os.listdir(app.directory)),
                         sorted(set(ages) - {"ffffffffffffffff.jpg"} | {shown}))
        # However old the cover on screen is, another one goes.
        os.utime(app.path, (written, written))
        (Path(app.directory) / "dddddddddddddddd.jpg").write_bytes(JPEG)
        app._trim_cache()
        self.assertEqual(sorted(os.listdir(app.directory)),
                         sorted(["aaaaaaaaaaaaaaaa.apple.jpg", "bbbbbbbbbbbbbbbb.apple.jpg",
                                 "dddddddddddddddd.jpg", shown]))
        self.assertEqual(artwork.CACHE_COUNT, 4)

    def test_covers_without_file_times_leave_in_name_order(self):
        self.catalog(0)
        app = self.new_app()
        names = ["cccccccccccccccc.jpg", "aaaaaaaaaaaaaaaa.jpg", "dddddddddddddddd.jpg",
                 "bbbbbbbbbbbbbbbb.jpg"]
        for name in names:
            (Path(app.directory) / name).write_bytes(JPEG)
        self.start(app=app)
        self.reply(app, groups(group()))
        # A filesystem that keeps no times reports the same one for every file.
        stat = os.stat
        with patch.object(artwork.os, "stat", lambda path: stat(path)[:8] + (0, 0)):
            self.reply(app, JPEG)
        self.assertEqual(sorted(os.listdir(app.directory)),
                         sorted(names[:1] + names[2:] + [app.key + ".jpg"]))

    def test_a_redirect_may_not_leave_its_catalog(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song()))
        self.reply(app, status=302, location="https://archive.org/download/x/cover.jpg")
        # Apple's cover may not come from elsewhere: MusicBrainz is asked instead.
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked(), [APPLE, APPLE_IMAGES, MUSICBRAINZ])
        self.reply(app, groups(group()))
        self.reply(app, status=307, location=ART % "cover")
        # Nor may the archive hand its request to Apple: Deezer is asked instead.
        self.assertEqual(app.stage, "deezer-search")
        self.assertEqual(self.asked(), [APPLE, APPLE_IMAGES, MUSICBRAINZ, ARCHIVE, DEEZER])
        self.reply(app, deezer())
        self.assertEqual(app.message, "Artwork unavailable")

        # A search is never redirected to a cover, nor a cover to a search.
        app = self.start()
        self.reply(app, status=301, location=ART % "cover")
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked(), [APPLE, MUSICBRAINZ])
        app = self.start()
        self.reply(app, songs(song()))
        self.reply(app, status=301, location="https://" + APPLE + APPLE_SEARCH + "Artist")
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked(), [APPLE, APPLE_IMAGES, MUSICBRAINZ])

    def test_apple_redirects_within_its_own_addresses_are_followed(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, status=301,
                   location="https://" + APPLE + "/search?term=Artist%20Song%20Album&media=music")
        self.assertEqual(app.stage, "apple-search")
        self.assertEqual(FakeCore.instances[-1].path, "/search?term=Artist%20Song%20Album&media=music")
        # Every request to Apple's search counts toward the minute's twelve.
        self.assertEqual(len(app.apple_calls), 2)
        self.reply(app, songs(song()))
        self.reply(app, status=302, location="https://is3-ssl.mzstatic.com/image/thumb/"
                                             "Music/v4/cc/dd/cover.jpg/250x250bb.jpg")
        self.assertEqual(app.stage, "apple-image")
        self.assertEqual(FakeCore.instances[-1].host, "is3-ssl.mzstatic.com")
        self.reply(app, JPEG)
        self.assertEqual(os.listdir(app.directory), [app.key + ".apple.jpg"])

    def test_a_fourth_redirect_is_refused(self):
        self.catalog(0)
        app = self.start()
        self.reply(app, groups(group()))
        for hop in range(artwork.MAX_REDIRECTS):
            self.reply(app, status=302, location="https://archive.org/download/x/%d.jpg" % hop)
            self.assertEqual(app.stage, "caa")
        self.reply(app, status=302, location="https://archive.org/download/x/last.jpg")
        self.assertEqual(app.stage, "deezer-search")
        self.assertEqual(self.asked(), [MUSICBRAINZ, ARCHIVE] + ["archive.org"] * 3 + [DEEZER])

    def test_a_redirect_to_an_address_that_is_not_allowed_is_refused(self):
        self.catalog(0)
        for location in ("https://evil.example/cover.jpg", "http://archive.org/download/x/cover.jpg",
                         "https://archive.org.evil.example/cover.jpg", "/download/x/cover.jpg", ""):
            with self.subTest(location=location):
                app = self.start()
                self.reply(app, groups(group()))
                self.reply(app, status=302, location=location)
                # No request goes there. The archive's image counts as failed,
                # so Deezer is asked for the album instead.
                self.assertEqual(app.stage, "deezer-search")
                self.assertEqual(self.asked(), [MUSICBRAINZ, ARCHIVE, DEEZER])

    def test_one_deadline_covers_the_whole_lookup(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs())
        self.reply(app, songs())
        self.reply(app, groups())
        self.assertEqual(app.stage, "mb-fallback")
        last = FakeCore.instances[-1]
        self.now = 45000
        app.step(self.now, True)
        self.assertEqual(app.stage, "mb-fallback")
        self.now = 45001
        app.step(self.now, True)
        self.assertEqual((app.stage, app.message), ("", "Artwork lookup timed out"))
        self.assertIsNone(app.request)
        self.assertEqual(last.resets, 1)
        # An ordinary album is not looked up again for its next track.
        self.assertFalse(app.title_changed("Another song"))

    def test_the_deadline_starts_when_the_clock_is_ready(self):
        self.catalog(2)
        clock_ok = [False]
        recovery = SimpleNamespace(message="Artwork needs a valid UTC clock",
                                   step=Mock(side_effect=lambda now: clock_ok[0]), rearm=Mock())
        with patch.object(artwork, "ClockRecovery", return_value=recovery), \
                patch.object(artwork, "clock_ready", side_effect=lambda: clock_ok[0]):
            app = self.start()
            self.assertEqual(app.stage, "clock-wait")
            clock_ok[0] = True
            self.now += 60000
            app.step(self.now, True)
            self.assertEqual(app.stage, "apple-search")
            self.now += 1000
            app.step(self.now, True)
            self.assertEqual(app.stage, "apple-search")

    def test_the_deadline_leaves_an_album_that_follows_the_title_following(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song(11, "Opening", year="1994", art="blue"),
                              song(22, "Song", year="2026", art="teal")))
        self.reply(app, JPEG)
        self.start(title="Opening", app=app)
        self.assertEqual(app.stage, "apple-search")
        self.now += 45001
        app.step(self.now, True)
        self.assertEqual((app.stage, app.message), ("", "Artwork lookup timed out"))
        self.assertIsNone(app.image)
        self.assertFalse(app.title_changed("Opening"))
        self.assertTrue(app.title_changed("Closing"))

    def test_an_unreached_apple_is_counted_when_its_lookup_is_cut_short(self):
        self.catalog(2)
        app = self.new_app()
        # Each lookup is left for the next album while its cover is on the way.
        for count, album in enumerate(("One", "Two", "Three")):
            self.start(album=album, app=app)
            self.assertEqual(app.apple_failures, count)
            self.reply(app, reached=False)
            self.reply(app, groups(group(title=album)))
            self.assertEqual(app.stage, "caa")
        self.assertFalse(app.apple_shut)
        self.start(album="Four", app=app)
        self.assertTrue(app.apple_shut)
        self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked().count(APPLE), 3)
        # The same holds for a lookup that runs into its deadline ...
        late = self.start()
        self.reply(late, reached=False)
        self.reply(late, groups(group()))
        self.assertEqual(late.stage, "caa")
        self.now += 45001
        late.step(self.now, True)
        self.assertEqual(late.message, "Artwork lookup timed out")
        self.assertEqual(late.apple_failures, 1)
        # ... and is counted once, not again when the next lookup starts.
        self.start(album="Next", app=late)
        self.assertEqual(late.apple_failures, 1)
        # Cut short before any other host answered, it says nothing about Apple.
        alone = self.start()
        self.reply(alone, reached=False)
        self.assertEqual(alone.stage, "mb")
        self.now += 45001
        alone.step(self.now, True)
        self.assertEqual(alone.message, "Artwork lookup timed out")
        self.start(album="Next", app=alone)
        self.assertEqual(alone.apple_failures, 0)

    def test_an_unreached_apple_of_a_stopped_lookup_is_settled_by_the_next_start(self):
        self.catalog(2)

        def stopped(how):
            app = self.new_app()
            self.start(album="One", app=app)
            self.reply(app, reached=False)
            self.reply(app, groups(group(title="One")))
            self.assertEqual((app.stage, app.apple_failures), ("caa", 0))
            how(app)
            return app

        # Wi-Fi is lost and comes back: the lookup starts again, and the one
        # that was cut short is counted then.
        app = stopped(lambda app: app.step(self.now, False))
        self.assertEqual(app.apple_failures, 0)
        app.step(self.now, True)
        self.assertEqual((app.stage, app.apple_failures), ("apple-search", 1))
        # Nothing of it is left over for this lookup, in which Apple answers.
        self.reply(app, songs())
        self.reply(app, songs())
        self.miss(app)
        self.assertEqual((app.message, app.apple_failures), ("No matching cover", 0))
        # A moment without track text, then the next album.
        app = stopped(lambda app: app.start("", "", self.now, ""))
        self.start(album="Two", app=app)
        self.assertEqual((app.stage, app.apple_failures), ("apple-search", 1))
        # A retry from Settings while the lookup runs.
        app = stopped(lambda app: app.retry(self.now))
        self.assertEqual((app.stage, app.apple_failures), ("apple-search", 1))

    def test_a_search_counted_late_holds_apple_from_the_time_it_failed(self):
        self.catalog(2)

        def cut_short(cut):
            """Two failures. A third search fails, MusicBrainz answers, the lookup is cut."""
            self.now = 0
            app = self.new_app()
            for album in ("One", "Two"):
                self.start(album=album, app=app)
                self.reply(app, reached=False)
                self.miss(app)
            self.start(album="Three", app=app)
            failed = self.now + 10
            self.reply(app, reached=False)
            self.reply(app, groups())
            self.assertEqual(app.stage, "mb-fallback")
            self.now += 100
            if cut == "no track text":
                app.start("", "", self.now, "")
            elif cut == "no Wi-Fi":
                app.step(self.now, False)
            # Nothing has settled that search yet.
            self.assertEqual((app.apple_failures, app.apple_shut), (2, False))
            return app, failed

        def go_on(app, cut):
            if cut == "no Wi-Fi":
                app.step(self.now, True)
                self.settle(app)
                return
            if cut == "deadline seen late":
                # The app made no artwork call meanwhile: its hosts page was open.
                app.step(self.now, True)
                self.assertEqual(app.message, "Artwork lookup timed out")
            self.start(album="Four", app=app)

        for cut in ("no track text", "no Wi-Fi", "deadline seen late"):
            with self.subTest(cut=cut):
                # Within ten minutes of the failed search Apple is left alone.
                app, failed = cut_short(cut)
                self.now = failed + artwork.APPLE_HOLD_MS - 1
                go_on(app, cut)
                self.assertTrue(app.apple_shut)
                self.assertEqual(app.apple_shut_at, failed)
                self.assertEqual(app.stage, "mb")
                self.assertEqual(self.asked().count(APPLE), 3)
                # After them the next search is the trial, however late the
                # failed one is counted.
                app, failed = cut_short(cut)
                self.now = failed + 2 * 60 * 60 * 1000
                go_on(app, cut)
                self.assertEqual(app.stage, "apple-search")
                self.assertEqual(app.apple_failures, artwork.APPLE_FAILURES)
                self.assertFalse(app.apple_shut)

    def test_an_unreached_search_of_an_abandoned_lookup_is_forgotten(self):
        self.catalog(2)
        app = self.new_app()
        self.start(album="One", app=app)
        self.reply(app, reached=False)
        self.assertEqual(app.stage, "mb")
        # No other host had answered when the next album took over. What
        # MusicBrainz answers in that album's lookup is no word about this one.
        self.start(album="Two", app=app)
        self.reply(app, reached=False)
        self.assertEqual(app.stage, "mb")
        self.start(album="Three", app=app)
        self.reply(app, songs())
        self.reply(app, songs())
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")
        self.assertEqual(app.apple_failures, 0)

    def test_another_hosts_answer_counts_only_in_its_own_lookup(self):
        self.catalog(2)
        app = self.new_app()
        self.start(album="One", app=app)
        self.reply(app, songs())
        self.reply(app, songs())
        self.miss(app)
        for album in ("Two", "Three", "Four"):
            self.start(album=album, app=app)
            self.reply(app, reached=False)
            self.reply(app, reached=False)
            self.assertEqual(app.message, "Artwork unavailable")
        self.assertEqual(app.apple_failures, 0)
        self.assertFalse(app.apple_shut)

    def test_three_incomplete_pages_put_apple_on_hold(self):
        self.catalog(2)
        app = self.new_app()
        for album in ("One", "Two", "Three"):
            self.assertFalse(app.apple_shut)
            self.start(album=album, app=app)
            self.reply(app, {"resultCount": 2, "results": []})
        self.assertTrue(app.apple_shut)

    def test_trouble_belongs_to_its_own_lookup(self):
        self.catalog(0)
        app = self.start()
        self.reply(app, status=500)
        self.assertEqual(app.message, "Artwork unavailable")
        self.start(album="Next", app=app)
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")

    def test_a_resumed_or_retried_lookup_keeps_its_title(self):
        self.catalog(2)
        app = self.start()
        self.now += 100
        app.step(self.now, False)
        self.assertTrue(app._resume_after_connect)
        self.assertEqual(app.message, "Artwork needs internet")
        self.now += 2000
        app.step(self.now, True)
        self.assertEqual(FakeCore.instances[-1].path, APPLE_SEARCH + "Artist%20Song%20Album")
        self.reply(app, songs())
        self.reply(app, songs())
        self.miss(app)
        self.assertEqual(app.message, "No matching cover")
        requests = len(FakeCore.instances)
        app.retry(self.now)
        self.assertEqual(len(FakeCore.instances), requests + 1)
        self.assertEqual(FakeCore.instances[-1].path, APPLE_SEARCH + "Artist%20Song%20Album")

    def test_a_generic_artist_is_never_looked_up(self):
        for setting in (0, 1, 2):
            self.catalog(setting)
            for artist in ("Various Artists", "various", " Unknown  Artist ", "[unknown]"):
                with self.subTest(setting=setting, artist=artist):
                    app = self.start(artist=artist)
                    self.assertEqual((app.stage, app.message), ("", "No matching cover"))
                    self.assertEqual(FakeCore.instances, [])

    def test_an_album_of_spaces_names_nothing(self):
        self.catalog(2)
        app = self.start(album=" \t  ")
        self.assertEqual((app.stage, app.message), ("", "No album artwork"))
        self.assertIsNone(app.key)
        self.assertEqual(FakeCore.instances, [])

    def test_a_cut_short_musicbrainz_page_decides_only_below_the_score_floor(self):
        self.catalog(0)
        # Nine groups matched and eight came back. The last one scores under
        # 95, so the ninth cannot be a second acceptable album.
        app = self.start()
        self.reply(app, scored_page([100, 91, 91, 85, 81, 81, 81, 81], 9))
        self.assertEqual(app.stage, "caa")
        self.assertEqual(FakeCore.instances[-1].path, "/release-group/" + GROUP_A + "/front-250")
        # Here the ninth could be one, so the page names nothing. That is no
        # empty search either, and it earns no looser search.
        app = self.start()
        self.reply(app, scored_page([100] * 7 + [95], 9))
        self.assertEqual((app.stage, app.message), ("", "No matching cover"))
        self.assertEqual(self.asked(), [MUSICBRAINZ])

    def test_an_incomplete_page_is_not_a_miss(self):
        self.catalog(0)
        for body in ({"count": 3, "release-groups": [group()]}, {"count": 1}, [], b"{\"count\":"):
            with self.subTest(body=body):
                app = self.start()
                self.reply(app, body)
                self.assertEqual((app.stage, app.message), ("", "Artwork unavailable"))
                self.assertEqual(self.asked(), [MUSICBRAINZ])

    def test_an_edition_label_is_looked_past_only_after_an_empty_strict_search(self):
        self.catalog(0)
        album = group(GROUP_A, "Diamond Eyes", "Deftones")
        single = group(GROUP_B, "Diamond Eyes", "Deftones", primary="Single")
        app = self.start("Deftones", "Diamond Eyes (Deluxe)", "Prince")
        self.assertEqual(FakeCore.instances[-1].path, MB_SEARCH + (
            "releasegroup%3A%22diamond%20eyes%20%28deluxe%29%22%20AND%20artist%3A%22Deftones%22"))
        self.reply(app, groups())
        self.assertEqual(app.stage, "mb-fallback")
        self.assertEqual(FakeCore.instances[-1].path, MB_SEARCH + (
            "releasegroup%3A%22diamond%20eyes%22%20AND%20artist%3A%22Deftones%22"))
        # The album's own single shares the base title and has another cover.
        self.reply(app, groups(single, album))
        self.assertEqual(app.stage, "caa")
        self.assertEqual(FakeCore.instances[-1].path, "/release-group/" + GROUP_A + "/front-250")

        # A strict search that found something, though not the album, is not empty.
        app = self.start("Deftones", "Diamond Eyes (Deluxe)", "Prince")
        self.reply(app, groups(group(GROUP_B, "Diamond Eyes (Deluxe)", "Another artist")))
        self.assertEqual((app.stage, app.message), ("", "No matching cover"))
        self.assertEqual(self.asked(), [MUSICBRAINZ])

    def test_a_missing_archive_cover_tries_deezer(self):
        self.catalog(0)
        app = self.start()
        self.reply(app, groups(group()))
        self.reply(app, status=404)
        search = FakeCore.instances[-1]
        self.assertEqual(app.stage, "deezer-search")
        self.assertEqual((search.host, search.path),
                         (DEEZER, "/search/album?limit=8&q=Artist%20album"))
        self.assertEqual(search.max_bytes, artwork.MAX_JSON)
        self.reply(app, deezer(deezer_album("Another album"), deezer_album(artist="Another artist")))
        # The archive said plainly that it has no image: a definite miss.
        self.assertEqual((app.stage, app.message), ("", "No matching cover"))

        # An archive that failed says nothing about the image.
        app = self.start()
        self.reply(app, groups(group()))
        self.reply(app, status=500)
        self.assertEqual(app.stage, "deezer-search")
        self.reply(app, deezer())
        self.assertEqual((app.stage, app.message), ("", "Artwork unavailable"))

    def test_a_deezer_cover_is_shown_and_kept(self):
        self.catalog(0)
        app = self.start()
        self.reply(app, groups(group()))
        self.reply(app, status=404)
        self.reply(app, deezer(deezer_album()))
        cover = FakeCore.instances[-1]
        self.assertEqual(app.stage, "deezer-image")
        self.assertEqual("https://" + cover.host + cover.path, DEEZER_COVER)
        # A file that is no baseline JPEG: the album's own image address is tried once.
        self.reply(app, b"not a jpeg")
        own = FakeCore.instances[-1]
        self.assertEqual(app.stage, "deezer-canonical")
        self.assertEqual((own.host, own.path), (DEEZER, "/album/7/image"))
        self.reply(app, status=302, location=DEEZER_COVER)
        self.assertEqual(app.stage, "deezer-canonical")
        self.reply(app, JPEG)
        self.assertEqual(app.image, (len(JPEG), 250, 250))
        self.assertEqual(app.message, "")
        self.assertEqual(os.listdir(app.directory), [app.key + ".jpg"])

    def test_two_deezer_albums_that_both_match_name_no_cover(self):
        self.catalog(0)
        app = self.start()
        self.reply(app, groups(group()))
        self.reply(app, status=404)
        self.reply(app, deezer(deezer_album(ident=7), deezer_album(ident=8)))
        self.assertEqual((app.stage, app.message), ("", "No matching cover"))
        self.assertIsNone(app.image)
        self.assertEqual(self.asked(), [MUSICBRAINZ, ARCHIVE, DEEZER])

    def test_a_missing_apple_image_is_a_definite_miss_and_a_failed_one_is_not(self):
        self.catalog(2)
        for status, message in ((404, "No matching cover"), (500, "Artwork unavailable")):
            with self.subTest(status=status):
                app = self.start()
                self.reply(app, songs(song()))
                self.reply(app, status=status)
                self.assertEqual(app.stage, "mb")
                self.miss(app)
                self.assertEqual((app.stage, app.message), ("", message))
                # Either way Apple's search itself answered.
                self.assertEqual(app.apple_failures, 0)

    def test_a_cover_that_is_no_baseline_jpeg_is_not_shown(self):
        self.catalog(2)
        progressive = JPEG[:3] + b"\xc2" + JPEG[4:]
        for body in (progressive, JPEG[:-2], b"<html>"):
            with self.subTest(body=body):
                app = self.start()
                self.reply(app, songs(song()))
                self.reply(app, body)
                self.assertIsNone(app.image)
                self.assertEqual(app.stage, "mb")
                self.assertEqual(os.listdir(app.directory), [])
                self.miss(app)
                self.assertEqual(app.message, "Artwork unavailable")

    def test_catalog_replies_are_read_from_memory_and_only_the_cover_touches_storage(self):
        opened = []
        real_open = open

        def spy(path, mode="r", *args, **kwargs):
            opened.append((os.path.basename(str(path)), mode))
            return real_open(path, mode, *args, **kwargs)

        self.catalog(2)
        with patch.object(artwork, "open", spy, create=True):
            app = self.start()
            temp = app.key + ".tmp"
            self.assertIsNone(app.temp)
            search = app.request
            # Apple's two searches, then MusicBrainz's strict and looser ones.
            self.reply(app, songs())
            # A reply that has been used is not held on to.
            self.assertIsNone(search.body)
            second = FakeCore.instances[-1]
            self.reply(app, songs())
            # Its request was closed once, as it finished, and then let go.
            self.assertEqual(second.resets, 1)
            self.reply(app, groups())
            self.assertEqual((app.stage, app.temp), ("mb-fallback", None))
            self.reply(app, groups(group()))
            self.assertEqual((app.stage, os.path.basename(app.temp)), ("caa", temp))
            self.reply(app, status=404)
            self.assertEqual((app.stage, app.temp), ("deezer-search", None))
            self.reply(app, deezer(deezer_album()))
            self.assertEqual(app.stage, "deezer-image")
            # Five catalog replies were used: nothing was written or read back.
            self.assertEqual(opened, [])
            self.assertEqual(os.listdir(app.directory), [])
            self.reply(app, JPEG)
        self.assertEqual(app.image, (len(JPEG), 250, 250))
        # The cover alone went to storage: written once, then read to be decoded.
        self.assertEqual(opened, [(temp, "wb"), (temp, "rb")])
        self.assertEqual(os.listdir(app.directory), [app.key + ".jpg"])

    def test_a_busy_musicbrainz_is_asked_again_three_times_at_most(self):
        self.catalog(0)
        app = self.start()
        for _ in range(artwork.MB_RETRIES):
            self.reply(app, status=503)
            self.assertEqual(app.stage, "mb")
        self.assertEqual(self.asked(), [MUSICBRAINZ] * 4)
        self.reply(app, status=503)
        self.assertEqual((app.stage, app.message), ("", "Artwork unavailable"))
        self.assertEqual(self.asked(), [MUSICBRAINZ] * 4)
        # The next lookup has three retries of its own.
        self.start(album="Next", app=app)
        self.reply(app, status=503)
        self.assertEqual(app.stage, "mb")

    def test_a_busy_looser_search_is_repeated_as_itself(self):
        self.catalog(0)
        app = self.start()
        self.reply(app, groups())
        self.assertEqual(app.stage, "mb-fallback")
        looser = FakeCore.instances[-1].path
        self.reply(app, status=503)
        self.assertEqual(app.stage, "mb-fallback")
        self.assertEqual(FakeCore.instances[-1].path, looser)
        self.reply(app, groups(group()))
        self.assertEqual(app.stage, "caa")

    def test_musicbrainz_searches_keep_their_distance(self):
        # The other tests step over the wait with settle(); this one counts it.
        self.catalog(0)
        app = self.new_app()
        app.start("Artist", "Album", 0, "Song")
        self.assertEqual(app.stage, "mb")
        FakeCore.instances[-1].actions = [json.dumps(groups()).encode()]
        app.step(10, True)
        self.assertEqual(app.stage, "mb-wait")
        self.assertEqual(len(FakeCore.instances), 1)
        app.step(artwork.HTTP_GAP_MS - 1, True)
        self.assertEqual(app.stage, "mb-wait")
        app.step(artwork.HTTP_GAP_MS, True)
        self.assertEqual(app.stage, "mb-fallback")
        self.assertEqual(len(FakeCore.instances), 2)
        # The next album's first search keeps the same distance.
        app.start("Artist", "Other", artwork.HTTP_GAP_MS + 5, "Song")
        self.assertEqual(app.stage, "mb-wait")
        self.assertEqual(len(FakeCore.instances), 2)

    def test_the_shipped_settings(self):
        # The numbers the README states, and room for the largest replies recorded.
        self.assertEqual(artwork.APPLE_CATALOG, 2)
        self.assertEqual(artwork._source_order(), "am")
        self.assertEqual((artwork.APPLE_HOLD_MS, artwork.APPLE_FAILURES), (600000, 3))
        self.assertEqual((artwork.APPLE_CALLS, artwork.APPLE_CALL_WINDOW_MS), (12, 60000))
        self.assertEqual(artwork.LONG_NUMBER, 64)
        self.assertEqual((artwork.MAX_MB_JSON, artwork.MAX_APPLE_JSON, artwork.MAX_JSON,
                          artwork.MAX_JPEG), (131072, 98304, 32768, 131072))
        self.assertEqual((artwork.FETCH_TIMEOUT_SECONDS, artwork.HTTP_GAP_MS), (10, 1100))
        self.assertGreaterEqual(artwork.MAX_MB_JSON, 85546)
        self.assertGreaterEqual(artwork.MAX_APPLE_JSON, 42621)

    def test_a_cover_the_cache_has_no_memory_to_copy_is_still_shown(self):
        self.catalog(2)
        app = self.start()
        self.reply(app, songs(song()))
        real_open = open

        def no_memory(path, mode="r", *args, **kwargs):
            if "w" in mode and str(path).endswith(".apple.jpg"):
                raise MemoryError("memory allocation failed")
            return real_open(path, mode, *args, **kwargs)

        with patch.object(artwork.os, "rename", side_effect=OSError("cannot rename")), \
                patch.object(artwork, "open", no_memory, create=True):
            self.reply(app, JPEG)
        self.assertEqual(app.image, (len(JPEG), 250, 250))
        self.assertEqual((app.message, app.stage), ("", ""))
        self.assertIsNone(app.path)

    def test_no_room_in_storage_costs_the_cover_and_counts_nothing_against_apple(self):
        real_open = open

        def no_room(path, mode="r", *args, **kwargs):
            if "w" in mode:
                raise OSError(28, "ENOSPC")
            return real_open(path, mode, *args, **kwargs)

        self.catalog(2)
        app = self.new_app()
        with patch.object(artwork, "open", no_room, create=True):
            for album in ("One", "Two", "Three", "Four"):
                self.start(album=album, app=app)
                # Apple's page needs no file, so it is read and it answers ...
                self.reply(app, songs(song(album=album)))
                self.assertEqual(app.stage, "apple-image")
                # ... but the cover has nowhere to go. MusicBrainz is asked next.
                self.reply(app, JPEG)
                self.assertEqual(app.stage, "mb")
                self.miss(app)
                self.assertEqual(app.message, "Artwork unavailable")
                self.assertIsNone(app.image)
        self.assertEqual((app.apple_failures, app.apple_shut), (0, False))
        self.assertEqual(self.asked().count(APPLE), 4)
        self.assertEqual(os.listdir(app.directory), [])

    def test_a_finished_request_is_let_go_before_its_reply_is_parsed(self):
        self.catalog(2)
        app = self.start()
        request = weakref.ref(app.request)
        gone = []
        parse = artwork.json.loads

        def spy(text):
            gone.append(request() is None)
            return parse(text)

        with patch.object(artwork.json, "loads", spy):
            self.reply(app, songs())
        # On the badge the parser may need the room the fetch's buffer took.
        self.assertEqual(gone, [True])

    def test_a_reply_that_holds_a_very_long_number_is_refused_unparsed(self):
        parsed = []
        parse = artwork.json.loads

        def spy(text):
            parsed.append(len(text))
            return parse(text)

        self.catalog(2)
        with patch.object(artwork.json, "loads", spy):
            app = self.start()
            # 200 digits: this PC's parser would read them. The badge's needs
            # time that grows with the square of their number.
            self.reply(app, b'{"resultCount": 1, "results": [{"collectionId": '
                       + b"9" * 200 + b"}]}")
            self.assertEqual(app.stage, "mb")
            self.assertIn("BM83 artwork: Artwork JSON number too long", self.log)
            self.assertEqual(app.apple_failures, 1)
            self.reply(app, b'{"count": 0, "release-groups": [], "offset": ' + b"1" * 128 + b"}")
            self.assertEqual((app.stage, app.message), ("", "Artwork unavailable"))
            self.assertEqual(parsed, [])
            # One digit fewer is read like any other reply.
            other = self.start()
            self.reply(other, b'{"resultCount": 0, "results": [], "n": ' + b"7" * 127 + b"}")
            self.assertEqual(len(parsed), 1)
            self.assertEqual((other.stage, other.apple_failures), ("apple-search", 0))

    def test_the_looser_search_and_deezer_refuse_a_very_long_number_too(self):
        self.catalog(0)
        with patch.object(artwork.json, "loads", Mock(side_effect=artwork.json.loads)) as parse:
            looser = self.start()
            self.reply(looser, groups())
            self.assertEqual((looser.stage, parse.call_count), ("mb-fallback", 1))
            self.reply(looser, b'{"count": 1, "release-groups": [%s], "offset": %s}'
                       % (json.dumps(group()).encode(), b"1" * 128))
            self.assertEqual((looser.stage, looser.message), ("", "Artwork unavailable"))
            other = self.start()
            self.reply(other, groups(group()))
            self.reply(other, status=404)
            self.assertEqual((other.stage, parse.call_count), ("deezer-search", 2))
            self.reply(other, b'{"total": 1, "data": [%s], "next": %s}'
                       % (json.dumps(deezer_album()).encode(), b"1" * 128))
            self.assertEqual((other.stage, other.message), ("", "Artwork unavailable"))
            self.assertEqual(parse.call_count, 2)
        self.assertEqual(self.log.count("BM83 artwork: Artwork JSON number too long"), 2)

    def test_a_run_of_128_digits_is_found_wherever_it_lies(self):
        found = artwork._long_number
        for run in (0, 1, 63, 64, 65, 127, 128, 129, 191, 192, 193, 400):
            for lead in range(0, 200, 7):
                for tail in (0, 1, 70):
                    body = b"x" * lead + b"5" * run + b"y" * tail
                    self.assertEqual(found(body), run >= 128, (run, lead, tail))
        for body in (b"", b"1", b"7" * 127 + b" " + b"7" * 127, b"12" * 63 + b"x" + b"34" * 63,
                     # '/' and ':' are the bytes on either side of '0' to '9'.
                     b"/" + b"0" * 127, b":" + b"9" * 127,
                     b"0" + b"/" * 127, b"9" + b":" * 127):
            self.assertFalse(found(body), body[:24])
        for body in (b"0123456789" * 13, b"{" + b"9" * artwork.MAX_MB_JSON):
            self.assertTrue(found(body), body[:24])
        # Against a plain search for such a run, over mixed replies.
        pattern = re.compile(rb"[0-9]{128,}")
        rng = random.Random(83)
        for _ in range(400):
            parts = []
            for _ in range(rng.randrange(1, 8)):
                if rng.random() < 0.5:
                    size = rng.choice((1, 5, 60, 63, 64, 65, 100, 127, 128, 130, 200))
                    parts.append(bytes(rng.choice(b"0123456789") for _ in range(size)))
                else:
                    parts.append(b"x" * rng.randrange(0, 150))
            body = b"".join(parts)
            self.assertEqual(found(body), bool(pattern.search(body)), body)


if __name__ == "__main__":
    unittest.main()
