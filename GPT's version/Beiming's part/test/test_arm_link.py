"""Exercise the production packet format, peer checks and leases on desktop."""

import importlib.util
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("bench_arm_link", Path(__file__).resolve().parents[1] / "arm_link.py")
link = importlib.util.module_from_spec(spec)
spec.loader.exec_module(link)
LEFT = bytes.fromhex("0a1122334455")
RIGHT = bytes.fromhex("0a9988776655")


class Station:
    IF_STA = 0

    def __init__(self, interface):
        assert interface == self.IF_STA

    def active(self, flag):
        assert flag

    def isconnected(self):
        return False

    def config(self, channel):
        assert channel == 1


class Radio:
    def __init__(self):
        self.sent = []
        self.inbox = []
        self.fail_send = False

    def active(self, flag):
        assert flag

    def add_peer(self, address):
        self.peer = address

    def send(self, address, msg, sync):
        assert address == self.peer and not sync
        if self.fail_send:
            raise OSError("radio busy")
        self.sent.append(msg)

    def recvinto(self, fields, timeout):
        assert timeout == 0
        if not self.inbox:
            return 0
        fields[0], msg, fields[3] = self.inbox.pop(0)
        fields[1][:len(msg)] = msg
        return len(msg)


def endpoint(role, peer):
    firmware = {"network": SimpleNamespace(WLAN=Station), "espnow": SimpleNamespace(ESPNow=Radio)}
    with patch.dict(sys.modules, firmware):
        return link.ArmLink(role, peer.hex(":"), 1)


def frame(seq=1, value=640, tag=b"L", boot=7, magic=b"A1"):
    return struct.pack("<2s1sIHHH", magic, tag, boot, seq, value, 0)


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.primary = endpoint("primary", LEFT)
        self.left = endpoint("left", RIGHT)
        self.now = 1000
        # Separate the radio's wrapped boot tick from application elapsed time.
        # A short synthetic wrap period exercises cross-wrap cases on desktop.
        self.modulus = 4096
        self.clock = SimpleNamespace(ticks_ms=lambda: self.now % self.modulus,
                                     ticks_diff=lambda a,b: ((a - b + 2048) % 4096) - 2048)
        self.enter_patch = patch.object(link, "time", self.clock)
        self.enter_patch.start()
        self.addCleanup(self.enter_patch.stop)

    def test_distance_sender_roundtrip_and_invalid_frame(self):
        self.left.send(None)
        self.assertEqual(self.left.radio.sent, [])
        for raw, expected in [(412, 412), (4000, 4000), (4050, 0), (0, 0), (-1, 0)]:
            with self.subTest(raw=raw):
                self.left.send(raw)
                msg = self.left.radio.sent[-1]
                self.assertEqual(len(msg), 13)
                self.primary.radio.inbox.append((LEFT, msg, self.now))
                self.assertEqual(self.primary.receive(0), expected)
        self.left.radio.fail_send = True
        self.left.send(370)
        self.assertEqual(self.left.send_errors, 1)

    def test_center_episode_repeats_and_expires_at_air_arrival(self):
        self.primary.boot_id = 0xBC
        for _ in range(2):
            self.primary.send("once", "C:12")
        self.now = 4100  # A few ms after the tick counter wraps.
        self.left.radio.inbox.extend((RIGHT, msg, 4080) for msg in self.primary.radio.sent)
        self.assertIsNone(self.left.receive(100))
        self.assertEqual(self.left.center_request(330), ("once", "C:bc:12"))
        self.assertEqual(self.left.center_request(331), ("off", None))
        self.primary.send("continuous")
        self.left.radio.inbox.append((RIGHT, self.primary.radio.sent[-1], 3700))
        self.assertIsNone(self.left.receive(331))
        self.assertFalse(self.left.connected(331))

    def test_near_center_strength_expires_with_center_command(self):
        self.primary.send("once", "C:12", full_strength=True)
        self.left.radio.inbox.append((RIGHT, self.primary.radio.sent[-1], self.now))
        self.assertIsNone(self.left.receive(100))
        self.assertEqual(self.left.center_request(100)[0], "once")
        self.assertTrue(self.left.center_full_strength(350))
        self.assertFalse(self.left.center_full_strength(351))

    def test_peer_type_length_and_value_are_checked(self):
        radio = self.primary.radio
        for mac, packet in [(RIGHT, frame()), (LEFT, b"!"), (LEFT, frame(tag=b"C")),
                            (LEFT, frame(value=4099)), (LEFT, frame(magic=b"Z9"))]:
            radio.inbox.append((mac, packet, self.now))
        self.assertIsNone(self.primary.receive(40))
        self.assertEqual(len(radio.inbox), 1)  # Each loop handles at most four packets.
        self.assertIsNone(self.primary.receive(40))
        self.assertEqual(self.primary.rejected, 5)
        self.assertFalse(self.primary.connected(40))

    def test_sequence_wrap_duplicate_late_and_peer_reboot(self):
        def feed(seq, when, boot=7):
            self.now = 1000 + when
            self.primary.radio.inbox.append((LEFT, frame(seq, boot=boot), self.now))
            return self.primary.receive(when)

        self.assertEqual(feed(65535, 0), 640)
        self.assertEqual(feed(0, 50), 640)
        self.assertIsNone(feed(65535, 60))
        self.assertIsNone(feed(0, 280))
        self.assertIsNone(feed(0, 301))
        self.assertFalse(self.primary.connected(301))
        self.assertEqual(feed(0, 302, boot=8), 640)
        self.assertTrue(self.primary.connected(302))


if __name__ == "__main__":
    unittest.main()
