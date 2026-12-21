"""Read the active Windows multimedia render mix on Speakers (BM83) only.

All Core Audio objects are acquired, used and released on one thread.
No endpoint setters, microphone, default-device fallback, or disk recording.
"""
from contextlib import ExitStack, contextmanager
import ctypes as ct
from functools import lru_cache
from math import isfinite
import struct
import sys
import time
from uuid import UUID

ENDPOINT = "Speakers (BM83)"
RATE = 48_000
FRAMES = RATE // 100
BLOCK = struct.Struct("<480h")
P, U, H = ct.c_void_p, ct.c_uint32, ct.c_int32
U64, I64 = ct.c_uint64, ct.c_int64

# Windows Core Audio CLSID and interface identifiers from mmdeviceapi.h and audioclient.h.
ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IMM_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
AUDIO_CLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
CAPTURE_CLIENT = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
FRIENDLY_NAME = "A45C254E-DF1C-4EFD-8020-67D146A850E0"
LOOPBACK = 0x00020000


class CaptureError(RuntimeError):
    pass


def _format(fmt):
    """Accept PCM16 or float32, including the full extensible subtype GUID."""
    tag, channels, hz, _, align, bits, cb = struct.unpack_from("<HHIIHHH", fmt)
    if tag == 65534:
        if cb < 22 or len(fmt) < 40 or struct.unpack_from("<H", fmt, 18)[0] != bits:
            raise CaptureError("Unsupported extended Windows mix format.")
        tag = {UUID(f"{t:08x}-0000-0010-8000-00aa00389b71").bytes_le: t for t in (1, 3)}.get(fmt[24:40])
    if ((tag, bits) not in ((3, 32), (1, 16)) or channels not in (1, 2) or
            hz not in (44_100, RATE) or align != channels * bits // 8):
        raise CaptureError("Expected 44.1 or 48 kHz, mono or stereo, float32 or PCM16.")
    return hz, channels, bits


def _quantize(v):
    return round(max(-32768, min(32767, v))) if isfinite(v) else 0


class Converter:
    """Stateful mono conversion at packet boundaries with whole 10 ms output blocks."""

    def __init__(self, rate, channels, bits):
        self.rate, self.channels, self.bits = rate, channels, bits
        self.width = rate // 100
        self.stride = channels * bits // 8
        self.samples = struct.Struct("<" + ("f" if bits == 32 else "h") * channels)
        self.scale = (32768.0 if bits == 32 else 1.0) / channels
        self.reset()

    def reset(self):
        self.pending = []
        self.previous = None

    def _encode(self, mono):
        if self.rate == RATE:
            return BLOCK.pack(*map(_quantize, mono))
        # Causal linear interpolation. Carry the previous sample across
        # blocks so that 441 input frames always yield exactly 480 outputs.
        data = [mono[0] if self.previous is None else self.previous] + mono
        self.previous = mono[-1]
        out = []
        for j in range(FRAMES):
            i, phase = divmod(j * 147, 160)
            out.append(_quantize((data[i] * (160 - phase) + data[i + 1] * phase) / 160))
        return BLOCK.pack(*out)

    def feed(self, raw, frames):
        if raw is None:
            self.pending.extend([0.0] * frames)
        elif len(raw) != frames * self.stride:
            raise CaptureError("Invalid Windows audio packet length.")
        else:
            self.pending.extend(sum(s) * self.scale for s in self.samples.iter_unpack(raw))
        blocks = []
        while len(self.pending) >= self.width:
            blocks.append(self._encode(self.pending[:self.width]))
            del self.pending[:self.width]
        return blocks


def _check(hr):
    if hr < 0:
        raise CaptureError(f"Windows audio error 0x{hr & 0xffffffff:08X}. Check the BM83 output and restart.")


def _guid(value):
    return ct.create_string_buffer(UUID(value).bytes_le, 16)


@lru_cache(maxsize=32)
def _signature(types):
    return ct.WINFUNCTYPE(H, P, *types)


def _call(obj, slot, types=(), *args):
    """Call one IUnknown-derived method. The first three slots belong to IUnknown."""
    table = ct.cast(obj, ct.POINTER(ct.POINTER(P))).contents
    hr = _signature(types)(table[slot])(obj, *args)
    if slot != 2:  # Release returns an unsigned reference count.
        _check(hr)


def _owned(stack):
    obj = P()
    stack.callback(lambda: _call(obj, 2) if obj.value else None)
    return obj


def _name(ole, device, stack):
    store = _owned(stack)
    _call(device, 4, (U, P), 0, ct.byref(store))  # STGM_READ
    key = ct.create_string_buffer(_guid(FRIENDLY_NAME).raw + struct.pack("<I", 14))
    value = ct.create_string_buffer(24)
    _call(store, 5, (P, P), key, value)
    try:
        if ct.c_ushort.from_buffer(value).value == 31:  # VT_LPWSTR
            ptr = P.from_buffer(value, 8).value
            if ptr:
                return ct.wstring_at(ptr)
    finally:
        ole.PropVariantClear(ct.byref(value))
    return None


def _guard(name, state, identity, pinned):
    if name != ENDPOINT or state != 1 or not identity:
        raise CaptureError(f"Set {ENDPOINT} as the active Windows multimedia output, then start again.")
    if pinned is not None and identity != pinned:
        raise CaptureError("The Windows BM83 endpoint changed. Check the output and restart.")


def _default(ole, enumerator, stack, pinned):
    device, state, ptr = _owned(stack), U(), P()
    _call(enumerator, 4, (U, U, P), 0, 1, ct.byref(device))  # eRender, eMultimedia only
    _call(device, 6, (P,), ct.byref(state))
    _call(device, 5, (P,), ct.byref(ptr))
    try:
        identity = ct.wstring_at(ptr) if ptr.value else None
    finally:
        ole.CoTaskMemFree(ptr)
    _guard(_name(ole, device, stack), state.value, identity, pinned)
    return device, identity


def _enumerator(stack):
    if sys.platform != "win32":
        raise CaptureError("BM83 loopback capture requires Windows.")
    ole = ct.WinDLL("ole32.dll")
    ole.CoInitializeEx.argtypes = [P, U]
    ole.CoCreateInstance.argtypes = [P, P, U, P, P]
    ole.CoTaskMemFree.argtypes = [P]
    ole.CoTaskMemFree.restype = ole.CoUninitialize.restype = None
    ole.PropVariantClear.argtypes = [P]
    _check(ole.CoInitializeEx(None, 0))
    stack.callback(ole.CoUninitialize)
    obj = _owned(stack)
    _check(ole.CoCreateInstance(_guid(ENUMERATOR), None, 1, _guid(IMM_ENUMERATOR), ct.byref(obj)))
    return ole, obj


@contextmanager
def loopback():
    """Open shared WASAPI loopback on one checked endpoint, never a capture endpoint."""
    with ExitStack() as stack:
        ole, enum = _enumerator(stack)
        device, identity = _default(ole, enum, stack, None)
        client, fmt = _owned(stack), P()
        _call(device, 3, (P, U, P, P), _guid(AUDIO_CLIENT), 23, None, ct.byref(client))
        _call(client, 8, (P,), ct.byref(fmt))
        try:
            raw = ct.string_at(fmt, 18)
            if raw[:2] == b"\xfe\xff" and struct.unpack_from("<H", raw, 16)[0] >= 22:
                raw = ct.string_at(fmt, 40)
            converter = Converter(*_format(raw))
            _call(client, 3, (U, U, I64, I64, P, P), 0, LOOPBACK, 1_000_000, 0, fmt, None)
        finally:
            ole.CoTaskMemFree(fmt)
        service = _owned(stack)
        _call(client, 14, (P, P), _guid(CAPTURE_CLIENT), ct.byref(service))
        size = U()
        _call(client, 4, (P,), ct.byref(size))
        stream = Stream(ole, enum, identity, service, size.value, converter)
        _call(client, 10)  # Start
        stack.callback(_call, client, 11)  # Stop before releasing interfaces
        yield stream


class Stream:
    def __init__(self, ole, enum, identity, service, size, converter):
        self.ole, self.enum, self.identity = ole, enum, identity
        self.service, self.size, self.converter = service, size, converter
        self.next_check = 0
        self.packets = self.frames = self.silent = self.discontinuities = self.timestamp_errors = 0
        self.initial_flags = None

    def read(self):
        now = time.monotonic()
        if now >= self.next_check:
            with ExitStack() as stack:
                _default(self.ole, self.enum, stack, self.identity)
            self.next_check = now + 0.1
        count = U()
        _call(self.service, 5, (P,), ct.byref(count))
        if not count.value:
            return []
        data, n, flags, pos, stamp = P(), U(), U(), U64(), U64()
        _call(self.service, 3, (P,) * 5, *map(ct.byref, (data, n, flags, pos, stamp)))
        if not n.value:
            return []
        try:
            silent = bool(flags.value & 2)
            if n.value > self.size or (not silent and not data.value):
                raise CaptureError("Invalid Windows audio packet.")
            raw = None if silent else ct.string_at(data, n.value * self.converter.stride)
        finally:
            _call(self.service, 4, (U,), n)
        if not self.packets:
            self.initial_flags = flags.value
        elif flags.value & 1:
            self.discontinuities += 1
            self.converter.reset()
        self.timestamp_errors += bool(flags.value & 4)
        self.silent += silent
        self.packets += 1
        self.frames += n.value
        return self.converter.feed(raw, n.value)
