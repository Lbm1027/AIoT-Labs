"""Drive the warning engine, device protocol, SQLite and dashboard together."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from run_demo import SimulatedWatch
from cloud.server.integrated_app import create_app
from integrated_device import Warnings, make_command_handler
import integration_net as net


class FlaskPeer:
    """Translate one real device HTTP request to Flask's in-process client."""

    def __init__(self, client):
        self.client = client
        self.request = bytearray()
        self.response = None

    def setblocking(self, flag):
        assert flag is False

    def connect(self, address):
        assert address == ("127.0.0.1", 5000)

    def send(self, data):
        self.request.extend(data)
        return len(data)

    def recv(self, count):
        if self.response is None:
            head, body = self.request.split(b"\r\n\r\n", 1)
            assert head.startswith(b"POST /telemetry HTTP/1.0\r\n")
            headers = dict(tuple(line.split(": ", 1)) for line in head.decode().splitlines()[1:])
            assert len(body) == int(headers["Content-Length"])
            reply = self.client.post("/telemetry", headers={"X-API-Key": headers["X-API-Key"]},
                                     data=bytes(body), content_type="application/json")
            self.response = b"HTTP/1.0 %d Result\r\nContent-Length: %d\r\n\r\n%s" % (
                reply.status_code, len(reply.data), reply.data)
        chunk, self.response = self.response[:count], self.response[count:]
        return chunk

    def close(self):
        pass


class WristbandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.watch = SimulatedWatch()
        self.warnings = Warnings(self.watch, "test-right")
        self.token = "test-command"
        handler = make_command_handler(self.warnings, self.token)
        self.client = create_app({
            "DB_PATH": str(Path(self.tmp.name) / "telemetry.db"), "API_KEY": "test-key",
            "NTFY_TOPIC": None, "CONTROL_KEY": "", "READ_KEY": None,
            "DEVICE_CLIENT": lambda cmd: handler(json.dumps(dict(cmd, token=self.token))),
        }).test_client()

    def frame(self, now, center):
        self.watch.advance({"t_ms": now, "L_mm": 3650, "C_mm": center, "R_mm": 3650,
                            "tilt": 0})
        self.warnings.capture()

    def clear(self):
        for now in range(0, 500, 50):
            self.frame(now, 3650)

    def upload(self):
        transport = net.TelemetryTransport("127.0.0.1", 5000, "test-key")
        with patch.object(net.socket, "socket", side_effect=lambda *a: FlaskPeer(self.client)):
            for _ in range(100):
                self.warnings.uplink.service_async(transport)
                if not len(self.warnings.uplink):
                    break
            else:
                self.fail("device did not receive a telemetry acknowledgment")

    def test_one_center_warning_is_classified_and_shown(self):
        self.clear()
        for now in range(500, 1700, 50):
            self.frame(now, 1100)
        self.assertEqual(self.watch.last_status["haptic_left"], "once")
        self.assertEqual(self.watch.last_status["haptic_right"], "once")
        self.assertEqual(len(self.warnings.uplink), 1)
        self.upload()
        self.assertEqual(self.warnings.uplink.stats["sent"], 1)
        panel = self.client.get("/system/data").get_json()
        self.assertEqual(len(panel["events"]), 1)
        event = panel["events"][0]
        self.assertEqual((event["dir"], event["kind"]), ("C", "obstacle"))
        self.assertIn(event["label"], (None, "wall", "obstacle", "noise"))
        self.assertEqual(panel["summary"]["total_warning_events"], 1)
        self.assertEqual(panel["summary"]["closest_obstacle_mm"], event["dist_mm"])
        self.assertIn(b"Obstacle warning device dashboard", self.client.get("/system").data)

    def test_dashboard_command_changes_real_warning_engine(self):
        self.clear()
        cmd = self.client.post("/control/command", json={"text": "set range to 2 meters"})
        self.assertEqual(cmd.status_code, 200)
        self.assertEqual(cmd.get_json()["msg"]["range_mm"], 2000)
        for now in range(500, 1100, 50):
            self.frame(now, 2400)
        self.assertEqual(self.watch.last_status["haptic_right"], "off")
        for now in range(1100, 1800, 50):
            self.frame(now, 1400)
        self.assertNotEqual(self.watch.last_status["haptic_right"], "off")
        status = self.client.get("/control/status").get_json()["msg"]
        self.assertEqual(status["settings"]["range_mm"], 2000)
        self.assertTrue(status["simulated"])

    def test_local_warning_continues_while_offline(self):
        transport = net.TelemetryTransport("127.0.0.1", 5000, "test-key")
        self.clear()
        for now in range(500, 1500, 50):
            self.frame(now, 1100)
            self.warnings.uplink.service_async(transport, connected=False)
        self.assertEqual(self.watch.last_status["haptic_right"], "once")
        self.assertEqual(len(self.warnings.uplink), 1)
        self.assertEqual(self.client.get("/system/data").get_json()["events"], [])
        self.upload()
        self.assertEqual(len(self.client.get("/system/data").get_json()["events"]), 1)
