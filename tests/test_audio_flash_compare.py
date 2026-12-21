"""Synthetic flash comparisons only. No hardware or transport."""
import hashlib
import json
import struct

import pytest

from tools.audio_sync import flash_compare as fc


def image(role, marker=1, boot=False):
    data = bytearray(24)
    data[0], data[1], data[3], data[12], data[23] = 0xE9, 1, 0x3F if role == "controller" else 0x2F, 9, 1
    segment = bytearray(256)
    if not boot:
        segment[:4] = bytes.fromhex("3254cdab")
    segment[48:80] = fc.BOARDS[role][3].ljust(32, b"\0")
    segment[-1] = marker
    data += struct.pack("<II", 0x3C000020, len(segment)) + segment
    checksum = 0xEF
    for item in segment:
        checksum ^= item
    data += bytes(15 - len(data) % 16) + bytes([checksum])
    return bytes(data) + hashlib.sha256(data).digest()


def changed(data, pos):
    out = bytearray(data)
    out[pos] ^= 1
    return bytes(out)


def fixture(role):
    size, _, layout, _ = fc.BOARDS[role]
    table = fc.table_bytes(layout)
    boot = image(role, boot=True)
    original = image(role)
    before = bytearray(b"\xff" * size)
    before[:len(boot)] = boot
    before[0x8000:0x8C00] = table
    before[0x9000:0xA000] = b"N" * 4096
    if role == "panel":
        before[0xE000:0x10000] = fc.PANEL_OTA
    before[0x10000:0x10000 + len(original)] = original
    before[0x10300] = 23
    before[0x12000] = 42
    candidate = image(role, 2)
    after = bytes(before[:0x10000]) + candidate.ljust(4096, b"\xff") + bytes(before[0x11000:])
    return bytes(before), candidate, table, boot, after


@pytest.mark.parametrize("role", ["controller", "panel"])
def test_compare_separates_inputs_and_results(role):
    before, app, table, boot, after = fixture(role)
    report = fc.compare(role, before, app, table, boot)
    assert report["status"] == "INPUTS_COMPARED" and report["supplied_result_sha256"] is None
    assert not report["same_app"] and report["captured_tail_non_ff"] == 2
    assert report["preserved_from"] == 0x11000 and report["candidate_app_bytes"] == len(app)
    result = fc.compare(role, before, app, table, boot, after)
    assert result["status"] == "RESULT_BYTES_MATCH"
    assert not result["physical_acceptance"] and not result["release_authorized"]
    assert result["supplied_result_sha256"] == fc.sha256(after)
    assert fc.compare(role, before, image(role), table, boot)["same_app"]


@pytest.mark.parametrize("role", ["controller", "panel"])
@pytest.mark.parametrize("offset", [0, 0x7FFF, 0x8000, 0x8FFF, 0x9000, 0xF000, 0x10001, 0x10300, 0x11000, 0x12000, -1])
def test_any_changed_region_blocks(role, offset):
    before, app, table, boot, after = fixture(role)
    with pytest.raises(ValueError):
        fc.compare(role, before, app, table, boot, changed(after, offset))


@pytest.mark.parametrize("index,offset", [(0, 0xE000), (0, 0x8FFF), (0, 0x10050), (1, 0), (1, 3),
                                          (1, 12), (1, 23), (1, 28), (1, 80), (1, 300),
                                          (1, -33), (1, -1), (2, 56), (3, 20)])
def test_guarded_inputs(index, offset):
    inputs = list(fixture("panel"))
    inputs[index] = changed(inputs[index], offset)
    with pytest.raises(ValueError):
        fc.compare("panel", *inputs)


@pytest.mark.parametrize("index", range(5))
def test_incomplete_evidence(index):
    inputs = list(fixture("controller"))
    inputs[index] = inputs[index][:-1]
    with pytest.raises(ValueError):
        fc.compare("controller", *inputs)


def test_consistent_but_unreviewed_map_and_erased_enrollment():
    before, app, table, boot, _ = fixture("panel")
    layout = list(fc.PANEL_LAYOUT)
    layout[-1] = ("coredump", 1, 3, 0x3F1000, 0xF000)
    wrong = fc.table_bytes(layout)
    with pytest.raises(ValueError, match="layout"):
        fc.compare("panel", before[:0x8000] + wrong + before[0x8C00:], app, wrong, boot)
    with pytest.raises(ValueError, match="blank NVS"):
        fc.compare("panel", before[:0x9000] + b"\xff" * 0x5000 + before[0xE000:], app, table, boot)
    with pytest.raises(ValueError, match="OTA"):
        fc.compare("panel", before[:0xE000] + b"\xff" * 0x2000 + before[0x10000:], app, table, boot)
    with pytest.raises(ValueError, match="standalone"):
        fc.compare("panel", before, app + b"\xff", table, boot)


def test_local_cli_needs_distinct_matching_inputs_and_pins(tmp_path, capsys):
    before, app, table, boot, after = fixture("panel")
    files = {}
    for name, data in dict(a=before, b=before, x=app, y=app, table=table, boot=boot, result=after).items():
        files[name] = str(tmp_path / name)
        (tmp_path / name).write_bytes(data)
    original = ["panel", "--before", files["a"], files["b"], "--before-sha256", fc.sha256(before),
                "--apps", files["x"], files["y"], "--app-sha256", fc.sha256(app),
                "--table", files["table"], "--boot", files["boot"]]
    assert fc.main(original) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "INPUTS_COMPARED"
    assert fc.main(original + ["--after", files["result"]]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "RESULT_BYTES_MATCH"
    for key, value in [(3, files["a"]), (5, "0" * 64), (8, files["x"]), (10, "0" * 64), (12, str(tmp_path))]:
        argv = original.copy()
        argv[key] = value
        assert fc.main(argv) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "BLOCKED"
    assert fc.main(original[:-2] + ["--captured-boot-sha256", fc.sha256(boot)]) == 0
    assert json.loads(capsys.readouterr().out)["boot_reference"] == "preserved_digest"
    assert fc.main(original[:-2] + ["--captured-boot-sha256", "0" * 64]) == 2
    assert "preserved bootloader pin" in capsys.readouterr().out
    (tmp_path / "y").write_bytes(image("panel", 3))
    assert fc.main(original) == 2
    assert "build mismatch" in capsys.readouterr().out
