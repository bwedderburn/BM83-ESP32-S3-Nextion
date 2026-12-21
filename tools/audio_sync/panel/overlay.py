"""Produce a private sizing overlay from the matching controller-independent panel tree.

No build, device or port operations. Use an independent, disposable copy.
"""
import argparse
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[2] / "firmware/crowpanel-remote"
EDITS = (
    ("static void ui_set_ble(uint32_t now) {", '#include "panel_ui.h"\n\nstatic void ui_set_ble(uint32_t now) {'),
    ("    build_transport_controls(scr);",
     "    speaker_ui::build(g_settings_page);\n    build_transport_controls(scr);"),
    ("    g_batt = battery_poll();", "    speaker_ui::before_poll();\n    g_batt = battery_poll();"),
    ("const bool sleep_due = screen_idle_tick(SCREEN_DIM_AFTER_MS);",
     "const bool speaker_active = speaker_ui::keep_awake();\n"
     "    const bool sleep_due = screen_idle_tick(SCREEN_DIM_AFTER_MS) && !speaker_active;"),
    ("if (screen_idle_tick(SCREEN_DIM_AFTER_MS)) {",
     "if (screen_idle_tick(SCREEN_DIM_AFTER_MS) && !speaker_ui::keep_awake()) {"),
)


def patched_main():
    text = (SOURCE / "src/main.cpp").read_text(encoding="utf-8")
    for old, new in EDITS:
        if text.count(old) != 1:
            raise ValueError(f"expected one match for {old}")
        text = text.replace(old, new)
    return text


def apply(destination):
    root = destination.resolve(strict=True)
    if (root / ".git").exists() or root.parent.name.lower() == "firmware" or root == SOURCE.resolve():
        raise ValueError("refusing a checkout")
    paths = ["src/main.cpp", "src/panel_tx.cpp", "include/panel_speaker.h",
             "include/panel_ui.h", "platformio.ini"]
    for name in paths:
        if (root / name).resolve() != root / name:
            raise ValueError("refusing linked targets")
    main = root / paths[0]
    ini = (root / "platformio.ini").read_text(encoding="utf-8")
    flags = [line.strip() for line in ini.splitlines() if not line.lstrip().startswith(";")]
    if ("-Wl,-u,panel_tx_probe" not in flags or (root / "select_port.py").exists()
            or any("select_port" in line or "monitor_port" in line for line in flags)):
        raise ValueError("expected an offline sizing copy without serial hooks")
    if main.read_bytes() != (SOURCE / paths[0]).read_bytes() or main.stat().st_nlink != 1:
        raise ValueError("expected a fresh independent main.cpp")
    if any((root / name).exists() for name in paths[1:4]):
        raise ValueError("refusing to replace an existing prototype")
    updated = patched_main()
    for name in paths[1:4]:
        with (root / name).open("xb") as dst:
            dst.write((HERE / Path(name).name).read_bytes())
    main.write_text(updated, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("offline_copy", type=Path)
    apply(parser.parse_args().offline_copy)
