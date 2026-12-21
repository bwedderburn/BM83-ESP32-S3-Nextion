"""Build the actual gauge and touch/idle logic with temporary host stubs."""
import re
import shutil
import subprocess  # nosec B404 - fixed compiler arguments and local fixture
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
REMOTE = ROOT / "firmware/crowpanel-remote"
STUB = """
#pragma once
#include <algorithm>
#include <stdint.h>
using std::max;
inline uint32_t now_ms;
inline uint32_t millis() { return now_ms; }
inline void delay(uint32_t ms) { now_ms += ms; }
constexpr int INPUT = 1, ROTATION_NORMAL = 0;
inline void pinMode(int,int) {}
inline void analogReadResolution(int) {}
int analogRead(int);
inline int map(int x,int a,int b,int c,int d) { return (x-a)*(d-c)/(b-a)+c; }
struct WireStub { void begin(int,int) {} };
inline WireStub Wire;
struct Point { int x, y; };
inline bool touched;
struct TAMC_GT911 {
    TAMC_GT911(int,int,int,int,int,int) {}
    Point points[1]{};
    bool isTouched = false;
    void read() { isTouched = touched; }
    void begin() {}
    void setRotation(int) {}
};
namespace lgfx { struct LGFX_Device {}; struct Panel_RGB {}; struct Bus_RGB {}; }
struct lv_disp_drv_t {}; struct lv_area_t {}; struct lv_color_t {}; struct lv_indev_drv_t {};
struct lv_indev_data_t { int state; Point point; };
constexpr int LV_INDEV_STATE_REL = 0, LV_INDEV_STATE_PR = 1;
"""


@pytest.fixture(scope="module")
def power_binary(tmp_path_factory):
    cxx = shutil.which("g++") or shutil.which("clang++")
    if not cxx:
        pytest.skip("requires C++17")
    tmp = tmp_path_factory.mktemp("panel_power")
    (tmp / "Arduino.h").write_text(STUB, encoding="ascii")
    rgb = "lgfx/v1/platforms/esp32s3/"
    for name in ("Wire.h", "TAMC_GT911.h", "lvgl.h", "LovyanGFX.hpp", rgb + "Panel_RGB.hpp", rgb + "Bus_RGB.hpp"):
        path = tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#include <Arduino.h>\n', encoding="ascii")
    ini = (REMOTE / "platformio.ini").read_text(encoding="utf-8")
    flags = re.findall(r"^\s*(-DBATTERY_(?:ADC_PIN|DIVIDER_RATIO)=[\d.f]+)", ini, re.M)
    assert flags == ["-DBATTERY_ADC_PIN=17", "-DBATTERY_DIVIDER_RATIO=2.485f"]
    out = tmp / "power_test"
    cmd = [cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter", *flags,
           f"-I{tmp}", f"-I{REMOTE / 'include'}", f"-I{ROOT / 'tools/audio_sync/panel'}",
           str(ROOT / "tests/crowpanel_host/panel_power.cpp"), str(REMOTE / "src/battery.cpp"),
           str(REMOTE / "src/touch_panel.cpp"), "-o", str(out)]
    run = subprocess.run(cmd, capture_output=True, text=True)  # nosec B603
    assert run.returncode == 0, run.stderr
    return out


@pytest.mark.parametrize("case", ["unguarded", "guarded", "plug", "trend", "invalid", "idle",
                                  "masked_unplug", "gradual_sag", "opposing_hints", "ages_usb", "ages_battery",
                                  "after_off"])
def test_power(power_binary, case):
    # Driver state is static. A fresh process per case preserves the real boot state.
    run = subprocess.run([str(power_binary), case], capture_output=True, text=True)  # nosec B603
    assert run.returncode == 0, run.stdout + run.stderr
