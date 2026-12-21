"""BWA1 sender. The application supplies current 10 ms blocks, never a backlog."""
import argparse
import ipaddress
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PORT = 45839
MAGIC = b"BWA1"
HEADER = struct.Struct("<QQIIHHBBH")
PROBE, STATUS, AUDIO, STOP = range(1, 5)
LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def endpoint(host):
    ip = ipaddress.IPv4Address(host)
    if str(ip) != "127.0.0.1" and (
        not any(ip in net for net in LAN) or ip.packed[-1] in (0, 255)
    ):
        raise ValueError("Specify the panel's private unicast IPv4 address or 127.0.0.1")
    return str(ip), PORT


def read_key(path):
    data = Path(path).read_bytes()
    if not re.fullmatch(rb"[a-fA-F0-9]{64}(?:\r?\n)?", data):
        raise ValueError("Expected a private 32-byte key as 64 hex digits")
    key = bytes.fromhex(data.decode("ascii"))
    if not any(key):
        raise ValueError("Invalid key")
    return key


def create_key(path):
    path = Path(path).resolve()
    if (Path(__file__).resolve().parents[3] in path.parents or
            any((p / ".git").exists() for p in path.parents)):
        raise ValueError("Choose a private location outside this checkout")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(secrets.token_hex(32).encode("ascii") + b"\n")


class Link:
    """Single-owner unicast stream. No PCM leaves until a fresh probe is answered."""

    def __init__(self, host: str, key_path: str, delay_ms: int):
        if type(delay_ms) is not int or not 40 <= delay_ms <= 250 or delay_ms % 10:
            raise ValueError("Set the target to 40–250 ms in 10 ms steps")
        self.target = endpoint(host)
        self.aead = AESGCM(read_key(key_path))
        self.delay = delay_ms
        self.session = secrets.randbits(64) or 1
        self.epoch = self.seq = self.sent = self.depth = self.underruns = 0
        self.probe = None
        self.last_probe = self.last_ack = -float("inf")
        self.playing = False
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # Winsock rejects recvfrom on an unbound socket before the first probe.
            self.sock.bind(("127.0.0.1" if host == "127.0.0.1" else "", 0))
            self.sock.setblocking(False)
        except OSError:
            self.sock.close()
            raise

    @property
    def connected(self):
        return bool(self.epoch) and time.monotonic() - self.last_ack < 0.85

    def _send(self, kind, seq, pcm=b""):
        nonce = secrets.token_bytes(12)
        body = HEADER.pack(self.session, 0 if kind == PROBE else self.epoch,
                           seq, 0, self.delay, 0, kind, 0, 0) + pcm
        packet = MAGIC + nonce + self.aead.encrypt(nonce, body, MAGIC)
        try:
            return self.sock.sendto(packet, self.target) == len(packet)
        except (BlockingIOError, ConnectionResetError, ConnectionRefusedError):
            return False

    def _receive(self, now):
        for _ in range(8):
            try:
                packet, addr = self.sock.recvfrom(2048)
            except (BlockingIOError, ConnectionResetError, ConnectionRefusedError):
                return
            except OSError as exc:
                if getattr(exc, "winerror", None) == 10040:  # WSAEMSGSIZE
                    continue
                raise
            if (addr != self.target or len(packet) != 64 or packet[:4] != MAGIC
                    or self.probe is None or now - self.last_probe > 0.25):
                continue
            try:
                data = self.aead.decrypt(packet[4:16], packet[16:], MAGIC)
            except InvalidTag:
                continue
            session, epoch, seq, count, delay, depth, kind, flags, reserved = HEADER.unpack(data)
            if (session != self.session or not epoch or seq != self.probe or delay != self.delay
                    or depth > 32 or kind != STATUS or flags > 1 or reserved):
                continue
            self.probe = None
            self.last_ack = now
            self.epoch, self.underruns, self.depth, self.playing = epoch, count, depth, bool(flags)

    def tick(self):
        now = time.monotonic()
        self._receive(now)
        if now - self.last_ack >= 0.85:
            self.epoch = self.depth = 0
            self.playing = False
        if now - self.last_probe >= 0.25:
            self.last_probe = now
            self.probe = secrets.randbits(32)
            self._send(PROBE, self.probe)

    def send(self, mono: bytes):
        self.tick()
        self.send_after_tick(mono)

    def send_after_tick(self, mono: bytes):
        """Use the just-polled epoch so fine-delay history cannot span sessions."""
        if len(mono) != 960:
            raise ValueError("Expected exactly 480 signed little-endian PCM16 samples")
        if self.connected:
            # End before sequence wrap. About 497 days of continuous PCM.
            if self.seq == 0xffffffff:
                self.close()
                raise RuntimeError("Restart the stream to renew the session")
            if self._send(AUDIO, self.seq, mono):
                self.sent += 1
            self.seq += 1

    def close(self):
        if self.sock is not None:
            try:
                if self.epoch:
                    self._send(STOP, self.seq)
            except OSError:
                pass  # Panel also expires independently without fresh PCM.
            finally:
                self.sock.close()
                self.sock = None
                self.epoch = self.depth = 0
                self.playing = False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create a new private BWA1 pairing key")
    parser.add_argument("--new-key", required=True, type=Path)
    create_key(parser.parse_args().new_key)
