"""Hardware-free sender tests. All PCM and network peers are synthetic."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
import struct
import unittest
from unittest.mock import patch
from uuid import UUID

from tools.audio_sync.wifi import capture, sender


def fmt(tag=3, channels=2, hz=48000, bits=32, extended=True):
    stride = channels * bits // 8
    info = struct.pack("<HHIIHHH", 65534 if extended else tag, channels, hz,
                       stride * hz, stride, bits, 22 if extended else 0)
    if extended:
        info += struct.pack("<HI", bits, 3) + UUID(f"{tag:08x}-0000-0010-8000-00aa00389b71").bytes_le
    return info


def mono(sample):
    return capture.BLOCK.pack(*([sample] * 480))


class Source:
    def __init__(self):
        self.packets = self.frames = self.discontinuities = self.silent = self.timestamp_errors = 0
        self.initial_flags = 0
        self.converter = capture.Converter(48000, 1, 16)
        self.queue = []

    def put(self, value, *, discontinuity=False):
        self.queue.append((value, discontinuity))

    def read(self):
        if not self.queue:
            return []
        value, broken = self.queue.pop(0)
        self.packets += 1
        self.discontinuities += int(broken)
        self.frames += 480
        self.silent += int(value is None)
        return self.converter.feed(None if value is None else mono(value), 480)


class Sink:
    connected = playing = True
    epoch = 41
    depth = 7
    underruns = 3

    def __init__(self, host, key, delay):
        self.args = host, key, delay
        self.ticks = self.closes = self.sent = 0
        self.blocks = []

    def send_after_tick(self, packet):
        self.blocks.append(packet)
        self.sent += 1

    def tick(self):
        self.ticks += 1

    def close(self):
        self.closes += 1


class TestCapture(unittest.TestCase):
    def test_exact_default_and_endpoint_pin(self):
        capture._guard("Speakers (BM83)", 1, "id", "id")
        for name, state, identity in [("Speakers (other BM83)", 1, "id"), ("Speakers (BM83)", 2, "id"),
                                      ("Speakers (BM83)", 1, "changed"), (None, 1, "id"), ("Speakers (BM83)", 1, "")]:
            with self.subTest(name=name, state=state), self.assertRaises(capture.CaptureError):
                capture._guard(name, state, identity, "id")

    def test_reject_unknown_formats_and_bogus_subtypes(self):
        self.assertEqual(capture._format(fmt()), (48000, 2, 32))
        self.assertEqual(capture._format(fmt(1, 1, 44100, 16, False)), (44100, 1, 16))
        for raw in [fmt(channels=6), fmt(hz=32000), fmt(tag=2), fmt()[:-1],
                    fmt()[:12] + b"\0\0" + fmt()[14:], fmt()[:-1] + b"\x00"]:
            with self.assertRaises(capture.CaptureError):
                capture._format(raw)

    def test_channel_mix_clip_and_silence(self):
        conv = capture.Converter(48000, 2, 32)
        packet = struct.pack("<12f", .5, 0, 0, -.5, 1, -1, 2, 2, -2, -2, float("nan"), 0)
        self.assertEqual(conv.feed(packet, 6), [])
        self.assertEqual(capture.BLOCK.unpack(conv.feed(None, 474)[0])[:6],
                         (8192, -8192, 0, 32767, -32768, 0))
        self.assertEqual(conv.feed(None, 480), [mono(0)])
        with self.assertRaises(capture.CaptureError):
            conv.feed(b"", 1)

    def test_resampling_carries_phase_across_packet_boundaries(self):
        conv = capture.Converter(44100, 1, 16)
        raw = struct.pack("<882h", *range(882))
        self.assertEqual(conv.feed(raw[:202], 101), [])
        blocks = conv.feed(raw[202:], 781)
        self.assertEqual(len(blocks), 2)
        values = struct.unpack("<960h", b"".join(blocks))
        self.assertEqual(values, tuple(round(max(0, i * 147 / 160 - 1)) for i in range(960)))
        conv.feed(b"\x7f\x7f", 1)
        conv.reset()
        self.assertEqual(conv.feed(None, 441), [mono(0)])

    def test_empty_poll_silent_frame_release_and_discontinuity(self):
        conv = capture.Converter(48000, 1, 16)
        stream = capture.Stream(None, None, "id", None, 480, conv)
        flags = [3, 7]
        released = []

        def call(_, slot, types, *args):
            if slot == 5:
                args[0]._obj.value = 480 if flags else 0
            elif slot == 3:
                args[1]._obj.value = 480
                args[2]._obj.value = flags.pop(0)
            elif slot == 4:
                released.append(args[0].value)
            else:
                self.fail("unexpected method")

        with patch.object(capture, "_default"), patch.object(capture, "_call", call):
            self.assertEqual(stream.read(), [mono(0)])
            self.assertEqual(stream.read(), [mono(0)])
            self.assertEqual(stream.read(), [])
        self.assertEqual(released, [480, 480])
        self.assertEqual((stream.silent, stream.initial_flags, stream.discontinuities, stream.timestamp_errors), (2, 3, 1, 1))


class TestSender(unittest.TestCase):
    def setUp(self):
        self.settings = sender.Settings(sender.LOCAL, "example", 120, 20)
        self.source = Source()
        self.relay = sender.Relay(self.settings, Sink)
        self.first = self.relay.link
        self.addCleanup(self.relay.close)

    def step(self, now):
        self.relay.step(self.source, now, lambda: False)

    def test_settings_and_tone_guard(self):
        for host in ["192.168.1.7", "10.0.0.1", "172.17.1.3", sender.LOCAL]:
            for delay in (40, 250):
                sender.Settings(host, "example", delay, 0).validate()
        for host in ["", "localhost", "127.0.0.2", "224.0.0.1", "192.168.1.255", "10.0.0.0", "8.8.8.8", "::1"]:
            with self.assertRaises(sender.SenderError):
                sender.Settings(host, "example", 120, 20).validate()
        for delay in (30, 45, 260):
            with self.assertRaises(sender.SenderError):
                sender.Settings(sender.LOCAL, "example", delay, 20).validate()
        for trim in (-1, 1.5, 10, True):
            with self.assertRaises(sender.SenderError):
                sender.Settings(sender.LOCAL, "example", 120, 20, trim).validate()
        with self.assertRaises(sender.SenderError):
            sender.tone(.5, sender.Settings("10.0.0.1", "example", 120, 20), self.fail)
        with patch.object(sender.time, "monotonic", side_effect=[0, 0, .01, .5]):
            report = sender.tone(.5, self.settings, lambda *_: self.first)
        self.assertEqual((report["sent"], self.first.closes), (2, 1))

    def test_attenuation_and_status(self):
        self.source.put(-2000)
        self.step(0)
        self.assertEqual(self.first.blocks, [mono(-400)])
        report = self.relay.snapshot()
        self.assertEqual((report["peak"], report["depth"], report["underruns"]), (400, 7, 3))
        self.assertEqual(self.relay.snapshot()["peak"], 0)
        for gain in (0, 100):
            self.assertEqual(sender.attenuate(mono(-32768), gain), mono(-32768 if gain else 0))
        for bad, level in [(b"", 1), (mono(1), 101), (mono(1), -1)]:
            with self.assertRaises(sender.SenderError):
                sender.attenuate(bad, level)

    def test_pause_silence_and_new_session_on_resume(self):
        self.source.put(200)
        self.step(0)
        self.source.put(None)
        self.step(.010)
        self.assertEqual(self.first.blocks, [mono(40), mono(0)])
        self.assertEqual(self.relay.state, "Windows silence")
        self.step(.020)
        self.step(.051)
        self.step(.077)
        self.assertEqual(self.relay.state, "No packets")
        self.assertEqual((self.first.ticks, self.first.sent, self.first.closes), (5, 2, 0))
        self.source.put(500)
        self.step(.079)
        self.assertEqual(self.first.closes, 1)
        self.assertEqual(self.relay.link.blocks, [mono(100)])
        self.assertEqual(self.relay.restarts, 1)

    def test_trim_exact_sample_shift_at_every_setting(self):
        pcm = struct.pack("<1440h", *range(1, 1441))
        for ms in range(10):
            trim = sender.FineDelay(ms)
            trim.poll(self.first, 100)
            actual = b"".join(trim.apply(pcm[j:j + 960]) for j in range(0, len(pcm), 960))
            self.assertEqual(actual, (bytes(96 * ms) + pcm)[:len(pcm)])
            trim.reset()
            self.assertEqual(trim.tail, bytes(96 * ms))

    def test_trim_mute_level_epoch_disconnect_and_restart(self):
        relay = sender.Relay(sender.Settings(sender.LOCAL, "example", 120, 100, 7), Sink)
        self.addCleanup(relay.close)
        zeros = bytes(96 * 7)

        def deliver(t, value=200):
            self.source.put(value)
            relay.step(self.source, t, lambda: False)
            return relay.link.blocks[-1]

        self.assertEqual(deliver(0), zeros + mono(200)[len(zeros):])
        self.assertEqual(deliver(.01, 300), mono(200)[:len(zeros)] + mono(300)[len(zeros):])
        relay.level = 0
        self.assertEqual(deliver(.02), mono(0))
        relay.level = 50
        self.assertEqual(deliver(.03), zeros + mono(100)[len(zeros):])
        relay.level = 100
        first = zeros + mono(200)[len(zeros):]
        self.assertEqual(deliver(.04), first)
        relay.link.epoch += 1
        self.assertEqual(deliver(.05), first)
        relay.link.connected = False
        relay.step(self.source, .055, lambda: False)
        self.assertEqual(relay.trim.tail, zeros)
        relay.link.connected = True
        self.assertEqual(deliver(.06), first)
        for t in (.08, .105, .12):
            relay.step(self.source, t, lambda: False)
        self.assertEqual(deliver(.13), first)
        self.assertEqual(relay.restarts, 1)
        relay.close()
        self.assertEqual(relay.trim.tail, zeros)

    def test_trim_no_old_packets_at_discontinuity_or_user_stop(self):
        relay = sender.Relay(sender.Settings(sender.LOCAL, "example", 40, 100, 9), Sink)
        self.addCleanup(relay.close)
        self.source.put(101)
        relay.step(self.source, 0, lambda: False)
        self.source.put(102, discontinuity=True)
        relay.step(self.source, .01, lambda: False)
        self.assertEqual(relay.trim.tail, bytes(864))
        self.source.put(103)
        relay.step(self.source, .02, lambda: False)
        self.assertEqual(relay.link.blocks, [bytes(864) + mono(103)[:96]])
        self.source.put(104)
        relay.step(self.source, .03, lambda: True)
        self.assertEqual(relay.trim.tail, bytes(864))
        self.assertEqual(len(relay.link.blocks), 1)

    def test_stalled_worker_drops_backlog_and_discontinuity(self):
        self.source.put(100)
        self.step(0)
        self.source.put(200)
        self.source.put(300)
        self.step(.080)
        self.source.put(400, discontinuity=True)
        self.step(.090)
        self.assertEqual(self.first.blocks, [mono(20)])
        self.source.put(500)
        self.step(.100)
        self.assertEqual(self.relay.link.blocks, [mono(100)])
        self.assertEqual((self.first.closes, self.relay.dropped), (1, 3))

    def test_backpressure_never_bursts_or_sends_after_stop(self):
        for value in (10, 20, 30):
            self.source.put(value)
        self.step(0)
        self.assertEqual(self.first.blocks, [mono(6)])
        self.source.put(40)
        self.step(.002)
        self.assertEqual(self.first.sent, 1)
        self.relay.step(self.source, .011, lambda: True)
        self.assertEqual(self.first.sent, 1)
        self.relay.close()
        self.relay.close()
        self.assertEqual(self.first.closes, 1)

    def test_endpoint_change_stops_worker_and_closes_transport(self):
        closed = []
        sink = self.first

        @contextmanager
        def fake_source():
            try:
                yield self.source
            finally:
                closed.append(True)

        worker = sender.Worker(self.settings)
        with patch.object(sender, "loopback", fake_source), patch.object(sender, "Relay", return_value=self.relay), \
                patch.object(self.source, "read", side_effect=capture.CaptureError("Changed endpoint")):
            worker.run()
        self.assertEqual(worker.error, "Changed endpoint")
        self.assertEqual((closed, sink.closes, sink.sent), ([True], 1, 0))
        self.assertNotIn("SECRET", sender.describe_error(ValueError("SECRET")))

    def test_probe_reports_only_metrics_without_link(self):
        self.source.put(15)

        @contextmanager
        def fake_source():
            yield self.source

        text = StringIO()
        with patch.object(sender, "loopback", fake_source), patch.object(sender, "Relay", side_effect=self.fail), \
                patch.object(sender.time, "monotonic", side_effect=[0, 0, 1, 1]), redirect_stdout(text):
            self.assertEqual(sender.main(["--probe", "1"]), 0)
        report = json.loads(text.getvalue())
        self.assertEqual((report["peak_pcm16"], report["rms_pcm16"], report["nonzero_blocks"]), (15, 15, 1))
        self.assertFalse(any(isinstance(item, (list, bytes)) for item in report.values()))


if __name__ == "__main__":
    unittest.main()
