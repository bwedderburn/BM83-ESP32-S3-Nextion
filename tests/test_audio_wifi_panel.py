"""Offline overlay invariants and portable DSP tests. No firmware upload."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tools.audio_sync.wifi.panel import overlay


@pytest.mark.parametrize("compile_only", (False, True))
def test_output_locked_and_stock_controls_kept(tmp_path, compile_only):
    out = tmp_path / "panel"
    overlay.apply(out, compile_test_only=compile_only)
    ini = (out / "platformio.ini").read_text()
    assert "BWA_VERIFIED_V3_R4_GPIO38" not in ini
    assert ("BWA_COMPILE_TEST_ONLY=1" in ini) == compile_only
    assert (out / "include/bwa_key.h").exists() == compile_only
    assert (out / "include/transport.h").exists() == compile_only
    assert "-DBATTERY_ADC_PIN=17" in ini and "pre:build_only.py" in ini
    assert "select_port" not in ini and "upload_port" not in ini
    assert "COMMAND_LINE_TARGETS" in (out / "build_only.py").read_text()
    assert "BWA_VERIFIED_V3_R4_GPIO38 == 1 && !BWA_COMPILE_TEST_ONLY" in (
        out / "include/audio_ui.h").read_text()
    main = (out / "src/main.cpp").read_text(encoding="utf8")
    assert main.count("build_transport_controls(scr);") == 1
    assert "battery_poll();" in main and "bwa_ui::battery(" in main
    assert "bwa_ui::prepare_sleep() && artwork_prepare_sleep()" in main
    assert "bwa_ui::hold_awake()" in main
    assert ("StepIgnore::Both" in (out / "src/battery.cpp").read_text(encoding="utf8")) == compile_only
    for stock in (overlay.SOURCE / "src").rglob("*"):
        if stock.is_file() and stock.name not in ("main.cpp", "network_setup.cpp", "battery.cpp"):
            assert (out / stock.relative_to(overlay.SOURCE)).read_bytes() == stock.read_bytes()
    audio = (out / "src/audio.cpp").read_text(encoding="utf8")
    assert "BATTERY_ADC_PIN == 17" in audio and "GPIO_NUM_17" not in audio
    assert "Data = GPIO_NUM_38" in audio and "mck_io_num = I2S_PIN_NO_CHANGE" in audio
    with pytest.raises(ValueError):
        overlay.apply(out)


def test_reject_ambiguous_or_unsafe_staging(tmp_path):
    out = tmp_path / "panel"
    key = tmp_path / "private.key"
    key.write_text("0" * 64)
    for options in ({"attest": True}, {"key_file": key},
                    {"attest": True, "key_file": key},
                    {"compile_test_only": True, "attest": True, "key_file": key}):
        with pytest.raises(ValueError):
            overlay.apply(out, **options)
        assert not out.exists()
    with pytest.raises(ValueError):
        overlay.external(overlay.SOURCE / "inside")
    with pytest.raises(ValueError):
        overlay.replace("twice twice", "twice", "once")


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("g++"), reason="Linux g++ host test")
def test_portable_playout(tmp_path):
    source = Path(overlay.HERE).parent / "tests/test_playout.cpp"
    exe = tmp_path / "playout"
    subprocess.run(["g++", "-std=c++11", "-Wall", "-Wextra", "-Werror", "-O2",
                    str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True, timeout=45)
