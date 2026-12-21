"""The stock and GPIO38 overlays must stay separate from this V3 opt-in."""
import secrets
import shutil
import subprocess
import sys

import pytest
from tools.audio_sync.wifi.panel.v3 import stage


def test_v3_staging(tmp_path):
    out = tmp_path / "stage"
    key = tmp_path / "test.key"
    for raw in ("", "0" * 64, "x" * 64):
        key.write_text(raw)
        with pytest.raises(ValueError):
            stage.stage(out, key)
    assert not out.exists()
    key.write_text(secrets.token_hex(32))
    stage.stage(out, key)
    ini = (out / "platformio.ini").read_text()
    assert "BWA_V3_SHARED=1" in ini and "BWA_VERIFIED_V3_R4_GPIO38" not in ini
    assert "upload_port" not in ini and "pre:build_only.py" in ini
    assert "-DBATTERY_ADC_PIN=17" in ini and "-DCORE_DEBUG_LEVEL=0" in ini
    main = (out / "src/main.cpp").read_text(encoding="utf8")
    assert "battery_poll()" not in main
    assert main.count("bwa_ui::poll();") == 1
    assert "bwa_ui::prepare_sleep() && artwork_prepare_sleep()" in main
    assert "bwa_ui::invalidate();" in main
    for f in ("artwork.cpp", "touch_panel.cpp", "display_init.cpp", "espnow_link.cpp"):
        assert (out / "src" / f).read_bytes() == (stage.overlay.SOURCE / "src" / f).read_bytes()
    ui = (out / "include/audio_ui.h").read_text(encoding="utf8")
    assert "cb_click" not in ui and "BT_" not in ui
    assert "if (!power.monitoring() || !adc_owned()) return;" in ui
    assert "battery_init(" not in main and ui.count("battery_init(nullptr)") == 1
    assert "const bool online = permit && requested" in ui
    assert "const bool permit = power.listening_allowed();" in ui
    assert "b.charging = false;" in ui and "b.supply = Supply::Unknown;" in ui
    assert 'lv_label_set_text(g_batt_text, "--%")' not in main
    assert "invalidate();\n        offer();" in ui
    with pytest.raises(ValueError):
        stage.stage(out, key)


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("g++"), reason="Linux g++ host test")
def test_shared_speaker_dsp_and_adc(tmp_path):
    source = stage.HERE.parents[1] / "tests/test_shared_speaker.cpp"
    exe = tmp_path / "shared"
    subprocess.run(["g++", "-std=c++11", "-Wall", "-Wextra", "-Werror", "-O2",
                    str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True, timeout=10)
