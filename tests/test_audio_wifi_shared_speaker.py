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
    assert 'usb = button(pane, "USB-C connected / Speaker"' in ui
    assert "keep USB-C connected. Battery may stay fitted." in ui
    assert "power.confirm_usb_power();\n        invalidate();" in ui
    assert "if (b == cell && stopped && !fault && power.can_select_cell())" in ui
    assert "power.confirm_cell();\n        invalidate();\n        battery_init(nullptr);" in ui
    assert "g_batt = {-1, -1, Supply::Unknown, false};" in ui
    assert main.count('lv_label_set_text(g_batt_text, "Unavailable")') == 2
    assert "static bool requested = false" in ui and ui.count("requested = true;") == 1
    assert "if (b == listen && power.listening_allowed() && stopped && adc_owned() && !fault)" in ui
    assert "const bool online = permit && requested" in ui
    assert "const bool permit = power.listening_allowed();" in ui
    assert "b.charging = false;" in ui and "b.supply = Supply::Unknown;" in ui
    assert 'lv_label_set_text(g_batt_text, "--%")' not in main
    assert "invalidate();\n        offer();" in ui
    with pytest.raises(ValueError):
        stage.stage(out, key)


def test_display_comparison_only_changes_the_staged_pixel_clock(tmp_path):
    key = tmp_path / "pair.key"
    key.write_text(secrets.token_hex(32))
    stock = stage.overlay.SOURCE / "src/display_init.cpp"
    original = stock.read_bytes()
    baseline, trial = tmp_path / "baseline", tmp_path / "trial"
    stage.stage(baseline, key)
    subprocess.run([sys.executable, "-B", str(stage.HERE / "stage.py"), str(trial),
                    "--key-file", str(key), "--display-12mhz"], check=True, timeout=30)
    files = {f.relative_to(baseline) for f in baseline.rglob("*") if f.is_file()}
    assert files == {f.relative_to(trial) for f in trial.rglob("*") if f.is_file()}
    assert stock.read_bytes() == (baseline / "src/display_init.cpp").read_bytes() == original
    assert original.count(b"cfg.freq_write  = 15000000;") == 1
    for path in files:
        expected = (baseline / path).read_bytes()
        if path.as_posix() == "src/display_init.cpp":
            expected = expected.replace(b"cfg.freq_write  = 15000000;", b"cfg.freq_write  = 12000000;")
        assert (trial / path).read_bytes() == expected, path


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("g++"), reason="Linux g++ host test")
def test_shared_speaker_dsp_and_adc(tmp_path):
    source = stage.HERE.parents[1] / "tests/test_shared_speaker.cpp"
    exe = tmp_path / "shared"
    subprocess.run(["g++", "-std=c++11", "-Wall", "-Wextra", "-Werror", "-O2",
                    str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True, timeout=10)
