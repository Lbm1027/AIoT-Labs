"""Cloud telemetry server for the obstacle-warning wristband (Part B).

Run:   API_KEY=           (dev server on port 5000)
Then:  open http://<host>:5000/dashboard

Endpoints
  POST /telemetry   device -> cloud. Body: {"events": [ ... ]} (or one event object). Needs X-API-Key.
  GET  /events      latest events as JSON            (?limit=100&device=right-arm)
  GET  /stats       counts per direction / kind
  GET  /dashboard   HTML page with a distance plot, counts and the latest events
  GET  /healthz     liveness check, no auth

Event schema (what the ESP32 sends)
  device (str)   boot (int)   seq (int)   t_ms (int, device uptime in ms)
  dist_mm (int 0..8191)   dir ("L"|"C"|"R")   dropoff (bool)   battery (int 0..100, optional)
  kind ("approach"|"dropoff"|"fault"|"fall", default "approach")   label (optional short string,
  e.g. the edge classifier's "obstacle"/"wall"/"drop_off"/"noise")

Design decisions (for the report):
  * SQLite, not a managed database. Zero cost, zero extra services, one file, and enough for this
    data rate. (Firestore would also work but needs billing and a service account.) Easy to swap:
    every query lives in this file.
  * Idempotent ingest. The device retries batches whose ACK was lost, so (device, boot, seq) is a
    UNIQUE key and duplicates are silently ignored: at-least-once delivery, exactly-once storage.
  * The device clock is "milliseconds since boot" (no RTC/NTP guarantee while offline), so we store
    `t_ms` AND the server's `received_at`. The dashboard plots in event order (see distance_svg).
  * Validate everything, trust nothing. Bad events are rejected individually and reported by index,
    so one poison event can never block the rest of a batch.
  * Authentication: write endpoints require an API key compared in constant time. Reads can be
    protected with READ_KEY. If API_KEY is not set we generate a random one and print it, instead
    of silently running open.
  * Fall alerts: a "fall" event triggers a push notification through ntfy.sh (free; the caregiver
    installs the ntfy phone app and subscribes to the topic). The topic is the shared secret, so it
    is configured only on the server (NTFY_TOPIC), never on the device. A cooldown stops repeated
    alerts from flooding the phone. Sending happens in a background thread so ingest never waits
    for the internet.
  * Plain HTTP and Flask's dev server are fine for a class demo; production would use HTTPS and a
    WSGI server (gunicorn).
"""
import hmac
import html
import json
import os
import secrets as pysecrets
import sqlite3
import threading
import time
import urllib.request

from flask import Flask, Response, g, jsonify, request

DIRS = ("L", "C", "R")
KINDS = ("approach", "dropoff", "fault", "fall", "obstacle")
MAX_BATCH = 100
CLOSE_MM = 500          # matches SAFETY_FLOOR_MM on the device: "close approach" in the dashboard

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device      TEXT    NOT NULL,
    boot        INTEGER NOT NULL,
    seq         INTEGER NOT NULL,
    t_ms        INTEGER NOT NULL,
    received_at REAL    NOT NULL,
    dist_mm     INTEGER NOT NULL,
    dir         TEXT    NOT NULL,
    dropoff     INTEGER NOT NULL,
    battery     INTEGER,
    kind        TEXT    NOT NULL,
    label       TEXT,
    sample_window TEXT,
    UNIQUE (device, boot, seq)
);
CREATE INDEX IF NOT EXISTS idx_events_received ON events (received_at);
"""


# --------------------------------------------------------------------------- validation
def _int(e, key, lo, hi, required=True, default=None):
    if key not in e or e[key] is None:
        if required:
            raise ValueError("missing %s" % key)
        return default
    v = e[key]
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("%s must be an integer" % key)
    if not lo <= v <= hi:
        raise ValueError("%s out of range %d..%d" % (key, lo, hi))
    return v


def clean_event(e):
    """Return a validated, normalised event or raise ValueError with a human-readable reason."""
    if not isinstance(e, dict):
        raise ValueError("event must be an object")
    device = e.get("device")
    if (not isinstance(device, str) or not 1 <= len(device) <= 32
            or not all(c.isalnum() or c in "-_" for c in device)):
        raise ValueError("device must be 1-32 chars of letters, digits, - or _")
    direction = e.get("dir")
    if direction not in DIRS:
        raise ValueError("dir must be one of L, C, R")
    kind = e.get("kind", "approach")
    if kind not in KINDS:
        raise ValueError("kind must be one of %s" % ", ".join(KINDS))
    dropoff = e.get("dropoff", False)
    if not isinstance(dropoff, bool):
        raise ValueError("dropoff must be true or false")
    label = e.get("label")
    if label is not None and (not isinstance(label, str) or len(label) > 24):
        raise ValueError("label must be a string of at most 24 chars")
    return {
        "device": device,
        "boot": _int(e, "boot", 0, 2 ** 31 - 1),
        "seq": _int(e, "seq", 0, 2 ** 31 - 1),
        "t_ms": _int(e, "t_ms", 0, 2 ** 40),
        "dist_mm": _int(e, "dist_mm", 0, 8191),
        "dir": direction,
        "dropoff": dropoff,
        "battery": _int(e, "battery", 0, 100, required=False),
        "kind": kind,
        "label": label,
    }


def clean_window(raw):
    """Keep at most twenty ordered samples and only the fields used by Part C."""
    if not isinstance(raw, list):
        return []
    result = []
    previous = -1
    for sample in raw[-20:]:
        if not isinstance(sample, dict):
            continue
        tick = sample.get("t_ms")
        if type(tick) is not int or not previous < tick <= 2 ** 40:
            continue
        row = {"t_ms": tick}
        previous = tick
        for key in ("L_mm", "C_mm", "R_mm"):
            value = sample.get(key)
            row[key] = value if type(value) is int and 0 < value <= 4000 else None
        tilt = sample.get("tilt")
        row["tilt"] = tilt if type(tilt) in (float, int) and -90 <= tilt <= 90 else None
        result.append(row)
    return result


# --------------------------------------------------------------------------- notifications
def make_ntfy_notifier(server, topic):
    """Return notify(title, message) that posts to ntfy.sh, or None when no topic is configured."""
    if not topic:
        return None

    def notify(title, message):
        req = urllib.request.Request(
            "%s/%s" % (server.rstrip("/"), topic), data=message.encode(), method="POST",
            headers={"Title": title, "Priority": "urgent", "Tags": "warning"})  # headers must be ASCII
        urllib.request.urlopen(req, timeout=5).close()

    return notify


# --------------------------------------------------------------------------- dashboard
COLORS = {"L": "#0072B2", "C": "#E69F00", "R": "#CC79A7"}   # colour-blind-safe palette


def distance_svg(rows, width=720, height=260):
    """Scatter plot of distance per event (oldest -> newest), colour per direction. Inline SVG, no JS/CDN."""
    pad_l, pad_r, pad_t, pad_b = 48, 12, 12, 28
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    ymax = 4000
    parts = ['<svg viewBox="0 0 %d %d" role="img" aria-label="Distance to obstacles over time" '
             'style="width:100%%;height:auto">' % (width, height)]
    for mm in (0, 1000, 2000, 3000, 4000):
        y = pad_t + h - h * mm / ymax
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="currentColor" opacity=".15"/>'
                     % (pad_l, pad_l + w, y, y))
        parts.append('<text x="%d" y="%.1f" font-size="10" text-anchor="end" fill="currentColor" '
                     'opacity=".7">%.1f m</text>' % (pad_l - 6, y + 3, mm / 1000))
    yc = pad_t + h - h * CLOSE_MM / ymax
    parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="#D55E00" stroke-dasharray="4 3"/>'
                 % (pad_l, pad_l + w, yc, yc))
    parts.append('<text x="%d" y="%.1f" font-size="10" fill="#D55E00">close approach (0.5 m)</text>'
                 % (pad_l + 4, yc - 3))
    if rows:
        # x = event order, not arrival time: after an outage the device flushes its queue in one
        # burst, so arrival times would pile the points into a vertical stripe. The device's own
        # timestamps (t_ms) stay in the database for analysis.
        n = len(rows)
        for i, r in enumerate(rows):
            x = pad_l + (w * i / (n - 1) if n > 1 else w / 2)
            y = pad_t + h - h * min(r["dist_mm"], ymax) / ymax
            parts.append('<circle cx="%.1f" cy="%.1f" r="3.5" fill="%s"><title>%s %d mm</title></circle>'
                         % (x, y, COLORS[r["dir"]], r["dir"], r["dist_mm"]))
    lx = pad_l
    for d, name in (("L", "Left"), ("C", "Center"), ("R", "Right")):
        parts.append('<circle cx="%d" cy="%d" r="5" fill="%s"/><text x="%d" y="%d" font-size="11" '
                     'fill="currentColor">%s</text>' % (lx, height - 10, COLORS[d], lx + 9, height - 6, name))
        lx += 80
    parts.append("</svg>")
    return "".join(parts)


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="5"><title>Obstacle Warning Telemetry</title>
<style>
:root{--bg:#fff;--fg:#1b1f24;--card:#f4f6f8;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#14171a;--fg:#e6e9ec;--card:#1e2328;--bad:#ff8a80}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:15px/1.4 system-ui,sans-serif;max-width:860px;margin-inline:auto}
h1{font-size:1.3rem;margin:0 0 12px}h2{font-size:1rem;margin:20px 0 8px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:8px}
.card{background:var(--card);border-radius:8px;padding:10px}.card b{display:block;font-size:1.4rem}
table{border-collapse:collapse;width:100%%;font-size:13px}th,td{text-align:left;padding:4px 6px;border-bottom:1px solid #8884}
.bad{color:var(--bad);font-weight:600}.wrap{overflow-x:auto}
</style></head><body>
<h1>Obstacle Warning Telemetry</h1>
<div class="grid">%(cards)s</div>
<h2>Distance to nearest obstacle (latest %(n)d events, oldest to newest)</h2>%(svg)s
<h2>Latest events</h2><div class="wrap"><table>
<tr><th>time</th><th>device</th><th>dir</th><th>dist (mm)</th><th>kind</th><th>label</th><th>drop-off</th><th>batt %%</th></tr>
%(rows)s</table></div></body></html>"""


# --------------------------------------------------------------------------- app factory
def create_app(config=None):
    cfg = {
        "DB_PATH": os.environ.get("DB_PATH", "telemetry.db"),
        "API_KEY": os.environ.get("API_KEY"),
        "READ_KEY": os.environ.get("READ_KEY"),            # optional: protect GET endpoints too
        "NTFY_SERVER": os.environ.get("NTFY_SERVER", "https://ntfy.sh"),
        "NTFY_TOPIC": os.environ.get("NTFY_TOPIC"),
        "NTFY_COOLDOWN_S": float(os.environ.get("NTFY_COOLDOWN_S", "60")),
        "NOTIFIER": None,                                   # tests inject a fake
        "CLASSIFY_EVENT": None,
    }
    cfg.update(config or {})
    if not cfg["API_KEY"]:
        cfg["API_KEY"] = pysecrets.token_urlsafe(16)
        print("WARNING: API_KEY not set. Generated one for this run: %s" % cfg["API_KEY"])
    notifier = cfg["NOTIFIER"] or make_ntfy_notifier(cfg["NTFY_SERVER"], cfg["NTFY_TOPIC"])

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024          # ~400 events; a batch is ~3 KB
    app.config["API_KEY"] = cfg["API_KEY"]                 # exposed so tests/tools can read it
    last_alert = {}                                        # device -> time of last notification
    alert_lock = threading.Lock()

    with sqlite3.connect(cfg["DB_PATH"]) as db:
        db.executescript(SCHEMA)
        columns = {column[1] for column in db.execute("PRAGMA table_info(events)")}
        if "sample_window" not in columns:
            db.execute("ALTER TABLE events ADD COLUMN sample_window TEXT")
        db.execute("PRAGMA journal_mode=WAL")              # readers don't block the writer

    def get_db():
        if "db" not in g:
            g.db = sqlite3.connect(cfg["DB_PATH"])
            g.db.row_factory = sqlite3.Row
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    def key_ok(supplied, expected):
        return supplied is not None and hmac.compare_digest(supplied.encode(), expected.encode())

    def require_write_key():
        if not key_ok(request.headers.get("X-API-Key"), cfg["API_KEY"]):
            return jsonify(ok=False, error="unauthorized"), 401
        return None

    def require_read_key():
        if cfg["READ_KEY"] and not key_ok(request.args.get("key"), cfg["READ_KEY"]):
            return jsonify(ok=False, error="unauthorized"), 401
        return None

    def maybe_alert(device, ev):
        """Send a ntfy push for a fall, at most once per cooldown per device."""
        if notifier is None:
            return
        now = time.time()
        with alert_lock:
            if now - last_alert.get(device, 0) < cfg["NTFY_COOLDOWN_S"]:
                return
            last_alert[device] = now
        msg = "Possible fall detected on %s (nearest obstacle %d mm)." % (device, ev["dist_mm"])

        def send():
            try:
                notifier("Fall alert", msg)
            except Exception as e:                        # alerts are best effort
                print("ntfy failed:", e)

        threading.Thread(target=send, daemon=True).start()

    # ---- routes ----
    @app.get("/")
    def index():
        return ("Obstacle-warning telemetry server. POST /telemetry, GET /dashboard, /events, /stats.\n",
                200, {"Content-Type": "text/plain; charset=utf-8"})

    @app.get("/healthz")
    def healthz():
        return jsonify(ok=True)

    @app.post("/telemetry")
    def telemetry():
        denied = require_write_key()
        if denied:
            return denied
        if request.content_length and request.content_length > app.config["MAX_CONTENT_LENGTH"]:
            return jsonify(ok=False, error="body too large"), 413    # get_json(silent=True) would hide this
        body = request.get_json(silent=True)
        if body is None:
            return jsonify(ok=False, error="body must be JSON"), 400
        events = body.get("events") if isinstance(body, dict) and "events" in body else [body]
        if not isinstance(events, list) or not events:
            return jsonify(ok=False, error="events must be a non-empty list"), 400
        if len(events) > MAX_BATCH:
            return jsonify(ok=False, error="at most %d events per batch" % MAX_BATCH), 400
        db, accepted, dups, rejected, falls = get_db(), 0, 0, [], []
        now = time.time()
        for i, raw in enumerate(events):
            try:
                e = clean_event(raw)
            except ValueError as err:
                rejected.append({"index": i, "error": str(err)})
                continue
            window = clean_window(raw.get("window"))
            if window and cfg["CLASSIFY_EVENT"] and e["label"] is None:
                try:
                    label = cfg["CLASSIFY_EVENT"](dict(e, window=window))
                    if isinstance(label, str) and 0 < len(label) <= 24:
                        e["label"] = label
                except Exception:
                    app.logger.exception("Could not classify telemetry")
            cur = db.execute(
                "INSERT OR IGNORE INTO events (device,boot,seq,t_ms,received_at,dist_mm,dir,dropoff,"
                "battery,kind,label,sample_window) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (e["device"], e["boot"], e["seq"], e["t_ms"], now, e["dist_mm"], e["dir"],
                 int(e["dropoff"]), e["battery"], e["kind"], e["label"],
                 json.dumps(window, separators=(",", ":")) if window else None))
            if cur.rowcount:
                accepted += 1
                if e["kind"] == "fall":
                    falls.append(e)
            else:
                dups += 1                                  # a retried batch: already stored
        db.commit()
        for e in falls:
            maybe_alert(e["device"], e)
        return jsonify(ok=True, accepted=accepted, duplicates=dups, rejected=rejected)

    def fetch(limit, device=None, include_window=False):
        q, args = "SELECT * FROM events", []
        if device:
            q += " WHERE device = ?"
            args.append(device)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        rows = [dict(r) for r in get_db().execute(q, args).fetchall()][::-1]
        for row in rows:
            samples = row.pop("sample_window")
            if include_window and samples:
                row["window"] = json.loads(samples)
        return rows

    app.extensions["wristband_events"] = fetch

    @app.get("/events")
    def events():
        denied = require_read_key()
        if denied:
            return denied
        try:
            limit = max(1, min(int(request.args.get("limit", 100)), 1000))
        except ValueError:
            return jsonify(ok=False, error="limit must be an integer"), 400
        return jsonify(ok=True, events=fetch(limit, request.args.get("device"),
                                             include_window=request.args.get("window") == "1"))

    def stats_dict():
        db = get_db()
        total = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        by_dir = {d: db.execute("SELECT COUNT(*) FROM events WHERE dir=?", (d,)).fetchone()[0] for d in DIRS}
        by_kind = {k: db.execute("SELECT COUNT(*) FROM events WHERE kind=?", (k,)).fetchone()[0] for k in KINDS}
        close = db.execute("SELECT COUNT(*) FROM events WHERE dist_mm < ?", (CLOSE_MM,)).fetchone()[0]
        return {"total": total, "by_dir": by_dir, "by_kind": by_kind, "close_approaches": close}

    @app.get("/stats")
    def stats():
        denied = require_read_key()
        if denied:
            return denied
        return jsonify(ok=True, **stats_dict())

    @app.get("/dashboard")
    def dashboard():
        denied = require_read_key()
        if denied:
            return denied
        rows, st = fetch(200), stats_dict()
        cards = "".join('<div class="card">%s<b>%s</b></div>' % (html.escape(label), html.escape(str(v)))
                        for label, v in (("events", st["total"]), ("close approaches", st["close_approaches"]),
                                         ("left", st["by_dir"]["L"]), ("center", st["by_dir"]["C"]),
                                         ("right", st["by_dir"]["R"]), ("falls", st["by_kind"]["fall"])))
        trs = []
        for r in reversed(rows[-20:]):                     # newest first in the table
            cls = ' class="bad"' if r["dist_mm"] < CLOSE_MM or r["kind"] == "fall" else ""
            trs.append("<tr%s><td>%s</td><td>%s</td><td>%s</td><td>%d</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                cls, time.strftime("%H:%M:%S", time.localtime(r["received_at"])), html.escape(r["device"]),
                r["dir"], r["dist_mm"], html.escape(r["kind"]), html.escape(r["label"] or ""),
                "yes" if r["dropoff"] else "", "" if r["battery"] is None else r["battery"]))
        page = PAGE % {"cards": cards, "n": len(rows), "svg": distance_svg(rows), "rows": "".join(trs)}
        return Response(page, mimetype="text/html")

    return app


if __name__ == "__main__":
    # Dev server. host 0.0.0.0 so the ESP32 on the LAN (or the internet, on the VM) can reach it.
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
