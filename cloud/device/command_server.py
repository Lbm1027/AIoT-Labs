"""On-device JSON command server (Part B).

Wire format (one JSON object per TCP connection, same style as the Lab 5 watch server):
    request : {"token": "<shared secret>", "name": "set_range", "args": [2.5]}
    response: {"ok": true, "msg": ...}   or   {"ok": false, "error": "..."}

Commands: set_range(meters) | quiet_mode(on/off) | prefer_side(left/center/right) | get_status()

Design decisions:
  * NEVER blocks the warning loop. The socket is non-blocking: poll() returns immediately when nobody
    is connecting, and otherwise spends at most ~REQ_DEADLINE_MS reading one short request. The main
    loop calls poll() once per iteration. (Trade-off: a slow client can delay the loop by that
    deadline, so keep it small. A hard guarantee would need a second thread.)
  * NEVER raises into the caller. handle() converts every failure into an {"ok": false} reply.
  * Authentication: a shared secret token, compared in constant time, plus a lockout after repeated
    failures to blunt brute-force guessing. This is "secured" in the sense of the course project, but
    it is plain TCP on the local network: the token and commands are NOT encrypted. A real product
    would use TLS. We state this limitation rather than hide it.
  * All arguments are clamped/validated in settings.py, so a bad (or malicious, or hallucinated by
    the voice LLM) command cannot disable the safety loop.
  * Request framing: we accept the request as soon as the bytes received so far parse as JSON, so
    clients need not send a newline or close their write side (the Lab 5 client does neither).

Assumptions: requests are tiny (< MAX_MSG bytes); the board and the client are on the same LAN.
"""
import json
import socket

from timeutil import now_ms, ms_diff, ms_add
import settings as S

MAX_MSG = 512             # bytes; commands are tiny, anything bigger is rejected
REQ_DEADLINE_MS = 200     # max time spent reading one request
MAX_FAILS = 5             # bad tokens before lockout
LOCKOUT_MS = 30000


def _const_eq(a, b):
    """Constant-time string compare (MicroPython has no hmac.compare_digest)."""
    a, b = a.encode(), b.encode()
    diff = len(a) ^ len(b)
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else 0
        y = b[i] if i < len(b) else 0
        diff |= x ^ y
    return diff == 0


class CommandServer:
    def __init__(self, settings, token, status_provider=None, port=8080, clock=now_ms):
        if not token:
            raise ValueError("a non-empty token is required")
        self.settings = settings
        self._token = token
        self._status_provider = status_provider    # optional callable -> dict (Part A / uplink / wifi info)
        self.port = port
        self._clock = clock
        self._t0 = clock()
        self._fails = 0
        self._locked_until = None
        self._srv = None
        self.started = False
        # name -> (function, number of arguments). Anything not listed here does not exist.
        self._commands = {
            "set_range": (self._set_range, 1),
            "quiet_mode": (self._quiet_mode, 1),
            "prefer_side": (self._prefer_side, 1),
            "get_status": (self._get_status, 0),
        }

    # ---- command implementations ------------------------------------------------------------
    def _set_range(self, meters):
        mm, clamped = self.settings.set_range_m(meters)
        return {"range_mm": mm, "clamped": clamped}

    def _quiet_mode(self, on):
        return {"quiet": self.settings.set_quiet(on), "safety_floor_mm": S.SAFETY_FLOOR_MM}

    def _prefer_side(self, side):
        return {"prefer_side": self.settings.set_prefer_side(side)}

    def _get_status(self):
        st = {"settings": self.settings.to_dict(),
              "uptime_s": ms_diff(self._clock(), self._t0) // 1000}
        if self._status_provider:
            try:
                st.update(self._status_provider())
            except Exception as e:                 # a broken provider must not break the command
                st["status_error"] = str(e)
        return st

    # ---- request handling (pure: easy to unit-test without sockets) -------------------------
    def _is_locked(self):
        if self._locked_until is None:
            return False
        if ms_diff(self._clock(), self._locked_until) >= 0:
            self._locked_until = None
            return False
        return True

    def _auth_failed(self):
        self._fails += 1
        if self._fails >= MAX_FAILS:
            self._locked_until = ms_add(self._clock(), LOCKOUT_MS)
            self._fails = 0

    def handle(self, raw):
        """Turn raw request bytes/str into a reply dict. Never raises."""
        try:
            if self._is_locked():
                return {"ok": False, "error": "locked: too many bad tokens, try later"}
            if isinstance(raw, (bytes, bytearray)):
                raw = bytes(raw).decode()
            msg = json.loads(raw)
            if not isinstance(msg, dict):
                return {"ok": False, "error": "request must be a JSON object"}
            tok = msg.get("token")
            if not isinstance(tok, str) or not _const_eq(tok, self._token):
                self._auth_failed()
                return {"ok": False, "error": "unauthorized"}
            self._fails = 0
            name, args = msg.get("name"), msg.get("args", [])
            if name not in self._commands:
                return {"ok": False, "error": "unknown command: %s" % name}
            func, nargs = self._commands[name]
            if not isinstance(args, list) or len(args) != nargs:
                return {"ok": False, "error": "%s needs %d argument(s)" % (name, nargs)}
            result = func(*args)
            self.settings.save_if_dirty()          # persist only if a setting actually changed
            return {"ok": True, "msg": result}
        except S.SettingError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:                     # bad JSON, flash error, anything unexpected
            return {"ok": False, "error": "bad request: %s" % e}

    # ---- socket plumbing --------------------------------------------------------------------
    def start(self):
        """Open the listening socket. Call once Wi-Fi is connected."""
        srv = socket.socket()
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except (OSError, AttributeError):
            pass
        srv.bind(("0.0.0.0", self.port))
        srv.listen(1)
        srv.setblocking(False)
        self._srv, self.started = srv, True
        if self.port == 0:                         # tests ask the OS for a free port
            self.port = srv.getsockname()[1]

    def stop(self):
        if self._srv:
            self._srv.close()
        self._srv, self.started = None, False

    def poll(self):
        """Serve at most one pending client. Returns True if a request was served."""
        if not self._srv:
            return False
        try:
            conn, _ = self._srv.accept()
        except OSError:                            # nobody waiting (EAGAIN / BlockingIOError)
            return False
        try:
            conn.settimeout(0.05)
            buf, t0 = b"", self._clock()
            while len(buf) < MAX_MSG and ms_diff(self._clock(), t0) < REQ_DEADLINE_MS:
                try:
                    chunk = conn.recv(MAX_MSG - len(buf))
                except OSError:                    # timeout: nothing more yet, check deadline
                    continue
                if not chunk:
                    break
                buf += chunk
                try:
                    json.loads(buf.decode())       # complete request received?
                    break
                except Exception:
                    pass                           # keep reading
            reply = self.handle(buf) if buf else {"ok": False, "error": "empty request"}
            conn.sendall(json.dumps(reply).encode())
        except Exception:
            pass
        finally:
            conn.close()
        return True
