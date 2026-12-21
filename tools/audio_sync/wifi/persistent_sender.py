"""Windows BM83 mirror for unattended operation. No action on import.

  python -B persistent_sender.py run --host <panel-ip> --key <private-file>
  python -B persistent_sender.py start --host <panel-ip> --key <private-file>
  python -B persistent_sender.py enable --host <panel-ip> --key <private-file>
  python -B persistent_sender.py status
  python -B persistent_sender.py stop
  python -B persistent_sender.py disable

Run stays in the foreground. Start launches a hidden copy for this session.
Enable creates a per-user Startup shortcut for future sign-ins only. Keep this
directory (including capture.py, sender.py and link.py), Python and the key at
stable paths. The shortcut contains the private address and key PATH only.
Stop ends this session. Disable removes the shortcut and requests a stop.
Stop before changing the target or timing. The default buffer is 150 ms.

All audio sent to the default Speakers (BM83) multimedia endpoint can be
mirrored, including notifications. No microphone or PCM files are used.
Only the copy is leveled, up to 32x and at most 10000 PCM16 peak. Control
listening volume on the panel. The link can confirm packets and buffering,
but cannot measure speaker loudness or acoustic synchronization.
"""
import argparse
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __package__:
    from .capture import BLOCK, CaptureError, FRAMES, loopback
    from .link import Link, read_key
    from .sender import DELAYS, LOCAL, Relay, SenderError, Settings, TRIMS
else:
    from capture import BLOCK, CaptureError, FRAMES, loopback
    from link import Link, read_key
    from sender import DELAYS, LOCAL, Relay, SenderError, Settings, TRIMS


DELAY_MS = 150
TARGET = 10_000
MAX_GAIN = 32
FADE = 4 * FRAMES
SHORTCUT = "BM83 CrowPanel audio.lnk"


class Leveler:
    """10 ms peak lookahead within the current block. No extra queued audio."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.fade = self.quiet = 0
        self.gain = None

    def apply(self, raw):
        samples = BLOCK.unpack(raw)
        peak = max(map(abs, samples))
        if peak <= 32:
            # Do not train gain on zeros or raise the digital noise floor.
            self.quiet += 1
            if self.quiet >= 10:
                self.reset()
            return raw
        self.quiet = 0
        # Ramp the boost allowance from unity to 32x between peaks 32 and 128.
        ceiling = min(MAX_GAIN, 1 + (peak - 32) * (MAX_GAIN - 1) / 96)
        wanted = min(TARGET / peak, ceiling)
        # Reduce immediately for transients. Recover by at most 4% per block
        # with sample interpolation, avoiding sudden jumps in quiet passages.
        first = min(wanted, self.gain) if self.gain is not None else wanted
        self.gain = min(wanted, first * 1.04)
        step = (self.gain - first) / FRAMES
        fade = self.fade
        self.fade = min(FADE, fade + FRAMES)
        return BLOCK.pack(*(round(x * (first + step * i) * min(1, (fade + i) / FADE))
                            for i, x in enumerate(samples)))


class LeveledLink(Link):
    """Keep BWA1 unmodified. Apply gain after the existing trim and gap policy."""

    def __init__(self, *args):
        super().__init__(*args)
        self.leveler = Leveler()

    def tick(self):
        previous = self.epoch if self.connected else None
        super().tick()
        if previous != self.epoch:
            self.leveler.reset()

    def send_after_tick(self, mono):
        if self.connected:
            super().send_after_tick(self.leveler.apply(mono))


class MirrorRelay(Relay):
    """Absorb short Windows batches without resetting the receiver."""

    max_pending = 4  # 40 ms. Stall and discontinuity checks still apply.

    def next_deadline(self, now):
        # Keep the 10 ms source clock. Charging every late wakeup to the
        # next block grows the queue even with steady WASAPI input.
        # Allow a bounded correction, with at most one block per poll.
        if not self.next_send:
            return now + .010
        # Recover one millisecond per queued block after repeated late wakes.
        interval = .009 if self.pending else .010
        return max(self.next_send + interval, now + .005)


class Mirror:
    """One owner of WASAPI and BWA1, with bounded queues in sender.Relay."""

    def __init__(self, settings, stopped, report):
        self.settings, self.stopped, self.report = settings, stopped, report
        self.identity = None

    def session(self):
        self.report("waiting for panel")
        relay = MirrorRelay(self.settings, LeveledLink)
        try:
            while not self.stopped():
                current = relay.link
                current.tick()
                if not current.connected:
                    self.report("waiting for panel")
                    time.sleep(.04)
                    continue
                with loopback() as source:
                    if self.identity is None:
                        self.identity = source.identity
                    if source.identity != self.identity:
                        raise CaptureError("BM83 identity changed")
                    self.pump(source, relay)
                if current is relay.link:
                    return
                # Relay already created a fresh session after a capture gap.
                # Keep its pending probe instead of dropping the start of a song.
        finally:
            relay.close()

    def pump(self, source, relay):
        # Relay can renew its link in place after an input gap. Reset capture
        # timing and trim so time spent waiting for the new peer's response
        # cannot trigger another restart when WASAPI reopens.
        relay.last_poll = None
        relay.next_send = 0
        relay.had_audio = False
        relay.gap(source)
        due = 0
        while not self.stopped() and relay.link.connected:
            now = time.monotonic()
            relay.step(source, now, self.stopped)
            if now >= due and relay.link.connected:
                self.report("linked", **relay.snapshot())
                due = now + 1
            time.sleep(.001)

    def run(self):
        while not self.stopped():
            try:
                self.session()
            except CaptureError:
                self.report("waiting for the original BM83 output")
            except (OSError, ValueError, RuntimeError):
                # Covers network loss and Link's deliberate sequence rollover.
                # Never include file contents, endpoint IDs or raw exceptions.
                self.report("retrying, check network and key file")
            for _ in range(10):
                if self.stopped():
                    return
                time.sleep(.1)


@contextmanager
def lease(root):
    """Nonblocking one-byte lock. Windows releases it if the sender dies."""
    import msvcrt
    with (root / "running.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno != errno.EACCES:
                raise
            yield False
            return
        try:
            yield True
        finally:
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def running(root):
    if not (root / "running.lock").exists():
        return False
    with lease(root) as available:
        return not available


class Control:
    """Only control files and low-rate status counters live in LocalAppData."""

    def __init__(self, root):
        self.root = root
        self.stop = root / "stop"
        self.stop.unlink(missing_ok=True)
        self.check_due = self.report_due = 0
        self.phase = None
        self.done = False

    def stopped(self):
        now = time.monotonic()
        if not self.done and now >= self.check_due:
            self.done = self.stop.exists()
            self.check_due = now + .05
        return self.done

    def report(self, phase, **counters):
        now = time.monotonic()
        if self.phase == phase and now < self.report_due:
            return
        self.phase, self.report_due = phase, now + 2
        data = dict(phase=phase, updated=int(time.time()), **counters)
        tmp = self.root / "status.tmp"
        tmp.write_text(json.dumps(data), encoding="ascii")
        try:
            tmp.replace(self.root / "status.json")
        except PermissionError:
            pass  # A concurrent status command may have the old file open.


def request_stop(root):
    if running(root):
        (root / "stop").touch()
        for _ in range(60):
            time.sleep(.1)
            if not running(root):
                return
        raise SenderError("The sender has not confirmed shutdown. Check status.")


def status(root, shortcut):
    result = dict(running=running(root), startup=shortcut.exists())
    if result["running"]:
        try:
            data = json.loads((root / "status.json").read_text(encoding="ascii"))
            result["report"] = data
        except (FileNotFoundError, json.JSONDecodeError):
            result["report"] = {"phase": "starting"}
    return result


def shortcut_path():
    import winreg
    folder_key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, folder_key) as key:
        directory = Path(winreg.QueryValueEx(key, "Startup")[0])
    return directory / SHORTCUT


def command(settings):
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        raise SenderError("This Python environment has no pythonw.exe.")
    return [str(pythonw), "-B", str(Path(__file__).resolve()), "run",
            "--host", settings.host, "--key", settings.key,
            "--delay-ms", str(settings.delay), "--trim-ms", str(settings.trim)]


def configure_shortcut(shortcut, cmd):
    # No string interpolation of owner-supplied paths into PowerShell code.
    if cmd and shortcut.exists():
        raise SenderError("Startup already exists. Disable before replacing it.")
    if not cmd and not shortcut.exists():
        return
    script = """
    $ErrorActionPreference = 'Stop'
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut($env:BM83_SHORTCUT)
    $description = 'Copy Speakers (BM83) to the paired CrowPanel'
    if (!$env:BM83_PYTHON) {
        if ($lnk.Description -ne $description -or $lnk.Arguments -notlike '*persistent_sender.py* run --host *') {
            throw 'Unrecognized shortcut. No change.'
        }
        exit 0
    }
    $lnk.TargetPath = $env:BM83_PYTHON
    $lnk.Arguments = $env:BM83_ARGS
    $lnk.Description = $description
    $lnk.Save()
    """
    env = dict(os.environ, BM83_SHORTCUT=str(shortcut), BM83_PYTHON=cmd[0] if cmd else "",
               BM83_ARGS=subprocess.list2cmdline(cmd[1:]) if cmd else "")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                   env=env, check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    if not cmd:
        shortcut.unlink()
    elif not shortcut.is_file():
        raise SenderError("Could not verify the Startup shortcut.")


def start(root, cmd):
    if running(root):
        raise SenderError("Already running. Stop before changing settings.")
    child = subprocess.Popen(cmd, creationflags=subprocess.CREATE_NO_WINDOW,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        time.sleep(.1)
        if child.poll() is not None:
            break
        if running(root):
            return
    raise SenderError("Background startup unconfirmed. Check status or use run.")


def run(root, settings):
    root.mkdir(parents=True, exist_ok=True)
    with lease(root) as acquired:
        if not acquired:
            raise SenderError("Another sender is already running.")
        ctrl = Control(root)
        try:
            Mirror(settings, ctrl.stopped, ctrl.report).run()
        except KeyboardInterrupt:
            pass  # session() has already closed the link and released WASAPI.


def validated(args):
    if args.host == LOCAL:
        raise SenderError("Specify the paired panel's private LAN address.")
    settings = Settings(args.host, args.key, args.delay_ms, 100, args.trim_ms)
    settings.validate()
    path = Path(args.key)
    if path.drive.startswith("\\\\"):
        raise SenderError("Use a local pairing key file.")
    key = path.resolve(strict=True)
    if key.drive.startswith("\\\\") or not key.is_file():
        raise SenderError("Use a local pairing key file.")
    if any((p / ".git").exists() for p in key.parents):
        raise SenderError("Keep the pairing key outside Git.")
    read_key(key)
    return Settings(args.host, str(key), args.delay_ms, 100, args.trim_ms)


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True, dest="action")
    for name in ("run", "start", "enable"):
        options = commands.add_parser(name)
        options.add_argument("--host", required=True, help="Paired panel private IPv4 address")
        options.add_argument("--key", required=True, help="Local path to the private BWA1 key")
        options.add_argument("--delay-ms", type=int, choices=DELAYS, default=DELAY_MS)
        options.add_argument("--trim-ms", type=int, choices=TRIMS, default=0)
    for name in ("status", "stop", "disable"):
        commands.add_parser(name)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    if sys.platform != "win32":
        print("Requires Windows.", file=sys.stderr)
        return 2
    root = Path(os.environ["LOCALAPPDATA"]) / "BM83CrowPanel"
    try:
        if args.action == "run":
            run(root, validated(args))
        elif args.action == "start":
            start(root, command(validated(args)))
        elif args.action == "enable":
            configure_shortcut(shortcut_path(), command(validated(args)))
        elif args.action == "disable":
            request_stop(root)
            configure_shortcut(shortcut_path(), None)
        elif args.action == "stop":
            request_stop(root)
        print(json.dumps(status(root, shortcut_path()), sort_keys=True))
        return 0
    except SenderError as exc:
        print(exc, file=sys.stderr)
    except (ValueError, OSError, subprocess.SubprocessError):
        print("Check the private key file and local Windows permissions.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
