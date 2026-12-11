"""Connect the real warning state to Part B's commands and telemetry queue."""

import json

from settings import Settings, SettingError
from uplink import Uplink


class LiveSettings(Settings):
    def __init__(self, watch):
        super().__init__()
        self.watch = watch

    def set_range_m(self, meters):
        mm, clamped = super().set_range_m(meters)
        actual_mm = self.watch.set_range_mm(mm)
        return actual_mm, clamped or actual_mm != mm

    def set_quiet(self, value):
        return self.watch.set_quiet(super().set_quiet(value))

    def set_prefer_side(self, side):
        raise SettingError("The current firmware provides a center recommendation")

    def to_dict(self):
        settings = super().to_dict()
        status = self.watch.get_status()
        settings["range_mm"] = status["range_mm"]
        settings["quiet"] = status["quiet"]
        del settings["prefer_side"]
        return settings


class Warnings:
    """Enqueue a warning once per direction and episode, with its sensor context."""

    def __init__(self, watch, device_id):
        self.watch = watch
        self.uplink = Uplink(None, device_id, max_queue=8, batch_size=1)
        self.log_path = None
        self.last_sample = None
        self.encounter = None
        self.pending_event = None

    def capture(self):
        count = self.watch.ticks_handled
        if count == self.last_sample:
            return
        self.last_sample = count
        status = self.watch.get_status()
        event = status["event"]
        usable = event is not None and event["dist_mm"] is not None
        dropoff = usable and event["kind"] == "possible_dropoff"
        encounter = (event["dir"], dropoff) if usable else None
        if self.pending_event:
            frames = self.watch.recent_readings(12)
            elapsed = frames[-1]["t_ms"] - self.pending_event["t_ms"] if frames else 0
            if elapsed >= 350 or encounter != self.encounter:
                self._publish(self.pending_event, frames)
                self.pending_event = None
        if encounter == self.encounter:
            return
        self.encounter = encounter
        if not usable:
            return
        kind = "obstacle"
        if dropoff:
            kind = "dropoff"
        elif event["kind"] in ("approaching", "closing"):
            kind = "approach"
        row = {
            "t_ms": event["t_ms"], "dir": event["dir"], "dist_mm": event["dist_mm"],
            "dropoff": dropoff, "kind": kind,
        }
        if dropoff:
            self._publish(row, self.watch.recent_readings(12))
        else:
            # Keep the original warning time. A short follow-up window gives
            # the classifier context while haptics continue on each sample.
            self.pending_event = row

    def _publish(self, row, readings):
        fields = ("t_ms", "L_mm", "C_mm", "R_mm", "tilt")
        row["window"] = [{key: sample.get(key) for key in fields} for sample in readings]
        if self.log_path:
            # Local collection mode: append one JSON line to flash, no network involved.
            try:
                with open(self.log_path, "a") as f:
                    f.write(json.dumps(row) + "\n")
            except OSError:
                pass
            return
        self.uplink.enqueue(row, urgent=row["dropoff"])

    def status(self):
        result = self.watch.get_status()
        result["telemetry"] = dict(self.uplink.stats)
        result["device_id"] = self.uplink.device_id
        result["boot"] = self.uplink.boot_id
        return result


def make_command_handler(warnings, token, status_provider=None):
    from command_server import CommandServer   # imported only when the control server is used
    return CommandServer(LiveSettings(warnings.watch), token,
                         status_provider=status_provider or warnings.status).handle


def run_primary(config):
    import gc
    import time
    from part_a import Watch

    watch = Watch()
    watch.enable()
    # Keep the primary reachable throughout a live session. Standalone
    # Part A still supports its existing optional motion sleep.
    watch.wake_pin = None
    wifi = endpoint = transport = None
    warnings = Warnings(watch, config.DEVICE_ID)
    collect = getattr(config, "COLLECT_LOCAL", False)
    if collect:
        # One log file per power-up: ev_0001.jsonl, ev_0002.jsonl, ... in recording order.
        n = 0
        try:
            with open("seq.txt") as f:
                n = int(f.read())
        except (OSError, ValueError):
            pass
        n += 1
        with open("seq.txt", "w") as f:
            f.write(str(n))
        warnings.log_path = "ev_%04d.jsonl" % n
        print("COLLECT: logging events to", warnings.log_path, "(Wi-Fi off)")

    def status():
        result = warnings.status()
        result["wifi_ip"] = wifi.ip if wifi else None
        result["wifi_channel"] = wifi.channel() if wifi else None
        return result

    next_wifi = time.ticks_ms()
    next_network = next_wifi
    connected = False
    channel_reported = False
    listening = False
    try:
        if not collect:
            from integration_net import CommandEndpoint, TelemetryTransport
            from wifi_manager import WifiManager
            try:
                wifi = WifiManager(config.WIFI_SSID, config.WIFI_PASSWORD, coexist_espnow=True)
                transport = TelemetryTransport(config.SERVER_IP, config.SERVER_PORT, config.API_KEY)
                if getattr(config, "COMMAND_SERVER", True):
                    handler = make_command_handler(warnings, config.COMMAND_TOKEN, status)
                    endpoint = CommandEndpoint(handler, config.COMMAND_PORT)
            except (AttributeError, ValueError, OSError) as exc:
                print("Cloud setup:", exc)
        next_gc = time.ticks_ms()
        while True:
            watch.step()
            warnings.capture()
            if time.ticks_diff(time.ticks_ms(), next_gc) >= 0:
                next_gc = time.ticks_add(time.ticks_ms(), 1000)
                gc.collect()
            if wifi is not None:
                now = time.ticks_ms()
                if time.ticks_diff(now, next_wifi) >= 0:
                    next_wifi = time.ticks_add(now, 250)
                    try:
                        connected = wifi.service()
                        if connected and not channel_reported:
                            channel_reported = True
                            print("Wristband command IP:", wifi.ip, "Wi-Fi channel:", wifi.channel())
                        if endpoint is not None:
                            if connected and not listening:
                                endpoint.start()
                                listening = True
                            elif not connected and listening:
                                endpoint.close()
                                listening = False
                    except OSError:
                        connected = False
                        if endpoint is not None:
                            endpoint.close()
                        listening = False
                if time.ticks_diff(now, next_network) >= 0:
                    next_network = time.ticks_add(now, 5)
                    if endpoint is not None and connected and listening:
                        endpoint.poll()
                    warnings.uplink.service_async(transport, connected)
            time.sleep_ms(2)
    finally:
        if endpoint is not None:
            endpoint.close()
        if transport is not None:
            transport.close()
        watch.close()
