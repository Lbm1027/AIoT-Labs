"""Dual-arm on-device warning loop. Hardware GPIO assignments live in board_config."""

import time
import machine
from machine import Pin

import board_config as cfg
from warning_logic import Engine, choose_pattern
from actuators import Haptics, Motion, Panel
from ranging import build_ranges
from arm_link import ArmLink

SAFETY_FLOOR_MM = 500


class Pins:
    def __init__(self, role):
        if role not in ("left", "primary"):
            raise ValueError("Set ROLE in board_config.py to 'left' or 'primary'")
        mapping = cfg.LEFT if role == "left" else cfg.PRIMARY
        required = ["SDA", "SCL"]
        if role == "primary":
            required += ["XSHUT_RIGHT", "XSHUT_CENTER"]
        spi = ("SPI_SCK", "SPI_MOSI", "SPI_MISO", "ADXL_CS")
        if any(mapping[k] is not None for k in spi):
            required.extend(spi)
        missing = [k for k in required if mapping[k] is None]
        if missing:
            raise ValueError("Fill %s GPIOs in board_config.py: %s" % (role, ", ".join(missing)))
        assigned = {}
        for name, number in mapping.items():
            setattr(self, name, number)
            if number is None:
                continue
            if not isinstance(number, int) or number < 0:
                raise ValueError("GPIO must be an integer: " + name)
            if number in assigned:
                raise ValueError("Duplicate GPIO: %s and %s" % (assigned[number], name))
            if name == "BAT_ADC" and number not in range(32, 40):
                raise ValueError("BAT_ADC needs an ADC1 pin on this ESP32 with Wi-Fi")
            if number >= 34 and name not in ("BAT_ADC", "ADXL_INT1", "SPI_MISO"):
                raise ValueError(name + " requires an output or internal pull-up capable GPIO")
            assigned[number] = name


class Button:
    """Edge IRQ only sets a flag. The foreground confirms a stable 35 ms level."""
    def __init__(self, gpio):
        self.pin = Pin(gpio, Pin.IN, Pin.PULL_UP)
        self.level = self.candidate = self.pin.value()
        self.edge = self.tracking = False
        self.since = 0
        self.pin.irq(handler=self._edge, trigger=Pin.IRQ_FALLING | Pin.IRQ_RISING)

    def _edge(self, pin):
        self.edge = True

    def pressed(self, now):
        state = machine.disable_irq()
        edge = self.edge
        self.edge = False
        machine.enable_irq(state)
        if not edge and not self.tracking:
            return False
        sample = self.pin.value()
        if edge or sample != self.candidate:
            self.tracking = True
            self.since = now
            self.candidate = sample
        if now - self.since < 35:
            return False
        self.tracking = False
        changed = self.level != sample
        self.level = sample
        return changed and sample == 0


def _device(label, constructor, *args):
    try:
        return constructor(*args)
    except OSError as exc:
        print(label, "unavailable:", exc)
        return None


def _motion(p):
    if p.ADXL_CS is None:
        return None
    cs = Pin(p.ADXL_CS, Pin.OUT, value=1)
    spi = machine.SPI(cfg.SPI_ID, baudrate=1_000_000, polarity=1, phase=1,
                      sck=Pin(p.SPI_SCK), mosi=Pin(p.SPI_MOSI), miso=Pin(p.SPI_MISO))
    return Motion(spi, cs)


class Watch:
    """Call step() frequently. B/C can read status and windows between steps."""
    def __init__(self):
        self.role = cfg.ROLE
        self.p = p = Pins(self.role)
        left = self.role == "left"
        self.zones = ("L",) if left else ("C", "R")
        self.engine = Engine(self.role, cfg.engine_options())
        self.engine.set_range_mm(cfg.FAR_RANGE_MM)
        self.quiet = False
        self.i2c = machine.I2C(cfg.I2C_ID, scl=Pin(p.SCL), sda=Pin(p.SDA), freq=cfg.I2C_HZ)
        print("Starting Part A:", self.role)
        self.io_config = {"HAPTIC_MAX_MV": cfg.HAPTIC_MAX_MV, "OLED_ADDR": cfg.OLED_ADDR,
                          "OLED_HEIGHT": cfg.OLED_HEIGHT}
        self.haptic = _device("DRV2605L", Haptics, self.i2c, self.io_config)
        self.ranges = build_ranges(self.role, self.i2c, p)
        self.imu = _device("ADXL345", _motion, p)
        self.panel_expected = cfg.LEFT_OLED if left else cfg.PRIMARY_OLED
        self.panel = _device("SSD1306", Panel, self.i2c, self.io_config) if self.panel_expected else None
        self.buttons = [(name, Button(pin)) for name, pin in
                        (("range", p.BTN_RANGE), ("quiet", p.BTN_QUIET)) if pin is not None]
        self.adc = None
        if p.BAT_ADC is not None:
            if cfg.BAT_DIVIDER is None or cfg.BAT_DIVIDER < 1:
                raise ValueError("Set BAT_DIVIDER for the physical battery divider")
            self.adc = machine.ADC(Pin(p.BAT_ADC))
            self.adc.atten(machine.ADC.ATTN_11DB)
        self.battery = None
        self.wake_pin = None
        sleep_enabled = cfg.LEFT_MOTION_SLEEP if left else cfg.PRIMARY_MOTION_SLEEP
        if sleep_enabled:
            if p.ADXL_INT1 not in (0, 2, 4, 12, 13, 14, 15, 25, 26, 27, 32, 33, 34, 35, 36, 37, 38, 39):
                raise ValueError("Motion sleep requires INT1 on a classic ESP32 RTC GPIO")
            if self.imu is None:
                print("Motion wake unavailable; this arm will stay awake")
            else:
                self.wake_pin = Pin(p.ADXL_INT1, Pin.IN)
        peer = cfg.LEFT_PEER_MAC if left else cfg.PRIMARY_PEER_MAC
        self.link = _device("ESP-NOW", ArmLink, self.role, peer, cfg.ESPNOW_CHANNEL) if peer else None
        self.last_activity = 0
        self.rest_vector = None
        self.window = []
        self.pending = 0
        self.ticks_handled = self.ticks_missed = self.max_period_error_ms = 0
        self.last_sample = None
        self.last_status = self.engine.evaluate(0)
        self.selected = ("off", None)
        self.full_strength = False
        self.last_tick = time.ticks_ms()
        self.now = 0
        self.next_display = self.next_battery = self.next_haptic_retry = 0
        self.timer = self.wdt = None

    def _timer_irq(self, timer):
        if self.pending < 255:
            self.pending += 1

    def enable(self):
        self.timer = machine.Timer(0)
        self.timer.init(period=cfg.SAMPLE_MS, mode=machine.Timer.PERIODIC, callback=self._timer_irq)
        self.wdt = machine.WDT(timeout=cfg.WDT_MS)

    def set_quiet(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("quiet requires true or false")
        self.quiet = enabled
        return enabled

    def set_range_mm(self, mm):
        return self.engine.set_range_mm(mm)

    def _read_motion(self):
        if self.imu is None:
            return None
        try:
            return self.imu.read_g()
        except OSError:
            return None

    def _range(self, zone):
        sensor = self.ranges.get(zone)
        if sensor is None:
            return 0
        try:
            return sensor.poll()
        except OSError:
            return 0

    def _observe(self, zone, mm, now):
        if mm is not None:
            self.engine.update_zone(zone, mm, now)

    def _sample(self, now):
        if self.last_sample is not None:
            err = abs(now - self.last_sample - cfg.SAMPLE_MS)
            self.max_period_error_ms = max(self.max_period_error_ms, err)
        self.last_sample = now
        self.ticks_handled += 1
        xyz = self._read_motion()
        self.engine.update_motion(xyz, now)
        sample = {"t_ms": now, "L_mm": None, "C_mm": None, "R_mm": None, "accel_g": xyz}
        for zone in self.zones:
            value = self._range(zone)
            self._observe(zone, value, now)
            sample[zone + "_mm"] = value
        if self.link:
            received = self.link.receive(now)
            if self.role == "primary" and received is not None:
                arrived = max(0, self.link.last_rx)
                self._observe("L", received, arrived)
                sample["L_mm"] = received
                sample["L_age_ms"] = now - arrived
        status = self.last_status = self.engine.evaluate(now)
        distances = status["distances"]
        self.full_strength = any(
            distances[zone] is not None and distances[zone] <= SAFETY_FLOOR_MM
            for zone in self.zones
        )
        if self.role == "left":
            pattern, token = status["haptic_left"], status["once_id_left"]
            if self.link:
                pattern, token = choose_pattern(pattern, token, *self.link.center_request(now))
                if self.link.center_full_strength(now) is True:
                    self.full_strength = True
        else:
            pattern, token = status["haptic_right"], status["once_id_right"]
        self.selected = pattern, token
        self._drive(time.ticks_ms())  # local action before transmitting anything
        if self.link:
            if self.role == "left":
                self.link.send(sample["L_mm"])
            else:
                center = distances["C"]
                if center is not None and center <= SAFETY_FLOOR_MM:
                    self.link.send(status["center_pattern"], status["center_once_id"],
                                   full_strength=True)
                else:
                    self.link.send(status["center_pattern"], status["center_once_id"])
        sample["tilt"] = status["tilt"]
        self.window.append(sample)
        if len(self.window) > 40:
            self.window.pop(0)
        self._idle(now, xyz)

    def _drive(self, ticks):
        if self.haptic:
            try:
                self.haptic.tick(self.selected[0], self.selected[1], ticks,
                                 self.quiet and not self.full_strength)
            except OSError as exc:
                print("DRV2605L fault:", exc)
                self.haptic = None
                self.next_haptic_retry = self.now + 2000

    def _idle(self, now, xyz):
        if self.wake_pin is None:
            return
        if xyz is None or not 0.85 ** 2 < sum(v*v for v in xyz) < 1.15 ** 2:
            self.last_activity, self.rest_vector = now, None
            return
        if self.rest_vector is None or max(abs(a-b) for a, b in zip(xyz, self.rest_vector)) > 0.08:
            self.last_activity, self.rest_vector = now, xyz
        s = self.last_status
        event = s["event"]
        if (self.selected[0] != "off" or self.haptic is None or
                any(s["distances"][z] is None for z in self.zones) or
                (event is not None and event["kind"] != "left_unavailable")):
            self.last_activity = now
        if now - self.last_activity >= cfg.IDLE_SLEEP_MS:
            self._sleep()
            self.last_activity = now

    def _sleep(self):
        import esp32
        import network
        try:
            self.imu.arm_wake()
            esp32.wake_on_ext0(pin=self.wake_pin, level=esp32.WAKEUP_ANY_HIGH)
            if self.wake_pin.value():
                self.imu.disarm_wake()
                return
        except OSError:
            return
        # Motion after the pin check stays latched and wakes us immediately.
        self.close(sleeping=True)
        if self.link:
            _device("ESP-NOW sleep", self.link.radio.active, False)
        for interface in (network.WLAN.IF_STA, network.WLAN.IF_AP):
            _device("Wi-Fi sleep", network.WLAN(interface).active, False)
        machine.deepsleep()

    def recent_readings(self, n=20):
        n = min(40, max(0, int(n)))
        return [row.copy() for row in self.window[-n:]] if n else []

    def telemetry(self, device):
        s = self.last_status
        direction = s["nearest_dir"]
        return {"device": device, "t": self.last_sample, "dir": direction,
                "dist": s["distances"].get(direction), "dropoff": s["dropoff"], "battery": self.battery}

    def get_status(self):
        result = self.last_status.copy()
        result.update({"role": self.role, "quiet": self.quiet, "range_mm": self.engine.cfg["range_mm"],
                       "local_haptic": self.selected[0], "motor_ok": self.haptic is not None,
                       "oled_ok": self.panel is not None, "battery_v": self.battery,
                       "link_ok": bool(self.link and self.link.connected(self.now)),
                       "samples": self.ticks_handled, "missed_ticks": self.ticks_missed,
                       "max_period_error_ms": self.max_period_error_ms})
        return result

    def _display(self):
        s = self.last_status
        values = s["distances"]
        lines = ["%s %s%s" % ("L" if self.role == "left" else "R", self.selected[0],
                               " Q" if self.quiet else ""),
                 "L%s C%s" % (values.get("L") or "-", values.get("C") or "-"),
                 "R%s Near:%s" % (values.get("R") or "-", s["nearest_dir"] or "-")]
        if not self.haptic:
            lines.append("MOTOR FAULT")
        elif s["dropoff"]:
            lines.append("Possible drop")
        elif s["faults"]:
            lines.append("Check " + ",".join(s["faults"]))
        elif s["recommendation"]:
            lines.append("Walk center")
        else:
            lines.append("Range %dmm" % self.engine.cfg["range_mm"])
        if self.panel:
            try:
                self.panel.show(lines)
            except OSError as exc:
                print("OLED fault:", exc)
                self.panel = None
        if not self.panel:
            print(" | ".join(lines))

    def step(self):
        raw = time.ticks_ms()
        self.now += time.ticks_diff(raw, self.last_tick)
        self.last_tick = raw
        now = self.now
        state = machine.disable_irq()
        due, self.pending = self.pending, 0
        machine.enable_irq(state)
        for name, button in self.buttons:
            if button.pressed(now):
                self.last_activity = now
                if name == "range":
                    near = self.engine.cfg["range_mm"] == cfg.NEAR_RANGE_MM
                    self.set_range_mm(cfg.FAR_RANGE_MM if near else cfg.NEAR_RANGE_MM)
                else:
                    self.set_quiet(not self.quiet)
        if due:
            self.ticks_missed += due - 1
            self._sample(now)
            if self.wdt:
                self.wdt.feed()  # only after a timer tick and completed decision pass
        else:
            self._drive(raw)
        if now >= self.next_display:
            self.next_display = now + (250 if self.panel else 1500)
            self._display()
        if self.haptic is None and now >= self.next_haptic_retry:
            self.next_haptic_retry = now + 2000
            self.haptic = _device("DRV2605L", Haptics, self.i2c, self.io_config)
        if self.adc and now >= self.next_battery:
            self.next_battery = now + 5000
            try:
                self.battery = round(self.adc.read_uv() * cfg.BAT_DIVIDER / 1000000, 2)
            except OSError:
                self.battery = None

    def close(self, sleeping=False):
        if self.timer:
            self.timer.deinit()
        for _, button in self.buttons:
            button.pin.irq(handler=None)
        for sensor in self.ranges.values():
            _device("ToF stop", sensor.stop)
        if self.haptic:
            _device("DRV2605L stop", self.haptic.standby if sleeping else self.haptic.off)
        if self.panel and sleeping:
            _device("OLED off", self.panel.off)


def start():
    watch = Watch()
    try:
        watch.enable()
        while True:
            watch.step()
            time.sleep_ms(2)
    finally:
        watch.close()
