# BM83 wireless speaker feasibility · Phase 2

For the separate Windows loopback sender, CrowPanel overlay and acoustic tests, see [Wi-Fi stages A and B](wifi/README.md).

Phase 2 is an **offline experiment**. Run it on the host from the repository root.
It has no connection to either firmware entry point, GPIO, radio, speaker or
flash tool. The existing direct BM83 path to the two parallel DACs stays in
place. Phase 2 provides no deployable wireless speaker.

## Reproduce the checks

```sh
python -B -m pytest -q -p no:cacheprovider tests/test_audio_sync_clock.py tests/test_audio_sync_model.py tests/test_audio_sync_native.py
python -B -m tools.audio_sync.simulate --seconds 1800 --sweep > simulation.json
```

Direct the JSON to a private output directory when keeping results. Only
pytest and the standard library are needed for the Python tests. On Linux
with GCC and G++, the suite also builds the probes as C99 and C++11 and
loads a temporary little-endian adapter. The native tests skip where those
tools or that ABI are missing. For a separate sanitizer pass use a temporary
executable outside the checkout.

```sh
cc -std=c99 -O2 -Wall -Wextra -Werror -pedantic -fsanitize=address,undefined -fno-sanitize-recover=all tools/audio_sync/test_dsp.c -o /tmp/bm83-test-dsp
/tmp/bm83-test-dsp
```

### What each layer proves

| Layer | Evidence | Limits |
| --- | --- | --- |
| [Arithmetic](dsp.h) and [native checks](test_dsp.c) | Stereo ring, wide mono sum, drop on queue saturation, Q24 linear interpolation, startup ramp, input validation | Calls are serialized. A real ISR, DMA driver and concurrent worker still need design and tests. |
| [PCM adapter](test_bridge.c) and [integration test](../../tests/test_audio_sync_native.py) | Actual interleaved samples cross the C delay, packet encoder, reordering queue, and C panel renderer. Both output channels and every stereo word are checked at three delays and two rates. | Zero drift and zero processing time isolate sample values. One extra mono sample supplies interpolation lookahead. |
| [Policy](model.py) and [tests](../../tests/test_audio_sync_model.py) | Epoch changes, timing, exact queue boundaries, stale and malformed blocks, duplicate commands, direct selection, loss of clock, gap fade, user mute and Off | Assumes trusted session setup and monotonic command IDs. No network authentication, discovery, retry stack or physical selector. |
| [Clock fit](clock_sync.py) and [tests](../../tests/test_audio_sync_clock.py) | Four timestamps, low-delay sample selection, outlier rejection, 120-sample window, expiry and four two-hour drift runs | An internally consistent fit cannot bound one-way asymmetry. Clock fit error and output error are different measurements. |
| [Scenario runner](simulate.py) | Independent clocks, block IDs, true scheduled presentation error, bounded queues and virtual recovery | Uses tagged frames and a Python timing loop. No CPU, codec, RF or acoustic measurement. |

## Scheduling contract

1. Count the 120 ms nominal delay **once**. Frame n is due at capture time
   plus that delay. At 44.1 and 48 kHz the offsets are 5,292 and 5,760 frames.
   The Python tick closes the preceding 10 ms capture and output intervals.
   Assert each returned block started at the tick minus 10 ms. Two modeled
   pipeline blocks are subtracted from software storage. The C arithmetic
   probe tests the full delay with no external latency. Budget the actual
   measured converter, driver and DMA delays before combining the paths.
2. Advance stereo without waiting for the network. Form one 10 ms mono
   packet at a time. If four are pending, skip the entire new block. The
   sender discards expired blocks on dequeue. A stopped source clock is
   different from lost packets. A full 120 ms ring can be stranded on abrupt
   clock loss. All successful drain tests supply continuing silent clocks.
3. The provisional format uses a 42-byte network-order header and signed
   little-endian PCM16. Fields are version, kind, delayed-path flag, format,
   epoch, sequence, first frame, absolute deadline in main microseconds,
   rate and frame count. It uses 924 or 1,002 bytes per packet, 100 packets/s,
   or 739.2 and 801.6 kb/s before transport and radio overhead. The host
   rejects wrong sessions, peers, lengths, duplicates, stale and implausibly
   early data. New rates require a new trusted epoch and a fresh clock fit.
4. Start muted. In the scenarios a user enables the panel. Require a stable
   clock, actual delayed-path confirmation, and 50 ms of contiguous data at
   the current presentation position. Fade up over 200 ms. A direct report
   invalidates queued audio immediately. A missed confirmation blocks any
   quantum whose lead and full duration extend beyond the last sender stamp
   plus 40 ms. A late or duplicate renewal cannot extend this deadline.
   Already submitted output can still play. A known data gap fades down in
   the last available quantum. Loss of authority is a hard stop. The C probe
   implements only the fade up. Recovery never overrides user mute or Off.
5. The virtual panel submits 220 or 240 samples with 5 ms lead. Use
   four-timestamp probes every 100 ms. Acquire at least eight valid probes
   over at least 600 ms. Expire a fit after 1 s without a good observation.
   Clamp the clock slope at ±300 ppm and total rate correction at ±500 ppm.
   A phase change over 0.85 ms forces refill. Positive scenario ppm means
   main time runs faster than panel time. The bounded linear interpolator
   is for timing experiments. Audio quality remains to be assessed.

## Repeated experiments

The 1,800-second run has eight steady scenarios, two rates with −100, −50,
+50 and +100 ppm. For the other scenarios only the five-minute outage lasts
longer than 30 seconds. Seed 83 fixes the event sequence. Offset probes use
0.50–0.94 ms in each direction, with occasional 18 ms additional delay and
2.5 ms timestamp errors. Audio takes 2–18 ms and every 47th block is copied.
Selector confirmations take 2–8 ms and are sent every 10 ms. A callback sees
only arrivals up to its own instant. The model also exercises a 150 ms
audio-only loss, a five-second worker stall, and full link outages.

| Result from this model | Observation | Design consequence |
| --- | --- | --- |
| Eight steady runs | 5,763,882 scheduled edges. Worst per-run median 16.815 µs, p99 61.405 µs and maximum 194.451 µs. No post-start mute. | Reserve measured converter and hardware latency before judging the 1 ms electrical target. |
| Fixed forward excess of 2.4 ms | Clock remains locked while peak error reaches 1,246.225 µs. | The electrical target fails. Check both outputs against a common reference. |
| Two consecutive confirmations delayed 25 ms every 320 ms, plus audio delayed 34 ms every 230 ms | 77 mutes at 44.1 kHz and 86 at 48 kHz per 30 seconds, for each of 100, 120 and 160 ms. | Increasing the audio queue misses the cause. A fresh path confirmation has its own deadline. |
| Removing only the extra confirmation delay | Zero post-start mutes in all six controls. The normal confirmation jitter remains. | Give confirmations bounded service independently of artwork and audio. Radio scheduling is unproven. |
| Five-second sender stall | 497 new wireless blocks skipped and four expired. All due local stereo blocks progressed. | Keep capture independent. Do not replay old blocks on recovery. |
| 60 ms, 150 ms, 5 s and 300 s link outages | One mute and one restart each. Simulated panel tail about 25.3 ms. Full gain after 310, 310, 1,141 and 1,040 ms respectively from link return. | Lock acquisition depends on probe phase and accepted timestamps. These are examples, not guaranteed limits. |

The extra sweep holds audio contention fixed and tests 11 extra confirmation
delays, five seeds and two rates, at 120 ms and +100 ppm. No mute occurred at
0, 5, 10 or 12 ms extra. All ten runs with 14 ms extra muted at least once.
This is a sampled transition under those scheduling assumptions. It cannot
establish a safe RF deadline. Extending the timeout increases exposure to
old panel audio when the main path falls back to direct.

Peak error compares the first and last source positions of each nonzero-gain
scheduled quantum against the checked local start plus the exact source-frame
offset. It excludes mute intervals. Read `panel_frames`, `edges` and
`transitions_us` alongside skew. `rejoin_schedule_us` measures time from fault
end to the first new callback. `rejoin_full_gain_us` includes the output lead
and ramp. `queued_after_loss_us` includes pre-submitted output after a link
or worker failure. None is a listening test.

## Target size and runtime budget

Both driver-free probe functions were retained individually by a linker
undefined-symbol option in private offline builds. Neither had a caller.
The same source header went into the host tests and both target builds.

| Packaged application in bytes | Baseline | With probe | Delta | Slot | Free |
| --- | ---: | ---: | ---: | ---: | ---: |
| Controller N8R8 | 1,976,816 | 1,977,392 | 576 | 2,097,152 | 119,760 |
| CrowPanel 4 MB, huge_app | 1,650,528 | 1,650,816 | 288 | 3,145,728 | 1,494,912 |

Controller baseline used the archived builder matching the saved application.
Its host dependency pins differ from the current build recipe. Panel numbers
compare two like-for-like source builds with serial selection disabled.
The saved panel application was 1,649,536 bytes and differs from the source
baseline. These deltas cover only the retained functions. The actual network,
scheduler, native API, peripheral drivers and UI must be linked and measured
together later.

- Main workspace is 65,320 bytes. It reserves a 61,440-byte stereo ring
  (160 ms at 48 kHz, two 32-bit slots), four 960-byte mono payloads and
  40 bytes of state. At 120 ms, samples alone consume 42,336 or 46,080 bytes
  before adjusting for pipeline latency.
- Panel state is 20 bytes. A maximum block needs 960 bytes of input and
  1,924 bytes of output. Add up to 19,200 bytes for 20 mono payloads if
  separate, plus metadata and transport. Peak queue depth was 12 in steady
  runs and 16 in the 160 ms trials. The synthetic panel keeps payloads only.
- As a sizing example, four 240-frame buffers per direction at 48 kHz need
  15,360 bytes total for controller stereo RX and TX in 32-bit slots. Panel
  TX alone needs 3,840 bytes for paired 16-bit slots. Add descriptors,
  task stacks, network buffers and margin. Buffer **capacity** does not
  establish pipeline occupancy or free DMA-capable memory. Neither image
  allocated the caller's workspace at boot.

## Remaining evidence

Keep the main DACs directly connected until electrical levels, clock tail,
format, loading and a safe isolated test path have been verified. Confirm
panel revision, GPIO38 routing and battery-sense isolation on GPIO17. Keep
continuous battery monitoring in the design. Test reset and direct fallback
with observed selector feedback. Use a common timebase to measure actual
skew, including conversion. Record free DMA memory, ISR/task timing,
overruns, queue peaks, control responsiveness and recovery under concurrent
BLE, artwork, display refresh and garbage collection. Measure actual sound,
battery behavior, fades, dropouts and reconnection separately.

Codex coordinated implementation, tests and integration. Codex subagents
worked on clock fitting and PCM checks, controller sizing and panel sizing.
The December 20, 2026 Claude Code BM83 peer exchange suggested high-RTT
rejection, expiry and outage cases, and separate timing statistics. Those
suggestions were checked by Codex in host tests. Claude Code did not run
the experiments. Device-specific records and build products stay private.
