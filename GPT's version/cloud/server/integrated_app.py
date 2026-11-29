"""One dashboard for the primary Feather, telemetry database and Part C algorithms."""

import hmac
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from flask import jsonify, render_template, request

if __package__ in (None, ""):  # Also allow python cloud/server/integrated_app.py.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from cloud.server import app as telemetry
from Harshita_Final_Project.integrated_ai import classify_event, parse_control, walk_summary


def send_to_board(host, port, token, command):
    """One JSON request and one JSON reply, framed by the board closing its TCP socket."""
    wire = dict(command, token=token)
    deadline = time.monotonic() + 3
    reply = bytearray()
    with socket.create_connection((host, port), timeout=2) as conn:
        conn.sendall(json.dumps(wire, separators=(",", ":")).encode())
        while len(reply) <= 32768:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Board reply timed out")
            conn.settimeout(remaining)
            data = conn.recv(2048)
            if not data:
                break
            reply.extend(data)
    if not reply or len(reply) > 32768:
        raise ValueError("Invalid board reply length")
    message = json.loads(reply)
    if not isinstance(message, dict) or not isinstance(message.get("ok"), bool):
        raise ValueError("Invalid board reply")
    return message


def create_app(config=None):
    settings = {
        "BOARD_HOST": os.environ.get("BOARD_HOST", ""),
        "BOARD_PORT": os.environ.get("BOARD_PORT", "8080"),
        "BOARD_TOKEN": os.environ.get("BOARD_TOKEN", ""),
        "CONTROL_KEY": os.environ.get("CONTROL_KEY", ""),
        "READ_KEY": os.environ.get("READ_KEY"),
        "CLASSIFY_EVENT": classify_event,
    }
    settings.update(config or {})
    app = telemetry.create_app(settings)
    board_lock = threading.Lock()
    speech_lock = threading.Lock()
    speech_model = None

    def read_allowed():
        expected = settings["READ_KEY"]
        actual = request.headers.get("X-Read-Key") or request.args.get("key", "")
        return not expected or hmac.compare_digest(actual.encode(), expected.encode())

    def control_allowed():
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            return False
        expected = settings["CONTROL_KEY"]
        if expected:
            actual = request.headers.get("X-Control-Key", "")
            return hmac.compare_digest(actual.encode(), expected.encode())
        # Default to a localhost operator. Check Host as well as peer address
        # so a different site cannot use browser DNS rebinding to operate a board.
        try:
            local = ipaddress.ip_address(request.remote_addr or "").is_loopback
        except ValueError:
            local = False
        return local and urlsplit(request.host_url).hostname in ("localhost", "127.0.0.1", "::1")

    def command_access():
        if not read_allowed() or not control_allowed():
            return jsonify(ok=False, error="Board control requires local access or a dashboard control key."), 403
        return None

    def board_command(command):
        client = settings.get("DEVICE_CLIENT")
        if not client and not (settings["BOARD_HOST"] and settings["BOARD_TOKEN"]):
            return jsonify(ok=False, error="Board not configured. Set BOARD_HOST and BOARD_TOKEN on the server."), 503
        if not board_lock.acquire(timeout=2):
            return jsonify(ok=False, error="Board is busy. Try again."), 503
        try:
            if client:
                reply = client(command)
            else:
                reply = send_to_board(settings["BOARD_HOST"], int(settings["BOARD_PORT"]),
                                      settings["BOARD_TOKEN"], command)
            if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                raise ValueError("Malformed device response")
            if reply.get("ok") is not True:
                return jsonify(ok=False, command=command,
                               error=str(reply.get("error", "Board rejected the command."))), 422
            return jsonify(ok=True, command=command, msg=reply.get("msg"))
        except (OSError, ValueError, TypeError):
            # A timeout does not establish whether the board applied the command.
            return jsonify(ok=False, error="No valid board reply. Check the board status before retrying."), 503
        finally:
            board_lock.release()

    @app.get("/system")
    def system_page():
        if not read_allowed():
            return "Dashboard read key required.", 403
        return render_template("system.html", control_key_required=bool(settings["CONTROL_KEY"]))

    # Keep the prior entry points leading to this same page and database.
    app.view_functions["index"] = system_page
    app.view_functions["dashboard"] = system_page

    @app.get("/system/data")
    def system_data():
        if not read_allowed():
            return jsonify(ok=False, error="Dashboard read key required."), 403
        fetch = app.extensions["wristband_events"]
        recent = fetch(200, include_window=True)
        session, rows = None, []
        if recent:
            newest = recent[-1]
            session = {"device": newest["device"], "boot": newest["boot"]}
            rows = [r for r in recent if (r["device"], r["boot"]) ==
                    (newest["device"], newest["boot"])]
            rows.sort(key=lambda r: (r["t_ms"], r["seq"]))
        plotted = [r for r in rows if r.get("dist_mm") is not None and r.get("dir") in ("L", "C", "R")]
        public = [{k: row.get(k) for k in ("device", "boot", "seq", "received_at", "t_ms",
                                            "dist_mm", "dir", "kind", "label", "dropoff")}
                  for row in reversed(rows)]
        return jsonify(ok=True, session=session, events=public, summary=walk_summary(rows),
                       plot=telemetry.distance_svg(plotted) if plotted else None)

    @app.get("/control/status")
    def board_status():
        denied = command_access()
        if denied:
            return denied
        return board_command({"name": "get_status", "args": []})

    @app.post("/control/command")
    def control():
        denied = command_access()
        if denied:
            return denied
        body = request.get_json(silent=True)
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 200:
            return jsonify(ok=False, error="Enter a command of 1–200 characters."), 400
        try:
            command = parse_control(text.strip())
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        return board_command(command)

    @app.post("/control/transcribe")
    def transcribe():
        nonlocal speech_model
        denied = command_access()
        if denied:
            return denied
        types = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".mp4",
                 "audio/wav": ".wav", "audio/x-wav": ".wav"}
        suffix = types.get(request.mimetype)
        if not suffix:
            return jsonify(ok=False, error="Unsupported recording format."), 415
        data = request.get_data()  # same 64 KiB Flask limit as telemetry
        if not data:
            return jsonify(ok=False, error="Empty recording."), 400
        if not speech_lock.acquire(blocking=False):
            return jsonify(ok=False, error="A recording is already being transcribed."), 409
        try:
            if not shutil.which("ffmpeg"):
                return jsonify(ok=False, error="Voice input needs FFmpeg on the server. Typed commands are available."), 503
            try:
                import whisper
            except ImportError:
                return jsonify(ok=False, error="Install openai-whisper on the server to enable voice input."), 503
            if speech_model is None:
                speech_model = whisper.load_model("tiny.en", device="cpu")
            # Close the file before FFmpeg reopens it on Windows; remove it after inference.
            with tempfile.TemporaryDirectory() as tmp:
                recording = Path(tmp) / ("command" + suffix)
                recording.write_bytes(data)
                transcript = speech_model.transcribe(str(recording), language="en",
                                                      task="transcribe", fp16=False, verbose=False)
            text = transcript.get("text", "").strip()
            if not text:
                return jsonify(ok=False, error="No speech recognized. Record again."), 422
            return jsonify(ok=True, text=text)
        except Exception:
            app.logger.exception("Audio transcription failed")
            return jsonify(ok=False, error="Transcription failed. Check FFmpeg and the local Whisper model."), 503
        finally:
            speech_lock.release()

    return app


if __name__ == "__main__":
    create_app().run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")))
