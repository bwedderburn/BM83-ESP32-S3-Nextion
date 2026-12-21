# V3.0 shared GPIO17 speaker candidate

**Build and review only.** This variant targets the 7-inch non-Advance
CrowPanel V3.0 with the existing battery divider and stock speaker socket.
The controller and both DACs keep their existing paths. Staging does not
program a device, change the stock application or enable startup.

## Power and audio limits

GPIO17 serves as both ADC input and amplifier data. BCLK is GPIO42 and WS is
GPIO18. The charger status pin has no connection to the MCU. The stock app
reported around 4.1 V, 100% and even a change in inferred power source.
The battery connection during individual historical trials is uncertain.
Those reports establish neither cell presence nor battery-only operation.
A separate RAM diagnostic observed a change in GPIO17 readings after I²S.
The clock loading check can reject suspect readings. It cannot establish
cell presence or software-only recovery with a battery attached.

At startup the gauge reads **Unavailable** and the speaker is off. The
power choices under **Settings → Speaker** are manual declarations. Leave
both unselected if unsure. Power down before any change in power wiring.

* **USB only / No battery** is for a panel powered from USB with the
  battery physically disconnected. Select it, then **Listen**. The gauge
  stays unavailable. The software skips ADC initialization, probing and
  polling. Off, sleep, a fault or a restart clears listening permission.
  A new boot is required to select a battery after choosing USB. The
  speaker may reconnect to a returning source within a listening session.
* **Battery fitted / Gauge only** keeps the speaker locked for that boot,
  including while charging. It uses conservative sleep timings. There is
  no charging bolt or inferred supply report. A failed loading check
  retries after ten seconds. Once it passes, three distinct stable readings
  are required. Missing, out-of-range or expired samples blank the display.
  The loading ratio is a rejection check specific to one panel. It does
  not establish calibration, state of charge or safe battery operation.
  A real-cell comparison with a reference is still needed.

**Speaker volume** changes the local mono copy in five-point steps. The
default is 75% on each boot. Start low for a first physical trial. The
gain follows the square of the control, with a short ramp and a PCM peak
limit of 10000. Mute leaves the session selected. Unmute from zero
starts at 5%. The lower transport row still sends commands to the BM83.
The digital limit does not establish speaker power or acoustic volume.

## Windows source

Use the existing Windows Python environment and keep `capture.py`,
`link.py`, `sender.py` and `persistent_sender.py` together. The PC must
remain awake, with **Speakers (BM83)** as the default multimedia render
endpoint. WASAPI loopback includes other apps routed there. Exclusive
or protected playback may be absent. Direct phone-to-BM83 audio bypasses
the PC. Only Wi-Fi carries the second copy. USB supplies power in this
configuration and is also used for programming and diagnostics.

The panel needs its committed Wi-Fi network, a reachable private IPv4
address and UDP port 45839. Use a stable address. Pair with a unique
private key outside Git. The same key belongs in the build and sender.
Do not run the desktop sender and unattended sender at the same time.

After separate installation approval and verification, a foreground launch
from the repository root would use the paired address and local file path.

```powershell
python -B tools/audio_sync/wifi/persistent_sender.py run --host <panel-ip> --key <private-key-file>
```

* `start` with the same arguments launches a hidden copy for this session.
  `enable` creates a shortcut for future Windows sign-ins only. Keep the
  Python, script and key paths stable. Neither action is part of a build.
* `status` shows the process lock, shortcut presence and latest counters.
  A shortcut alone cannot confirm a successful sign-in launch. The peak
  meter reflects input level. Playing refers to buffered packets.
* `stop` ends the running sender. `disable` also removes its own shortcut.
  Stop and restart to change a pinned endpoint identity or destination.

The sender waits for the paired receiver before capture. It can boost quiet
audio by up to 32 times and limits peaks. The default buffer is 150 ms.
Use `--delay-ms` and `--trim-ms` only after measuring the two outputs.
See [acoustic timing](../../README.md#measure-once-both-speakers-sound).
A buffer setting alone cannot establish synchronization.

## Staging and acceptance

Use `stage.py <new-external-folder> --key-file <private-key-file>`
in this directory with the existing toolchain. It generates a separate
PlatformIO build tree and refuses existing destinations. Protect generated
sources, paired binaries and flash copies as private material. The stock
source, GPIO38 overlay and normal upload procedure remain separate.
The overlay sets Arduino core debug logging to zero to reduce the flash
footprint. The application's own serial heartbeats remain available.

Before any programming, identify the exact panel and compare two complete
flash reads. Check the image digest, partition map and full affected sectors
including any nonempty bytes beyond the previous app. Preserve an exact
restoration image for all affected sectors and rehearse it against the
original. There is only one application slot on the reviewed target.
Never assume the unused slot tail is erased.

Host tests cover the source bridge, paired C++ playout, gain, power choices
and staging. A previous RAM-only listening trial used a different receiver.
Physical acceptance still requires the integrated image, speaker and
transport checks, simultaneous artwork, disconnect/rejoin, recovery and a
common-clock acoustic measurement. Battery-only listening remains on hold.

Codex implemented the overlay and sender. Parallel Codex reviews covered
the Windows path, RAM diagnostics, backup and host LVGL interaction.
The project handoff records the distinction between simulated and physical
results. No independent approval is implied.
