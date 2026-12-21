"""Read-only comparison of saved, unencrypted ESP32-S3 flash and two local builds.

No transport, image output, programming, live identity check or release decision.
Use private local files. See RELEASE.md for provenance and model assumptions.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from tools.update_circuitpython_runtime import (
    APP_OFFSET, APP_SIZE, FLASH_SIZE, PARTITIONS, TABLE_OFFSET, require, sha256,
    validate_app_image, validate_ota_metadata,
)


SECTOR = 4096
PANEL_LAYOUT = [
    ("nvs", 1, 2, 0x9000, 0x5000),
    ("otadata", 1, 0, 0xE000, 0x2000),
    ("app0", 0, 16, APP_OFFSET, 0x300000),
    ("spiffs", 1, 130, 0x310000, 0xE0000),
    ("coredump", 1, 3, 0x3F0000, 0x10000),
]
# The reviewed single-app panel uses Arduino boot_app0.bin. Its second
# sector differs from the two-slot controller's supported OTA records.
PANEL_OTA = (b"\x01\x00\x00\x00" + b"\xff" * 24 + bytes.fromhex("9a984347")).ljust(SECTOR, b"\xff")
PANEL_OTA += bytes(4).ljust(SECTOR, b"\xff")
BOARDS = {
    "controller": (FLASH_SIZE, APP_SIZE, PARTITIONS, b"circuitpython"),
    "panel": (0x400000, 0x300000, PANEL_LAYOUT, b"arduino-lib-builder"),
}


def table_bytes(layout):
    """Reconstruct the exact reviewed binary layout, including flags and padding."""
    rows = b"".join(struct.pack("<HBBII16sI", 0x50AA, kind, sub, offset, size, name.encode(), 0)
                    for name, kind, sub, offset, size in layout)
    footer = b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(rows, usedforsecurity=False).digest()
    return (rows + footer).ljust(0xC00, b"\xff")


def payload_end(data, app):
    """Check segments and locate the end of an image within a larger saved region."""
    pos = 24
    checksum = 0xEF
    for index in range(data[1]):
        require(pos + 8 <= len(data), "segment header")
        length = struct.unpack_from("<I", data, pos + 4)[0]
        pos += 8
        require(0 < length <= len(data) - pos, "segment size")
        if app and not index:
            require(length >= 256, "short descriptor")
        for value in data[pos:pos + length]:
            checksum ^= value
        pos += length
    end = (pos // 16 + 1) * 16
    require(end + 32 <= len(data) and data[pos:end - 1] == bytes(end - 1 - pos)
            and data[end - 1] == checksum, "checksum or padding")
    require(hashlib.sha256(data[:end]).digest() == data[end:end + 32], "embedded digest")
    return end + 32


def extract(data, role, *, boot=False):
    """Validate the reviewed unsigned application or boot image format."""
    _, limit, _, project = BOARDS[role]
    require(24 <= len(data) <= (TABLE_OFFSET if boot else limit), "image length")
    require(data[0] == 0xE9 and 1 <= data[1] <= 16 and data[12:14] == b"\x09\x00"
            and data[23] == 1, "ESP32-S3 header")
    require(data[3] >> 4 == (3 if role == "controller" else 2), "declared flash capacity")
    image = data[:payload_end(data, not boot)]
    if boot:
        require(len(image) >= 36 and image[32:36] != b"\x32\x54\xcd\xab", "expected bootloader")
        return image
    require(image[32:36] == b"\x32\x54\xcd\xab" and image[80:112] == project.ljust(32, b"\0"),
            "app descriptor or role")
    if role == "controller":
        validate_app_image(image)
    return image


def read(path, limit, seen):
    """Reject aliases, non-files and unbounded inputs. Never echo private bytes."""
    require(not path.is_symlink() and path.is_file(), "regular local files required")
    info = path.stat()
    key = info.st_dev, info.st_ino
    require(key not in seen, "aliased evidence files")
    seen.add(key)
    require(0 < info.st_size <= limit, "file size")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    require(len(data) == info.st_size, "file changed during comparison")
    return data


def check_layout(role, before, table, boot):
    flash, _, parts, _ = BOARDS[role]
    require(len(before) == flash, "incomplete snapshot")
    require(table == table_bytes(parts), "unexpected candidate layout")
    require(before[TABLE_OFFSET:TABLE_OFFSET + SECTOR] == table.ljust(SECTOR, b"\xff"),
            "captured partition sector differs")
    require(extract(boot, role, boot=True) == boot
            and before[:TABLE_OFFSET] == boot.ljust(TABLE_OFFSET, b"\xff"), "boot region differs")
    ota = before[0xE000:APP_OFFSET]
    if role == "controller":
        validate_ota_metadata(ota)
    else:
        require(ota == PANEL_OTA, "unreviewed panel OTA data")
    nvs = before[0x9000:0xE000]
    require(nvs not in (bytes(len(nvs)), b"\xff" * len(nvs)), "blank NVS, check enrollment separately")


def check_after(before, after, image, end):
    require(len(after) == len(before), "incomplete result")
    require(after[:APP_OFFSET] == before[:APP_OFFSET], "boot, layout, NVS or OTA changed")
    stop = APP_OFFSET + len(image)
    require(after[APP_OFFSET:stop] == image, "application readback differs")
    require(after[stop:end] == b"\xff" * (end - stop), "last sector padding differs")
    require(after[end:] == before[end:], "unexpected change beyond application sectors")


def compare(role, before, image, table, boot, after=None):
    """Test an app-only sector replacement that preserves everything beyond its last sector."""
    _, size, _, _ = BOARDS[role]
    check_layout(role, before, table, boot)
    slot = before[APP_OFFSET:APP_OFFSET + size]
    old = extract(slot, role)
    require(extract(image, role) == image, "expected a standalone app without trailing bytes")
    tail = slot[len(old):]
    end = APP_OFFSET + ((len(image) + SECTOR - 1) // SECTOR) * SECTOR
    if after is not None:
        check_after(before, after, image, end)
    return dict(role=role, flash_bytes=len(before), offset=APP_OFFSET, slot_bytes=size,
                captured_app_bytes=len(old), captured_app_sha256=sha256(old),
                captured_slot_sha256=sha256(slot), captured_tail_bytes=len(tail),
                captured_tail_non_ff=len(tail) - tail.count(255),
                candidate_app_bytes=len(image), candidate_app_sha256=sha256(image),
                candidate_spare_bytes=size - len(image), same_app=old == image,
                bootloader_sha256=sha256(boot), partition_sha256=sha256(table),
                preserved_from=end, before_sha256=sha256(before),
                supplied_result_sha256=sha256(after) if after is not None else None,
                status="RESULT_BYTES_MATCH" if after is not None else "INPUTS_COMPARED",
                physical_acceptance=False, release_authorized=False)


def inspect(args):
    seen = set()
    flash, slot, _, _ = BOARDS[args.role]
    a, b = (read(p, flash, seen) for p in args.before)
    require(a == b and sha256(a) == args.before_sha256, "baseline mismatch")
    x, y = (read(p, slot, seen) for p in args.apps)
    require(x == y and sha256(x) == args.app_sha256, "build mismatch")
    table = read(args.table, SECTOR, seen)
    if args.boot:
        boot = read(args.boot, TABLE_OFFSET, seen)
    else:
        boot = extract(a[:TABLE_OFFSET], args.role, boot=True)
        require(sha256(boot) == args.captured_boot_sha256, "preserved bootloader pin")
    after = read(args.after, flash, seen) if args.after else None
    report = compare(args.role, a, x, table, boot, after)
    report["boot_reference"] = "external_file" if args.boot else "preserved_digest"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=BOARDS)
    parser.add_argument("--before", type=Path, nargs=2, required=True)
    parser.add_argument("--before-sha256", required=True)
    parser.add_argument("--apps", type=Path, nargs=2, required=True)
    parser.add_argument("--app-sha256", required=True)
    parser.add_argument("--table", type=Path, required=True)
    boot = parser.add_mutually_exclusive_group(required=True)
    boot.add_argument("--boot", type=Path)
    boot.add_argument("--captured-boot-sha256")
    parser.add_argument("--after", type=Path)
    try:
        print(json.dumps(inspect(parser.parse_args(argv)), indent=2))
    except (ValueError, OSError) as exc:
        reason = "local file error" if isinstance(exc, OSError) else str(exc)
        print(json.dumps(dict(status="BLOCKED", reason=reason, physical_acceptance=False, release_authorized=False)))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
