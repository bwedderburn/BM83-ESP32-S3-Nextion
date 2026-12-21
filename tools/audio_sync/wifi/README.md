# BM83 Windows mirror • Stages A and B

The Windows PC must be the source. Shared WASAPI loopback copies the mix sent
to **Speakers (BM83)**. Bluetooth playback goes directly to the BM83 as before.
Only the extra copy goes to the CrowPanel, using encrypted unicast UDP. This
path needs neither a DAC connection nor a change to the main ESP32-S3. A
phone playing directly to the BM83 bypasses this sender.

**Stock V3.0 wiring** — See the [V3 speaker overlay](panel/v3/README.md)
for the separate Windows sender, local panel volume and power restrictions.
Keep USB-C connected from power confirmation until you tap **Off**, even
while muted or waiting for music. A battery may remain fitted. The panel
cannot detect USB removal and the gauge stays unavailable for the rest of
the speaker-mode boot. Battery-only listening is unverified. The GPIO38
instructions below apply only to the earlier prototype.

**Earlier prototype** — Capture and host playback processing work. The two offline panel
builds keep the output locked. The stock panel has no receiver. Radio delivery,
amplifier operation, battery accuracy under load, physical controls and
speaker timing require a separate trial. No settings here automatically
change, program or restart either board.

## A • Windows sender

From the repository root on Windows, use 64-bit Python 3.11+ with Tk.
The verified environment used Python 3.14, cryptography 49.0.0 for the link
and NumPy 2.5.1 for acoustic analysis. Use a private virtual environment for
missing packages. Capture-only mode needs just Python.

```powershell
python -B tools/audio_sync/wifi/sender.py --probe 4
python -B tools/audio_sync/wifi/sender.py
```

[Microsoft's WASAPI loopback](https://learn.microsoft.com/en-us/windows/win32/coreaudio/loopback-recording)
returns the endpoint mix. That includes alerts or other apps routed there.
Protected or exclusive content may be unavailable. A playing media session
alone cannot establish which app contributed every sample. This program
opens no microphone and writes no PCM file. The endpoint check requires the
active default multimedia render endpoint with that exact name, pins its
device ID and checks it again every 100 ms. A changed endpoint stops capture.

The sender opens stopped. **Start** requires one private IPv4 address and a
local key file. Use the panel's specific host address on a trusted LAN.
Windows uses an ephemeral port. The panel listens on UDP 45839 while enabled.
The earlier UDP 45837 Windows-launch control service is unrelated. The meter
shows the copy level. Sent counts local sends, and depth and underruns are
sampled peer reports. Rendering only means its buffer is running.
**Mute** and **Stop** end the copy. **Resume** starts a new session.
These buttons leave Windows volume and the BM83 untouched.
An interrupted stop packet can leave a short tail of buffered audio.

Capture supports float32 or PCM16, mono or stereo, at 44.1 or 48 kHz.
The copy is a mono average at 48 kHz. Each 10 ms packet holds 480 PCM16
samples. Digital silence stays silent. A stall, discontinuity or excess
capture backlog drops pending samples and renews the link on resume.
Coarse buffering is 40–250 ms in 10 ms steps. Fine trim shifts the copy
by 0–9 ms in whole milliseconds. Stop before changing either value.
A setting of 120 plus 3 means a **nominal** 123 ms, excluding Bluetooth,
sender scheduling, packet arrival, I²S DMA, amplification and acoustics.

## B • Isolated CrowPanel build

[overlay.py](panel/overlay.py) takes the current stock 7-inch project, checks
its integration points, and generates a separate directory. Use fresh output
paths outside the repository. The selector script and upload targets are
excluded. These commands do not deploy anything.

```powershell
$dir = Join-Path $env:TEMP ("bm83-panel-" + [guid]::NewGuid())
python -B tools/audio_sync/wifi/panel/overlay.py $dir --compile-test-only
pio run -d $dir -e crowpanel_esp32s3_7in
```

Omit `--compile-test-only` in another fresh directory to build just the
locked UI. The compile test links all the worker code with a disposable
key. Its hardware check always returns false. Neither build can start
listening. Never deploy a compile test. The stock project remains separate.

The integrated UI adds **Settings → PC audio → Listen / Off**. Existing
artwork, ESP-NOW, SD, battery display and source controls remain in use.
The lower transport buttons still affect the BM83. Listening starts off and
is never saved. Only a committed network can start the task. Wi-Fi loss
or an IP generation change retires the previous session. Following network
recovery the receiver waits for fresh PCM, refills and fades in. Explicit
Off or sleep cancels local consent. Dimming continues. While rendering,
idle sleep is deferred through brief interruptions for up to 10 seconds.
An invalid reading, less than 20% or at most 3.35 V cancels listening and
requires another tap. These are conservative prototype limits. Amplifier
and backlight load hints occurring in opposite directions before a battery
poll make a significant voltage step ambiguous. USB detection still depends
on the voltage trend. V3.0 provides no wired CHRG status to resolve it.

The audio worker owns UDP and I²S. A 32-block ring uses 30,720 bytes in
PSRAM. A 12 KiB task stack, worker and driver allocations require internal
RAM. The buffer smooths queue error to track small clock differences.
Gaps fade down over the last 5 ms of contiguous audio and require a fresh
contiguous fill. Fade-in takes 200 ms. Mono is duplicated into two Philips
I²S slots. Samples are capped at 1/16 full scale before the amplifier.
This digital limit cannot establish a safe speaker wattage.

## Physical prerequisites before commissioning

1. Confirm the non-Advance V3.0 layout on the physical board. Compare
   [Elecrow's reference CAD](https://github.com/Elecrow-RD/CrowPanel-7.0-HMI-ESP32-Display-800x480/tree/c9799dba5a382b7f6b7fadcf754142dea595029b/Eagle_SCH%26PCB)
   with actual continuity and component population, with all power removed
   for continuity checks. The factory data route shares GPIO17 with this
   project's battery divider. **Never connect GPIO38 to an intact R4 path.**
2. Keep the divider and ADC on the MCU side of R4 (reference pad 2, U2.10).
   A separately authorized reversible modification must isolate U11's
   SDATA (R4 pad 1, U11.4) from GPIO17. The design uses GPIO38 only for that
   isolated amplifier input. Confirm R57 is open to the touch interrupt
   and PCA9557, check R5, and verify J4.4 and J7.1 are free. If those checks
   fail, stop and redesign this route. GPIO42 is BCLK, GPIO18 is WS.
   No MCLK or input pin is assigned. Recheck battery calibration against
   a meter after removing the amplifier input load. The original multiplier
   2.485 includes that load. Adjust the private build only after measurement.
3. Check U11 supply selection, logic levels, output components and power
   margin with USB and battery. Verify the 8 Ω speaker's rating before
   raising level. [Elecrow recommends 8 Ω, 2 W](https://www.elecrow.com/esp32-display-7-inch-hmi-display-rgb-tft-lcd-touch-screen-support-lvgl.html?idd=2).
   Both speaker leads are driven. Use acoustic microphones for timing.
   Keep grounded probes off the speaker terminals. See
   [TI's differential measurement guidance](https://www.ti.com/lit/an/sloa068a/sloa068a.pdf#page=5).
4. Only after verification and separate authorization, provision a unique
   pairing key in a protected folder outside Git. `link.py --new-key PATH`
   creates a new random 32-byte key encoded as 64 hex characters.
   The paired overlay requires `--key-file PATH` and
   `--attest-v3-r4-isolated-gpio38` together. This flag records a human
   assertion, it cannot check the board. Treat the generated source, binary,
   backups and key as private. Verify current backups, layout and recovery
   before a separate panel installation. No controller update is required.
5. Verify that both devices can communicate on the LAN. Confirm the saved
   network, panel address, normal artwork, gauge, sleep and BM83 controls.
   Set copy level to zero, then enable the panel and sender. Use a familiar
   quiet source and increase the copy gradually. Check independent Off,
   dropout, rejoin and concurrent cover downloads. Check battery voltage,
   load, false USB indications and temperature throughout. Listen for
   audible gaps and verify main playback independently.

## Measure once both speakers sound

No DAC tap is involved. Use two microphones recorded to **one simultaneous
stereo WAV on a single clock**. Verify channel isolation, acoustic bleed,
clipping, processing and polarity before trusting a result. Equalize
mic-to-speaker distances and include positioning error in the budget.
Use a separate scheduled test for chirps. Never inject them over live music.

1. Generate the 31 distinct low-level markers. With both mics co-located,
   capture the same source at equal distance to calibrate recording-chain
   delay. Use unchanged channels and gain for the trial.
2. Play the same file through the normal Windows BM83 endpoint with the
   mirror running. Put the left mic near the main speaker and the right
   equally near the panel. Keep one stereo recorder at 44.1, 48 or 96 kHz,
   integer PCM16, 24 or 32. Set `--first-s` separately if either first chirp
   is outside the default search window. Supply the actual common-clock ID,
   combined path and placement uncertainty in µs, and current delay settings.

```powershell
python -B -m tools.audio_sync.wifi.acoustic source chirps.wav --count 31
python -B -m tools.audio_sync.wifi.acoustic calibrate colocated.wav cal.json --origin measured --clock $recorder --uncertainty-us $boundUs --count 31
python -B -m tools.audio_sync.wifi.acoustic analyze speakers.wav lag.json --calibration cal.json --origin measured --clock $recorder --delay-ms 120 --trim-ms 0 --count 31
```

Positive lag means the panel is late. Review median, absolute p95, worst
absolute lag plus uncertainty, drift and each marker. Missing, ambiguous or
clipped markers block a result. Apply any suggested change manually and
remeasure after restarts, reconnects, artwork transfers and a long run.
The earlier 1 ms engineering goal needs worst absolute lag plus uncertainty
within that limit. A suggested value or a stable buffer cannot prove it.
If the panel is late at minimum delay, this path cannot advance it further
while keeping the main path untouched. A changing Bluetooth delay can also
prevent a fixed setting from holding.

## Reproducible host checks

Run `python -B -m pytest -q -ra tests/test_audio_wifi_*.py` in Linux with
pytest, NumPy, cryptography, g++ and libmbedtls-dev 2.x. The C++ receiver
harness uses the same session, decryption, buffer and playout headers.
Missing optional prerequisites cause explicit skips. Use the following in
a fresh private working directory with `repo` set to the checkout path.

```sh
g++ -O2 -Wall -Wextra -Werror -std=c++11 "$repo/tools/audio_sync/wifi/tests/test_playout.cpp" -o playout
./playout --soak
g++ -O2 -Wall -Wextra -Werror -std=c++11 "$repo/tools/audio_sync/wifi/tests/receiver.cpp" -lmbedcrypto -o receiver
python "$repo/tools/audio_sync/wifi/link.py" --new-key test.key
python -c "import sys; sys.stdout.buffer.write(bytes.fromhex(open('test.key').read()))" | ./receiver --udp 7 &
pid=$!
sleep 1
python "$repo/tools/audio_sync/wifi/sender.py" --test-tone 4 --key test.key --delay-ms 120
wait "$pid"
```

This receiver binds only to localhost, counts nonzero renders, and never
opens a speaker. The diagnostic tone is restricted to localhost.

### Wire format

Each datagram is `BWA1`, 12 random nonce bytes, AES-256-GCM ciphertext
and a 16-byte tag. The four magic bytes are associated data. Python uses
cryptography and the receiver uses mbedTLS. Header `<QQIIHHBBH` is little
endian session, receiver epoch, sequence, underruns, target ms, depth,
type, rendering flag and reserved zero. A probe (1) requests a status (2)
with the same session and challenge. A validated reply from the configured
address enables audio (3). Stop (4) clears queued data. Controls are 64
bytes. Audio adds 960 bytes. The receiver binds to one source tuple and
session, rejects duplicate or retired frames, and rotates its epoch on
timeout. It expires after 350 ms without accepted PCM or 800 ms without
initial PCM. Probes run every 250 ms and cannot keep an old queue alive.
All of this is separate from the Bluetooth pairing and artwork protocols.

### Evidence and attribution

Codex integrated and tested the Windows and panel code in a separate
checkout from `0d3c3f9`. Codex collaborators covered WASAPI and Tk, the
panel worker and builds, and the playout, host UI and acoustic tests.
Claude Code's December 20 project review suggested checking prefill,
clock drift and silent-gap recovery. Codex verified those cases on the
host. No AI review, host metric or firmware compilation establishes
physical playback or synchronized sound.
