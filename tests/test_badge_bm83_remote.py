"""Offline contract tests for the optional Universe badge BM83 client.

Load helpers directly: importing the badge entrypoint would start its runtime.
The socket is always replaced, and no artwork fetch or device files are used.
"""

import ast
import errno
import hashlib
import hmac
import importlib.util
import inspect
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
APP = next((path for path in (
    ROOT / "addons/universe-badge/apps/bm83_remote",
    ROOT / "badge/apps/bm83_remote",
) if path.is_dir()), None)
if APP is None:
    raise RuntimeError("Cannot locate the badge BM83 client")


def load_helper(name):
    spec = importlib.util.spec_from_file_location("badge_test_" + name, APP / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with patch.dict(sys.modules, {"fetch": None}):
    protocol = load_helper("protocol")
    with patch.dict(sys.modules, {"protocol": protocol}):
        models = load_helper("models")
        with patch.dict(sys.modules, {"models": models}):
            transport = load_helper("transport")
    artwork = load_helper("artwork")

KEY = bytes(range(32))
PEER = ("192.0.2.50", 8767)


def snapshot(**changes):
    value = {
        "power_on": True, "connected": True, "aux": False,
        "clock_advancing": True, "play_status": 1, "eq_index": 0,
        "duration_ms": 10000, "position_ms": 1000, "position_age_ms": 100,
        "title": "Song", "artist": "Artist", "album": "Album", "eq": "Flat",
    }
    value.update(changes)
    return value


def ble_state(**changes):
    value = {"session": 1, "sequence": 1, "mode": 0, "flags": 15,
             "error": 0, "req_client": None, "req_seq": None}
    value.update(changes)
    return value


HOST = "0123456789abcdef"
OTHER_HOST = "fedcba9876543210"


def host_state(**changes):
    value = {"state": "PAUSED", "requested": "PAUSED", "applied": "PAUSED", "flags": 65,
             "target": None, "connected": None, "generation": 7, "operation": 10,
             "request_operation": 0, "req_client": None, "req_seq": None, "remaining": 0,
             "error_domain": "NONE", "error_code": 0, "peers": [[HOST, "B-Intel", True]],
             "launch": "READY", "launch_ready": True, "launch_client": None, "launch_seq": None}
    value.update(changes)
    return value


class HostControlTests(unittest.TestCase):
    def test_disconnect_requires_correlated_new_operation_persisted_and_off_air(self):
        control = models.HostControls()
        self.assertTrue(control.accept(host_state(), 0))
        control.begin("disconnect", None, 1, 2, 1)
        control.accept(host_state(req_client=1, req_seq=2, request_operation=10), 2)
        self.assertTrue(control.busy)
        control.accept(host_state(req_client=1, req_seq=2, request_operation=11, operation=11, flags=67), 3)
        self.assertTrue(control.busy)
        control.accept(host_state(req_client=1, req_seq=2, request_operation=11, operation=11), 4)
        self.assertEqual(control.result, "Disconnected. Pairings kept.")
        self.assertEqual(control.state["peers"], [{"id": HOST, "alias": "B-Intel", "resumable": True}])

    def test_select_does_not_confirm_other_host_or_missing_hid_subscription(self):
        control = models.HostControls()
        control.accept(host_state(), 0)
        control.begin("select", HOST, 1, 3, 1)
        ready = models.HID_READY_FLAGS | models.READY
        state = host_state(state="CONNECTED", requested="AUTO", applied="AUTO", flags=ready,
                           target=OTHER_HOST, connected=OTHER_HOST,
                           req_client=1, req_seq=3, request_operation=11, operation=11)
        control.accept(state, 2)
        self.assertTrue(control.busy)
        state.update(target=HOST, connected=HOST, flags=ready & ~32)
        control.accept(state, 3)
        self.assertTrue(control.busy)
        state["flags"] = ready
        control.accept(state, 4)
        self.assertEqual(control.result, "Volume host connected")

    def test_enrollment_and_launch_have_distinct_confirmations(self):
        control = models.HostControls()
        control.accept(host_state(), 0)
        control.begin("enroll", None, 1, 4, 1)
        control.accept(host_state(state="ENROLLING", requested="ENROLL", applied="ENROLL", flags=3,
                                  remaining=59, operation=11, request_operation=11, req_client=1, req_seq=4), 2)
        self.assertEqual(control.result, "Pairing window open")
        control.accept(host_state(operation=11, request_operation=11, req_client=1, req_seq=4,
                                  error_domain="POLICY", error_code=6), 3)
        self.assertEqual(control.result, "Pairing window closed")
        control.begin("open_windows", None, 1, 5, 4)
        control.accept(host_state(launch="OPENED", launch_client=1, launch_seq=3), 5)
        self.assertTrue(control.busy)
        control.accept(host_state(launch="OPENED", launch_client=1, launch_seq=5), 6)
        self.assertEqual(control.result, "BM83 Volume Remote opened")

    def test_host_snapshot_rejects_malformed_or_duplicate_saved_rows(self):
        for peers in ([[HOST, "line\nbreak", True]], [[HOST, "A", True], [HOST, "B", True]],
                      [[HOST, "é" * 13, True]], [[HOST, "A", 1]], [[HOST, "\ud800", True]]):
            with self.subTest(peers=peers):
                self.assertFalse(models.valid_hosts(host_state(peers=peers)))

    def test_host_select_wire_keeps_selected_generation_and_offline_drops_retry(self):
        wire = FakeSocket()
        with patch.object(transport.socket, "socket", return_value=wire):
            remote = transport.Remote(*PEER, KEY)
        remote.unit, remote.client = "aabbccdd", 1
        remote.hosts.accept(host_state(), 0)
        self.assertTrue(remote.queue_host("select", 1, HOST))
        remote.step(1)
        sent, peer = wire.sent[0]
        message = protocol.decode(KEY, sent)
        self.assertEqual((peer, message["token"], message["target"], message["generation"]),
                         (PEER, "HOST_SELECT", HOST, 7))
        remote.step(151, connected=False)
        remote.step(152, connected=True)
        self.assertEqual([protocol.decode(KEY, frame)["token"] for frame, _ in wire.sent],
                         ["HOST_SELECT", "STATUS"])


class FakeSocket:
    def __init__(self):
        self.incoming = []
        self.sent = []
        self.closed = False

    def setblocking(self, blocking):
        if blocking:
            raise AssertionError("Client socket must remain nonblocking")

    def sendto(self, wire, peer):
        self.sent.append((wire, peer))
        return len(wire)

    def recvfrom(self, size):
        if not self.incoming:
            raise OSError(errno.EAGAIN, "fake socket has no reply")
        wire, peer = self.incoming.pop(0)
        return wire[:size], peer

    def close(self):
        self.closed = True


class ProtocolTests(unittest.TestCase):
    def test_hmac_matches_standard_library_reference(self):
        payload = b'{"v":1,"type":"hello","nonce":"0123456789abcdef"}'
        expected = hmac.new(KEY, payload, hashlib.sha256).digest()[:16].hex().encode()
        self.assertEqual(protocol.mac(KEY, payload), expected)

    def test_unicode_and_control_character_round_trip(self):
        value = {"v": 1, "text": 'Möbius\n"quoted"\\\t\x00',
                 "nested": [True, False, None, 42]}
        self.assertEqual(protocol.decode(KEY, protocol.encode(KEY, value)), value)

    def test_modified_payload_and_tag_are_rejected(self):
        wire = protocol.encode(KEY, {"v": 1, "type": "hello"})
        self.assertIsNone(protocol.decode(KEY, wire[:-1] + b"!"))
        self.assertIsNone(protocol.decode(KEY, wire[:5] + b"0" * 32 + wire[37:]))

    def test_bad_envelopes_and_authenticated_json_are_rejected(self):
        for payload in (b"{", b"[]", b'{"v":true}', b'{"v":2}', b"\xff"):
            with self.subTest(payload=payload):
                wire = b"BMW1." + protocol.mac(KEY, payload) + b"." + payload
                self.assertIsNone(protocol.decode(KEY, wire))
        for wire in (b"", b"other." + bytes(40), b"BMW1." + bytes(1200)):
            self.assertIsNone(protocol.decode(KEY, wire))

    def test_packet_and_key_limits(self):
        with self.assertRaises(ValueError):
            protocol.encode(KEY, {"v": 1, "text": "x" * 300})
        for maximum in (True, 39, 1201):
            with self.subTest(maximum=maximum), self.assertRaises(ValueError):
                protocol.encode(KEY, {"v": 1}, maximum)
        for key in ("00", "G" * 64, "A" * 64):
            with self.subTest(key=key), self.assertRaises(ValueError):
                protocol.key_bytes(key)

    def test_configuration_checks_types_without_reading_secrets(self):
        config = SimpleNamespace(BM83_HOST=PEER[0], BM83_KEY=KEY.hex())
        self.assertEqual(protocol.configuration(config), (PEER[0], PEER[1], KEY))
        for changes in ({"BM83_HOST": "host.invalid"}, {"BM83_PORT": True},
                        {"BM83_PORT": 0}, {"BM83_PORT": 65536}):
            values = vars(config).copy()
            values.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                protocol.configuration(SimpleNamespace(**values))


class ModelTests(unittest.TestCase):
    def test_missing_position_fields_are_rejected_without_crashing(self):
        for name in ("duration_ms", "position_ms", "position_age_ms"):
            state = snapshot()
            del state[name]
            with self.subTest(name=name):
                self.assertFalse(models.valid_np(state))
                playback = models.Playback()
                self.assertFalse(playback.accept(state, 100))
                self.assertIsNone(playback.state)

    def test_unknown_position_fields_may_explicitly_be_null(self):
        playback = models.Playback()
        self.assertTrue(playback.accept(snapshot(duration_ms=None, position_ms=None,
                                                 position_age_ms=None), 0))
        self.assertIsNone(playback.position(1))

    def test_invalid_playback_field_types_are_rejected(self):
        for changes in ({"position_ms": True}, {"position_age_ms": -1},
                        {"play_status": 99}, {"title": "x" * 97},
                        {"power_on": 1}, {"eq_index": False}):
            with self.subTest(changes=changes):
                self.assertFalse(models.valid_np(snapshot(**changes)))

    def test_advancing_clock_is_bounded_by_age_and_duration(self):
        playback = models.Playback()
        playback.accept(snapshot(), 1000)
        self.assertEqual(playback.position(2000), 2100)
        self.assertIsNone(playback.position(6001))
        self.assertFalse(playback.fresh(7000))
        playback.accept(snapshot(position_ms=9900), 8000)
        self.assertEqual(playback.position(8200), 10000)
        playback.accept(snapshot(clock_advancing=False), 9000)
        self.assertEqual(playback.position(10000), 1000)

    def test_paused_clock_stays_fixed_and_track_change_resets_it(self):
        playback = models.Playback()
        playback.accept(snapshot(play_status=2), 0)
        playback.accept(snapshot(play_status=2, position_ms=1500), 1000)
        self.assertEqual(playback.position(1500), 1000)
        playback.accept(snapshot(play_status=2, title="New song", position_ms=200), 2000)
        self.assertEqual(playback.position(2200), 200)

    def test_display_text_maps_latin_accents_without_shifting_letters(self):
        self.assertEqual(models.display_text("François, niño"), "Francois, nino")
        self.assertEqual(models.display_text("àáâãäå ç èéêë ìíîï ñ òóôõöø ùúûü ýÿ"),
                         "aaaaaa c eeee iiii n oooooo uuuu yy")
        self.assertEqual(models.display_text("ÀÁÂÃÄÅ Ç ÈÉÊË ÌÍÎÏ Ñ ÒÓÔÕÖØ ÙÚÛÜ ÝŸ"),
                         "AAAAAA C EEEE IIII N OOOOOO UUUU YY")

    def test_display_text_folds_icelandic_and_ligatures_legibly(self):
        self.assertEqual(models.display_text("Sigur R\u00f3s \u2013 \u00c1g\u00e6tis byrjun"),
                         "Sigur Ros - Agaetis byrjun")
        self.assertEqual(models.display_text("\u00de\u00f6gn \u00d0\u00f0 \u00c6 \u0153 Stra\u00dfe"),
                         "Thogn Dd AE oe Strasse")
        self.assertEqual(models.display_text("\u5742\u672c \U0001f389"), "?? ?")

    def test_accent_folding_does_not_rely_on_unicode_case_methods(self):
        # MicroPython's str.lower()/upper()/isupper() leave non-ASCII letters unchanged.
        tree = ast.parse(inspect.getsource(models.display_text))
        methods = {node.func.attr for node in ast.walk(tree)
                   if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
        self.assertFalse(methods & {"lower", "upper", "isupper", "islower", "casefold"})

    def test_ble_confirmation_requires_new_matching_request(self):
        control = models.BleControl()
        control.accept(ble_state(), 0)
        self.assertTrue(control.begin(True, 7, 9, 10))
        control.accept(ble_state(mode=2, flags=2, req_client=7, req_seq=9), 20)
        control.tick(20)
        self.assertEqual(control.result, "Waiting")
        control.accept(ble_state(sequence=2, mode=2, flags=2, req_client=7, req_seq=9), 30)
        control.tick(30)
        self.assertEqual(control.result, "Confirmed")

    def test_ble_stale_status_and_superseded_request_do_not_confirm(self):
        control = models.BleControl()
        control.accept(ble_state(), 0)
        self.assertFalse(control.begin(True, 7, 9, 3000))
        self.assertTrue(control.begin(True, 7, 9, 1))
        control.accept(ble_state(sequence=2, mode=2, flags=2, req_client=8, req_seq=9), 2)
        control.tick(2)
        self.assertEqual(control.result, "Unconfirmed (superseded)")

    def test_source_label_shows_only_a_proven_text_origin(self):
        self.assertTrue(models.valid_np(snapshot()))
        self.assertEqual(models.source_label(snapshot()), "")
        self.assertEqual(models.source_label(None), "")
        for src, label in (("avrcp", "via AVRCP"), ("mac", "via Mac Wi-Fi"), ("", ""),
                           ("AVRCP", ""), ("bt", ""), (None, ""), (1, ""), (["mac"], "")):
            with self.subTest(src=src):
                value = snapshot(src=src)
                self.assertTrue(models.valid_np(value))
                self.assertEqual(models.source_label(value), label)

    def test_null_ble_is_ignored_without_clearing_fresh_status(self):
        control = models.BleControl()
        control.accept(ble_state(), 0)
        control.accept(None, 10)
        self.assertEqual(control.state, ble_state())
        self.assertEqual(control.received, 0)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.socket = FakeSocket()
        self.socket_patch = patch.object(transport.socket, "socket", return_value=self.socket)
        self.socket_patch.start()
        self.addCleanup(self.socket_patch.stop)
        self.remote = transport.Remote(PEER[0], PEER[1], KEY)

    def reply(self, value, peer=PEER):
        self.socket.incoming.append((protocol.encode(KEY, value, 1200), peer))

    def connect(self):
        self.remote.step(0)
        self.reply({"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                    "unit": "01020304", "client": 7})
        self.remote.step(1)
        self.assertEqual(self.remote.client, 7)

    def state_reply(self, **changes):
        value = {"v": 1, "type": "state", "unit": "01020304", "client": 7,
                 "seq": self.remote.seq, "dup": False, "np": snapshot()}
        value.update(changes)
        return value

    def test_welcome_requires_configured_peer_and_matching_nonce(self):
        self.remote.step(0)
        welcome = {"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                   "unit": "01020304", "client": 7}
        self.reply(welcome, ("192.0.2.99", 8767))
        self.remote.step(1)
        self.assertIsNone(self.remote.client)
        welcome["nonce"] = "wrong"
        self.reply(welcome)
        self.remote.step(2)
        self.assertIsNone(self.remote.client)

    def test_authenticated_welcome_establishes_session(self):
        self.connect()
        self.assertIsNone(self.remote.pending)
        self.assertEqual(self.remote.unit, "01020304")
        self.assertEqual(self.remote.feedback, "Audio unit authenticated")

    def test_retry_uses_same_wire_and_timed_out_command_is_not_replayed(self):
        self.connect()
        self.remote.queue_command("BT_PLAY")
        self.remote.step(2)
        original = self.socket.sent[-1]
        message = protocol.decode(KEY, original[0])
        self.assertEqual(message["token"], "BT_PLAY")
        self.assertNotIn("command", message)
        self.assertEqual(self.remote.pending["command"], "BT_PLAY")
        for now in (152, 302, 452, 602):
            self.remote.step(now)
        self.assertIsNone(self.remote.pending)
        self.assertEqual(self.socket.sent[1:], [original] * 4)
        self.assertEqual(self.remote.seq, 1)
        self.assertIn("no reply", self.remote.feedback)

    def test_release_retry_interval_is_wrap_safe(self):
        self.connect()
        sent = 0xfffffff0
        self.remote.pending = {"wire": b"release", "command": "BT_VOLUP_R",
                               "attempts": 1, "sent": sent}
        self.remote.step(0x85)
        self.assertEqual(len(self.socket.sent), 1)
        self.remote.step(0x86)
        self.assertEqual(len(self.socket.sent), 2)

    def test_stalled_release_and_poll_intervals_are_wrap_safe(self):
        self.connect()
        sent = 0xfffffff0
        self.remote.pending = {"wire": b"release", "command": "BT_VOLUP_R",
                               "attempts": 4, "sent": sent, "stalled": True}
        self.remote.step(0x3d7)
        self.assertEqual(len(self.socket.sent), 1)
        self.remote.step(0x3d8)
        self.assertEqual(len(self.socket.sent), 2)

        self.remote.pending = None
        self.remote.last_poll = 0xffffff00
        self.remote.step(0x2e7)
        self.assertEqual(len(self.socket.sent), 2)
        self.remote.step(0x2e8)
        self.assertEqual(len(self.socket.sent), 3)
        self.assertEqual(self.remote.pending["command"], "STATUS")

    def test_mismatched_response_does_not_clear_pending_command(self):
        self.connect()
        self.remote.queue_command("BT_PLAY")
        self.remote.step(2)
        for changes in ({"client": 8}, {"seq": 2}, {"unit": "05060708"}):
            self.reply(self.state_reply(**changes))
            self.remote.step(3)
            self.assertIsNotNone(self.remote.pending)
        self.reply(self.state_reply())
        self.remote.step(4)
        self.assertIsNone(self.remote.pending)
        self.assertEqual(self.remote.feedback, "BT_PLAY: sent (reply)")

    def test_denied_reply_reports_refusal_instead_of_delivery(self):
        self.connect()
        self.remote.queue_command("BT_EBIND")
        self.remote.step(2)
        self.reply(self.state_reply(denied=True))
        self.remote.step(3)
        self.assertIsNone(self.remote.pending)
        self.assertEqual(self.remote.feedback, "Erase bonds: refused by audio unit")
        for denied in (1, "true", False, None):
            with self.subTest(denied=denied):
                self.remote.queue_command("BT_EBIND")
                self.remote.step(4)
                self.reply(self.state_reply(denied=denied))
                self.remote.step(5)
                self.assertIsNone(self.remote.pending)
                self.assertEqual(self.remote.feedback, "BT_EBIND: sent (reply)")

    def test_status_reply_clears_link_errors_but_keeps_command_outcomes(self):
        self.connect()
        self.remote.queue_command("STATUS")
        for now in (2, 152, 302, 452, 602):
            self.remote.step(now)
        self.assertEqual(self.remote.feedback, "STATUS: no reply")
        for stale, expected in (
                ("STATUS: no reply", "Audio unit responding"),
                ("UDP receive error: 104", "Audio unit responding"),
                ("UDP unavailable: 113", "Audio unit responding"),
                ("BT_NEXT: no reply", "BT_NEXT: no reply"),
                ("Erase bonds: refused by audio unit", "Erase bonds: refused by audio unit")):
            with self.subTest(stale=stale):
                self.remote.feedback = stale
                self.remote.queue_command("STATUS")
                self.remote.step(700)
                self.reply(self.state_reply())
                self.remote.step(701)
                self.assertIsNone(self.remote.pending)
                self.assertEqual(self.remote.feedback, expected)

    def test_legacy_net_retry_outcomes_read_as_receiver_retry_unavailable(self):
        for reply in ({"denied": True}, {"dup": True, "denied": True}, {"dup": True}):
            with self.subTest(reply=reply):
                self.setUp()
                self.connect()
                self.remote.queue_command("NET_RETRY")
                self.remote.step(2)
                self.reply(self.state_reply(**reply))
                self.remote.step(3)
                self.assertIsNone(self.remote.pending)
                self.assertEqual(self.remote.feedback, "Receiver retry unavailable")
        self.setUp()
        self.connect()
        self.remote.queue_command("NET_RETRY")
        self.remote.step(2)
        self.reply({"v": 1, "type": "rehello", "client": self.remote.client,
                    "seq": self.remote.seq})
        self.remote.step(3)
        self.assertEqual(self.remote.feedback, "Receiver retry unavailable")

    def sent_tokens(self):
        return [protocol.decode(KEY, wire).get("token") for wire, _ in self.socket.sent]

    def test_press_during_handshake_is_sent_after_welcome(self):
        self.remote.step(0)
        self.assertTrue(self.remote.queue_command("BT_PLAY"))
        self.assertEqual(self.remote.feedback, "BT_PLAY: waiting for audio unit")
        self.reply({"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                    "unit": "01020304", "client": 7})
        self.remote.step(1)
        self.remote.step(2)
        self.assertEqual(self.remote.pending["command"], "BT_PLAY")

    def test_presses_are_dropped_when_the_unit_never_answers(self):
        self.remote.step(0)
        self.remote.queue_command("BT_POWER")
        self.remote.queue_command("BT_VOLUP_P")
        for now in (150, 300, 450, 600):
            self.remote.step(now)
        self.assertIsNone(self.remote.pending)
        self.assertEqual(self.remote.queue, [])
        self.assertEqual(self.remote.volume_queue, [])
        self.assertEqual(self.remote.feedback, "Audio unit: no reply - 2 not sent")
        self.remote.step(1600)
        self.reply({"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                    "unit": "01020304", "client": 7})
        self.remote.step(1601)
        self.remote.step(2601)
        self.assertNotIn("BT_POWER", self.sent_tokens())
        self.assertNotIn("BT_VOLUP_P", self.sent_tokens())
        self.assertEqual(self.remote.pending["command"], "STATUS")

    def test_late_welcome_cannot_rescue_expired_presses_even_without_retries(self):
        for start in (0, 0xffffff00):
            with self.subTest(start=start):
                self.socket.sent.clear()
                self.socket.incoming.clear()
                self.remote = transport.Remote(PEER[0], PEER[1], KEY)
                self.remote.last_poll = (start - 1000) & 0xffffffff
                self.remote.step(start)
                self.remote.queue_command("BT_POWER")
                self.remote.volume("BT_VOLUP")
                self.reply({"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                            "unit": "01020304", "client": 7})
                # A delayed frame crosses the whole hello budget in one step.
                self.remote.step((start + 600) & 0xffffffff)
                self.assertIsNone(self.remote.client)
                self.assertIsNone(self.remote.pending)
                self.assertFalse(self.remote.queue)
                self.assertFalse(self.remote.volume_queue)
                self.assertIsNone(self.remote.held_volume)
                self.assertEqual(self.remote.feedback, "Audio unit: no reply - 2 not sent")
                self.remote.release_volume()
                self.remote.step((start + 1600) & 0xffffffff)
                self.reply({"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                            "unit": "01020304", "client": 8})
                self.remote.step((start + 1601) & 0xffffffff)
                self.assertEqual(self.remote.client, 8)
                self.assertFalse(any(self.sent_tokens()))

    def test_welcome_before_elapsed_deadline_can_deliver_a_fresh_press(self):
        self.remote.step(0)
        self.remote.queue_command("BT_PLAY")
        self.reply({"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                    "unit": "01020304", "client": 7})
        self.remote.step(599)
        self.assertEqual(self.remote.pending["command"], "BT_PLAY")

    def test_handshake_timeout_clears_unsent_held_volume_without_a_stop(self):
        self.remote.step(0)
        self.remote.volume("BT_VOLUP")
        for now in (150, 300, 450, 600):
            self.remote.step(now)
        self.assertIsNone(self.remote.held_volume)
        self.remote.release_volume()
        self.assertFalse(self.remote.volume_queue)

    def test_offline_steps_drop_unsent_input_without_any_network_io(self):
        self.connect()
        self.remote.queue_command("BT_PLAY")
        self.remote.volume("BT_VOLUP")
        with patch.object(self.socket, "recvfrom", side_effect=AssertionError("offline receive")):
            self.remote.step(2, connected=False)
        self.assertEqual(self.sent_tokens(), [None])
        self.assertFalse(self.remote.queue)
        self.assertFalse(self.remote.volume_queue)
        self.assertIsNone(self.remote.held_volume)
        self.remote.release_volume()
        self.remote.step(1002)
        self.assertEqual(self.sent_tokens(), [None, "STATUS"])

    def test_offline_steps_service_in_flight_command_timeout(self):
        self.connect()
        self.remote.queue_command("BT_PLAY")
        self.remote.step(2)
        for now in (152, 302, 452, 602):
            self.remote.step(now, connected=False)
        self.assertIsNone(self.remote.pending)
        self.assertEqual(self.sent_tokens(), [None, "BT_PLAY"])
        self.remote.step(603)
        self.assertEqual(self.sent_tokens(), [None, "BT_PLAY"])

    def test_wifi_loss_keeps_sent_press_release_but_drops_same_button_repress(self):
        self.connect()
        self.remote.volume("BT_VOLUP")
        self.remote.step(2)
        self.remote.release_volume()
        self.remote.volume("BT_VOLUP")
        self.remote.step(3, connected=False)
        self.assertIsNone(self.remote.held_volume)
        self.assertEqual(self.remote.volume_queue,
                         [{"command": "BT_VOLUP", "pressed": True, "released": True}])
        self.remote.release_volume()
        self.reply(self.state_reply())
        self.remote.step(4)
        self.assertEqual(self.remote.pending["command"], "BT_VOLUP_R")
        self.reply(self.state_reply())
        self.remote.step(5)
        self.assertEqual(self.sent_tokens(), [None, "BT_VOLUP_P", "BT_VOLUP_R"])

    def test_wifi_loss_keeps_release_wire_and_sends_it_only_after_reconnect(self):
        self.connect()
        self.remote.volume("BT_VOLDN")
        self.remote.step(2)
        self.remote.release_volume()
        self.reply(self.state_reply())
        self.remote.step(3)
        release = self.socket.sent[-1]
        for now in (153, 303, 453, 603, 1603):
            self.remote.step(now, connected=False)
        self.assertEqual(self.socket.sent[-1], release)
        self.assertEqual(len(self.socket.sent), 3)
        self.assertTrue(self.remote.pending["stalled"])
        self.remote.step(1604)
        self.assertEqual(self.socket.sent[-1], release)
        self.assertEqual(len(self.socket.sent), 4)

    def load_ble_status(self):
        self.remote.queue_command("STATUS")
        self.remote.step(2)
        self.reply(self.state_reply(ble=ble_state()))
        self.remote.step(3)
        self.assertTrue(self.remote.ble.available(3))

    def test_null_ble_command_reply_waits_for_later_status_confirmation(self):
        self.connect()
        self.load_ble_status()
        self.remote.queue_command("BLE_PAUSE")
        self.remote.step(4)
        seq = self.remote.seq
        self.reply(self.state_reply(ble=None))
        self.remote.step(5)
        self.assertIsNone(self.remote.pending)
        self.assertEqual(self.remote.feedback, "BLE_PAUSE: sent (reply)")
        self.assertEqual(self.remote.ble.state, ble_state())
        self.assertEqual(self.remote.ble.result, "Waiting")
        self.remote.queue_command("STATUS")
        self.remote.step(6)
        self.reply(self.state_reply(ble=ble_state(sequence=2, mode=2, flags=2,
                                                  req_client=7, req_seq=seq)))
        self.remote.step(7)
        self.assertEqual(self.remote.ble.result, "Confirmed")

    def test_denied_ble_request_stops_waiting(self):
        self.connect()
        self.load_ble_status()
        self.remote.queue_command("BLE_PAUSE")
        self.remote.step(4)
        self.assertEqual(self.remote.ble.result, "Waiting")
        self.reply(self.state_reply(ble=None, denied=True))
        self.remote.step(5)
        self.assertEqual(self.remote.feedback, "BLE_PAUSE: refused by audio unit")
        self.assertEqual(self.remote.ble.result, "Refused")

    def test_restart_does_not_replay_non_idempotent_command(self):
        self.connect()
        self.remote.queue_command("BT_PLAY")
        self.remote.step(2)
        self.reply({"v": 1, "type": "rehello", "client": 7, "seq": 1})
        self.remote.step(3)
        self.assertFalse(self.remote.queue)
        self.assertIn("unconfirmed", self.remote.feedback)
        messages = [protocol.decode(KEY, wire) for wire, _ in self.socket.sent]
        self.assertEqual(sum(m.get("token") == "BT_PLAY" for m in messages), 1)
        self.assertEqual(messages[-1]["type"], "hello")

    def test_release_precedes_other_commands_and_retries_when_stalled(self):
        self.connect()
        self.remote.volume("BT_VOLUP")
        self.remote.release_volume()
        self.remote.queue_command("BT_PLAY")
        self.remote.step(2)
        self.assertEqual(self.remote.pending["command"], "BT_VOLUP_P")
        self.reply(self.state_reply())
        self.remote.step(3)
        self.assertEqual(self.remote.pending["command"], "BT_VOLUP_R")
        release = self.socket.sent[-1]
        for now in (153, 303, 453, 603, 1603):
            self.remote.step(now)
        self.assertTrue(self.remote.pending["stalled"])
        self.assertEqual(self.socket.sent[-1], release)
        self.assertEqual(self.remote.queue, ["BT_PLAY"])

    def test_release_of_in_flight_press_precedes_same_button_repress(self):
        self.connect()
        self.remote.volume("BT_VOLUP")
        self.remote.step(2)
        self.remote.release_volume()
        self.remote.volume("BT_VOLUP")
        self.reply(self.state_reply())
        self.remote.step(3)
        self.assertEqual(self.remote.pending["command"], "BT_VOLUP_R")
        self.reply(self.state_reply())
        self.remote.step(4)
        self.assertEqual(self.remote.pending["command"], "BT_VOLUP_P")
        commands = [protocol.decode(KEY, wire).get("token") for wire, _ in self.socket.sent[1:]]
        self.assertEqual(commands, ["BT_VOLUP_P", "BT_VOLUP_R", "BT_VOLUP_P"])
        self.assertEqual(self.remote.held_volume, "BT_VOLUP")

    def test_complete_rapid_taps_each_keep_their_own_release(self):
        self.connect()
        for _ in range(2):
            self.remote.volume("BT_VOLUP")
            self.remote.release_volume()
        self.remote.step(2)
        for now in (3, 4, 5, 6):
            self.reply(self.state_reply())
            self.remote.step(now)
        commands = [protocol.decode(KEY, wire).get("token") for wire, _ in self.socket.sent[1:]]
        self.assertEqual(commands, ["BT_VOLUP_P", "BT_VOLUP_R", "BT_VOLUP_P", "BT_VOLUP_R"])
        self.assertFalse(self.remote.volume_queue)
        self.assertIsNone(self.remote.pending)

    def test_release_requeued_after_restart_precedes_new_gesture(self):
        self.connect()
        self.remote.volume("BT_VOLUP")
        self.remote.release_volume()
        self.remote.volume("BT_VOLDN")
        self.remote.step(2)
        self.reply(self.state_reply())
        self.remote.step(3)
        self.assertEqual(self.remote.pending["command"], "BT_VOLUP_R")
        self.reply({"v": 1, "type": "rehello", "client": 7, "seq": self.remote.seq})
        self.remote.step(4)
        self.reply({"v": 1, "type": "welcome", "nonce": self.remote.nonce,
                    "unit": "01020304", "client": 8})
        self.remote.step(5)
        self.assertEqual(self.remote.pending["command"], "BT_VOLUP_R")
        self.assertEqual(protocol.decode(KEY, self.socket.sent[-1][0])["token"], "BT_VOLUP_R")

    def test_volume_gesture_queue_is_bounded_but_keeps_stop_requests(self):
        for _ in range(8):
            self.assertTrue(self.remote.queue_command("BT_VOLUP_P"))
        self.assertFalse(self.remote.queue_command("BT_VOLUP_P"))
        for _ in range(8):
            self.assertTrue(self.remote.queue_command("BT_VOLUP_R"))
        self.assertEqual(len(self.remote.volume_queue), 8)
        self.assertTrue(all(gesture["released"] for gesture in self.remote.volume_queue))
        for _ in range(100):
            self.remote.queue_command("BT_VOLDN_R")
        self.assertEqual(len(self.remote.volume_queue), 9)

    def close_with_delayed_replies(self, now):
        clock = [now]

        def sleep(milliseconds):
            clock[0] += milliseconds
            pending = self.remote.pending
            if pending and pending["command"] and clock[0] - pending["sent"] >= 100:
                self.reply(self.state_reply())

        self.remote.close(now, sleep)

    def test_close_drops_eight_unsent_taps_without_starting_a_press(self):
        self.connect()
        for _ in range(8):
            self.remote.volume("BT_VOLUP")
            self.remote.release_volume()
        self.close_with_delayed_replies(2)
        commands = [protocol.decode(KEY, wire).get("token") for wire, _ in self.socket.sent[1:]]
        self.assertEqual(commands, [])
        self.assertFalse(self.remote.volume_queue)
        self.assertTrue(self.socket.closed)

    def test_close_finishes_only_the_in_flight_gesture(self):
        self.connect()
        self.remote.volume("BT_VOLUP")
        self.remote.step(2)
        self.remote.release_volume()
        for _ in range(7):
            self.remote.volume("BT_VOLUP")
            self.remote.release_volume()
        self.close_with_delayed_replies(3)
        commands = [protocol.decode(KEY, wire).get("token") for wire, _ in self.socket.sent[1:]]
        self.assertEqual(commands, ["BT_VOLUP_P", "BT_VOLUP_R"])
        self.assertIsNone(self.remote.pending)
        self.assertFalse(self.remote.volume_queue)
        self.assertTrue(self.socket.closed)

    def test_close_preserves_a_standalone_stop_request(self):
        self.connect()
        self.remote.queue_command("BT_VOLDN_R")
        self.close_with_delayed_replies(2)
        commands = [protocol.decode(KEY, wire).get("token") for wire, _ in self.socket.sent[1:]]
        self.assertEqual(commands, ["BT_VOLDN_R"])
        self.assertIsNone(self.remote.pending)
        self.assertTrue(self.socket.closed)

    def test_close_keeps_stalled_release_wire_and_drops_unsent_taps(self):
        self.connect()
        self.remote.queue_command("BT_VOLUP_R")
        self.remote.step(2)
        wire = self.remote.pending["wire"]
        for now in (152, 302, 452, 602):
            self.remote.step(now)
        self.assertTrue(self.remote.pending["stalled"])
        for _ in range(8):
            self.remote.volume("BT_VOLUP")
            self.remote.release_volume()
        with patch("builtins.print") as warning:
            self.remote.close(602, lambda milliseconds: None)
        self.assertTrue(self.remote.pending["stalled"])
        self.assertEqual(self.remote.pending["wire"], wire)
        self.assertTrue(all(sent == wire for sent, _ in self.socket.sent[1:]))
        self.assertFalse(self.remote.volume_queue)
        self.assertTrue(self.socket.closed)
        warning.assert_called_once()

    def test_input_queue_is_bounded_and_rejects_unknown_commands(self):
        for _ in range(8):
            self.assertTrue(self.remote.queue_command("BT_PLAY"))
        self.assertFalse(self.remote.queue_command("BT_PLAY"))
        self.assertTrue(self.remote.queue_command("BT_VOLUP_R"))
        self.assertEqual(self.remote.volume_queue,
                         [{"command": "BT_VOLUP", "pressed": True, "released": True}])
        with self.assertRaises(ValueError):
            self.remote.queue_command("not-a-command")


class ArtworkTests(unittest.TestCase):
    def test_https_allowlist_rejects_userinfo_deceptive_hosts_and_schemes(self):
        for url in ("https://musicbrainz.org/search", "https://ia801.archive.org/cover.jpg",
                    "https://cdn-images.dzcdn.net/images/cover/test.jpg"):
            self.assertTrue(artwork._allowed_url(url), url)
        for url in ("http://musicbrainz.org/search", "https://musicbrainz.org.evil.test/x",
                    "https://user@musicbrainz.org/x", "https://musicbrainz.org:443/x",
                    "https://evil.test/x", "https://musicbrainz.org/\n"):
            self.assertFalse(artwork._allowed_url(url), url)

    def test_baseline_jpeg_dimensions_and_size_limits(self):
        jpeg = b"\xff\xd8\xff\xc0\x00\x08\x08\x00\x10\x00\x20\x01\xff\xd9"
        self.assertEqual(artwork._jpeg_dimensions(jpeg), (32, 16, True))
        oversized = jpeg[:9] + b"\x01\x41" + jpeg[11:]
        with self.assertRaises(ValueError):
            artwork._jpeg_dimensions(oversized)

    def test_progressive_and_truncated_jpegs_are_rejected(self):
        jpeg = b"\xff\xd8\xff\xc2\x00\x08\x08\x00\x10\x00\x20\x01\xff\xd9"
        for data in (jpeg, jpeg[:-2], b"not a jpeg"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                artwork._jpeg_dimensions(data)

    def test_artwork_match_requires_exact_identity_and_unique_result(self):
        group = {"id": "12345678-1234-1234-1234-123456789abc", "score": 100,
                 "title": "Album", "artist-credit": [{"name": "Artist", "artist": {"name": "Artist"}}]}
        data = {"count": 1, "release-groups": [group]}
        self.assertEqual(artwork._match_group(data, "Artist", "Album"), group["id"])
        self.assertIsNone(artwork._match_group(data, "Different artist", "Album"))
        second = dict(group, id="87654321-1234-1234-1234-123456789abc")
        self.assertIsNone(artwork._match_group({"count": 2, "release-groups": [group, second]}, "Artist", "Album"))

    # The rules below restate the CrowPanel firmware's matching rules for the
    # badge. Their cases follow that firmware's host tests in
    # tests/crowpanel_host/artwork_matching_test.cpp and
    # tests/crowpanel_host/artwork_apple_catalog_test.cpp.

    def test_names_compare_exactly_after_case_spacing_and_typographic_marks(self):
        for value, expected in (
                ("  The   ALBUM\t", "the album"),
                # Only ASCII letters change case; every other letter is kept as it is.
                ("ÉTÉ", "ÉtÉ"),
                ("Don’t “Stop”", "don't \"stop\""),
                ("‘Tis", "'tis"),
                ("A‐B‑C‒D–E—F−G", "a-b-c-d-e-f-g"),
                ("Wait…", "wait..."),
                ("a​b⁠c﻿d", "abcd"),
                ("a b　c d e f g h", "a b c d e f g h"),
                ("\x7fa\x85\x00b\x1f", "a b"),
                ("", ""), (" \t\n", "")):
            self.assertEqual(artwork._normal(value), expected, repr(value))
        # An apostrophe inside a word is not part of a name's identity.
        for value, expected in (
                ("Dream's", "dreams"), ("Dream’s", "dreams"), ("'Tis", "'tis"),
                ("Rock 'n' Roll", "rock 'n' roll"), ("Guns N' Roses", "guns n' roses"),
                ("O''Brien", "o''brien"), ("été's", "été's")):
            self.assertEqual(artwork._identity(value), expected, repr(value))

    def test_only_a_trailing_remaster_note_is_dropped_from_a_name(self):
        for value in ("Album (2011 Remaster)", "Album [Remastered 2009]", "Album - Remastered",
                      "Album (Remaster)", "Album - 2011 Remaster", "ALBUM  (Remastered  1999)"):
            self.assertEqual(artwork._normal(value, True), "album", value)
        for value in ("Album (Live)", "Album (Deluxe)", "Album (2011 Remastered Live)",
                      "Album (1800 Remaster)", "Album (Remaster", "Album Remastered",
                      "Album(Remastered)", "(Remastered)", "Remastered",
                      "Album (20111 Remaster)", "Album (Remastered) x"):
            self.assertEqual(artwork._normal(value, True), artwork._normal(value), value)
        self.assertEqual(artwork._normal("Album (2011 Remaster)"), "album (2011 remaster)")

    def test_edition_words_are_a_closed_list_with_years_and_ordinals(self):
        for word in ("deluxe", "edition", "version", "expanded", "bonus", "track", "tracks",
                     "anniversary", "reissue", "special", "super", "standard", "legacy",
                     "collector's", "collectors", "explicit", "clean", "remaster", "remastered",
                     "1st", "2nd", "3rd", "4th", "6th", "9th", "19th", "20th", "25th", "90th",
                     "99th", "100th", "999th", "1900", "1999", "2011", "2099"):
            self.assertTrue(artwork._edition_word(word), word)
        # These name other recordings, with covers of their own, or are no words at all.
        for word in ("live", "acoustic", "remix", "demo", "instrumental", "mono", "stereo",
                     "soundtrack", "taylor's", "taylors", "encore", "ep", "single", "sessions",
                     "unplugged", "", "Deluxe", "DELUXE", "deluxe,", "deluxe-edition",
                     "editions", "remasters", "th", "st", "20", "20t", "20thh", "1000th",
                     "x0th", "-1st", "1899", "2100", "199", "19999", "20x1", "and", "end",
                     "nth", "xth", "1xth", "12xth", "x1th", "1/th", "1:th", "/th", ":th"):
            self.assertFalse(artwork._edition_word(word), word)

    def test_one_trailing_edition_group_is_removed_and_nothing_else(self):
        for album, base in (
                ("diamond eyes (deluxe)", "diamond eyes"),
                ("white pony (20th anniversary deluxe edition)", "white pony"),
                ("x [deluxe edition]", "x"), ("x (collector's edition)", "x"),
                ("x (super deluxe)", "x"), ("x (bonus track version)", "x"),
                ("x (2011 remaster)", "x"), ("x [explicit]", "x"),
                ("ac/dc: live, 'again' (special edition)", "ac/dc: live, 'again'"),
                ("x (live) [deluxe]", "x (live)")):
            self.assertEqual(artwork._strip_edition(album), base, album)
        for album in ("mtv unplugged in new york (live acoustic)", "x (deluxe live)",
                      "x (taylor's version)", "x (deluxe, remastered)", "x (Deluxe)",
                      "(deluxe)", " (deluxe)", "x(deluxe)", "album(deluxe)", "x (deluxe) y", "x deluxe",
                      "x - deluxe", "x (deluxe", "x deluxe)", "x [deluxe)", "x (deluxe]",
                      "x ()", "x ( deluxe)", "x (deluxe )", "x (deluxe  edition)",
                      "x (deluxe (remastered))", "x ((deluxe))", "", ")", "x)"):
            self.assertIsNone(artwork._strip_edition(album), album)
        # Stores stack two such groups at most.
        for album, expected in (
                ("supernatural (remastered) [bonus track version]", ("supernatural", 2)),
                ("x (deluxe) (deluxe) (deluxe)", ("x (deluxe)", 2)),
                ("1989 (taylor's version) [deluxe]", ("1989 (taylor's version)", 1)),
                ("x (deluxe) (live)", ("x (deluxe) (live)", 0)),
                ("(deluxe) [remastered]", ("(deluxe)", 1)), ("x", ("x", 0))):
            self.assertEqual(artwork._strip_editions(album), expected, album)

    def test_the_looser_musicbrainz_search_is_built_only_from_plain_words(self):
        query = artwork._fallback_query
        words = 'releasegroup:(at AND the AND dreams~1 AND edge~1) AND artist:"Chimp Spanner"'
        self.assertEqual(query("Chimp Spanner", "At the Dreams Edge"), words)
        self.assertEqual(query("Chimp Spanner", "At the Dream’s Edge"), words)
        self.assertEqual(
            query('A "Quoted" \\ Artist', "Some Album"),
            'releasegroup:(some~1 AND album~1) AND artist:"A \\"Quoted\\" \\\\ Artist"')
        self.assertEqual(query("Artist", "Some Song - Single"),
                         'releasegroup:(some~1 AND song~1) AND artist:"Artist"')
        # Where a store's label was removed, the base title is searched exactly.
        for artist, album, expected in (
                ("Deftones", "Diamond Eyes (Deluxe)",
                 'releasegroup:"diamond eyes" AND artist:"Deftones"'),
                ("Santana", "Supernatural (Remastered) [Bonus Track Version]",
                 'releasegroup:"supernatural" AND artist:"Santana"'),
                ("AC/DC", "Back in Black (Deluxe Edition)",
                 'releasegroup:"back in black" AND artist:"AC/DC"'),
                ("Artist", "Album (Encore Edition)", 'releasegroup:"album" AND artist:"Artist"'),
                # A label after an edition group, and a labelled title whose
                # letters the word search could not take.
                ("Artist", "Song (Deluxe) - Single", 'releasegroup:"song" AND artist:"Artist"'),
                ("Artist", "Señorita - Single", 'releasegroup:"señorita" AND artist:"Artist"')):
            self.assertEqual(query(artist, album), expected, album)
        # The most words one search may hold, and a remaster note, which an
        # album's identity leaves out before the words are taken.
        self.assertEqual(query("Artist", "a b c d e f g h"),
                         'releasegroup:(a AND b AND c AND d AND e AND f AND g AND h)'
                         ' AND artist:"Artist"')
        self.assertEqual(query("Artist", "Album (2011 Remaster)"),
                         'releasegroup:(album~1) AND artist:"Artist"')
        for album in ("", "a b c d e f g h i", "AC/DC", "At-the-Dreams", "Album (Live)",
                      "Album OR artist:Other", "'Album'", "Album'", "Alb''um",
                      "アルバム", "x" * 385):
            self.assertIsNone(query("Artist", album), album)
        for artist in ("Various Artists", "Artist\nOther", "a" * 370):
            self.assertIsNone(query(artist, "Album"), artist)

    def test_a_search_score_is_read_only_as_a_number_from_0_to_100(self):
        for value, expected in ((100, 100), (95, 95), (0, 0), ("100", 100), ("95", 95),
                                ("7", 7), ("0", 0)):
            self.assertEqual(artwork._score(value), expected, repr(value))
        for value in (101, -1, True, False, None, 95.0, "101", "095", "00", "", "1000",
                      "9 5", "+95", "-0", " 95", [95]):
            self.assertIsNone(artwork._score(value), repr(value))

    def test_a_cut_short_page_names_groups_only_when_none_that_counts_can_be_missing(self):
        def page(scores, count=9):
            return {"count": count, "release-groups": [{"score": score} for score in scores]}

        # Nine groups matched and eight came back, in descending score.
        for scores in ([100, 91, 91, 85, 81, 81, 81, 81], [100] * 7 + [92], [100] * 7 + [94],
                       [100] * 7 + [0], ["100"] * 7 + ["94"]):
            self.assertEqual(len(artwork._mb_groups(page(scores))), 8, scores)
        for scores in ([100] * 8, [100] * 7 + [96], [100] * 7 + [95], [101] + [90] * 7,
                       [90, 91] + [80] * 6, [100] * 7 + [None], [100] * 6 + ["x", 80]):
            self.assertIsNone(artwork._mb_groups(page(scores)), scores)
        # A complete page is taken as it is.
        self.assertEqual(len(artwork._mb_groups(page([100] * 8, 8))), 8)
        self.assertEqual(artwork._mb_groups(page([], 0)), [])
        for data in (page([100], 3), page([100] * 8, 7), page([], -1), page([100], "1"),
                     page([100], True), {"count": 1}, {"count": 1, "release-groups": {}},
                     {"release-groups": []}, [], None, "page"):
            with self.assertRaises(ValueError, msg=repr(data)):
                artwork._mb_groups(data)

    def test_one_release_group_must_carry_the_artist_and_the_album(self):
        first = "a1234567-1234-1234-1234-123456789abc"
        second = "b1234567-1234-1234-1234-123456789abc"
        absent = object()

        def group(ident=first, title="Album", artist="Artist", primary="Album",
                  secondary=absent, score=100):
            item = {"id": ident, "title": title, "score": score, "primary-type": primary,
                    "artist-credit": [{"name": artist, "artist": {"name": artist}}]}
            if secondary is not absent:
                item["secondary-types"] = secondary
            return item

        def select(groups, album="Album", artist="Artist"):
            return artwork._select_group(groups, artist, album)

        self.assertEqual(select([group()]), first)
        self.assertEqual(select([group()], "album  ", " ARTIST "), first)
        self.assertEqual(select([group(ident=first.upper())]), first)
        self.assertEqual(select([group(score="96"), group(score=95)]), first)
        self.assertEqual(select([group(score=95)]), first)
        self.assertEqual(select([None, "group", [], group(secondary=[])]), first)
        for item in (group(score=94), group(score=None), group(score="095"),
                     group(ident="not-an-id"),
                     group(ident="00000000-0000-0000-0000-000000000000"),
                     group(artist="Another artist"), group(title="Album II"),
                     group(title=5), group(title="x" * 385),
                     group(secondary=["Compilation"]), group(secondary=["Live", "Compilation"]),
                     # A value that is no list cannot show the group is no compilation.
                     group(secondary="Live"), group(secondary=None), group(secondary={})):
            self.assertIsNone(select([item]), repr(item))
        self.assertIsNone(select([group(artist="Various Artists")], artist="Various Artists"))
        self.assertIsNone(select([group(title=" ")], " "))

        # An Album often shares its title with its own Single or live set. The
        # one plain group of the wanted type decides; two of them decide nothing.
        self.assertEqual(select([group(second, primary="Single"), group()]), first)
        self.assertEqual(select([group(second, secondary=["Live"]), group()]), first)
        self.assertIsNone(select([group(), group(second)]))
        self.assertIsNone(select([group(primary="Single"), group(second, primary="EP")]))

        # A store's own label names the release type that the base title needs.
        self.assertEqual(select([group(title="Song", primary="Single")], "Song - Single"), first)
        self.assertEqual(select([group(title="Song - Single")], "Song - Single"), first)
        self.assertIsNone(select([group(title="Song")], "Song - Single"))
        self.assertEqual(select([group(title="X", primary="EP")], "X - EP"), first)
        self.assertEqual(select([group()], "Album (Encore Edition)"), first)
        self.assertIsNone(select([group(primary="Single")], "Album (Encore Edition)"))
        self.assertEqual(select([group(second, title="Song"), group(title="Song", primary="Single")],
                                "Song - Single"), first)
        # The base title with the type the label names decides, also beside an
        # album that carries the label in its own title.
        self.assertEqual(select([group(second, title="Song - Single"),
                                 group(title="Song", primary="Single")], "Song - Single"), first)

        # A packaging label is looked past for the album itself, and for no
        # Single, live set or remix album that shares the base title.
        deluxe = "Diamond Eyes (Deluxe)"
        self.assertEqual(select([group(title="Diamond Eyes")], deluxe), first)
        self.assertEqual(select([group(title="Diamond Eyes", primary="EP")], deluxe), first)
        self.assertEqual(select([group(second, "Diamond Eyes", primary="Single"),
                                 group(title="Diamond Eyes")], deluxe), first)
        for other in (group(title="Diamond Eyes", primary="Single"),
                      group(title="Diamond Eyes", primary="Broadcast"),
                      group(title="Diamond Eyes", primary=None),
                      group(title="Diamond Eyes", secondary=["Live"]),
                      group(title="Diamond Eyes", secondary=["Remix"])):
            self.assertIsNone(select([other], deluxe), repr(other))
        self.assertEqual(select([group(title="Song", primary="Single")],
                                "Song (Deluxe) - Single"), first)
        self.assertIsNone(select([group(title="Song")], "Song (Deluxe) - Single"))
        # Only edition words are looked past: "Taylor's Version" is part of the title.
        swift = "1989 (Taylor's Version) [Deluxe]"
        self.assertEqual(select([group(second, "1989"),
                                 group(title="1989 (Taylor’s version)", score=96)], swift), first)
        self.assertIsNone(select([group(title="1989")], swift))
        self.assertEqual(select([group(title="Supernatural")],
                                "Supernatural (Remastered) [Bonus Track Version]"), first)
        self.assertEqual(select([group(title="X")], "X (Deluxe) [Expanded]"), first)
        self.assertIsNone(select([group(title="X")], "X (Deluxe) [Expanded] (Reissue)"))
        self.assertEqual(select([group(title="X (Deluxe)")], "X (Deluxe) [Expanded] (Reissue)"),
                         first)
        # A remaster note counts for nothing on either side.
        self.assertEqual(select([group()], "Album (2011 Remaster)"), first)
        self.assertEqual(select([group(title="Album (Remastered)")]), first)

    def test_an_artist_credit_names_the_artist_directly_or_by_an_owned_name(self):
        # The cases of the firmware's artwork_artist_aliases_test.cpp and
        # artwork_artist_credit_test.cpp, for one credit as MusicBrainz sends it.
        owner = "1cbd7faf-938f-4c10-aeb1-426e83d38407"
        canonical, requested = "Jakub Żytecki", "Jakub Zytecki"
        absent = object()

        def credit(name=canonical, own=canonical, ident=owner, aliases=absent):
            artist = {}
            if own is not absent:
                artist["name"] = own
            if ident is not absent:
                artist["id"] = ident
            if aliases is not absent:
                artist["aliases"] = aliases
            entry = {"artist": artist}
            if name is not absent:
                entry["name"] = name
            return [entry]

        def hint(name=requested, kind="Search hint"):
            return {"name": name} if kind is absent else {"name": name, "type": kind}

        matches = artwork._artist_credit_matches

        # The credited name decides on its own: no id and no alias list is read.
        self.assertTrue(matches(credit("Credit", "Canonical", absent), "Credit"))
        self.assertTrue(matches(credit("Credit", "Canonical", "invalid", 5), " CREDIT "))
        self.assertTrue(matches(credit("Credit", "Canonical", absent, [None] * 99), "Credit"))
        self.assertTrue(matches([{"name": "Credit"}], "Credit"))
        self.assertTrue(matches([{"name": "Credit", "artist": 5}], "Credit"))
        # An artist with many aliases is matched like any other.
        crowd = [hint("Alias %d" % number, "Artist name") for number in range(57)]
        self.assertTrue(matches(credit("Taylor Swift", "Taylor Swift", owner, crowd), "Taylor Swift"))
        # Without a credited name the artist's own name decides.
        self.assertTrue(matches(credit(absent, "Canonical", absent), " canonical "))
        self.assertTrue(matches(credit(5, "Canonical", absent), "Canonical"))
        self.assertFalse(matches(credit(absent, "Canonical", absent), "Credit"))
        # Under a different credit the artist's own name needs the artist's id.
        for ident in (absent, None, 5, "", "invalid", "../../id",
                      "00000000-0000-0000-0000-000000000000"):
            self.assertFalse(matches(credit("Credit", "Canonical", ident), "Canonical"), repr(ident))
        self.assertTrue(matches(credit("Credit", "Canonical", owner), " canonical "))
        self.assertFalse(matches(credit("", "Canonical", owner), "Canonical"))
        self.assertFalse(matches(credit("Various Artists", "Canonical", owner), "Canonical"))
        # Exactly one credit, and never a generic name.
        self.assertFalse(matches([], "Credit"))
        self.assertFalse(matches([5], "Credit"))
        self.assertFalse(matches(None, "Credit"))
        self.assertFalse(matches(credit("Credit") * 2, "Credit"))
        self.assertFalse(matches(credit("Various Artists", "Various Artists"), "Various Artists"))
        self.assertFalse(matches(credit("Credit"), ""))
        self.assertFalse(matches(credit("Bad\nName", "Bad\nName"), "Bad\nName"))

        # An alias is exact, and counts only beside its artist's id.
        self.assertFalse(matches(credit(), requested))
        self.assertTrue(matches(credit(aliases=[hint()]), requested))
        self.assertTrue(matches(credit(aliases=[hint()]), "JAKUB  ZYTECKI"))
        self.assertTrue(matches(credit(absent, aliases=[hint()]), requested))
        self.assertFalse(matches(credit(aliases=[hint("Jakub Zytecki Tribute", "Artist name")]), requested))
        # No letter is transliterated: the accented name is another name.
        self.assertFalse(matches(credit(aliases=[hint(canonical, "Artist name")]), requested))
        for ident in (absent, None, 5, "", "invalid", "../../id",
                      "00000000-0000-0000-0000-000000000000"):
            self.assertFalse(matches(credit(ident=ident, aliases=[hint()]), requested), repr(ident))
        for kind in (absent, None, "Artist name", "Legal name", "Search hint"):
            self.assertTrue(matches(credit(aliases=[hint(kind=kind)]), requested), repr(kind))
        for kind in ("", "artist name", "Artist name ", "Other", "Unknown type", 5, [],
                     "Search hint\x00tail"):
            self.assertFalse(matches(credit(aliases=[hint(kind=kind)]), requested), repr(kind))
        # The whole list must be well formed, also after the matching entry.
        for other in (5, None, [], {}, {"type": "Artist name"}, hint(None), hint(5), hint(""),
                      hint("   "), hint("Various Artists"), hint("Unknown Artist"),
                      hint("Bad\nName"), hint("Jakub Zytecki\x00tail"), hint("x\ud800"),
                      hint("x" * 385), hint("Other", "Unknown")):
            self.assertFalse(matches(credit(aliases=[hint(), other]), requested), repr(other))
            self.assertFalse(matches(credit(aliases=[other, hint()]), requested), repr(other))
        for aliases in (None, 5, {}, [], "Jakub Zytecki"):
            self.assertFalse(matches(credit(aliases=aliases), requested), repr(aliases))
        # 16 aliases at most.
        many = [hint("Other", None)] * 15 + [hint()]
        self.assertTrue(matches(credit(aliases=many), requested))
        self.assertFalse(matches(credit(aliases=[hint("Other", None)] + many), requested))
        # The names beside an alias must be names themselves.
        for own in (absent, None, 5, "", "Various Artists", "Bad\nName", "x\udfff", "x" * 385):
            self.assertFalse(matches(credit(own, own, aliases=[hint()]), requested), repr(own))
        self.assertFalse(matches(credit("Bad\nName", aliases=[hint()]), requested))
        for bad in ("Bad\nName", "x\ud800", "x" * 385, "Unknown Artist", "  "):
            self.assertFalse(matches(credit(aliases=[hint(bad)]), bad), repr(bad))

        # The other guards still apply to a group whose artist matched by alias.
        group = {"id": "14add676-8dba-44e2-80fe-84b11d20b32a", "score": 100,
                 "title": "Nothing Lasts, Nothing’s Lost", "primary-type": "Album",
                 "artist-credit": credit(aliases=[hint()])}
        album = "Nothing Lasts, Nothing's Lost"
        self.assertEqual(artwork._select_group([group], requested, album), group["id"])
        for change in ({"score": 94}, {"secondary-types": ["Compilation"]},
                       {"title": "Different Album"}, {"id": "invalid"},
                       {"artist-credit": credit(aliases=[hint()]) * 2},
                       {"artist-credit": credit()}):
            self.assertIsNone(artwork._select_group([dict(group, **change)], requested, album),
                              repr(change))
        self.assertIsNone(artwork._select_group([group, dict(group, id=owner)], requested, album))

    def test_apple_search_words_are_the_players_own_spelling(self):
        term = artwork._apple_term
        self.assertEqual(term("Deftones", "Diamond Eyes (Deluxe)", "Prince"),
                         "Deftones Prince Diamond Eyes (Deluxe)")
        self.assertEqual(term("Deftones", "Diamond Eyes (Deluxe)"),
                         "Deftones Diamond Eyes (Deluxe)")
        self.assertEqual(term("Sigur Rós", "( )", "Vaka"), "Sigur Rós Vaka ( )")
        for artist, album, title in (
                ("Various Artists", "Album", "Song"), (" various ", "Album", None),
                ("", "Album", None), ("Artist", "  ", None), ("Artist", "", "Song"),
                ("Artist\x00", "Album", None), ("Artist", "Al\x1fbum", None),
                ("Artist", "Album", "So\x7fng"), ("Artist", "Album", " "),
                ("Artist", "Album", ""), ("Artist", "Album", 5), (5, "Album", None),
                ("Artist", "Al\ud800bum", None), ("Artist", "x" * 385, None)):
            self.assertIsNone(term(artist, album, title), repr((artist, album, title)))
        # 384 bytes of words at most, so that the search address always fits.
        album = "!" + "é" * 190
        self.assertEqual(len(term("é", album).encode("utf-8")), artwork.MAX_TEXT)
        self.assertIsNone(term("é", album + "!"))
        self.assertIsNone(term("é", album, "x"))

    def test_text_is_sent_percent_encoded_byte_by_byte(self):
        self.assertEqual(artwork._url_encode("AZaz09-_.~"), "AZaz09-_.~")
        self.assertEqual(artwork._url_encode("a b&c=d/e?f#g%h+i"),
                         "a%20b%26c%3Dd%2Fe%3Ff%23g%25h%2Bi")
        self.assertEqual(artwork._url_encode("é÷ア"), "%C3%A9%C3%B7%E3%82%A2")
        self.assertEqual(artwork._url_encode('"\\\n(x)'), "%22%5C%0A%28x%29")

    def test_generic_artists_and_unsafe_text_name_nothing(self):
        for artist in ("", "various artists", "various", "unknown artist", "[unknown]"):
            self.assertTrue(artwork._generic_artist(artist), artist)
        for artist in ("various artist", "the various", "unknown", "artist"):
            self.assertFalse(artwork._generic_artist(artist), artist)
        for value in ("", "Artist", "éア", "x" * 384, "a b c"):
            self.assertTrue(artwork._safe_text(value), repr(value))
        for value in (None, 5, b"Artist", "x" * 385, "a\x00b", "a\nb", "a\x1fb", "a\x7fb",
                      "a\x9fb", "a\ud800b", "a\udfffb"):
            self.assertFalse(artwork._safe_text(value), repr(value))

    def test_apple_search_addresses_are_exact(self):
        endpoint = "https://itunes.apple.com/search?"
        request = endpoint + "media=music&entity=song&country=US&limit=25&term="
        valid = artwork._apple_search_url
        self.assertTrue(valid(request + "Deftones%20Prince%20Diamond%20Eyes%20%28Deluxe%29"))
        self.assertTrue(valid(endpoint + "term=AZaz09-_.~%C3%B7&x=y"))
        self.assertTrue(valid(endpoint))
        for url in (None, 5, "", "http://itunes.apple.com/search?term=a",
                    "HTTPS://itunes.apple.com/search?term=a",
                    "https://ITUNES.APPLE.COM/search?term=a",
                    "https://itunes.apple.com/Search?term=a", "https://itunes.apple.com/search",
                    "https://itunes.apple.com/search/?term=a",
                    "https://itunes.apple.com/search#term=a",
                    "https://itunes.apple.com/lookup?id=1099846321",
                    "https://itunes.apple.com//search?term=a",
                    "https://itunes.apple.com./search?term=a",
                    "https://itunes.apple.com:443/search?term=a",
                    "https://user@itunes.apple.com/search?term=a",
                    "https://itunes.apple.com@evil.example/search?term=a",
                    "https://itunes.apple.com.evil.example/search?term=a",
                    "https://music.apple.com/search?term=a",
                    "https://evil.example/https://itunes.apple.com/search?term=a",
                    " https://itunes.apple.com/search?term=a", "itunes.apple.com/search?term=a"):
            self.assertFalse(valid(url), repr(url))
        # After the endpoint: unreserved characters, "%", "=" and "&" only.
        for text in (" ", "+", "#", "?", "/", "\\", "\"", "'", "(", ")", ",", ":", ";", "@", "!",
                     "$", "*", "<", ">", "[", "]", "{", "}", "|", "^", "`", "\n", "\r", "\t",
                     "\x7f", "é"):
            for url in (endpoint + "term=a" + text, endpoint + text + "term=a",
                        endpoint + "term=a" + text + "b&limit=25"):
                self.assertFalse(valid(url), repr(url))
        longest = endpoint + "term=" + "a" * (artwork.MAX_URL - len(endpoint) - 5)
        self.assertEqual(len(longest), 1536)
        self.assertTrue(valid(longest))
        self.assertFalse(valid(longest + "a"))
        self.assertFalse(valid(longest + "a" * 4096))
        # The words themselves are no address until they are encoded, and the
        # longest words the app accepts still fit with every byte escaped.
        words = artwork._apple_term("Deftones", "Diamond Eyes (Deluxe)", "Prince")
        self.assertFalse(valid(request + words))
        self.assertTrue(valid(request + artwork._url_encode(words)))
        words = artwork._apple_term("é", "!" + "é" * 190)
        longest = request + artwork._url_encode(words)
        self.assertEqual(len(longest), len(request) + 3 * artwork.MAX_TEXT)
        self.assertTrue(valid(longest))
        with patch.object(artwork, "APPLE_CATALOG", 2):
            self.assertTrue(artwork._allowed_url(longest, True))

    def test_apple_cover_addresses_are_exact(self):
        thumb = "https://is1-ssl.mzstatic.com/image/thumb/"
        valid = artwork._apple_art_url
        for path in ("a/100x100bb.jpg", "a/250x250bb.jpg", "A.b_c-d/0/e.rgb.jpg/250x250bb.jpg",
                     ".hidden/a./100x100bb.jpg", "600x600bb.jpg/100x100bb.jpg",
                     "Features115/v4/f0/31/b2/f031b2b2-bcf0-6102-426f-e0b2c7437415/"
                     "dj.vrgpwamf.jpg/100x100bb.jpg"):
            self.assertTrue(valid(thumb + path), path)
        for shard in "12345":
            self.assertTrue(valid(thumb.replace("is1", "is" + shard) + "a/100x100bb.jpg"), shard)
        for shard in "069aS-.":
            self.assertFalse(valid(thumb.replace("is1", "is" + shard) + "a/100x100bb.jpg"), shard)
        # Scheme, credentials, port, host look-alikes and other trees of the image host.
        for url in (None, 5, "", thumb,
                    "http://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "HTTPS://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https:/is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "//is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    " https://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com.evil.example/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com@evil.example/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://user@is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://user:secret@is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com:443/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com./image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://IS1-SSL.MZSTATIC.COM/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.net/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is10-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://a1.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://evil.example/is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://evil.example/?https://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg"
                    "/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com/image/pf/us/r30/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com/image/Thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com/image/thumbs/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com//image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com/Music/a.jpg/100x100bb.jpg",
                    "https://is1-ssl.mzstatic.com/100x100bb.jpg"):
            self.assertFalse(valid(url), repr(url))
        for path in (
                # No path, or a path that is not plain segments.
                "100x100bb.jpg", "/100x100bb.jpg", "/Music/a.jpg/100x100bb.jpg",
                "Music/a.jpg//100x100bb.jpg", "Music//a.jpg/100x100bb.jpg",
                "Music/../a.jpg/100x100bb.jpg", "../a.jpg/100x100bb.jpg",
                "Music/a.jpg/../100x100bb.jpg", "../../search/100x100bb.jpg",
                "Music/a..jpg/100x100bb.jpg", "../100x100bb.jpg", "Music/.../100x100bb.jpg",
                # Escapes, queries, fragments and every other character.
                "Music/a%2Fb.jpg/100x100bb.jpg", "Music/%2e%2e/a.jpg/100x100bb.jpg",
                "Music/a.jpg%00/100x100bb.jpg", "Music/a.jpg?x=1/100x100bb.jpg",
                "Music/a.jpg#x/100x100bb.jpg", "Music/a b.jpg/100x100bb.jpg",
                "Music\\a.jpg/100x100bb.jpg", "Music/a@b.jpg/100x100bb.jpg",
                "Music/a:b.jpg/100x100bb.jpg", "Music/a+b.jpg/100x100bb.jpg",
                "Music/a,b.jpg/100x100bb.jpg", "Music/a~b.jpg/100x100bb.jpg",
                "Music/a;b.jpg/100x100bb.jpg", "Music/a=b.jpg/100x100bb.jpg",
                "Music/a&b.jpg/100x100bb.jpg", "Music/a\nb.jpg/100x100bb.jpg",
                "Music/a\x7f.jpg/100x100bb.jpg", "Music/é.jpg/100x100bb.jpg",
                # Other sizes and suffixes, or anything after the suffix.
                "Music/a.jpg/100x100bb.png", "Music/a.jpg/100x100cc.jpg",
                "Music/a.jpg/250x250bb-80.jpg", "Music/a.jpg/100x100bb-80.jpg",
                "Music/a.jpg/600x600bb.jpg", "Music/a.jpg/1000x1000bb.jpg",
                "Music/a.jpg/1100x100bb.jpg", "Music/a.jpg/100x250bb.jpg",
                "Music/a.jpg/250x100bb.jpg", "Music/a.jpg/100x100.jpg",
                "Music/a.jpg/100x100bb.jpeg", "Music/a.jpg/100x100bb.webp",
                "Music/a.jpg/100x100BB.jpg", "Music/a.jpg/100X100bb.jpg",
                "Music/a.jpg/100x100bb.JPG", "Music/a.jpg/100x100bb.jpg/",
                "Music/a.jpg/100x100bb.jpg?x=1", "Music/a.jpg/100x100bb.jpg#f",
                "Music/a.jpg/100x100bb.jpg%00", "Music/a.jpg/100x100bb.jpg\n",
                "Music/a.jpg/100x100bb.jpg ", "Music/a.jpg/", "Music/a.jpg", ""):
            self.assertFalse(valid(thumb + path), repr(path))
        longest = thumb + "a" * (512 - len(thumb) - 14) + "/100x100bb.jpg"
        self.assertEqual(len(longest), 512)
        self.assertTrue(valid(longest))
        # A longer address is never read as its first 512 characters.
        for url in (longest + "g", longest + "/100x100bb.jpg", longest + "a" * 4096,
                    thumb + "a" + longest[len(thumb):]):
            self.assertFalse(valid(url), len(url))

    def test_an_apple_cover_is_resized_only_from_the_returned_form(self):
        thumb = "https://is1-ssl.mzstatic.com/image/thumb/"
        sized = artwork._apple_sized
        self.assertEqual(sized(thumb + "Music/v4/a.jpg/100x100bb.jpg"),
                         thumb + "Music/v4/a.jpg/250x250bb.jpg")
        # Only the final segment changes, whatever the path resembles.
        self.assertEqual(
            sized("https://is5-ssl.mzstatic.com/image/thumb/100x100bb.jpg/100x100bb.jpg"
                  "/100x100bb.jpg"),
            "https://is5-ssl.mzstatic.com/image/thumb/100x100bb.jpg/100x100bb.jpg/250x250bb.jpg")
        # Already sized, or no allowed address at all: nothing is produced.
        for url in (None, "", "g", "100x100bb.jpg", "/100x100bb.jpg",
                    thumb + "Music/v4/a.jpg/250x250bb.jpg", thumb + "/100x100bb.jpg",
                    "http://is1-ssl.mzstatic.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    "https://example.com/image/thumb/Music/a.jpg/100x100bb.jpg",
                    thumb + "Music/a.jpg/600x600bb.jpg", thumb + "Music/a.jpg/100x100bb.jpg?x=1",
                    thumb + "Music/../a.jpg/100x100bb.jpg"):
            self.assertIsNone(sized(url), repr(url))
        longest = thumb + "a" * (512 - len(thumb) - 14)
        self.assertEqual(sized(longest + "/100x100bb.jpg"), longest + "/250x250bb.jpg")
        self.assertIsNone(sized(longest + "a/100x100bb.jpg"))

    def test_release_years_agree_only_when_both_are_given(self):
        same = artwork._same_year
        self.assertTrue(same("2010-05-04T07:00:00Z", "2010-12-01T08:00:00Z"))
        self.assertTrue(same("1994", "1994-05-10"))
        for first, second in (("2010-05-04", "2011-05-04"), ("2010", None), (None, None),
                              ("", ""), ("201", "201"), ("abcd", "abcd"),
                              ("20x0-01-01", "20x0-01-01"), (2010, 2010), ("2010", " 2010")):
            self.assertFalse(same(first, second), repr((first, second)))

    def test_an_apple_reply_must_be_one_complete_page(self):
        item = {"collectionId": 1}
        self.assertEqual(artwork._apple_results({"resultCount": 1, "results": [item]}), [item])
        self.assertEqual(artwork._apple_results({"resultCount": 0, "results": []}), [])
        self.assertEqual(len(artwork._apple_results({"resultCount": 25, "results": [item] * 25})),
                         25)
        for data in ({"resultCount": 2, "results": [item]},
                     {"resultCount": 26, "results": [item] * 26},
                     {"resultCount": True, "results": [item]},
                     {"resultCount": "1", "results": [item]}, {"resultCount": -1, "results": []},
                     {"resultCount": 0}, {"results": []},
                     {"resultCount": 1, "results": {"0": item}}, [], None, "page"):
            with self.assertRaises(ValueError, msg=repr(data)):
                artwork._apple_results(data)

    def test_apple_names_a_cover_only_for_exactly_the_artist_and_album(self):
        art = "https://is1-ssl.mzstatic.com/image/thumb/Music/v4/aa/bb/%s.jpg/100x100bb.jpg"

        def track(collection=11, title="Song", album="Album", artist="Artist",
                  date="2010-01-01T08:00:00Z", **more):
            item = {"collectionId": collection, "trackName": title, "collectionName": album,
                    "artistName": artist, "releaseDate": date, "artworkUrl100": art % "a"}
            item.update(more)
            return item

        def select(results, title="Song", stand_in=True, artist="Artist", album="Album"):
            return artwork._apple_select(results, artist, album, title, stand_in)

        # The playing title's own result wins, wherever it stands on the page.
        self.assertEqual(select([track(title="Opening"), track()]), 1)
        self.assertEqual(select([track(11, "Opening", date="1994-05-10T07:00:00Z"),
                                 track(22, date="2026-01-01T08:00:00Z")]), 1)
        # Otherwise another track of the album stands in for it ...
        self.assertEqual(select([track(title="Opening")]), 0)
        self.assertEqual(select([track(album="Another album"), track(title="Opening")], ""), 1)
        # ... also where explicit and clean twins of one year share the page ...
        self.assertEqual(select([track(11, "Opening"), track(22, "Closing"),
                                 track(11, "Third")]), 0)
        # ... and where one collection's own tracks show different years ...
        self.assertEqual(select([track(11, "Opening", date="1994-05-10T07:00:00Z"),
                                 track(11, "Closing", date="1995-01-01T08:00:00Z")]), 0)
        # ... but not where the name may belong to two albums.
        two = [track(11, "Opening", date="1994-05-10T07:00:00Z"),
               track(22, "Closing", date="2026-01-01T08:00:00Z")]
        self.assertEqual(select(two), artwork.AMBIGUOUS)
        self.assertEqual(select(two, stand_in=False), artwork.AMBIGUOUS)
        self.assertEqual(select(two, "Closing", False), 1)
        # A missing or malformed date proves nothing, not even against another.
        for date in (None, "", "soon", 2010):
            self.assertEqual(select([track(11, "Opening", date=date),
                                     track(22, "Closing", date=date)]), artwork.AMBIGUOUS, date)
        # Once a page of a lookup was ambiguous, only the title chooses on its later pages.
        self.assertIsNone(select([track(title="Opening")], stand_in=False))
        self.assertEqual(select([track(title="Opening"), track()], stand_in=False), 1)

        # Results that do not count, alone or beside one that does.
        for item in (track(album="Album II"), track(artist="Artist Two"),
                     track(collection=None), track(collection=True), track(collection=0),
                     track(collection=-5), track(collection=1 << 64), track(collection=11.0),
                     track(collection="11"), track(artworkUrl100=None),
                     track(artworkUrl100="https://example.com/a/100x100bb.jpg"),
                     track(artworkUrl100=art.replace("100x100", "600x600") % "a"),
                     track(album=5), track(artist=None), None, "track", []):
            self.assertIsNone(select([item]), repr(item))
            self.assertEqual(select([item, track(22, "Opening", date="1994-01-01")]), 1, repr(item))
        self.assertEqual(select([track(collection=(1 << 64) - 1)]), 0)
        # The artist may be credited on the track or on its collection.
        self.assertEqual(select([track(artist="Artist feat. Guest",
                                       collectionArtistName="Artist")]), 0)
        self.assertEqual(select([track(artist="ARTIST ", album="Album  (2011 Remaster)",
                                       title="Song (Remastered)")]), 0)
        self.assertEqual(select([track(title="Opening"), track(title="Song - Remastered 2011")]), 1)
        # Nothing names a cover for a generic artist, an empty album or a page that is no page.
        self.assertIsNone(select([track(artist="Various Artists")], artist="Various Artists"))
        self.assertIsNone(select([track(album=" ")], album=" "))
        self.assertIsNone(select([]))
        self.assertIsNone(select({"0": track()}))
        self.assertEqual(select([track()] * 25), 0)
        self.assertIsNone(select([track()] * 26))

    def test_apples_hosts_are_allowed_only_while_the_catalog_is_in_use(self):
        search = "https://itunes.apple.com/search?media=music&term=Artist%20Album"
        cover = "https://is2-ssl.mzstatic.com/image/thumb/Music/v4/a.jpg/250x250bb.jpg"
        for setting, order in ((0, "m"), (1, "ma"), (2, "am"), (3, "m"), (None, "m"),
                               ("2", "m"), (-1, "m")):
            with patch.object(artwork, "APPLE_CATALOG", setting):
                self.assertEqual(artwork._source_order(), order, repr(setting))
        # Any setting but 1 and 2 leaves Apple out altogether.
        for setting in (0, 3, None, "2"):
            with patch.object(artwork, "APPLE_CATALOG", setting):
                for url in (search, cover):
                    for wants_json in (None, True, False):
                        self.assertFalse(artwork._allowed_url(url, wants_json), repr(setting))
                self.assertTrue(artwork._allowed_url("https://musicbrainz.org/ws/2/release-group/"))
        for setting in (1, 2):
            with patch.object(artwork, "APPLE_CATALOG", setting):
                # A search is asked for a page and a cover for an image, never the reverse.
                self.assertTrue(artwork._allowed_url(search))
                self.assertTrue(artwork._allowed_url(search, True))
                self.assertFalse(artwork._allowed_url(search, False))
                self.assertTrue(artwork._allowed_url(cover))
                self.assertTrue(artwork._allowed_url(cover, False))
                self.assertFalse(artwork._allowed_url(cover, True))
                for url in ("https://itunes.apple.com/lookup?id=1", "https://itunes.apple.com/",
                            "https://a1.mzstatic.com/image/thumb/Music/v4/a.jpg/250x250bb.jpg",
                            "https://is2-ssl.mzstatic.com/image/thumb/Music/v4/a.jpg/600x600bb.jpg",
                            "https://evil.mzstatic.com/image/thumb/a/250x250bb.jpg",
                            "https://www.apple.com/", "https://music.apple.com/search?term=a"):
                    self.assertFalse(artwork._allowed_url(url), url)


if __name__ == "__main__":
    unittest.main()
