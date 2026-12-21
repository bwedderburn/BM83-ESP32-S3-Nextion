"""Create an independent, build-only CrowPanel source tree outside any checkout.

Default is locked. --compile-test-only links the worker with a disposable key
and a false hardware gate. No hardware access, uploads, network or Git calls.
"""
import argparse
import re
import secrets
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[3] / "firmware/crowpanel-remote"
EDITS = (
    ("static void ui_set_ble(uint32_t now) {", '#include "audio_ui.h"\n\nstatic void ui_set_ble(uint32_t now) {'),
    ("    build_transport_controls(scr);", "    bwa_ui::build(g_settings_page);\n    build_transport_controls(scr);"),
    ("    network_setup_tick();", "    network_setup_tick();\n    bwa_ui::tick();"),
    ("    g_batt = battery_poll();", "    g_batt = battery_poll();\n    bwa_ui::battery(g_batt.percent, g_batt.volts);"),
    ("const bool sleep_due = screen_idle_tick(SCREEN_DIM_AFTER_MS);",
     "const bool sleep_due = screen_idle_tick(SCREEN_DIM_AFTER_MS) && !bwa_ui::hold_awake();"),
    ("if (screen_idle_tick(SCREEN_DIM_AFTER_MS)) {",
     "if (screen_idle_tick(SCREEN_DIM_AFTER_MS) && !bwa_ui::hold_awake()) {"),
    ("if (artwork_prepare_sleep() && network_setup_prepare_sleep()) {",
     "if (bwa_ui::prepare_sleep() && artwork_prepare_sleep() && network_setup_prepare_sleep()) {"),
)
READY = """
// LVGL thread only. Exclude uncommitted, paused and trial connections.
bool network_setup_audio_ready(uint32_t &generation) {
    if (!g_started || g_suspended || g_scanning || g_retry_pending || g_export_open ||
        g_export_secret_tx || g_export_release_pending || g_completion_pending ||
        network_setup_serial_busy() || !committed_target_connected(millis())) return false;
    generation = g_ip_generation.load(std::memory_order_relaxed);
    return true;
}
"""
LOAD_EDITS = (
    ("{ None, Rise, Fall };", "{ None, Rise, Fall, Both };"),
    ("g_step_ignore = load_increased ? StepIgnore::Fall : StepIgnore::Rise;",
     "const StepIgnore hint = load_increased ? StepIgnore::Fall : StepIgnore::Rise;\n"
     "    if (g_step_ignore == StepIgnore::None) g_step_ignore = hint;\n"
     "    else if (g_step_ignore != hint) g_step_ignore = StepIgnore::Both;"),
    ("if (step >= STEP_DV_V && ignore != StepIgnore::Rise) {",
     "if (ignore == StepIgnore::Both) {\n"
     "            // Opposite load changes cannot distinguish USB from battery.\n"
     "            if (step >= STEP_DV_V || step <= -STEP_DV_V) set_supply(Supply::Unknown, \"mixed-load\", step);\n"
     "        } else if (step >= STEP_DV_V && ignore != StepIgnore::Rise) {"),
)
BUILD_ONLY = """from SCons.Script import COMMAND_LINE_TARGETS
if COMMAND_LINE_TARGETS:
    raise RuntimeError("Build-only audio overlay. No additional targets.")
"""


def external(path, *, secret=True):
    path = path.resolve()
    if path.is_relative_to(HERE.parents[3]):
        raise ValueError("Keep overlay and pairing material outside the project")
    if secret and any((p / ".git").exists() for p in (path, *path.parents)):
        raise ValueError("Keep private keys and paired builds outside Git")
    return path


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"unexpected source around {old}")
    return text.replace(old, new)


def pairing(compile_test_only, attest, key_file):
    if attest != (key_file is not None) or (compile_test_only and attest):
        raise ValueError("Attestation and a key file are required together and exclude compile tests")
    key = None
    flags = ""
    if compile_test_only:
        key = secrets.token_bytes(32)
        flags = "    -DBWA_COMPILE_TEST_ONLY=1\n"
    elif attest:
        key_path = external(key_file)
        if not key_path.is_file() or key_path.stat().st_size not in (64, 65, 66):
            raise ValueError("Expected a private 64-hex-digit key")
        raw = key_path.read_bytes()
        if not re.fullmatch(rb"[A-Fa-f0-9]{64}(?:\r?\n)?", raw):
            raise ValueError("Expected a private 64-hex-digit key")
        key = bytes.fromhex(raw.decode("ascii"))
        if not any(key):
            raise ValueError("Invalid key")
        flags = "    -DBWA_VERIFIED_V3_R4_GPIO38=1\n"

    return key, flags


def stock(flags):
    ini = (SOURCE / "platformio.ini").read_text(encoding="utf8")
    # Omit the stock upload instructions and port enumeration hook entirely.
    ini = ini[ini.index("[env:crowpanel_esp32s3_7in]"):]
    ini = (ini[:ini.index("; Resolve the CrowPanel")] + "extra_scripts = pre:build_only.py\n\n"
           + ini[ini.index("build_flags ="):])
    ini = replace(ini, "build_flags =\n", "build_flags =\n" + flags)
    if "-DBATTERY_ADC_PIN=17" not in ini or "select_port" in ini or "monitor_port" in ini:
        raise ValueError("Unexpected panel configuration")
    files = {"platformio.ini": ini.encode(), "build_only.py": BUILD_ONLY.encode(), ".gitignore": b"*\n"}
    for folder in ("src", "include", "lib", "fonts"):
        for path in (SOURCE / folder).rglob("*"):
            if path.resolve() != path:
                raise ValueError("Unexpected link in panel source")
            if path.is_file():
                files[path.relative_to(SOURCE).as_posix()] = path.read_bytes()
    main = files["src/main.cpp"].decode().replace("\r\n", "\n")
    for old, new in EDITS:
        main = replace(main, old, new)
    files["src/main.cpp"] = main.encode()
    files["src/network_setup.cpp"] += READY.encode()
    if flags:
        battery = files["src/battery.cpp"].decode().replace("\r\n", "\n")
        for old, new in LOAD_EDITS:
            battery = replace(battery, old, new)
        files["src/battery.cpp"] = battery.encode()
    return files


def apply(destination, *, compile_test_only=False, attest=False, key_file=None):
    out = external(destination, secret=attest)
    if out.exists():
        raise ValueError("Choose a fresh private output path")
    key, flags = pairing(compile_test_only, attest, key_file)
    files = stock(flags)
    if "include/bwa_key.h" in files:
        raise ValueError("Unexpected existing key")
    names = ["audio.h", "audio_ui.h", "audio.cpp"]
    if key is not None:
        names += ["playout.h", "protocol.h", "transport.h"]
        data = ", ".join("0x%02x" % b for b in key)
        files["include/bwa_key.h"] = ("#pragma once\n#include <stdint.h>\n"
                                      "static constexpr uint8_t bwa_key[32] = {" + data + "};\n").encode()
    for name in names:
        target = ("src/" if name.endswith(".cpp") else "include/") + name
        if target in files:
            raise ValueError("Unexpected overlay collision")
        files[target] = (HERE / name).read_bytes()
    out.mkdir(mode=0o700)
    for name, data in files.items():
        dest = out / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as fp:
            fp.write(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--compile-test-only", action="store_true")
    group.add_argument("--attest-v3-r4-isolated-gpio38", action="store_true")
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    apply(args.directory, compile_test_only=args.compile_test_only,
          attest=args.attest_v3_r4_isolated_gpio38, key_file=args.key_file)
