"""Run the wristband dashboard and a loopback simulator using the board protocol."""

import argparse
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import threading

from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "cloud" / "device"), str(ROOT / "Beiming's part")]

from cloud.server.integrated_app import create_app
from integrated_device import Warnings, make_command_handler
from integration_net import CommandEndpoint, TelemetryTransport
from replay import apply_row, demo
from warning_logic import Engine


class SimulatedWatch:
    """Feed recorded-shaped frames into Part A's actual warning algorithm."""

    def __init__(self):
        self.engine = Engine("primary")
        self.ticks_handled = 0
        self.window = []
        self.quiet = False
        self.last_status = self.engine.evaluate(0)

    def set_range_mm(self, value):
        return self.engine.set_range_mm(value)

    def set_quiet(self, enabled):
        self.quiet = enabled
        return self.quiet

    def advance(self, row):
        apply_row(self.engine, row, row["t_ms"])
        self.last_status = self.engine.evaluate(row["t_ms"])
        self.window.append(row)
        if len(self.window) > 40:
            self.window.pop(0)
        self.ticks_handled += 1

    def recent_readings(self, n):
        return self.window[-n:]

    def get_status(self):
        status = self.last_status.copy()
        status.update(role="primary", simulated=True, range_mm=self.engine.cfg["range_mm"],
                      quiet=self.quiet, local_haptic=status["haptic_right"],
                      motor_ok=None, oled_ok=None, link_ok=True,
                      samples=self.ticks_handled, missed_ticks=0)
        return status


def live_simulation(watch, warnings, command, transport, stop):
    frames = tuple(demo())
    while not stop.is_set():
        index = watch.ticks_handled
        row = dict(frames[index % len(frames)], t_ms=index * 50)
        watch.advance(row)
        warnings.capture()
        # Advance each socket often while preserving one 50 ms simulated sample.
        for _ in range(10):
            command.poll()
            warnings.uplink.service_async(transport)
            if stop.wait(0.005):
                break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5000, help="dashboard port on 127.0.0.1")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="wristband-demo-") as tmp:
        key, token = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        watch = SimulatedWatch()
        warnings = Warnings(watch, "simulated-right-arm")
        command = CommandEndpoint(make_command_handler(warnings, token), 0, host="127.0.0.1")
        command.start()
        board_port = command.listener.getsockname()[1]
        server = make_server("127.0.0.1", args.port, create_app({
            "DB_PATH": str(Path(tmp) / "demo.db"), "API_KEY": key, "NTFY_TOPIC": None,
            "BOARD_HOST": "127.0.0.1", "BOARD_PORT": board_port, "BOARD_TOKEN": token,
            "CONTROL_KEY": "", "READ_KEY": None,
        }), threaded=True)
        transport = TelemetryTransport("127.0.0.1", server.server_port, key)
        stop = threading.Event()
        simulator = threading.Thread(target=live_simulation,
                                     args=(watch, warnings, command, transport, stop))
        try:
            simulator.start()
            print("Open http://127.0.0.1:%d/system for the integrated simulator." % server.server_port,
                  flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            if simulator.is_alive():
                simulator.join()
            command.close()
            transport.close()
            server.server_close()


if __name__ == "__main__":
    main()
