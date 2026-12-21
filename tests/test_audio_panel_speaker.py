"""Host checks of the actual panel speaker policy, renderer and TX translation unit."""

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "tests/crowpanel_host"
PANEL = ROOT / "tools/audio_sync/panel"


@pytest.fixture(scope="module")
def speaker_binary(tmp_path_factory):
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler:
        pytest.skip("requires a C++17 compiler")
    tmp = tmp_path_factory.mktemp("panel_speaker")
    exe = tmp / "speaker"
    args = [
        compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-DBATTERY_ADC_PIN=17",
        f"-I{HOST}", f"-I{PANEL}", str(HOST / "panel_speaker.cpp"), str(PANEL / "panel_tx.cpp"),
        "-o", str(exe),
    ]
    subprocess.run(args, cwd=tmp, check=True, timeout=60)  # nosec B603
    return exe


@pytest.mark.parametrize("scenario", ["policy", "gates", "renderer", "lifecycle", "errors"])
def test_panel_speaker(speaker_binary, scenario, tmp_path):
    # Each case gets the same cold start for the real static TX owner.
    subprocess.run([str(speaker_binary), scenario], cwd=tmp_path, check=True, timeout=10)  # nosec B603


def verify_reference(path, rate):
    """Independently check every rendered stereo frame, including the silent gaps."""
    with wave.open(str(path), "rb") as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (rate, 2, 2)
        assert wav.getnframes() == 4 * rate
        data = wav.readframes(4 * rate)
    assert len(data) == 4 * rate * 4
    # Zero-filled expectations cover the four lead-ins and the entire anti-phase segment.
    expected = [0] * (4 * rate)
    length = 3 * rate // 4
    for sec, frequency, divisor in [(0, 660, 20), (1, 880, 20), (2, 660, 10)]:
        start = sec * rate + rate // 4
        for i in range(length):
            edge = min(i, length - 1 - i)
            envelope = min(1.0, edge / (rate // 100))
            value = 4096 * envelope * math.sin(math.tau * ((frequency * i) % rate) / rate)
            # Round input to nearest and truncate the combined mix and gain toward zero.
            magnitude = math.floor(abs(value) + 0.5) // divisor
            expected[start + i] = -magnitude if value < 0 else magnitude
    for index, (left, right) in enumerate(struct.iter_unpack("<hh", data)):
        assert left == right == expected[index], (rate, index, left, right, expected[index])
    assert [max(expected[i:i + rate]) for i in range(0, len(expected), rate)] == [204, 204, 409, 0]


def render_reference(binary, rate, folder):
    """Render to a caller-owned folder, with no playback or audio-device access."""
    raw = folder / f"speaker-{rate}.pcm"
    path = folder / f"panel-speaker-{rate}.wav"
    subprocess.run(  # nosec B603
        [str(binary), "reference", str(rate), str(raw)], cwd=folder, check=True, timeout=10
    )
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(raw.read_bytes())
    verify_reference(path, rate)
    return path


@pytest.mark.parametrize("rate", [44100, 48000])
def test_panel_speaker_reference(speaker_binary, rate, tmp_path):
    render_reference(speaker_binary, rate, tmp_path)
