# Phase 6 · Reproduce and compare the two systems

**Release on hold.** The current firmware implements the remote and main controller.
The [audio prototype](README.md) runs on a host. Reproducing the baseline is
valuable for recovery. It cannot qualify a future wireless audio build. Record a
new set of results whenever the candidate bytes or wiring change.

## Freeze the inputs

Keep one private record per attempt outside Git. Record the exact commit and
tree, local changes, tool versions, build commands and environment, candidate
SHA-256 values, unit identities, security and active slot checks, board
revisions, pin map, calibration and complete pre-change receipts. Compare the
actual bytes with the source inventory. Keep original failures and both
independent reads. Never publish flash, profiles, host records, keys or logs
containing them. A second copy of one file cannot establish independent origin.

1. In two clean matching Linux amd64 checkouts on a Linux filesystem, follow the
   [native build procedure](../circuitpython-runtime/README.md). Compare the
   build manifests with `verify_reproducibility.py`, then run
   `python tools/update_circuitpython_runtime.py PATH/TO/artifact-manifest.json`
   separately for each output in its default offline mode. Check active pins,
   all patch and native file hashes, toolchain and configuration independently.
   Equality of two manifests alone cannot establish correct provenance.
   Preserve the [host contract](../circuitpython-runtime/HOST-POLICY-API.md).
2. [Build the project MPYs](../../docs/guides/building.md) twice from
   `firmware/circuitpython/` using the verified compiler digest, optimization
   level and device-relative filenames. Match the inventories, binary bytes,
   source commit, boot.py and main.py. Check against the private payload.
   Preserve additional libraries and enrolled profiles. The settings example
   is a template. Never substitute the generic dist folder for a qualified unit.
3. Use the identical CrowPanel source and locked dependencies on Windows.
   Keep serial discovery disabled for offline work. The project port selector
   can enumerate ports even for a build. Supply a non-device
   `PLATFORMIO_UPLOAD_PORT` sentinel and verify the skip branch before using
   `pio run -d firmware/crowpanel-remote -e crowpanel_esp32s3_7in`.
   Keep both clean outputs, compare the application, ELF, startup files and
   map. Record the build epoch and debug path mapping. Investigate any mismatch.
   Retain the original timestamp when reproducing historical bytes only.
4. Run [reliability checks](../../docs/reliability/README.md), the full suite,
   `RUN_MPY_TESTS=1 python -m pytest -q tests/test_mpy_build.py` with the
   pinned MPY_CROSS, and the CrowPanel host tests including the pinned
   ArduinoJson headers. Keep the dependency audits and any platform skips.

## Offline comparison

This command reads files only. Supply local regular files retained in a
restricted directory. The example uses shell variables for previously reviewed
values. Provide hashes from independently checked receipts. Use role
`controller` for 8 MiB or `panel` for 4 MiB.

```sh
python -B -m tools.audio_sync.flash_compare panel \
  --before "$READ_A" "$READ_B" --before-sha256 "$KNOWN_FLASH_SHA" \
  --apps "$BUILD_A" "$BUILD_B" --app-sha256 "$KNOWN_APP_SHA" \
  --table "$REVIEWED_PARTITIONS" --boot "$REVIEWED_BOOTLOADER"
```

The expected bootloader is an exact standalone binary for the captured
boot region. For an application-only comparison with a retained bootloader,
use `--captured-boot-sha256 "$KNOWN_BOOT_SHA"` in place of `--boot` and
record any difference from the newly built bootloader separately. The report
identifies which reference was checked. Never replace a mismatched pin with a
digest taken from an unexplained result.

The checker expects the reviewed ESP32-S3 layouts, unsigned images with
appended digests, exact 3,072-byte partition files and matching 4,096-byte
table sectors. It checks the two-slot controller selection or the exact
single-app panel startup bytes. It rejects empty or all-zero NVS. It cannot
parse enrollment semantics or tell who acquired the files. Verify the
correct unit, current saved hosts and normal reconnects separately.

- `INPUTS_COMPARED` checks the saved pair and the candidate pair. Read
  `same_app` to see whether the candidate matches the captured application.
  A difference is a new candidate, even if only a build stamp changed.
- Optional `--after "$RESULT"` checks a separate full-size local file. Use
  only when the intended operation preserves all data except the sectors
  occupied by the standalone application at 0x10000. The last partial sector
  must end with erased bytes. Every other byte including unused slot space,
  startup data, settings, filesystem and other partitions must match the
  pre-image. Compare immediately before normal boot can change runtime state.
  A shorter replacement may leave old data beyond its final sector. Record
  this explicitly and review rollback feasibility before changing anything.
- `RESULT_BYTES_MATCH` describes that comparison only. Label a simulated
  result as simulated, even when every byte agrees. `BLOCKED` or exit 2
  requires review. No command here performs a write or grants release.

## Physical evidence still required

Keep the following records together under one candidate ID and configuration.

| Test | Required evidence |
| --- | --- |
| Original system | Fresh matching backup pairs, installed file set and working controls, both DACs, original divider and calibration |
| Bus and prototype | Measured levels, board and pin checks, clock continuity, delay, stereo integrity and target load |
| Selector | [Fault checks](bypass_evidence.py) with both DACs, power loss, stalled controller, reset and residual panel audio |
| Panel | [Panel checks](panel_bench.py) with isolated amplifier data, both channels, live gauge, charging, touch and sleep |
| Timing and listening | [Measurement guide](MEASUREMENT.md), common-clock captures, uncertainty, control load, iPhone and Windows listening, ten recoveries |
| Release images | Target identity and fresh full pre-images, recorded byte comparisons, normal boot, physical acceptance repeated on final bytes |
| Restoration | Measured return to direct sound, original calibration, normal boot, host reconnects and listening results |

## Recovery order for a separately authorized bench session

Mute the extension, return to direct BM83 data and verify each DAC. If direct
audio fails, stop, power down and restore the documented original wiring.
Keep the panel modification and its matching calibration together. Restore
only the affected code or application from that unit's verified set if
needed. Never erase saved hosts as part of audio rollback. Stop if credentials,
bonds, unit identity, security state, active slot or layout diverge from the
reviewed record. A whole-image restoration can discard newer state.

Use the project's automatic controller CDC-to-native-USB or panel DTR/RTS
procedure only after a new device decision. Verify complete expected bytes
and unchanged regions, normal boot, Apple Music, independent DAC output,
touch, controls, gauge and host reconnects. A memory rehearsal cannot
exercise real erase behavior, brownouts or audio. Keep physical release
blocked until a human reviews the results.
