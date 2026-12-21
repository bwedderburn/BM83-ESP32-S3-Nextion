"""Join the Phase 2 queue, controller and interpolator to the Phase 4 output."""
import ctypes as ct
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.audio_sync.model import BLOCK_US, Panel, Stream
from tools.audio_sync.panel import overlay


ROOT = Path(__file__).resolve().parents[1]


def test_private_overlay(tmp_path):
    root = tmp_path / "candidate"
    (root / "include").mkdir(parents=True)
    (root / "src").mkdir()
    src = overlay.SOURCE / "src/main.cpp"
    dest = root / "src/main.cpp"
    original = src.read_bytes()
    dest.write_bytes(original)
    config = root / "platformio.ini"
    config.write_text("-Wl,-u,panel_tx_probe\nmonitor_port = X\n")
    with pytest.raises(ValueError):
        overlay.apply(root)
    assert dest.read_bytes() == original
    config.write_text("-Wl,-u,panel_tx_probe\n")
    (root / "select_port.py").touch()
    with pytest.raises(ValueError):
        overlay.apply(root)
    (root / "select_port.py").unlink()
    dest.write_bytes(original + b"// drift")
    with pytest.raises(ValueError):
        overlay.apply(root)
    dest.write_bytes(original)
    overlay.apply(root)
    assert src.read_bytes() == original
    main = dest.read_text(encoding="utf-8")
    assert main.count("speaker_ui::keep_awake()") == 2
    assert main.index("speaker_ui::before_poll()") < main.index("g_batt = battery_poll()")
    assert main.count("speaker_ui::build(g_settings_page)") == 1
    assert "panel_tx_probe" not in main
    for name in ("include/panel_speaker.h", "include/panel_ui.h", "src/panel_tx.cpp"):
        assert (root / name).read_bytes() == (overlay.HERE / Path(name).name).read_bytes()
    with pytest.raises(ValueError):
        overlay.apply(root)


@pytest.fixture(scope="module")
def extension(tmp_path_factory):
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler or not sys.platform.startswith("linux") or sys.byteorder != "little":
        pytest.skip("requires little-endian Linux and a C++17 compiler")
    lib = tmp_path_factory.mktemp("extension") / "witness.so"
    subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O2",
                    "-shared", "-fPIC", "-I" + str(overlay.HERE),
                    str(ROOT / "tests/crowpanel_host/extension.cpp"), "-o", str(lib)],
                   check=True, timeout=60)  # nosec B603
    obj = ct.CDLL(str(lib))
    u32 = ct.c_uint32
    mono, stereo = ct.POINTER(ct.c_int16), ct.POINTER(ct.c_int32)
    obj.init_audio.argtypes = [u32, u32]
    obj.init_audio.restype = None
    obj.capture_block.argtypes = [stereo, stereo, mono]
    obj.output_block.argtypes = [ct.c_uint64, u32, u32, u32, mono, mono, ct.c_bool]
    return obj


@pytest.mark.parametrize("rate", (44100, 48000))
def test_dropped_blocks_preserve_main_and_restart_extension(extension, rate):
    stream = Stream((1 << 44) + rate, rate, 120)
    p = Panel(stream, "trusted")
    assert p.command(stream.session, 1, True, False)
    n = stream.block
    extension.init_audio(rate, stream.delay_frames)
    stereo, mono = ct.c_int32 * (2*n), ct.c_int16 * n
    raw, mixes, pending = [], [], []
    lost = {30, 70, 71, 72}
    completed = []
    ramp = 0
    for i in range(112):
        tick = (i + 1) * BLOCK_US
        # A different waveform on each channel. No loss in the main branch.
        data = stereo(*((((j * 3917) % 65536) - 32768) * 65536
                        for j in range(2*i*n, 2*(i+1)*n)))
        delayed, copy = stereo(), mono()
        assert extension.capture_block(data, delayed, copy) == 0
        raw.append(bytes(data))
        mixes.append([int((data[j] + data[j+1]) / 131072) for j in range(0, 2*n, 2)])
        assert bytes(delayed) == (bytes(stereo()) if i < 12 else raw[i-12])
        assert p.renew("trusted", stream.session, tick, tick, True)
        if i not in lost:
            pending.append(stream.encode(i, bytes(copy)))
        if i % 2:
            for packet in reversed(pending):
                assert p.receive("trusted", packet, tick)
            pending.clear()
        seq = i - 10
        if seq < 0 or seq >= 100:
            continue
        # Schedule the next 10 ms from within the current output period.
        now = tick + BLOCK_US - p.lead_us
        assert stream.due(seq) == now + p.lead_us
        r = p.render(now, True, n, 0)
        head = stream.session, rate, now // 1000, tick // 1000
        if seq in lost:
            assert r is None
            assert extension.output_block(*head, None, None, False) == 0
            ramp = 0
            continue
        assert r and r.base == r.first == seq*n and r.step == 1 and len(r.blocks) == 1
        assert (r.gain_end == 0) == (seq + 1 in lost)
        src, out = mono.from_buffer_copy(r.blocks[0]), (ct.c_int16 * (2*n))()
        assert extension.output_block(*head, src, out, r.gain_end == 0) == n
        for j, sample in enumerate(mixes[seq]):
            expected = int(sample * min(ramp, rate // 5) / (2*rate))
            if r.gain_end == 0:
                expected = int(expected * (n-1-j) / (n-1))
            assert out[2*j] == out[2*j+1] == expected
            ramp += 1
        completed.append(seq)
    assert completed == sorted(set(range(100)) - lost)
    assert p.stats["starts"] == 3 and p.stats["reordered"] > 0
