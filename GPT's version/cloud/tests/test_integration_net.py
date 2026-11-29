"""Run offline with unittest; scripted sockets fragment every request and reply."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "device"))
import integration_net as net


class Peer:
    def __init__(self, reads):
        self.reads = list(reads)
        self.sent = bytearray()
        self.closed = False
        self.nonblocking = False

    def setblocking(self, value):
        assert value is False
        self.nonblocking = True

    def connect(self, addr):
        assert self.nonblocking and addr == ("127.0.0.1", 5000)
        raise OSError(115)

    def recv(self, size):
        assert self.nonblocking and size <= net.CHUNK
        if not self.reads:
            raise OSError(11)
        chunk = self.reads.pop(0)
        if chunk is None:
            raise OSError(11)
        assert len(chunk) <= size
        return chunk

    def send(self, data):
        assert self.nonblocking and len(data) <= net.CHUNK
        n = min(31, len(data))
        self.sent.extend(data[:n])
        return n

    def close(self):
        self.closed = True


def reply(status=200, payload=None, framed=True):
    body = json.dumps(payload).encode()
    head = b"HTTP/1.0 %d Result\r\n" % status
    if framed:
        head += b"Content-Length: %d\r\n" % len(body)
    full = head + b"\r\n" + body
    return [full[:3], None, full[3:17], full[17:41], full[41:], b""]


class IntegrationNetTests(unittest.TestCase):
    def post(self, fragments, n=3):
        peer = Peer(fragments)
        transport = net.TelemetryTransport("127.0.0.1", 5000, "test-token")
        with patch.object(net.socket, "socket", return_value=peer):
            batch = [{"seq": i} for i in range(n)]
            self.assertTrue(transport.start(batch))
            self.assertFalse(transport.start(batch))
            for _ in range(150):
                result = transport.poll()
                if result is not None:
                    break
            else:
                self.fail("transport never finished")
        self.assertTrue(peer.closed)
        head, body = peer.sent.split(b"\r\n\r\n", 1)
        self.assertTrue(head.startswith(b"POST /telemetry HTTP/1.0\r\n"))
        self.assertIn(b"X-API-Key: test-token\r\n", head)
        self.assertEqual(json.loads(body), {"events": batch})
        self.assertIsNone(transport.poll())
        return result

    def test_partial_success_with_all_rows_accounted_for(self):
        ack = dict(accepted=1, duplicates=1, rejected=[dict(index=2, error="bad value")])
        for framed in [True, False]:
            self.assertEqual(self.post(reply(payload=dict(ok=True, **ack), framed=framed)),
                             ("ack", ack))

    def test_malformed_success_is_retried(self):
        bad_acks = [
            dict(accepted=1, duplicates=1, rejected=[]),
            dict(accepted=True, duplicates=2, rejected=[]),
            dict(accepted=1, duplicates=0, rejected=[dict(index=1, error="x")] * 2),
            dict(accepted=1, duplicates=1, rejected=[dict(index=4, error="x")]),
            dict(accepted=1, duplicates=1, rejected=[dict(index=0)])
        ]
        for ack in bad_acks:
            with self.subTest(ack=ack):
                self.assertEqual(self.post(reply(payload=dict(ok=True, **ack)))[0], "retry")
        self.assertEqual(self.post([b"HTTP/1.0 200 ok\r\nContent-Length: 99\r\n\r\n{}", b""])[0], "retry")

    def test_transient_and_permanent_errors(self):
        for status in [401, 403, 408, 429, 503]:
            self.assertEqual(self.post(reply(status))[0], "retry")
        self.assertEqual(self.post(reply(422))[0], "drop")

    def test_non_numeric_host_refused_and_stalled_session_expires(self):
        with self.assertRaises(ValueError):
            net.TelemetryTransport("example.test", 5000, "test-only")
        peer = Peer([])
        transport = net.TelemetryTransport("127.0.0.1", 5000, "test-only")
        with patch.object(net.socket, "socket", return_value=peer), patch.object(net, "now_ms", return_value=0):
            self.assertTrue(transport.start([{}]))
            self.assertIsNone(transport.poll())
        with patch.object(net, "now_ms", return_value=net.UPLOAD_TIMEOUT_MS + 1):
            self.assertEqual(transport.poll()[0], "retry")
        self.assertTrue(peer.closed)

    def test_command_split_without_newline_dispatches_once(self):
        peer = Peer([b'{"name":"get_', None, b'status","args":[]}'])
        class Listener:
            def accept(self):
                return peer, None
        handled = []
        def handle(raw):
            handled.append(json.loads(raw))
            return {"ok": True, "msg": "a" * 100}
        endpoint = net.CommandEndpoint(handle)
        endpoint.listener = Listener()
        for _ in range(20):
            endpoint.poll()
            if peer.closed:
                break
        self.assertTrue(peer.closed)
        self.assertEqual(handled, [{"name": "get_status", "args": []}])
        self.assertEqual(json.loads(peer.sent), {"ok": True, "msg": "a" * 100})

    def test_slow_command_client_expires_without_dispatch(self):
        peer = Peer([b'{"name"'])
        endpoint = net.CommandEndpoint(lambda _: self.fail("partial command was dispatched"))
        endpoint.listener = object()
        endpoint.client = peer
        peer.setblocking(False)
        endpoint.started_ms = 5000
        with patch.object(net, "now_ms", return_value=5001):
            endpoint.poll()
        with patch.object(net, "now_ms", return_value=5000 + net.CLIENT_TIMEOUT_MS):
            endpoint.poll()
        self.assertTrue(peer.closed)


if __name__ == "__main__":
    unittest.main()
