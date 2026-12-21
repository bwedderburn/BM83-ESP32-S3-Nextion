# Phase 4 • CrowPanel speaker feasibility

**Offline prototype. Physical acceptance is open.** The main audio path still
goes directly to the two parallel DACs. The [selector](../bypass/) needs a
safe failure transition and the actual panel revision is unknown. The
firmware projects do not reference this directory.

## Reproduce the host checks

From the repository root, use Python 3.11+ with pytest. Little-endian Linux
with G++ runs all four suites. Keep generated evidence outside the checkout.

```sh
python -B -m pytest -q -p no:cacheprovider tests/test_audio_panel_bench.py tests/test_audio_panel_extension.py tests/test_audio_panel_power.py tests/test_audio_panel_speaker.py
python -B -m tools.audio_sync.panel_bench init ../private-panel-trial
python -B -m tools.audio_sync.panel_bench check ../private-panel-trial/synthetic.json
```

The new directory contains a guide, blank worksheet and fabricated example.
The blank file should block with exit 2. The example returns SYNTHETIC_ONLY.
The fit never updates calibration. Even complete measurement records need
independent review. The proposed 0.10 V tolerance applies to the raw
conversion, telemetry and displayed voltage separately. The display rounds
binary32 volts to centivolts independently of the three-decimal heartbeat.
A later instrumented run needs all 32 raw samples per poll, synchronized
meter readings, load limits, three or more calibration levels, 16 independent
conditions, tone, touch, sleep and wake evidence. No hardware data is included.

## What the prototype does

- [Policy and mixer](panel_speaker.h) default to Off. The six local hardware
  checks default false. A trusted stream needs a delayed main path, a fresh
  lease, clock lock, refill and a nonzero 64-bit session. Recheck for every
  write. Invalidate retained snapshots on disconnect, reset and sleep.
  The 40 ms lease covers a 5 ms lead and a conservative 5 ms submit window.
  Ordinary dimming stays active. Sleep is inhibited during playout and for
  up to 30 seconds of eligible recovery after the last valid audio. This
  grace is provisional. Explicit mute or Off cancels the hold.
- [LVGL controls](panel_ui.h) add local mute and a provisional 5–25% linear
  amplitude setting in 5-point steps, initially 10%. These values give
  digital headroom. They do not specify safe SPL or speaker power. Source
  controls keep their existing callbacks. The UI reads serialized snapshots.
  A production worker must enforce separate deadlines and mute priority
  without relying on the display refresh loop.
- [TX feasibility probe](panel_tx.cpp) uses the [ESP-IDF 4.4 S3 I²S API](https://docs.espressif.com/projects/esp-idf/en/v4.4.8/esp32s3/api-reference/peripherals/i2s.html).
  Signed 16-bit mono occupies both Philips-format slots at 44.1 or 48 kHz.
  BCLK is nominally 1.4112 or 1.536 MHz. MCLK and input routing are unused.
  Two 64-frame buffers would hold 512 bytes of sample payload. Zero-timeout
  writes can still accept a prefix. Stop on a fault and require new lock,
  refill and configuration before resuming. A stop cannot retract those
  samples. No real-time worker, DMA measurements or network receiver is included.
- [Cross-phase witness](../../../tests/test_audio_panel_extension.py)
  connects the [Phase 2](../README.md) stereo ring, reordered packets and
  unity-rate interpolator to this renderer at a 120 ms nominal delay. The
  interpolator runs at full gain. The renderer owns the 200 ms fade-in.
  The fixture fades down before a known hole. A missing block and a separate
  three-block loss interrupt only the modeled extension. Sample comparisons
  cover both rates and each restart. This checks arithmetic and scheduling
  with ideal clocks. Phase 2 models drift separately.
- [Speaker tests](../../../tests/test_audio_panel_speaker.py) capture fake
  driver writes. Both four-second fixtures use left-only, right-only, equal
  and opposite-polarity sources. The last second cancels in mono. The tests
  independently compare all 368,400 frames and inject failures.
- [Power tests](../../../tests/test_audio_panel_power.py) compile the actual
  battery and idle code with stub ADC, touch and sleep. At 1 Hz a simulated
  battery run dims and holds through 630 s, then after Off and a touch
  allows idle sleep at 601 s. The USB trial stays awake through 630 s.

## Supply detection remains unresolved

The directional hint rejects tested abrupt 60 mV speaker steps. Three
**passing negative tests** preserve misclassifications. An unplug coinciding
with playback start remains classified as USB for at least 30 s. Gradual
60 mV sag over 15 s resembles an unplug. A coincident backlight dim and
speaker start can overwrite the first hint and produce a false USB reading.
A voltage trace alone can be identical for different physical sources.

[Independent supply evidence](supply_review.h) is a host comparison only.
Fresh, independent presence resolved those simulated cases. Missing or
stale evidence yields Unknown and USB timers, which can cost battery life.
The one-second expiry used in tests is illustrative. No such hardware
input has been validated. The existing SOC estimator retains its voltage
history. Preserve continuous polling and check real charging transitions,
music, silence, mute, brightness, sag, current and temperature together.

## Build and board limits

[Overlay generation](overlay.py) is for a fresh, independent sizing copy
of the matching panel source. Remove automatic serial selection and its
script and monitor setting from the copy before any build. The candidate
also requires the linker retention flag `-Wl,-u,panel_tx_probe`. Only then
can `python -B -m tools.audio_sync.panel.overlay PATH_TO_PRIVATE_COPY`
insert the UI, battery hint and idle guards, and copy the uncalled probe.
There is no upload step. The paired private build from base `260b4f80`
used Espressif 32 6.13.0, Arduino 2.0.17 and LVGL 8.3.11 on Windows.

| Resource in bytes | Matched baseline | Candidate | Change |
| --- | ---: | ---: | ---: |
| Packaged application | 1,650,528 | 1,668,144 | +17,616 |
| Remaining in 3,145,728-byte partition | 1,495,200 | 1,477,584 | −17,616 |
| Static RAM | 109,672 | 110,104 | +432 |

The saved installation differs from the baseline. Link checks found no TX
caller. Runtime heap, DMA, task timing, radio contention and physical sound
remain unmeasured. A separate host LVGL run used the settings, artwork
display, gauge and transport code with synthetic input, generated artwork
and substitute metadata fonts. It exercised 26 pointer taps and 103 artwork
events. No panel, real artwork worker or network participated.

[Elecrow's example](https://github.com/Elecrow-RD/CrowPanel-7.0-HMI-ESP32-Display-800x480/blob/c9799dba5a382b7f6b7fadcf754142dea595029b/example/V3.0/Arduino/Course/Example2_Play_music/Example2_Play_music.ino#L89-L112)
uses the same GPIO17 as this panel's battery divider. Keep GPIO17 as an
ADC. The [reference designs](https://github.com/Elecrow-RD/CrowPanel-7.0-HMI-ESP32-Display-800x480/tree/c9799dba5a382b7f6b7fadcf754142dea595029b/Eagle_SCH%26PCB)
tie GPIO38 to touch on V1/V2. V3 remains conditional on revision, R57,
R5, both headers and a verified reversible separation at R4 with the
divider on the MCU side. Check the actual U11 supply and logic levels
against the [NS4168 data sheet](https://xonstorage.z8.web.core.windows.net/pdf/nsiway_ns4168__xonlink.pdf).
Check fitted C38 and C39 and loaded response before assuming bandwidth.
The speaker pair requires differential measurement. Neither lead is a
ground reference. Keep the existing 2.485 multiplier until a separate
physical calibration. No rerouting or deployment is authorized by this tool.

Codex implemented the prototype and cross-phase witness, ran the UI tests
and integrated the results. Codex subagents handled board and build review,
TX and power tests and the evidence checker. A December 20, 2026 Claude Code
project exchange suggested battery step, rebound and prolonged-load cases.
Codex reproduced these with synthetic inputs. Field acceptance is outstanding.
