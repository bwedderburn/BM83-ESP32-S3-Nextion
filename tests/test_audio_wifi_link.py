"""Offline interoperability between the real BWA1 sender and the C++ receiver."""
from contextlib import contextmanager
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import sys

import pytest

pytest.importorskip("cryptography.hazmat.primitives.ciphers.aead")
from tools.audio_sync.wifi import link  # noqa: E402

TESTS = Path(__file__).resolve().parents[1] / "tools/audio_sync/wifi/tests"
ZERO = bytes(960)
SIGNAL = struct.pack("<480h", *([16384] * 480))
TARGET = ("127.0.0.1", link.PORT)


@pytest.fixture
def key(tmp_path):
    path = tmp_path / "pairing.key"
    link.create_key(path)
    return path


class Datagram:
    """Control the order of complete datagrams without a socket or real clock."""

    def __init__(self):
        self.inbox, self.outbox = [], []
        self.closed = False

    def bind(self, local):
        assert local == ("127.0.0.1", 0)

    def setblocking(self, block):
        assert not block

    def sendto(self, data, target):
        assert target == TARGET
        self.outbox.append(data)
        return len(data)

    def recvfrom(self, size):
        if not self.inbox:
            raise BlockingIOError
        return self.inbox.pop(0)

    def close(self):
        self.closed = True


@pytest.fixture
def sender(key, monkeypatch):
    io = Datagram()
    now = [0.]
    monkeypatch.setattr(link.socket, "socket", lambda *args: io)
    monkeypatch.setattr(link, "time", type("Clock", (), {"monotonic": lambda: now[0]}))
    tx = link.Link(TARGET[0], key, 40)
    yield tx, io, now
    tx.close()


def test_private_key_destination_and_address(key, tmp_path):
    assert len(link.read_key(key)) == 32
    with pytest.raises(FileExistsError):
        link.create_key(key)
    for data in (b"0" * 64, b"unknown", b"f" * 64 + b" extra"):
        key.write_bytes(data)
        with pytest.raises(ValueError):
            link.read_key(key)
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError):
        link.create_key(tmp_path / "second.key")
    for ip in ("localhost", "127.0.0.2", "0.0.0.0", "192.168.1.255", "8.8.8.8", "224.0.0.1"):
        with pytest.raises(ValueError):
            link.endpoint(ip)
    assert link.endpoint("192.168.1.12") == ("192.168.1.12", link.PORT)
    for target in (0, 39, 49, 260, 50.0):
        with pytest.raises(ValueError):
            link.Link(TARGET[0], key, target)


def status(tx):
    nonce = secrets.token_bytes(12)
    body = link.HEADER.pack(tx.session, 5, tx.probe, 3, tx.delay, 12, link.STATUS, 1, 0)
    return link.MAGIC + nonce + tx.aead.encrypt(nonce, body, link.MAGIC)


def test_wait_for_authenticated_current_reply_and_expire(sender):
    tx, io, now = sender
    tx.send(SIGNAL)
    assert len(io.outbox) == 1 and len(io.outbox.pop()) == 64
    ack = status(tx)
    damaged = ack[:-1] + bytes([ack[-1] ^ 1])
    io.inbox.extend([(ack, ("127.0.0.2", link.PORT)), (damaged, TARGET), (ack[:-1], TARGET)])
    tx.send(SIGNAL)
    assert not io.outbox and not tx.connected
    io.inbox.append((ack, TARGET))
    tx.send(SIGNAL)
    assert len(io.outbox.pop()) == 1024 and tx.playing and tx.sent == 1
    now[0] = 1.
    io.inbox.append((ack, TARGET))
    tx.send(SIGNAL)
    assert not tx.connected and not tx.playing and tx.sent == 1
    assert len(io.outbox.pop()) == 64
    with pytest.raises(ValueError):
        tx.send_after_tick(b"")
    tx.close()
    assert io.closed


@pytest.fixture(scope="module")
def binary(tmp_path_factory, request):
    if sys.platform != "linux" or not shutil.which("g++"):
        pytest.skip("requires Linux host with g++ and mbedTLS 2.x")
    found = subprocess.run(["g++", "-E", "-x", "c++", "-"], capture_output=True,
                           input=b"#include <mbedtls/gcm.h>\n")
    if found.returncode:
        pytest.skip("install libmbedtls-dev for the cross-language receiver test")
    output = tmp_path_factory.mktemp("rx") / "receiver"
    subprocess.run(["g++", "-std=c++11", "-Wall", "-Wextra", "-Werror", "-O2",
                    *getattr(request, "param", ()), str(TESTS / "receiver.cpp"),
                    "-lmbedcrypto", "-o", str(output)], check=True)
    return output


@contextmanager
def receiver(binary, key):
    with subprocess.Popen([str(binary), "--script"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as proc:
        proc.stdin.write(link.read_key(key))

        def step(ms, packet=b"", peer=1):
            proc.stdin.write(struct.pack("<QIH", peer, ms, len(packet)) + packet)
            proc.stdin.flush()
            n = struct.unpack("<H", proc.stdout.read(2))[0] if packet else 960
            data = proc.stdout.read(n)
            assert len(data) == n
            return data

        try:
            yield step
        finally:
            proc.stdin.close()
            assert proc.wait(timeout=4) == 0


def test_end_to_end_jitter_stop_rejoin_and_expiry(sender, key, binary):
    tx, io, now = sender
    with receiver(binary, key) as rx:
        tx.tick()
        probe = io.outbox.pop()
        assert not rx(0, probe[:-1] + bytes([probe[-1] ^ 1]))
        ack = rx(1, probe)
        assert len(ack) == 64 and not rx(2, probe, peer=7)
        io.inbox.append((ack, TARGET))
        for _ in range(5):
            tx.send(SIGNAL)
        assert len(io.outbox) == 5
        first, second, third, fourth, fifth = io.outbox
        io.outbox.clear()
        for index, packet in enumerate((first, third, second, first, fourth[:-1], fourth+b"x")):
            assert not rx(5+index, packet)
        assert not rx(11, fourth, peer=9)
        assert rx(12) == ZERO  # no early playback, extra frames and duplicates rejected
        rx(13, fourth)
        assert rx(14) != ZERO
        assert rx(24) != ZERO
        tx.close()
        rx(25, io.outbox.pop())
        assert rx(26) == ZERO
        assert rx(27, probe) != ack
        for packet in (first, second, third, fourth, fifth):
            rx(28, packet)
        assert rx(29) == ZERO  # retired receiver epoch
        now[0] = 1.
        again = link.Link(TARGET[0], key, 40)
        again.tick()
        fresh = io.outbox.pop()
        assert not rx(30, fresh)
        io.inbox.append((rx(1000, fresh), TARGET))
        for index in range(5):
            again.send(SIGNAL)
            rx(1001 + index, io.outbox.pop())
        assert rx(1010) != ZERO
        assert rx(1400) == ZERO  # expired despite a previously primed queue
        again.close()


def test_receiver_restart_rejects_old_pcm_and_recovers(sender, key, binary):
    tx, io, now = sender
    tx.tick()
    with receiver(binary, key) as old:
        io.inbox.append((old(0, io.outbox.pop()), TARGET))
        for _ in range(4):
            tx.send(SIGNAL)
        before = tx.epoch
    with receiver(binary, key) as new:
        stale = io.outbox[:]
        io.outbox.clear()
        now[0] = .26
        tx.tick()
        io.inbox.append((new(1, io.outbox.pop()), TARGET))
        tx.tick()
        assert tx.connected and tx.epoch != before
        for frame in stale:
            new(2, frame)
        assert new(3) == ZERO
        for _ in range(4):
            tx.send(SIGNAL)
            new(4, io.outbox.pop())
        assert new(5) != ZERO


@pytest.mark.parametrize("binary", [("-DBWA_V3_SHARED=1",)], indirect=True)
def test_shared_speaker_receives_leveled_pcm(key, binary, monkeypatch):
    from tools.audio_sync.wifi.persistent_sender import LeveledLink

    io = Datagram()
    now = [0.]
    monkeypatch.setattr(link.socket, "socket", lambda *args: io)
    monkeypatch.setattr(link, "time", type("Clock", (), {"monotonic": lambda: now[0]}))
    tx = LeveledLink(TARGET[0], key, 150)
    quiet = struct.pack("<480h", *([298, -298] * 240))
    with receiver(binary, key) as rx:
        tx.tick()
        io.inbox.append((rx(0, io.outbox.pop()), TARGET))
        peaks = []
        for i in range(200):
            now[0] = (i + 1) * .01
            tx.send(quiet)
            while io.outbox:
                reply = rx((i + 1) * 10, io.outbox.pop(0))
                if reply:
                    io.inbox.append((reply, TARGET))
            pcm = rx((i + 1) * 10)
            peaks.append(max(map(abs, struct.unpack("<480h", pcm))))
        assert not any(peaks[:14])
        assert tx.playing and tx.underruns == 0
        assert min(peaks[-20:]) == max(peaks) == 298 * 32
        tx.close()
        rx(2001, io.outbox.pop())
        assert rx(2002) == ZERO
