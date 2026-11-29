"""VL53L1X long-range continuous measurements for MicroPython on ESP32.

The register defaults and first-ranging sequence are adapted from Adafruit's
MIT-licensed CircuitPython VL53L1X driver. The timing configuration follows
ST's ultra lite driver (33 ms budget, 50 ms period, calibrated per sensor).
https://github.com/adafruit/Adafruit_CircuitPython_VL53L1X/blob/main/adafruit_vl53l1x.py
https://github.com/stm32duino/VL53L1X/blob/main/src/vl53l1x_class.cpp
"""

# SPDX-License-Identifier: MIT
# Copyright (c) 2017 Scott Shawcroft, written for Adafruit Industries
# Copyright (c) 2021 Carter Nelson for Adafruit Industries
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.

import time
from machine import Pin

_DEFAULT_ADDR = 0x29
_RIGHT_ADDR = 0x30

# Consecutive registers 0x002D..0x0087 from the manufacturer's default profile.
# Includes long distance mode, full field of view, and new-sample-ready IRQ.
_DEFAULTS = (
    b"\x00\x00\x00\x01\x02\x00\x02\x08\x00\x08\x10\x01"
    b"\x01\x00\x00\x00\x00\xff\x00\x0f\x00\x00\x00\x00"
    b"\x00\x20\x0b\x00\x00\x02\x0a\x21\x00\x00\x05\x00"
    b"\x00\x00\x00\xc8\x00\x00\x38\xff\x01\x00\x08\x00"
    b"\x00\x01\xcc\x0f\x01\xf1\x0d\x01\x68\x00\x80\x08"
    b"\xb8\x00\x00\x00\x00\x0f\x89\x00\x00\x00\x00\x00"
    b"\x00\x00\x01\x0f\x0d\x0e\x0e\x00\x00\x02\xc7\xff"
    b"\x9b\x00\x00\x00\x01\x00\x00"
)


class VL53L1X:
    def __init__(self, i2c):
        self.i2c = i2c
        self.address = _DEFAULT_ADDR
        self._ready_level = 1

    def _read(self, register, size=1):
        return self.i2c.readfrom_mem(self.address, register, size, addrsize=16)

    def _write(self, register, data):
        self.i2c.writeto_mem(self.address, register, data, addrsize=16)

    def initialize(self, address):
        started = time.ticks_ms()
        while True:
            try:
                if self._read(0x00E5)[0] & 1:  # Firmware booted
                    break
            except OSError:
                pass  # A device coming out of XSHUT may still NACK.
            if time.ticks_diff(time.ticks_ms(), started) >= 150:
                raise OSError("VL53L1X boot timeout at 0x29")
            time.sleep_ms(2)

        if self._read(0x010F, 2) != b"\xea\xcc":
            raise OSError("unexpected VL53L1X model ID")
        if address != self.address:
            self._write(0x0001, bytes((address,)))
            self.address = address
            if self._read(0x010F, 2) != b"\xea\xcc":
                raise OSError("VL53L1X address change failed")

        self.stop()  # Covers a MicroPython soft reset with the sensor powered.
        self._write(0x002D, _DEFAULTS)
        self._ready_level = 0 if self._read(0x0030)[0] & 0x10 else 1
        self._write(0x0087, b"\x40")  # Start initial VHV calibration range.
        started = time.ticks_ms()
        while not self._ready():
            if time.ticks_diff(time.ticks_ms(), started) >= 500:
                raise OSError("VL53L1X calibration timeout")
            time.sleep_ms(3)
        self._write(0x0086, b"\x01")
        self.stop()
        self._write(0x0008, b"\x09")
        self._write(0x000B, b"\x00")

        self._write(0x005E, b"\x00\x60")  # Long-mode 33 ms timing budget A/B.
        self._write(0x0061, b"\x00\x6e")
        pll = int.from_bytes(self._read(0x00DE, 2), "big") & 0x3FF
        if not pll:
            raise OSError("invalid VL53L1X oscillator calibration")
        period = pll * 50 * 1075 // 1000
        self._write(0x006C, period.to_bytes(4, "big"))
        self._write(0x0087, b"\x40")

    def _ready(self):
        return (self._read(0x0031)[0] & 1) == self._ready_level

    def poll(self):
        """None = no new conversion, 0 = unusable return, positive mm = range.

        At/below the specified 40 mm minimum, 40 means "very close".
        An I/O error propagates so the sampling loop can mark a bus fault.
        """
        if not self._ready():
            return None
        # One burst keeps status and distance in the same measurement.
        frame = self._read(0x0089, 15)
        self._write(0x0086, b"\x01")  # Rearm even when this return is invalid.
        status = frame[0] & 0x1F
        if status == 8:  # ST RANGE_VALID_MIN_RANGE_CLIPPED: too near to resolve.
            return 40
        if status != 9:  # ST RANGECOMPLETE.
            return 0
        mm = (frame[13] << 8) | frame[14]
        return max(40, mm)

    def stop(self):
        self._write(0x0087, b"\x00")


def _start_one(sensors, zone, i2c, address, shutdown):
    if shutdown is not None:
        shutdown.value(1)  # Release open drain. The breakout supplies the pull-up.
        time.sleep_ms(3)
    sensor = VL53L1X(i2c)
    try:
        sensor.initialize(address)
    except OSError as error:
        if shutdown is not None:
            shutdown.value(0)  # Keep a failed sensor isolated from the other zone.
            time.sleep_ms(3)
        else:
            try:
                sensor.stop()
            except OSError:
                pass
        print("VL53L1X", zone, "startup failed:", error)
        return
    sensors[zone] = sensor


def build_ranges(role, i2c, config):
    """Initialize locally connected zones. Missing keys identify startup faults."""
    sensors = {}
    if role == "left":
        pin = getattr(config, "XSHUT_LEFT", None)
        shutdown = None
        if pin is not None:
            shutdown = Pin(pin, Pin.OPEN_DRAIN, value=0)
            time.sleep_ms(3)
        _start_one(sensors, "L", i2c, _DEFAULT_ADDR, shutdown)
        return sensors

    if role not in ("primary", "right"):
        raise ValueError("unknown arm role")
    if config.XSHUT_RIGHT == config.XSHUT_CENTER:
        raise ValueError("each primary VL53L1X needs its own XSHUT")
    right = Pin(config.XSHUT_RIGHT, Pin.OPEN_DRAIN, value=0)
    center = Pin(config.XSHUT_CENTER, Pin.OPEN_DRAIN, value=0)
    time.sleep_ms(3)
    try:
        present = i2c.scan()
        if _DEFAULT_ADDR in present or _RIGHT_ADDR in present:
            print("VL53L1X: check XSHUT wiring or address collision at 0x29/0x30")
            return sensors
    except OSError as error:
        print("VL53L1X startup bus error:", error)
        return sensors
    _start_one(sensors, "R", i2c, _RIGHT_ADDR, right)
    _start_one(sensors, "C", i2c, _DEFAULT_ADDR, center)
    return sensors
