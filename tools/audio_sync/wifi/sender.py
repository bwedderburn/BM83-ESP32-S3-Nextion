"""BM83 Windows sender. Starts stopped. No PCM is written to disk.

python -B tools/audio_sync/wifi/sender.py --probe 4
python -B tools/audio_sync/wifi/sender.py --test-tone 4 --key path/to/key
python -B tools/audio_sync/wifi/sender.py --host 192.168.1.14 --key path/to/key

The receiver buffers 40–250 ms in 10 ms steps. Optional sender trim adds
0–9 ms in 48-sample steps. Neither control can advance the Windows signal
or guarantee acoustic alignment. Trim history is discarded at boundaries.
"""
import argparse
from collections import deque
from dataclasses import dataclass, replace
from ipaddress import IPv4Address, IPv4Network
import json
import math
import sys
import threading
import time

if __package__:
    from .capture import BLOCK, ENDPOINT, FRAMES, RATE, CaptureError, loopback
else:
    from capture import BLOCK, ENDPOINT, FRAMES, RATE, CaptureError, loopback


LOCAL = "127.0.0.1"
DELAYS = tuple(range(40, 251, 10))
TRIMS = tuple(range(10))
PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
GAP = 0.040


class SenderError(RuntimeError):
    pass


def link_factory(*args):
    try:
        if __package__:
            from .link import Link
        else:
            from link import Link
    except ImportError as exc:
        raise SenderError("Install the sender dependencies before streaming.") from exc
    return Link(*args)


@dataclass(frozen=True)
class Settings:
    host: str
    key: str
    delay: int
    volume: int
    trim: int = 0

    def validate(self):
        try:
            addr = IPv4Address(self.host)
        except ValueError as exc:
            raise SenderError("Enter one private IPv4 address.") from exc
        if self.host != LOCAL and (not any(addr in net for net in PRIVATE) or addr.packed[-1] in (0, 255)):
            raise SenderError("Use one private LAN receiver address or 127.0.0.1 for a local test.")
        if not self.key.strip():
            raise SenderError("Choose the shared key file.")
        if type(self.delay) is not int or type(self.trim) is not int or self.delay not in DELAYS or self.trim not in TRIMS:
            raise SenderError("Choose a 40–250 ms buffer and 0–9 ms trim.")
        if not 0 <= self.volume <= 100:
            raise SenderError("Invalid copy level.")


def attenuate(block, percent):
    if len(block) != BLOCK.size or not 0 <= percent <= 100:
        raise SenderError("Invalid PCM block or level.")
    if percent == 100:
        return block
    return BLOCK.pack(*(round(sample * percent / 100) for sample in BLOCK.unpack(block)))


class FineDelay:
    """Shift the copy by 48 PCM16 samples per millisecond without changing packet cadence."""

    def __init__(self, trim):
        self.width = trim * (RATE // 1000) * 2
        self.reset()

    def reset(self):
        self.tail = bytes(self.width)
        self.context = None

    def poll(self, link, level):
        link.tick()
        context = (link.epoch if link.connected else None, level)
        changed = self.context is not None and context != self.context
        if changed:
            self.reset()
        self.context = context
        return changed

    def apply(self, block):
        if self.context is None or not self.context[0] or not self.context[1]:
            return bytes(BLOCK.size)
        if not self.width:
            return block
        shifted = self.tail + block[:-self.width]
        self.tail = block[-self.width:]
        return shifted


def metrics(link):
    return dict(connected=link.connected, playing=link.playing, sent=link.sent,
                depth=link.depth, underruns=link.underruns)


def probe(seconds):
    """Capture only. No network initialization or key file access."""
    blocks = nonzero = peak = squares = 0
    with loopback() as source:
        converter = source.converter
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            data = source.read()
            if not data:
                time.sleep(.002)
            for block in data:
                values = BLOCK.unpack(block)
                amplitude = max(map(abs, values))
                peak = max(peak, amplitude)
                nonzero += amplitude > 0
                squares += sum(x * x for x in values)
                blocks += 1
        duration = time.monotonic() - started
    return dict(mode="capture-only", endpoint=ENDPOINT, elapsed_s=round(duration, 3),
                source_hz=converter.rate, channels=converter.channels, bits=converter.bits,
                source_frames=source.frames, packets=source.packets, silent_packets=source.silent,
                initial_flags=source.initial_flags, discontinuities=source.discontinuities,
                timestamp_errors=source.timestamp_errors, output_hz=RATE, mono_blocks=blocks,
                nonzero_blocks=nonzero, peak_pcm16=peak, rms_pcm16=round(math.sqrt(squares / max(1, blocks * FRAMES)), 2))


def tone(seconds, settings, factory=link_factory):
    """A finite local transport check. It never opens an audio endpoint."""
    settings.validate()
    if settings.host != LOCAL:
        raise SenderError("The diagnostic tone is restricted to 127.0.0.1.")
    block = BLOCK.pack(*(round(4096 * math.sin(2 * math.pi * 600 * i / RATE)) for i in range(FRAMES)))
    block = attenuate(block, settings.volume)
    trim = FineDelay(settings.trim)
    link = factory(LOCAL, settings.key, settings.delay)
    try:
        started = due = time.monotonic()
        while (now := time.monotonic()) - started < seconds:
            trim.poll(link, settings.volume)
            if now >= due:
                link.send_after_tick(trim.apply(block))
                due = max(due + .010, now + .008)
            else:
                time.sleep(.002)
        return dict(mode="localhost-tone", seconds=seconds, trim_ms=settings.trim, **metrics(link))
    finally:
        trim.reset()
        link.close()


class Relay:
    """Bound pending audio and use a new session after any input gap."""

    max_pending = 2

    def next_deadline(self, now):
        return now + .008

    def __init__(self, settings, factory=link_factory):
        settings.validate()
        self.open = lambda: factory(settings.host, settings.key, settings.delay)
        self.trim = FineDelay(settings.trim)
        self.link = self.open()
        self.level = settings.volume
        self.pending = deque()
        self.last_poll = self.last_packet = None
        self.next_send = 0
        self.restart = False
        self.had_audio = False
        self.peak = self.restarts = self.dropped = 0
        self.state = "Waiting for audio packets"

    def close(self):
        self.trim.reset()
        self.pending.clear()
        self.peak = 0
        if self.link is not None:
            old, self.link = self.link, None
            old.close()

    def gap(self, source):
        self.trim.reset()
        self.dropped += len(self.pending)
        self.pending.clear()
        source.converter.reset()
        self.restart = self.had_audio
        self.last_packet = None
        self.peak = 0
        self.state = "No packets"

    def _read(self, source, now):
        stalled = self.last_poll is not None and now - self.last_poll >= GAP
        self.last_poll = now
        if stalled or (self.last_packet is not None and now - self.last_packet >= GAP):
            self.gap(source)
        # Drain only the bounded WASAPI buffer. Never send a delayed catch-up burst.
        for _ in range(32):
            before = source.packets, source.discontinuities, source.silent
            blocks = source.read()
            if source.packets == before[0]:
                break
            if stalled or source.discontinuities != before[1]:
                self.dropped += len(blocks)
                self.gap(source)
                continue
            self.last_packet = now
            self.state = "Windows silence" if source.silent != before[2] else "Capturing"
            self.pending.extend(blocks)
        else:
            raise CaptureError("Windows audio did not drain in time. Restart the sender.")
        if len(self.pending) > self.max_pending:
            newest = self.pending[-1]
            self.pending.pop()
            self.gap(source)
            self.pending.append(newest)
            self.last_packet = now
            self.state = "Resuming"

    def step(self, source, now, stopped):
        if self.trim.poll(self.link, self.level):
            self.dropped += len(self.pending)
            self.pending.clear()
            source.converter.reset()
            self.peak = 0
        self._read(source, now)
        if stopped():
            self.trim.reset()
            self.pending.clear()
            return
        if not self.pending or now < self.next_send:
            return
        audio = attenuate(self.pending.popleft(), self.level)
        if self.restart:
            self.close()
            self.link = self.open()
            self.restarts += 1
            self.restart = False
        if self.trim.context is None:
            self.trim.poll(self.link, self.level)
        peak = max(map(abs, BLOCK.unpack(audio)))
        self.peak = max(self.peak, peak)
        if not stopped():
            self.link.send_after_tick(self.trim.apply(audio))
            self.had_audio = True
            self.next_send = self.next_deadline(now)

    def snapshot(self):
        report = dict(source=self.state, peak=self.peak, restarts=self.restarts, dropped=self.dropped, **metrics(self.link))
        self.peak = 0
        return report


def describe_error(exc):
    if isinstance(exc, (SenderError, CaptureError)):
        return str(exc)
    if isinstance(exc, (ValueError, OSError)):
        return "Check the receiver address, network and shared key file."
    return f"Sender stopped ({type(exc).__name__}). Check the endpoint and receiver."


class Worker(threading.Thread):
    """Keep capture, link and close on this thread. The GUI polls immutable snapshots."""

    def __init__(self, settings):
        super().__init__(daemon=False)
        self.settings = settings
        self.volume = settings.volume
        self.halt = threading.Event()
        self.report = self.error = None

    def run(self):
        try:
            with loopback() as source:
                if self.halt.is_set():
                    return
                relay = Relay(self.settings)
                try:
                    self._pump(source, relay)
                finally:
                    relay.close()
        except Exception as exc:
            self.error = describe_error(exc)

    def _pump(self, source, relay):
        due = 0
        while not self.halt.is_set():
            now = time.monotonic()
            relay.level = self.volume
            relay.step(source, now, self.halt.is_set)
            if now >= due:
                self.report = relay.snapshot()
                due = now + .1
            # CPython on Windows uses a high-resolution timer for sleep.
            # Short Event.wait timeouts can round up past the 10 ms period.
            time.sleep(.002)


def _duration(text):
    value = float(text)
    if not .5 <= value <= 30:
        raise argparse.ArgumentTypeError("choose 0.5 to 30 seconds")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description="BM83 Windows audio sender. The GUI opens stopped.")
    parser.add_argument("--host", default="", help="Receiver private IPv4 address")
    parser.add_argument("--key", default="", help="Path to the shared key file")
    parser.add_argument("--delay-ms", type=int, choices=DELAYS, default=120)
    parser.add_argument("--trim-ms", type=int, choices=TRIMS, default=0, help="Additional sender delay, 0–9 ms")
    parser.add_argument("--volume", type=int, default=20, help="Copy level, 0 to 100 percent")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--probe", type=_duration, metavar="SECONDS", help="Read the BM83 mix in memory without sending")
    modes.add_argument("--test-tone", type=_duration, metavar="SECONDS", help="Synthetic 600 Hz to 127.0.0.1 only")
    args = parser.parse_args(argv)
    if not 0 <= args.volume <= 100:
        parser.error("volume must be 0 to 100 percent")
    settings = Settings(args.host.strip(), args.key, args.delay_ms, args.volume, args.trim_ms)
    try:
        if args.probe:
            print(json.dumps(probe(args.probe), sort_keys=True))
        elif args.test_tone:
            report = tone(args.test_tone, replace(settings, host=settings.host or LOCAL))
            print(json.dumps(report, sort_keys=True))
            return 0 if report["connected"] else 1
        else:
            gui(settings)
    except Exception as exc:
        print(describe_error(exc), file=sys.stderr)
        return 2
    return 0


class Dashboard:
    """Tk owns all widgets. Start and resume are the only actions that create workers."""

    def __init__(self, root, settings):
        import tkinter as tk
        from tkinter import ttk

        self.root, self.ttk = root, ttk
        self.worker = None
        self.muted = self.closing = False
        self.host = tk.StringVar(root, settings.host)
        self.key = tk.StringVar(root, settings.key)
        self.delay = tk.StringVar(root, str(settings.delay))
        self.trim = tk.StringVar(root, str(settings.trim))
        self.volume = tk.DoubleVar(root, settings.volume)
        self.status = tk.StringVar(root, "Stopped")
        self.message = tk.StringVar(root, "Choose a receiver and key file. Start only when ready to share this output.")
        self.details = tk.StringVar(root)
        self.level = tk.DoubleVar(root)
        self.level_text = tk.StringVar(root)
        self.percent = tk.StringVar(root, f"{settings.volume}%")
        self._style()
        self._layout()
        self._clear()
        self._controls()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(75, self.poll)

    def _style(self):
        root = self.root
        root.title("BM83 wireless speaker")
        root.configure(background="#f3f6f9")
        root.columnconfigure(0, weight=1)
        style = self.ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), foreground="#172e43", background="#f3f6f9")
        style.configure("TButton", padding=(12, 7))
        style.configure("TEntry", padding=6)
        style.configure("TCombobox", padding=5)
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 17))
        style.configure("Data.TLabel", font=("Segoe UI Semibold", 10), foreground="#00665e")
        style.configure("Muted.TLabel", foreground="#455972")
        style.configure("Primary.TButton", background="#00665e", foreground="white")
        style.map("Primary.TButton", background=[("disabled", "#ced7df"), ("active", "#004d47")],
                  foreground=[("disabled", "#4b5a66")])
        style.configure("Horizontal.TProgressbar", background="#009184", troughcolor="#dce5eb")

    def _layout(self):
        ttk = self.ttk
        box = ttk.Frame(self.root, padding=(24, 20))
        box.grid(sticky="nsew")
        box.columnconfigure(1, weight=1)
        ttk.Label(box, text="BM83 wireless speaker", style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(box, textvariable=self.status, style="Data.TLabel").grid(row=0, column=2, sticky="e")
        ttk.Label(box, text=f"Source   {ENDPOINT}   ·   Windows default output", style="Data.TLabel").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(13, 3))
        ttk.Label(box, text="Shares every sound played through this output, including notifications.",
                  style="Muted.TLabel").grid(row=2, column=0, columnspan=3, sticky="w", pady=(0, 12))
        for row, label in enumerate(("Receiver IPv4", "Shared key file", "Buffer (ms)", "Copy volume"), start=3):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", padx=(0, 15), pady=9)
        self.address = ttk.Entry(box, textvariable=self.host, width=38)
        self.address.grid(row=3, column=1, columnspan=2, sticky="ew")
        self.key_path = ttk.Entry(box, textvariable=self.key, width=36)
        self.key_path.grid(row=4, column=1, sticky="ew")
        self.browse = ttk.Button(box, text="Browse…", command=self.choose_key)
        self.browse.grid(row=4, column=2, padx=(10, 0), sticky="ew")
        timing = ttk.Frame(box)
        timing.grid(row=5, column=1, columnspan=2, sticky="w")
        self.buffer = ttk.Combobox(timing, values=DELAYS, textvariable=self.delay, width=6, state="readonly")
        self.buffer.grid(row=0, column=0)
        ttk.Label(timing, text="+   Trim (ms)").grid(row=0, column=1, padx=14)
        self.fine = ttk.Combobox(timing, values=TRIMS, textvariable=self.trim, width=5, state="readonly")
        self.fine.grid(row=0, column=2)
        ttk.Scale(box, from_=0, to=100, variable=self.volume, command=self.change_level).grid(
            row=6, column=1, sticky="ew")
        ttk.Label(box, textvariable=self.percent, style="Data.TLabel").grid(row=6, column=2, sticky="e")
        ttk.Label(box, text="Copy peak").grid(row=7, column=0, sticky="w", pady=(8, 14))
        ttk.Progressbar(box, maximum=60, variable=self.level).grid(row=7, column=1, sticky="ew", pady=(8, 14))
        ttk.Label(box, textvariable=self.level_text).grid(row=7, column=2, sticky="e", pady=(8, 14))
        ttk.Separator(box).grid(row=8, column=0, columnspan=3, sticky="ew")
        ttk.Label(box, textvariable=self.message, wraplength=535, anchor="w").grid(
            row=9, column=0, columnspan=3, sticky="ew", pady=(13, 3))
        ttk.Label(box, textvariable=self.details, style="Muted.TLabel", wraplength=535).grid(
            row=10, column=0, columnspan=3, sticky="ew", pady=(0, 16))
        row = ttk.Frame(box)
        row.grid(row=11, column=0, columnspan=3, sticky="ew")
        row.columnconfigure(0, weight=1)
        self.start_button = ttk.Button(row, text="Start sharing", command=self.start, style="Primary.TButton")
        self.start_button.grid(row=0, column=0, sticky="ew")
        self.mute_button = ttk.Button(row, text="Mute", command=self.toggle_mute)
        self.mute_button.grid(row=0, column=1, padx=10)
        self.stop_button = ttk.Button(row, text="Stop", command=self.stop)
        self.stop_button.grid(row=0, column=2)
        self.root.update_idletasks()
        self.root.minsize(self.root.winfo_reqwidth(), self.root.winfo_reqheight())

    def choose_key(self):
        from tkinter.filedialog import askopenfilename
        path = askopenfilename(parent=self.root, title="Select your private sharing key")
        if path:
            self.key.set(path)

    def change_level(self, _value):
        percent = round(self.volume.get())
        self.percent.set(f"{percent}%")
        if self.worker:
            self.worker.volume = percent

    def _controls(self):
        running = self.worker is not None
        stopping = running and self.worker.halt.is_set()
        for field in (self.address, self.key_path, self.browse):
            field.configure(state="disabled" if running else "normal")
        for field in (self.buffer, self.fine):
            field.configure(state="disabled" if running else "readonly")
        self.start_button.configure(state="disabled" if running or self.muted else "normal")
        state = "normal" if (running or self.muted) and not stopping else "disabled"
        self.mute_button.configure(text="Resume" if self.muted else "Mute", state=state)
        self.stop_button.configure(state=state)

    def _clear(self):
        self.level.set(0)
        self.level_text.set("— dBFS")
        self.details.set("No stream   ·   Copy volume leaves the Windows output level unchanged.")

    def start(self):
        if self.worker or self.closing:
            return
        settings = Settings(self.host.get().strip(), self.key.get(), int(self.delay.get()),
                            round(self.volume.get()), int(self.trim.get()))
        try:
            settings.validate()
            worker = Worker(settings)
            worker.start()
        except Exception as exc:
            self.message.set(describe_error(exc))
            return
        self.worker, self.muted = worker, False
        self.status.set("Starting")
        self.message.set("Checking the default BM83 output…")
        self._controls()

    def stop(self, mute=False):
        self.muted = mute
        if self.worker:
            self.worker.halt.set()
            self.status.set("Stopping")
        else:
            self._finish(None)
        self._controls()

    def toggle_mute(self):
        if self.muted:
            self.start()
        elif self.worker:
            self.stop(mute=True)

    def _finish(self, error):
        self.worker = None
        self._clear()
        if error:
            self.muted = False
        self.status.set("Muted" if self.muted else "Stopped")
        self.message.set(error or ("Capture and streaming paused. Resume starts a new session."
                                   if self.muted else "Capture and streaming stopped."))
        self._controls()

    def _display(self, report):
        db = 20 * math.log10(report["peak"] / 32768) if report["peak"] else None
        self.level.set(max(0, db + 60) if db is not None else 0)
        self.level_text.set(f"{db:.1f} dBFS" if db is not None else "— dBFS")
        peer = "Local test peer" if self.worker.settings.host == LOCAL else "Receiver"
        if not report["connected"]:
            self.status.set("Waiting for peer")
            state = "waiting for authentication"
        else:
            self.status.set("Sharing")
            state = "reports rendering" if report["playing"] else "authenticated, waiting for playback"
        self.message.set(f"{report['source']}   ·   {peer} {state}")
        self.details.set(f"Sent {report['sent']}   ·   Buffered {10 * report['depth']} ms   ·   "
                         f"Underruns {report['underruns']}   ·   Restarts {report['restarts']}   ·   "
                         f"Dropped {report['dropped']}")

    def close(self):
        self.closing = True
        self.stop()

    def poll(self):
        worker = self.worker
        if worker and not worker.is_alive():
            worker.join()
            self._finish(worker.error)
        elif worker and worker.report and not worker.halt.is_set():
            self._display(worker.report)
        if self.closing and self.worker is None:
            self.root.destroy()
        else:
            self.root.after(75, self.poll)


def gui(settings):
    import tkinter as tk
    root = tk.Tk()
    app = Dashboard(root, settings)
    try:
        root.mainloop()
    finally:
        if app.worker:
            app.worker.halt.set()
            app.worker.join()


if __name__ == "__main__":
    sys.exit(main())
