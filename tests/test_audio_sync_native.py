"""Optional C/C++ runs and a serialized, unity-rate end-to-end PCM witness."""
import ctypes as ct
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tools.audio_sync.model import BLOCK_US, Panel, Stream

SRC = Path(__file__).resolve().parents[1] / "tools" / "audio_sync"
FLAGS = ["-Wall", "-Wextra", "-Werror", "-pedantic", "-O2"]


def compiler(name):
    path = shutil.which(name)
    if not path:
        pytest.skip(f"{name} is unavailable")
    return path


@pytest.mark.parametrize("cc,language,standard", [("gcc", "c", "c99"), ("g++", "c++", "c++11")])
def test_native_arithmetic(tmp_path, cc, language, standard):
    exe = tmp_path / ("check.exe" if sys.platform == "win32" else "check")
    subprocess.run([compiler(cc), *FLAGS, "-x", language, "-std=" + standard,
                    str(SRC / "test_dsp.c"), "-o", str(exe)], check=True)
    result = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
    assert "1937334 stereo frames, 42 delay cases, 14 resampler cases" in result.stdout
    assert "Workspaces 65320 and 20 bytes" in result.stdout


@pytest.fixture(scope="module")
def adapter(tmp_path_factory):
    if not sys.platform.startswith("linux") or sys.byteorder != "little":
        pytest.skip("the shared-library adapter requires a little-endian Linux host")
    path = tmp_path_factory.mktemp("offline_pcm") / "adapter.so"
    subprocess.run([compiler("gcc"), *FLAGS, "-std=c99", "-shared", "-fPIC",
                    str(SRC / "test_bridge.c"), "-o", str(path)], check=True)
    lib = ct.CDLL(str(path))
    i32, i16 = ct.POINTER(ct.c_int32), ct.POINTER(ct.c_int16)
    lib.init_audio.argtypes = [ct.c_uint32, ct.c_uint32]
    lib.init_audio.restype = None
    lib.capture_block.argtypes = [i32, i32, i16]
    lib.panel_block.argtypes = [i16, i16, ct.c_size_t]
    return lib


def truncate(x, divisor):
    return (abs(x) // divisor) * (-1 if x < 0 else 1)


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("delay", [100, 120, 160])
def test_native_to_packet_to_native_at_nominal_rate(adapter, rate, delay):
    """Track each sample through stereo, mono copy, reorder, playout and ramp.

    One second of playout with a continuous lookahead sample for interpolation.
    Separate zero-drift clocks here isolate data flow from estimator tests.
    """
    s = Stream(1, rate, delay)
    p = Panel(s, "sender", lead_us=0)
    p.command(1, 1, True, False)
    adapter.init_audio(rate, s.delay_frames)
    n = s.block
    stereo = ct.c_int32 * (2 * n)
    mono = ct.c_int16 * n
    fade = rate // 5
    prepared = None
    pending, source, reference = [], [], []
    for i in range(100 + delay // 10):
        tick = (i + 1) * BLOCK_US
        words = stereo(*((j * 2750633 + 1597) % 2**32 - 2**31
                         for j in range(i * 2 * n, (i + 1) * 2 * n)))
        source.append(bytes(words))
        reference.extend(truncate(words[j] + words[j + 1], 131072) for j in range(0, 2*n, 2))
        delayed, copy = stereo(), mono()
        assert adapter.capture_block(words, delayed, copy) == 0
        play = i - delay // 10
        assert bytes(delayed) == (bytes(stereo()) if play < 0 else source[play])
        # Complete the scheduled output at tick. It was prepared in the
        # previous iteration, before the corresponding local block started.
        if play >= 0:
            assert tick - BLOCK_US == s.due(play)
            assert prepared == play
        assert p.renew("sender", 1, tick, tick, True)
        pending.append(s.encode(i, bytes(copy)))
        if len(pending) == 2:
            for packet in reversed(pending):
                assert p.receive("sender", packet, tick)
            pending.clear()
        upcoming = play + 1
        if not 0 <= upcoming < 100:
            continue
        # Zero processing time isolates the exact sample mapping.
        r = p.render(tick, True, n, 0)
        assert r.first == r.base == upcoming * n and r.step == 1
        assert len(r.blocks) == 1
        following = p.queue[upcoming + 1]
        samples = mono.from_buffer_copy(r.blocks[0])
        out = ct.c_int16 * (2 * (n + 1))
        pairs = out()
        if not upcoming:
            assert adapter.panel_block(samples, pairs, 1) == 0
        lookahead = mono.from_buffer_copy(r.blocks[0][2:] + following[:2])
        assert adapter.panel_block(lookahead, pairs, n) == n
        for j in range(n):
            k = r.base + j
            expect = truncate(reference[k] * min(fade, k), fade)
            assert pairs[2*j] == pairs[2*j+1] == expect
        prepared = upcoming
    assert prepared == 99 and p.stats["reordered"] > 0
