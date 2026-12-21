"""Native/offline tests for the persistent sender. No audio, sockets or sign-in changes."""
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import Mock, patch

import pytest
from tools.audio_sync.wifi import capture

pytest.importorskip("cryptography.hazmat.primitives.ciphers.aead")
ps = import_module("tools.audio_sync.wifi.persistent_sender")
link = import_module("tools.audio_sync.wifi.link")


def pcm(sample):
    return ps.BLOCK.pack(*([sample] * ps.FRAMES))


def peak(block):
    return max(map(abs, ps.BLOCK.unpack(block)))


@pytest.mark.parametrize("level", [0, -1, 32, -32, 96, 128, 298, -512, 21600, 32767, -32768])
def test_headroom_and_quiet_limit(level):
    limiter = ps.Leveler()
    blocks = [limiter.apply(pcm(level)) for _ in range(6)]
    assert all(peak(b) <= min(abs(level) * 32, 10000) for b in blocks)
    if abs(level) <= 32:
        assert blocks == [pcm(level)] * 6
    elif abs(level) >= 128:
        assert peak(blocks[-1]) == min(10000, abs(level) * 32)
        assert ps.BLOCK.unpack(blocks[0])[0] == 0
        assert peak(blocks[0]) <= peak(blocks[-1]) // 4 + 1


def test_attack_release_and_refade_after_silence():
    limiter = ps.Leveler()
    for _ in range(6):
        assert peak(limiter.apply(pcm(298))) <= 9536
    loud = ps.BLOCK.pack(-32768, 32767, *([128] * 478))
    assert ps.BLOCK.unpack(limiter.apply(loud))[:2] == (-10000, 10000)
    assert peak(limiter.apply(pcm(298))) < 100
    for _ in range(130):
        resumed = limiter.apply(pcm(298))
    assert peak(resumed) == 9536
    for _ in range(10):
        assert limiter.apply(pcm(0)) == pcm(0)
    assert peak(limiter.apply(pcm(298))) <= 2384


def test_new_epoch_and_expired_peer_restart_fade(tmp_path):
    path = tmp_path / "synthetic"
    path.write_bytes(b"01" * 32)
    with patch.object(link.socket, "socket") as factory, patch.object(link.Link, "tick") as tick:
        stream = ps.LeveledLink("192.168.1.10", path, 150)
        stream.epoch = 1
        stream.last_ack = link.time.monotonic()
        with patch.object(link.Link, "send_after_tick") as send:
            for _ in range(5):
                stream.send_after_tick(pcm(512))
            assert peak(send.call_args.args[0]) == 10000
            tick.side_effect = lambda: setattr(stream, "epoch", 2)
            stream.tick()
            stream.send_after_tick(pcm(512))
            assert peak(send.call_args.args[0]) <= 2500
            tick.side_effect = lambda: setattr(stream, "epoch", 0)
            stream.tick()
            stream.send_after_tick(pcm(512))
            assert send.call_count == 6
        stream.close()
        factory.return_value.close.assert_called_once()


class FakeLink:
    def __init__(self, *_):
        self.epoch = self.sent = self.depth = self.underruns = 0
        self.connected = self.closed = self.playing = False
        self.packets = []

    def tick(self):
        self.epoch = 1
        self.connected = True

    def close(self):
        self.closed = True

    def send_after_tick(self, packet):
        self.packets.append(packet)
        self.sent += 1
        self.connected = False


class FakeSource:
    packets = discontinuities = silent = 0

    def __init__(self, identity, sample):
        self.identity, self.sample = identity, sample
        self.converter = capture.Converter(48000, 1, 16)

    def read(self):
        if self.packets:
            return []
        self.packets += 1
        return self.converter.feed(pcm(self.sample), 480)


def test_retries_after_missing_endpoint_and_peer_loss_refuses_changed_device(monkeypatch):
    links, reports, releases = [], [], []
    settings = ps.Settings("192.168.1.10", "synthetic", 150, 100, 1)

    def open_peer(*args):
        assert args == (settings.host, settings.key, settings.delay)
        links.append(FakeLink())
        return links[-1]

    @contextmanager
    def source():
        assert links[-1].connected
        n = len(links)
        if n == 1:
            raise capture.CaptureError("Unavailable")
        try:
            yield FakeSource("different" if n == 3 else "original", n)
        finally:
            releases.append(n)

    monkeypatch.setattr(ps, "loopback", source)
    monkeypatch.setattr(ps, "LeveledLink", open_peer)
    monkeypatch.setattr(ps.time, "sleep", lambda _: None)
    mirror = ps.Mirror(settings, lambda: len(links) >= 4 and links[-1].closed,
                       lambda phase, **_: reports.append(phase))
    mirror.run()
    assert all(p.closed for p in links)
    assert [p.sent for p in links] == [0, 1, 0, 1]
    assert releases == [2, 3, 4]
    assert links[3].packets == [bytes(96) + pcm(4)[:-96]]
    assert reports.count("waiting for the original BM83 output") == 2


def test_wait_for_peer_and_graceful_stop_without_capture():
    settings = ps.Settings("192.168.1.10", "synthetic", 150, 100)
    peer = FakeLink()
    peer.tick = Mock()

    def stop():
        return peer.tick.call_count >= 3

    with patch.object(ps, "LeveledLink", return_value=peer), patch.object(ps, "loopback") as source:
        with patch.object(ps.time, "sleep"):
            ps.Mirror(settings, stop, Mock()).run()
    assert peer.closed and not peer.sent
    source.assert_not_called()


def test_cli_validates_target_key_latency_and_preserves_external_path(tmp_path):
    file = tmp_path / "temporary example"
    args = ps.parse(["run", "--host", "192.168.1.10", "--key", str(file)])
    file.write_bytes(b"ab" * 32)
    settings = ps.validated(args)
    assert (settings.delay, settings.trim, settings.volume) == (150, 0, 100)
    assert settings.key == str(file.resolve())
    for invalid in ["127.0.0.1", "192.168.1.0", "192.168.1.255", "8.8.8.8", "224.0.0.1", "remote", "::1"]:
        with pytest.raises(ps.SenderError):
            ps.validated(SimpleNamespace(**{**vars(args), "host": invalid}))
    file.write_bytes(bytes(32))
    with pytest.raises(ValueError):
        ps.validated(args)
    (tmp_path / ".git").mkdir()
    with pytest.raises(ps.SenderError):
        ps.validated(args)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows local user process lock")
def test_process_lock_status_and_stop_with_temporary_files_only(tmp_path):
    shortcut = tmp_path / "missing"
    assert ps.status(tmp_path, shortcut) == {"running": False, "startup": False}
    with ps.lease(tmp_path) as acquired:
        assert acquired
        ctrl = ps.Control(tmp_path)
        ctrl.report("waiting")
        assert ps.status(tmp_path, shortcut)["report"]["phase"] == "waiting"
        assert not ctrl.stopped()
        ctrl.stop.touch()
        ctrl.check_due = 0
        assert ctrl.stopped()
    assert not ps.running(tmp_path)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows hidden launch arguments")
def test_startup_command_is_opt_in_and_does_not_embed_key(tmp_path):
    args = ps.Settings("192.168.1.10", str(tmp_path / "a b.key"), 150, 100, 2)
    shortcut = tmp_path / "mock.lnk"
    with patch.object(Path, "is_file", return_value=True), patch.object(ps.subprocess, "run") as shell:
        command = ps.command(args)
        assert command[3] == "run"
        assert command[-4:] == ["--delay-ms", "150", "--trim-ms", "2"]
        shell.assert_not_called()
        ps.configure_shortcut(shortcut, command)
        options = shell.call_args.kwargs
        assert args.key in options["env"]["BM83_ARGS"]
        assert args.key not in str(shell.call_args.args)
        assert options["env"]["BM83_SHORTCUT"] == str(shortcut)
        assert options["creationflags"] == ps.subprocess.CREATE_NO_WINDOW
        shortcut.touch()
        with pytest.raises(ps.SenderError):
            ps.configure_shortcut(shortcut, command)
        shell.assert_called_once()
        shell.side_effect = ps.subprocess.CalledProcessError(1, "unrecognized shortcut")
        with pytest.raises(ps.subprocess.CalledProcessError):
            ps.configure_shortcut(shortcut, None)
        assert shortcut.exists()
        shell.side_effect = None
        ps.configure_shortcut(shortcut, None)
        assert not shortcut.exists()


def test_gap_keeps_replacement_probe_without_full_retry(monkeypatch):
    settings = ps.Settings("192.168.1.10", "synthetic", 150, 100)
    old, fresh = FakeLink(), FakeLink()
    mirror = ps.Mirror(settings, lambda: False, Mock())
    monkeypatch.setattr(ps, "LeveledLink", Mock(side_effect=[old, fresh]))
    calls = []

    def gap(source, relay):
        calls.append(relay.link)
        if relay.link is old:
            relay.close()
            relay.link = relay.open()
        elif relay.link is fresh:
            relay.link.connected = False

    @contextmanager
    def source():
        yield FakeSource("same", 0)

    monkeypatch.setattr(ps, "loopback", source)
    monkeypatch.setattr(mirror, "pump", gap)
    mirror.session()
    assert calls == [old, fresh]
    assert old.closed and fresh.closed


class VirtualClock:
    ms = 0

    def monotonic(self):
        return self.ms / 1000

    def sleep(self, seconds):
        self.ms += round(seconds * 1000)


@pytest.mark.parametrize("ack_ms", [1, 3, 10, 50, 100])
def test_real_relay_resumes_after_capture_gap_and_delayed_probe(monkeypatch, ack_ms):
    """An ACK after the 40 ms wait must not trigger a second gap on the new stream."""
    links = []
    clock = VirtualClock()

    class Peer(FakeLink):
        def __init__(self, *args):
            super().__init__(*args)
            self.ack_due = clock.ms + ack_ms
            links.append(self)

        def tick(self):
            if clock.ms >= self.ack_due:
                self.connected = True
                self.epoch = len(links)

        def send_after_tick(self, packet):
            if self.connected:
                self.packets.append(packet)
                self.sent += 1

    class Source(FakeSource):
        due = 0

        def read(self):
            if clock.ms < self.due or 160 <= clock.ms < 250:
                return []
            self.due = clock.ms + 10
            self.packets += 1
            sample = self.sample if clock.ms < 160 else -self.sample
            return self.converter.feed(pcm(sample), 480)

    @contextmanager
    def source():
        assert links[-1].connected
        yield Source("original", 512)

    monkeypatch.setattr(ps, "time", clock)
    monkeypatch.setattr(ps, "loopback", source)
    monkeypatch.setattr(ps, "LeveledLink", Peer)
    settings = ps.Settings("192.168.1.10", "synthetic", 150, 100, 1)
    ps.Mirror(settings, lambda: clock.ms >= 1000, Mock()).run()
    assert len(links) == 2
    assert all(peer.closed for peer in links)
    assert links[0].sent > 0 and links[1].sent >= 60
    assert links[1].packets[0] == bytes(96) + pcm(-512)[:-96]
    assert links[1].packets[-1] == pcm(-512)


def test_network_error_uses_bounded_retry_and_honors_stop(monkeypatch):
    settings = ps.Settings("192.168.1.10", "synthetic", 150, 100)
    report, connect = Mock(), Mock(side_effect=OSError("private diagnostic"))
    monkeypatch.setattr(ps, "LeveledLink", connect)
    with patch.object(ps.time, "sleep") as sleep:
        ps.Mirror(settings, lambda: connect.call_count == 2, report).run()
    assert sleep.call_count == 10
    assert connect.call_count == 2
    assert "private diagnostic" not in repr(report.call_args_list)


def test_stop_requests_exit_without_killing_a_process(tmp_path):
    with patch.object(ps, "running", side_effect=[True, True, False]), patch.object(ps.time, "sleep"):
        ps.request_stop(tmp_path)
    assert (tmp_path / "stop").exists()
    ctrl = ps.Control(tmp_path)
    assert not ctrl.stopped()


@pytest.mark.parametrize("poll_us,batch", [(2550, 1), (3600, 1), (2550, 3)])
def test_absolute_cadence_and_short_batches(poll_us, batch):
    # The engine generates packets on its own clock, regardless of Python wakeups.
    sent_at = []
    class Peer(FakeLink):
        def send_after_tick(self, packet):
            sent_at.append(now)
            self.sent += 1

    class Engine(FakeSource):
        def read(self):
            if self.packets >= 999 or now < (self.packets // batch) * batch * 10000:
                return []
            self.packets += 1
            return [pcm(self.packets)]

    engine = Engine("example", 1)
    relay = ps.MirrorRelay(ps.Settings("127.0.0.1", "synthetic", 150, 100), Peer)
    for now in range(0, 10_010_000, poll_us):
        relay.step(engine, 1000 + now / 1e6, lambda: False)
    assert (len(sent_at), relay.restarts, relay.dropped) == (999, 0, 0)
    assert min(b - a for a, b in zip(sent_at, sent_at[1:])) >= 5000
    assert max(abs(timestamp - n * 10000) for n, timestamp in enumerate(sent_at)) < 30000


def test_persistent_bounded_queue_and_real_gap_still_reset():
    class Peer(FakeLink):
        def send_after_tick(self, packet):
            self.sent += 1

    class Engine(FakeSource):
        count = 1

        def read(self):
            count, self.count = self.count, 0
            self.packets += count
            return [pcm(400)] * count

    engine = Engine("example", 1)
    relay = ps.MirrorRelay(ps.Settings("127.0.0.1", "synthetic", 150, 100), Peer)
    relay.step(engine, 0, lambda: False)
    engine.count = 5
    relay.step(engine, .025, lambda: False)
    assert (relay.dropped, relay.restarts) == (4, 1)
    engine.count = 1
    relay.step(engine, .080, lambda: False)
    assert not relay.pending and relay.dropped == 5
    engine.count = 1
    relay.step(engine, .090, lambda: False)
    assert relay.restarts == 2


@pytest.mark.parametrize("period_us,late_us,seconds", [(10000, 16000, 15), (10000, 25000, 15), (9999, 0, 450)])
def test_sender_recovers_phase_after_late_wakeups_and_clock_drift(period_us, late_us, seconds):
    class Peer(FakeLink):
        def send_after_tick(self, packet):
            self.sent += 1

    class Engine(FakeSource):
        def read(self):
            if now < self.packets * period_us:
                return []
            self.packets += 1
            return [block]

    block = pcm(500)
    source = Engine("example", 500)
    relay = ps.MirrorRelay(ps.Settings("127.0.0.1", "synthetic", 150, 100), Peer)
    for now in range(0, seconds * 1_000_000, 1000 if late_us else 2500):
        if 0 < now % 1_000_000 < late_us:
            continue
        relay.step(source, 1000 + now / 1e6, lambda: False)
    assert relay.restarts == relay.dropped == 0
    assert source.packets - 1 <= relay.link.sent <= source.packets
