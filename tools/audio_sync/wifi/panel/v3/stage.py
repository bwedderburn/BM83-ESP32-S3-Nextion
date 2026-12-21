"""Build-only V3 stock speaker variant for the existing shared GPIO17 divider.

This is separate from the isolated GPIO38 prototype. No port selection, device
access, automatic uploads or provisioning. Keep the key and output private.
"""
import argparse
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
if __package__:
    from .. import overlay
else:
    sys.path.insert(0, str(HERE.parent))
    import overlay


def stage(directory, key_file, *, display_12mhz=False):
    out = overlay.external(directory)
    key_path = overlay.external(key_file)
    if out.exists() or key_path.stat().st_size not in (64, 65, 66):
        raise ValueError("Expected a fresh destination and an existing pairing key")
    raw = key_path.read_bytes()
    if not re.fullmatch(rb"[a-fA-F0-9]{64}(?:\r?\n)?", raw):
        raise ValueError("Expected a private hex pairing key")
    key = bytes.fromhex(raw.decode("ascii"))
    if not any(key):
        raise ValueError("Invalid pairing key")
    files = overlay.stock("    -DBWA_V3_SHARED=1\n")
    replace = overlay.replace
    if display_12mhz:
        # B9 is a one-variable display experiment. Leave B8 and stock alone.
        display = "src/display_init.cpp"
        files[display] = replace(files[display].decode("utf8"),
                                 "cfg.freq_write  = 15000000;",
                                 "cfg.freq_write  = 12000000;").encode("utf8")
    # Keep the paired app inside the original sector envelope. The app's
    # rlog heartbeats and transport diagnostics use their own log path.
    files["platformio.ini"] = replace(files["platformio.ini"].decode(),
                                      "-DCORE_DEBUG_LEVEL=3", "-DCORE_DEBUG_LEVEL=0").encode()
    main = files["src/main.cpp"].decode()
    main = replace(main,
                   "    g_batt = battery_poll();\n    bwa_ui::battery(g_batt.percent, g_batt.volts);\n"
                   "    ui_set_battery(g_batt);\n    apply_power_mode(g_batt.supply);",
                   "    bwa_ui::poll();")
    main = replace(main, "        lv_label_set_text(g_batt_text, \"--%\");",
                   '        lv_label_set_text(g_batt_text, "Unavailable");')
    main = replace(main, "                        screen_light_sleep();",
                   "                        bwa_ui::invalidate();\n                        screen_light_sleep();")
    # Even a plausible voltage cannot prove a battery is attached.
    main = replace(main, "    battery_init(rlog);", "    // Defer ADC init until battery confirmation.")
    main = replace(main, '    lv_label_set_text(g_batt_text, "--%");\n    lv_obj_set_style_text_color',
                   '    lv_label_set_text(g_batt_text, "Unavailable");\n    lv_obj_set_style_text_color')
    main = replace(main, "[power] on battery:", "[power] battery policy:")
    main = replace(main, "[power] on USB:", "[power] USB policy:")
    main = replace(main, "    // Start on USB timings: battery timings need a plug/unplug step as\n"
                   '    // evidence (battery.cpp), because a wrongly "on battery" remote would\n'
                   "    // light-sleep behind the BOOT button.\n    screen_set_battery_mode(false);",
                   "    // Use the shorter timeouts until explicit USB-C power confirmation.\n"
                   "    screen_set_battery_mode(true);")
    main = replace(main, '    rlog("[power] USB timings until a plug/unplug step shows the supply "\n'
                   '         "(dim after %lus, light sleep %s)",\n'
                   '         (unsigned long)(SCREEN_DIM_AFTER_MS / 1000),\n'
                   '         SCREEN_SLEEP_AFTER_MS > 0 ? "enabled" : "off");',
                   '    rlog("[power] supply unknown, conservative sleep policy");')
    files["src/main.cpp"] = main.encode()
    battery = files["src/battery.cpp"].decode()
    battery = replace(battery, "constexpr float PLAUSIBLE_MAX_V = 4.50f;",
                      "constexpr float PLAUSIBLE_MAX_V = 4.22f;")
    battery = replace(battery, "    uint32_t sum = 0;",
                      """    // Reject an unstable middle half, including a saturated ADC.
    if (samples[ADC_SAMPLE_COUNT - ADC_TRIM_PER_SIDE - 1] -
        samples[ADC_TRIM_PER_SIDE] > 40) return -1.0f;
    uint32_t sum = 0;""")
    battery = replace(battery, "    if (v < PLAUSIBLE_MIN_V || v > PLAUSIBLE_MAX_V) {",
                      "    if (!(v >= PLAUSIBLE_MIN_V && v <= PLAUSIBLE_MAX_V)) {\n"
                      "        g_soc_tracked = -1.0f;")
    battery += """
// UI owner only. Invalidate the entire estimator across use of the ADC pad by I2S.
void battery_forget() {
    g_last_v = g_soc_tracked = -1.0f;
    g_last_poll_ms = 0;
    g_at_float = false;
    g_step_ignore = StepIgnore::None;
    g_supply = Supply::Unknown;
    trend_reset();
}
"""
    battery += (HERE / "recovery.inc").read_text(encoding="utf8")
    files["src/battery.cpp"] = battery.encode()
    files["include/battery.h"] += b"\nvoid battery_forget();\nbool battery_check_loading();\n"
    if "include/bwa_key.h" in files:
        raise ValueError("Unexpected existing key")
    files["include/bwa_key.h"] = (
        "#pragma once\n#include <stdint.h>\nstatic constexpr uint8_t bwa_key[32] = {" +
        ", ".join(f"0x{b:02x}" for b in key) + "};\n").encode()
    for name in ["protocol.h", "transport.h", "playout.h"]:
        files["include/" + name] = (HERE.parent / name).read_bytes()
    for name in ["audio.cpp", "audio.h", "audio_ui.h", "power_guard.h"]:
        target = ("src/" if name.endswith(".cpp") else "include/") + name
        if target in files:
            raise ValueError("Unexpected overlay collision")
        files[target] = (HERE / name).read_bytes()
    out.mkdir(mode=0o700)
    for name, data in files.items():
        dest = out / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--key-file", required=True, type=Path)
    parser.add_argument("--display-12mhz", action="store_true",
                        help="Stage the B9 display experiment (default B8 uses 15 MHz)")
    opts = parser.parse_args()
    stage(opts.directory, opts.key_file, display_12mhz=opts.display_12mhz)
