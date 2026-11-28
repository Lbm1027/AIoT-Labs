"""Tiny HTTP POST client for telemetry, built on raw sockets (works on MicroPython and CPython).

Why not urequests/requests? Their availability and `timeout=` support differ between MicroPython
builds, and a request that hangs would stall the main loop. With a raw socket we control the
timeout exactly, and the SAME code is exercised by the desktop simulator and the real board.

Limitation (stated on purpose): plain http:// only, no TLS. Our Lab 6 server also ran on plain
HTTP, port 5000. A deployment with real user data should put the server behind HTTPS.
"""
import json
import socket

from uplink import ACK, RETRY, DROP


def _split(url):
    if not url.startswith("http://"):
        raise ValueError("only http:// URLs are supported")
    rest = url[7:]
    hostport, _, path = rest.partition("/")
    host, _, port = hostport.partition(":")
    return host, int(port or 80), "/" + path


def make_post(url, api_key, timeout_s=2):
    """Return post(batch) -> ACK | RETRY | DROP for Uplink.

    Status mapping:
      2xx                   -> ACK    (stored; remove from queue)
      401 / 403 / 408 / 429 / 5xx / network error -> RETRY (config problem or server trouble: keep the
                               data and back off; 401/403 mean a wrong API key, so dropping would lose data)
      any other 4xx         -> DROP   (the server will never accept this batch; do not block the queue)
    """
    host, port, path = _split(url)

    def post(batch):
        body = json.dumps({"events": batch}).encode()
        head = ("POST %s HTTP/1.0\r\nHost: %s\r\nContent-Type: application/json\r\n"
                "X-API-Key: %s\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                % (path, host, api_key, len(body))).encode()
        s = None
        try:
            addr = socket.getaddrinfo(host, port)[0][-1]
            s = socket.socket()
            s.settimeout(timeout_s)          # bounds connect, send and recv individually
            s.connect(addr)
            s.sendall(head + body)
            first = b""
            while len(first) < 12:           # need "HTTP/1.x NNN"
                chunk = s.recv(64)
                if not chunk:
                    break
                first += chunk
            status = int(first[9:12])
        except Exception:
            return RETRY
        finally:
            if s:
                try:
                    s.close()
                except Exception:
                    pass
        if 200 <= status < 300:
            return ACK
        if status in (401, 403, 408, 429) or status >= 500:
            return RETRY
        return DROP

    return post
