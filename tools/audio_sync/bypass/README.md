# Shared stereo bypass · Phase 3

**Simulation and bench preparation only.** No board, pin or installed firmware
is used by this study. The bypass has not been built or qualified. Keep the
existing direct wiring until the clock tail, levels, driver timing, isolation
and a protected load have been verified. The [Phase 2 study](../README.md)
describes the common stereo delay and the panel's separate 40 ms permission.

## What the bypass must do

The proposed reversible harness keeps one clock owner and one driver per
net. Subject to measurement, both DACs retain BM83 SCLK1 and RFS1 continuously.
Route live DT1 to the default input of one two-input data selector. Only the
other input sees the isolated delayed output. The one selector output feeds
both DAC data inputs. The [candidate selector truth table](https://assets.nexperia.com/documents/data-sheet/74LVC1G157.pdf#page=3)
selects input 0 with S low. Its rail and the independent supervisor must
survive controller power loss. Neither a pulldown nor a dead selector can
pass audio through an unpowered chip. Provide a removable, mutually exclusive
straight-through link for restoration with power off. No final wiring or
parts are specified here.

- Observe both clocks and the original data upstream of the selector. Qualify
  rail, reset, clock geometry, full delay, valid TX data and a fresh request.
  Require a low request following a fault and two new rising progress pulses.
  Derive progress only from completed local input and output. The panel,
  a periodic interrupt and a network task cannot establish local audio health.
- Read back the selector pin across a protected interface. A high request does
  not establish that either DAC is receiving delayed audio. Revoke panel
  permission on direct or uncertain readback. Invalidate the old session on
  a fault, discard buffered data and requalify before enabling delayed output.
  Losing only the network should leave local stereo timing intact.
- With valid data, request a planned transfer and keep both streams valid
  until readback. The [standard I²S specification, §3](https://www.nxp.com/docs/en/user-manual/UM11732.pdf#page=5)
  places the WS change one bit before the next MSB. The first rising sample
  with WS low still belongs to the previous right slot. Switch on the next
  falling edge under the modeled polarity. The actual mode, phase, WS duty,
  BCLK widths, converter timing and data launch still require measurement.
  A clean frame boundary can still skip about one delay interval on fallback
  or repeat one when entering delay. Use a controlled quiet transition when
  possible.
- A stopped clock must never hold the delayed path indefinitely. The hard
  clear in [selector.sv](selector.sv) deliberately exposes the tradeoff. It
  can tear a word when timing or power disappears. Do not release a circuit
  based on this reference. A real implementation needs verified early warning
  and valid-data hold-up, or independent transient protection and a bounded
  fallback. A clockless direct selection does not create missing source audio.

## Reproduce on a host

Run from the repository root. The command that creates the blank record
requires a new private directory. Keep recorded waveforms outside Git.

```sh
python -B -m tools.audio_sync.bypass.study
python -B -m pytest -q -p no:cacheprovider tests/test_audio_bypass.py tests/test_audio_bypass_evidence.py
python -B -m tools.audio_sync.bypass_evidence init ../bypass-record
python -B -m tools.audio_sync.bypass_evidence check ../bypass-record/worksheet.json
```

A blank worksheet must return status BLOCKED and exit 2. The checker verifies
records and trace identity. It cannot interpret a waveform, prove provenance
or sign off hardware. A complete measured record still needs physical review.

The optional serial test uses Icarus Verilog with SystemVerilog 2012 support.
To retain a waveform, run in a separate scratch directory with the two source
paths adjusted to this folder.

```sh
iverilog -g2012 -Wall -o trial selector.sv tb.sv
vvp trial +dump
```

### Read the results

| Experiment | Observation and boundary |
| --- | --- |
| [Serial testbench](tb.sv) | 2,880 planned changes in both directions preserved source identity. 144 bit positions across 16, 24 and 32 bit full slots were swept with ten complementary patterns. Of 1,440 hard cuts, 1,380 mixed bits within one word, 30 separated the left and right sources and 30 landed at frame start. These counts describe deliberate digital challenges, not a probability distribution. |
| Signed splice | After the sign bit, switching from −1 to 0 gives the most negative representable value. Physical DAC filtering, pulses and audible clicks are unmeasured. |
| [Time model](study.py) | 1,800 combinations cover ten events, two rates, three slots, three heartbeat timeouts and ten phases. Injected hard faults have zero modeled detector delay. A loss of clocks uses an illustrative independent 100 µs limit. The code models rearming, not automatic network recovery. |
| Data integrity | The Phase 2 block path and an independent full-delay byte comparison distinguish stale data, zero substitution, swapped channels, one retained bit error and truncation from good audio and valid silence. This oracle costs extra memory. It is not implemented in the proposed selector. A pulsing controller can still send wrong audio. |
| Panel overlap | A last positive confirmation just before an immediate fallback can remain valid for up to 40 ms in the ideal time model, assuming no new confirmations. A stale stuck-high report can defeat this bound. Measure actual overlap including clock error and in-flight audio. |

The serial testbench uses abstract reference ticks and deliberately stops
the reference while shifting bits. These are event tests, not a real-time
clock ratio. The independent Python model advances elapsed time. Neither
implements analog power behavior, metastability, pulse filtering, bus
contention or measured propagation. The SystemVerilog is an executable
reference with abstract conditioned inputs. Its separate planned request
and permission are logical functions. Physical encoding and the independent
fault detector are unresolved.

At nominal rate F and B clocks per stereo frame, allow a frame plus 2.5
bit clocks for an orderly request synchronized to BCLK. The ideal upper
bound is (1 + 2.5/B) / F. Across the six cases this is at most 24.448 µs
rounded up to a nanosecond. The example clock screen tolerates ±1% in frame
period and requires four good intervals. A uniformly slower period at the
upper limit raises the bound to 24.692 µs. The screen does not bound a single
long clock interval. Add detection time, component delays, measured duty and
skew, and measurement uncertainty before budgeting actual hold-up. The model
uses 5 ms as a provisional minimum heartbeat interval and sweeps expiry at
40, 50 and 60 ms from the last accepted edge. Coincident expiry wins.

## Physical gate

First use an isolated load. Then, after review, repeat with both DACs at
reduced gain. The [record checker](../bypass_evidence.py) requires ten
consecutive trials of every challenge in each stage and a separate
restoration check. Report every click, skipped passage, residual panel output,
waveform interruption and cross-power reading. A controller fault holding
delayed selection, bus contention, an uncontrolled pulse or persistent silence
with valid BM83 input blocks approval. Failure to meet upstream electrical or
clock-tail conditions also blocks a data-only design.

Codex implemented the study and integration. Codex reviewers covered the
evidence schema, selector timing and supervisory components. The December 20,
2026 BM83 Claude Code peer review suggested challenging stale audio while the
heartbeat continues and testing mid-word switching. Codex reproduced both
cases offline. No participant performed physical validation.
