# Phase 5 • Simultaneous output and recovery

These are host tools. No firmware project imports them. This work does not
enable a speaker, change pairing, access a device or approve physical use.
The earlier [timing model](README.md), [bypass](bypass/) and
[panel investigation](panel/README.md) remain prerequisites. Both the
automatic selector transition and battery supply inference have unresolved
failure cases.

## Reproduce on the host

Use a clean output directory outside Git. Python 3.11 or later is sufficient
for the models, stimulus writer and worksheet. The PCM analyzer also needs
NumPy in the caller's environment. Its tests skip when NumPy is absent.
The study uses virtual clocks and tagged samples. No radio runs here.

```sh
python -B -m pytest -q -p no:cacheprovider tests/test_audio_markers.py tests/test_audio_soak.py tests/test_audio_recovery.py tests/test_audio_playback_bench.py
python -B -m tools.audio_sync.soak --output ../private-soak --workers 4
python -B -m tools.audio_sync.recovery > ../private-recovery.json
python -B -m tools.audio_sync.playback_bench init ../private-trial --rates 44100 48000
python -B -m tools.audio_sync.playback_bench check ../private-trial/synthetic.json
```

Read the generated guide. The blank worksheet should block with exit 2.
The example is fabricated. Even a complete measured worksheet requires
human review of the original captures and all conditions.

### Interpretation of the model

- [Scheduling](soak.py) uses 1,802 virtual seconds including startup for
  each rate and load. Positive error means the panel is late. Each audible
  quantum contributes its first and last affine sample times. Muted spans
  contribute no timing samples. Inspect interruptions and time muted even
  when the timing budget says `inside_target`. Rows 1 through 1801 give
  one sampled edge per second after startup. The precise sample times are
  in the CSV. Judge duration from the full continuous run.
- Normal and prioritized busy cases share the same clock jitter. Bursts
  affect packet delivery, while control messages reuse confirmation event
  times. Model updates check ordering and duplicate rejection. They do
  not consume target CPU or additional RF airtime. The default 150 µs
  combined allowance is an example. Replace it with a reviewed bound.
- [Recovery](recovery.py) verifies the delayed main ring independently
  through repeated outages, offline content changes, wrong epochs, command
  replay and a stalled network sender. It records the end of queued output, muted
  duration, first synchronized schedule and full gain separately. A
  censored interval ends at the simulation horizon. A missing rejoin time
  means no rejoin. Do not average these failures away. The checker tests
  the underlying main ring during selector veto. It cannot establish what
  a physical DAC received during the switch.
- The committed AP policy allows three retries with waits of 5, 30 and 60 s
  and 20 s timeouts. A continuously fresh peer and full timeouts give 155 s
  from pause and 175 s from an unsuccessful startup join's beginning. The
  extension proposal tests another attempt after each further 60 s wait
  inside a 300 s budget. This requires a known profile, fresh peer and
  an enabled, unmuted speaker. The controller must also rejoin. Successful
  transport setup takes an assumed 1 s. Current firmware has no such speaker
  worker. A panel already beyond battery idle can sleep after the proposed
  30 s hold. The separate extended hold trades battery life for recovery.
  A sleeping panel cannot simply be assumed to hear the returning AP.
- The abrupt bypass model can overlap direct main audio with remaining
  panel samples even after permission revocation. Report local monitor
  timeout, actual selector state, permission expiry and remaining audio
  separately. Do not infer click-free operation or zero overlap.

## Prepare a timing stimulus and channel manifest

```sh
python -B -m tools.audio_sync.markers source ../private-trial/44100.wav --rate 44100
python -B -m tools.audio_sync.markers source ../private-trial/48000.wav --rate 48000
python -B -m tools.audio_sync.markers config ../private-trial/setup.json reference dac1 dac2 panel
```

Each file has 1,801 one-second intervals. The first marker begins at
0.25 s. Every 80 ms marker has a deterministic code of 16 windowed sweeps
with matching L/R, a PCM16 peak of at most 1024 and different codes for
successive seconds. Leave at least one complete search window before and
after the expected markers. Digital amplitude does not establish a safe
test level. Restrict testing to generated signals until the audio path
and peer protection have been qualified.

### Later measurement setup

Only consider a powered trial after the earlier physical checks and
separate approval. The panel speaker is a driven pair. Neither lead is
a ground. Use appropriate isolated or differential acquisition, attenuation
and Class-D reconstruction filtering. Never feed a raw switching output
into a grounded line input. See [TI's measurement guide, sections 2–3](https://www.ti.com/lit/an/sloa068a/sloa068a.pdf#page=5).
Check ratings, actual levels, clipping margin and monitor isolation on
the intended load before capture.

1. Preserve both DAC loads. Document which channel corresponds to each
   DAC and the output selected on that DAC. Use one acquisition clock.
   A three-channel capture can use `dac1 dac2 panel`. With two inputs,
   repeat the entire trial as `dac1 panel` and `dac2 panel`.
   Different free-running clocks cannot be compared as one acquisition.
2. For added delay, capture the same digital source reference alongside
   each DAC on the direct and delayed paths. The `reference` channel
   represents the signal at the common timing origin, such as the decoded
   pre-delay stereo source, converted onto the same sample clock with
   a measured pickup delay. A playback app clock or Bluetooth transmit
   time cannot substitute. Pair the same marker IDs across runs.
3. Establish channel skew and measurement-filter delay with independent
   simultaneous split signals through the actual measurement chains. Use
   the identical marker band and confirm linearity and phase over that band.
   Use a zero correction in this calibration acquisition. Record positive
   per-channel uncertainty estimates. Delays are relative to the first
   split channel. A constant offset cannot correct arbitrary phase distortion.
   If response depends on frequency, bound the residual or stop. Never
   subtract the product's actual DAC, amplifier, speaker or playback delay.
4. Use signed integer PCM WAV (16, 24 or 32 bits), 44.1, 48 or 96 kHz
   acquisition, no independent resampling, automatic gain or noise suppression.
   Document the actual operating rate separately. Physical channel names
   must correspond to the WAV order. Set the run ID, origin, selected route,
   common reference, calibration evidence and marker count. Use the same
   first-marker center for all channels. A known timeline sets the common
   search center and radius. Keep the entire possible offset within the
   window. An out-of-window marker is missing. Never realign one output
   to improve its result.
5. Confirm isolation by driving each measurement input independently.
   A copied signal or coherent crosstalk alone can look synchronized to
   any correlator. Verify actual output level, channel identity, noise
   floor and silence separately. Use continuous independent dropout and
   frame counters between markers. Silence between the chirps is intentional.

### Analyze existing files

The following examples use separate manifests filled out from the actual
acquisition. Choose unique output filenames. Use `calibration`, `direct`
or `delayed` in the route field. The split acquisition needs at least
three markers. Review the signed offsets, then carry the corresponding
instrument-only values into each recording's manifest.

```sh
python -B -m tools.audio_sync.markers analyze split.wav split-config.json split.json
python -B -m tools.audio_sync.markers calibration split.json correction.json
python -B -m tools.audio_sync.markers analyze direct.wav direct-config.json direct.json
python -B -m tools.audio_sync.markers analyze delayed.wav delayed-config.json delayed.json
python -B -m tools.audio_sync.markers added direct.json delayed.json delay.json
```

The [analyzer](markers.py) uses an FFT to compute linear, zero-mean
normalized correlation at full-template offsets. It checks the signed
peak and competing peaks separately. Conservative initial screens reject
RMS below 0.00015 full scale, peak correlation below 0.70, inversion,
clipping, a boundary peak or a rival at least 75% as large outside
±0.4 ms. Validate these choices with the actual noise and bandwidth.
The synthetic one-period replay exercise reached 0.613 in absolute
correlation. The 0.70 threshold retains margin even if polarity reverses.
This experiment cannot bound every replay, filter or signal distortion.
Do not count an ambiguous or absent marker as a zero error.

- A pick is an integer sample. Lag is panel minus DAC minus the signed
  instrument difference. Report the signed median, nearest-rank absolute
  p95, worst absolute lag, first-to-last change and linear slope in µs/s
  (ppm). Slopes use nominal one-second marker intervals. A fit through
  missing data does not establish uninterrupted lock.
- Add both declared error bounds and one capture frame per channel pair
  for the two half-frame picks. Each independent direct/delayed comparison
  adds both pair budgets. Include timebase, filter, calibration, detection
  and pickup uncertainty in the declared terms. Residuals from the split
  run alone cannot establish total uncertainty.
- The limit is 1,000 µs including uncertainty for each DAC against the
  panel. Added delay must remain within 100–160 ms including uncertainty.
  The timing flags only screen numerical limits. A short run, missing
  lock history, a bad setup or any unintended dropout precludes acceptance.
  The separate worksheet requires verified full-duration records, listening,
  idle, simultaneous controls, failed attempts and bypass evidence.

Codex coordinated implementation and verification. Codex subagents
implemented scheduling and control-load trials, the recovery timeline
and the bench worksheet. The December 20, 2026 Claude Code project peer
exchange suggested wrong-period lock, echo or bleed, polarity, filtering
and offset jumps. Codex checked those cases with synthetic PCM. No physical
playback or board measurements are claimed.
