"""Cooperatively polled local commands and uploads for the primary ESP32.

Each poll performs at most one nonblocking socket I/O operation. Uploads use a
numeric IPv4 peer and HTTP/1.0; Flask's JSON response may have a Content-Length
or terminate at EOF. Never call the older blocking command or upload methods
from the sampling loop when using these transports.
"""

import json
import socket
import gc

from timeutil import ms_diff, now_ms


CHUNK = 384
MAX_COMMAND = 512
MAX_REPLY = 4096
MAX_BATCH = 10
MAX_POST = 12 * 1024
MAX_HEADERS = 2048
UPLOAD_TIMEOUT_MS = 8000
CLIENT_TIMEOUT_MS = 1500

# EAGAIN/EWOULDBLOCK, EINPROGRESS, EALREADY. lwIP and Winsock also report
# ENOTCONN until an asynchronous connect completes.
_PENDING = (11, 35, 36, 37, 119, 114, 115, 128, 107, 10035, 10036, 10037, 10057)


def _pending(exc):
    return bool(exc.args) and exc.args[0] in _PENDING


def _close(sock):
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass


def _write(sock, data, pos):
    size = sock.send(data[pos:pos + CHUNK])
    if size == 0:
        raise OSError("socket closed during write")
    return pos + (size or 0)


class CommandEndpoint:
    """One connection, one complete JSON command and one JSON reply per client."""

    def __init__(self, handle, port=8080, host="0.0.0.0"):
        if not 0 <= port <= 65535:
            raise ValueError("invalid command port")
        self.handle = handle
        self.port = port
        self.host = host
        self.listener = None
        self.client = None
        self.request = bytearray()
        self.reply = None
        self.offset = 0
        self.started_ms = 0

    def start(self):
        if self.listener is not None:
            return
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.setblocking(False)
            listener.bind((self.host, self.port))
            listener.listen(2)
        except OSError:
            _close(listener)
            raise
        self.listener = listener

    def _end_client(self):
        _close(self.client)
        self.client = self.reply = None
        self.request = bytearray()
        self.offset = 0

    def close(self):
        self._end_client()
        _close(self.listener)
        self.listener = None

    def _answer(self, response):
        data = json.dumps(response).encode()
        self.reply = data if len(data) <= MAX_REPLY else b'{"ok":false,"error":"reply too large"}'
        self.started_ms = now_ms()

    def poll(self):
        if self.listener is None:
            return
        if self.client is None:
            try:
                self.client, _ = self.listener.accept()
                self.client.setblocking(False)
                self.started_ms = now_ms()
            except OSError:
                if self.client is not None:
                    self._end_client()
            return
        if ms_diff(now_ms(), self.started_ms) >= CLIENT_TIMEOUT_MS:
            self._end_client()
            return
        try:
            if self.reply is not None:
                self.offset = _write(self.client, self.reply, self.offset)
                if self.offset == len(self.reply):
                    self._end_client()
                return
            chunk = self.client.recv(CHUNK)
            if chunk is None:
                return
            if len(self.request) + len(chunk) > MAX_COMMAND:
                self._answer({"ok": False, "error": "request too large"})
                return
            self.request.extend(chunk)
            try:
                raw = bytes(self.request)
                obj = json.loads(raw.decode())
            except ValueError:
                if not chunk or len(self.request) == MAX_COMMAND:
                    self._answer({"ok": False, "error": "incomplete or invalid JSON"})
                return
            if not isinstance(obj, dict):
                self._answer({"ok": False, "error": "request must be an object"})
                return
            # Handler (authentication, clamping and dispatch) runs only once.
            self._answer(self.handle(raw))
        except OSError as exc:
            if not _pending(exc):
                self._end_client()


class TelemetryTransport:
    """One bounded batch in flight; poll() yields one final (outcome, payload)."""

    def __init__(self, host, port, key):
        octets = host.split(".")
        if (len(octets) != 4 or any(
                not 1 <= len(s) <= 3 or not all(c in "0123456789" for c in s)
                or int(s) > 255 or str(int(s)) != s for s in octets)):
            raise ValueError("telemetry host must be a numeric IPv4 address")
        if not 1 <= port <= 65535:
            raise ValueError("invalid telemetry port")
        if not key or len(key) > 256 or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise ValueError("invalid telemetry API key")
        self.host, self.port, self.key = host, port, key
        self.sock = self.result = None
        self.request = None
        self.response = bytearray()
        self.offset = self.count = self.started_ms = 0
        self.status = self.length = None

    def close(self):
        _close(self.sock)
        self.sock = self.result = self.request = None
        self.response = bytearray()
        self.status = self.length = None
        self.offset = self.count = 0

    def start(self, batch):
        if self.sock is not None or self.result is not None:
            return False
        gc.collect()
        if not isinstance(batch, (list, tuple)) or not 1 <= len(batch) <= MAX_BATCH:
            self.result = ("drop", "batch must contain 1 to 10 events")
            return True
        try:
            body = json.dumps({"events": batch}).encode()
        except (ValueError, TypeError):
            self.result = ("drop", "events must be JSON serializable")
            return True
        if len(body) > MAX_POST:
            self.result = ("drop", "batch too large")
            return True
        header = ("POST /telemetry HTTP/1.0\r\nHost: %s:%d\r\nX-API-Key: %s\r\n"
                  "Content-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                  % (self.host, self.port, self.key, len(body)))
        self.request = header.encode() + body
        self.count = len(batch)
        self.started_ms = now_ms()
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.setblocking(False)
            try:
                self.sock.connect((self.host, self.port))
            except OSError as exc:
                if not _pending(exc):
                    raise
        except OSError as exc:
            self.result = ("retry", "connection failed %s" % (exc.args,))
        return True

    def _headers(self, header):
        lines = header.split(b"\r\n")
        parts = lines[0].split()
        if len(parts) < 2 or parts[0] not in (b"HTTP/1.0", b"HTTP/1.1"):
            raise ValueError()
        if len(parts[1]) != 3 or not parts[1].isdigit():
            raise ValueError()
        self.status = int(parts[1])
        for line in lines[1:]:
            key, value = line.split(b":", 1)
            if key.lower() == b"content-length":
                value = value.strip()
                if self.length is not None or not value.isdigit():
                    raise ValueError()
                self.length = int(value)
            elif key.lower() == b"transfer-encoding":
                raise ValueError()  # HTTP/1.0 request; framing must be unambiguous.

    def _ack(self):
        data = json.loads(bytes(self.response).decode())
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise ValueError()
        accepted, duplicates, rejected = data.get("accepted"), data.get("duplicates"), data.get("rejected")
        if (type(accepted) is not int or type(duplicates) is not int or
                min(accepted, duplicates) < 0 or not isinstance(rejected, list) or
                accepted + duplicates + len(rejected) != self.count):
            raise ValueError()
        indices = set()
        for rejection in rejected:
            if not isinstance(rejection, dict):
                raise ValueError()
            i = rejection.get("index")
            if (type(i) is not int or not 0 <= i < self.count or i in indices or
                    not isinstance(rejection.get("error"), str)):
                raise ValueError()
            indices.add(i)
        return ("ack", {"accepted": accepted, "duplicates": duplicates, "rejected": rejected})

    def _read(self):
        chunk = self.sock.recv(CHUNK)
        if chunk is None:
            return None
        self.response.extend(chunk)
        if self.status is None:
            end = self.response.find(b"\r\n\r\n")
            if end < 0:
                if not chunk or len(self.response) > MAX_HEADERS:
                    raise ValueError()
                return None
            if end > MAX_HEADERS:
                raise ValueError()
            self._headers(bytes(self.response[:end]))
            self.response = self.response[end + 4:]
            if not 200 <= self.status < 300:
                permanent = 400 <= self.status < 500 and self.status not in (401, 403, 408, 429)
                return ("drop" if permanent else "retry", "HTTP %d" % self.status)
        n = len(self.response)
        if n > MAX_REPLY or (self.length is not None and (self.length > MAX_REPLY or n > self.length)):
            raise ValueError()
        if self.length is not None and n == self.length:
            return self._ack()
        if not chunk:
            if self.length is not None:
                raise ValueError()
            return self._ack()
        return None

    def poll(self):
        result = self.result
        if result is None and self.sock is None:
            return None
        if result is None:
            try:
                if ms_diff(now_ms(), self.started_ms) >= UPLOAD_TIMEOUT_MS:
                    result = ("retry", "upload timed out")
                elif self.offset < len(self.request):
                    self.offset = _write(self.sock, self.request, self.offset)
                else:
                    result = self._read()
            except OSError as exc:
                if not _pending(exc):
                    result = ("retry", "socket I/O failed")
            except (ValueError, OverflowError):
                # The server may have stored the batch; resend with original IDs.
                result = ("retry", "invalid or incomplete HTTP acknowledgment")
        if result is not None:
            self.close()
        return result