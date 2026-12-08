"""Run the production SD cache writer, cut from artwork.cpp, on a card held in memory."""
import os
import shutil
import subprocess  # nosec B404 - host-only regression compiler harness
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware/crowpanel-remote"


def build(work, catalog, source=None):
    """Compile the card program into 'work' from artwork.cpp, or from the 'source' text given."""
    compiler = shutil.which("clang++") or shutil.which("g++")
    if not compiler:
        return None
    if source is None:
        source = (FIRMWARE / "src/artwork.cpp").read_text()

    def section(start, end):
        # Compile these production definitions unchanged. A source refactor
        # should update this seam instead of leaving a copied writer behind.
        return source[source.index(start):source.index(end, source.index(start))]

    (work / "artwork_card_types.inc").write_text(section("constexpr size_t TEXT_MAX", "QueueHandle_t jobs"))
    (work / "artwork_card_code.inc").write_text(
        section("String path_for(", "struct JpegSource {") + section("bool cached(", "String request_host(")
    )
    binary = work / "artwork_card"
    command = [compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-Wno-unused-const-variable",
               "-DARTWORK_APPLE_CATALOG=%d" % catalog,
               "-I" + str(FIRMWARE / "include"), "-I" + str(work),
               str(ROOT / "tests/crowpanel_host/artwork_card_test.cpp"), "-o", str(binary)]
    if os.environ.get("RUN_ARTWORK_SANITIZERS") == "1":
        # Without the second flag an undefined-behaviour report is printed and the run still passes.
        command[1:1] = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer"]
    result = subprocess.run(command, capture_output=True, text=True)  # nosec B603 - fixed local compiler/source argv, no shell
    assert result.returncode == 0, result.stdout + result.stderr
    return binary


# The writer is the same in every build but for what it says in a miss: the
# catalogs that were asked. Its reader differs in two rules: a build that leaves
# Apple's catalog out (0, the default) does not show a cover taken from it, and
# a miss counts only in a build that asks the catalogs it names.
@pytest.mark.parametrize("catalog", (0, 1, 2))
def test_artwork_card(tmp_path, catalog):
    binary = build(tmp_path, catalog)
    if binary is None:
        pytest.skip("no C++ compiler available")
    result = subprocess.run([str(binary)], capture_output=True, text=True)  # nosec B603 - run only the locally built harness
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "artwork card tests passed\n"


def test_a_card_left_over_full_is_what_the_trim_during_the_scan_is_for(tmp_path):
    """Without that trim the program must fail, or its over-full cards prove nothing."""
    source = (FIRMWARE / "src/artwork.cpp").read_text()
    trim = "        if (entries.size() > CACHE_ENTRIES + 1) evict_oldest(entries, total);\n"
    assert source.count(trim) == 1
    # What the scan did before: give up once more records are found than the cache keeps.
    binary = build(tmp_path, 2, source.replace(trim, "        if (entries.size() > CACHE_ENTRIES + 1) return false;\n"))
    if binary is None:
        pytest.skip("no C++ compiler available")
    result = subprocess.run([str(binary)], capture_output=True, text=True)  # nosec B603 - run only the locally built harness
    assert result.returncode != 0
    assert "a_card_left_over_full_is_brought_back_by_the_first_store" in result.stderr
