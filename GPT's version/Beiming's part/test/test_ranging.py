"""Host-side register and address-sequencing tests for the MicroPython driver."""

import hashlib
import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class Clock:
    def __init__(self):
        self.now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, a, b):
        return a - b

    def sleep_ms(self, ms):
        self.now += ms


class Chip:
    def __init__(self):
        self.reg = bytearray(0x112)
        self.reg[0xE5] = 1  # Firmware ready
        self.reg[0x10F:0x111] = b"\xea\xcc"
        self.reg[0xDE:0xE0] = b"\x04\x28"  # PLL low ten bits = 40
        self.address = 0x29
        self.present = self.power = True
        self.stalled = False

    def value(self, level):
        self.power = bool(level)
        if not level:
            self.address = 0x29

    def reading(self, status, mm):
        self.reg[0x31] = 1
        self.reg[0x89] = status
        self.reg[0x96:0x98] = mm.to_bytes(2, "big")


class Bus:
    def __init__(self):
        self.right, self.center = Chip(), Chip()
        self.chips = {1: self.right, 2: self.center}

    def scan(self):
        return [c.address for c in self.chips.values() if c.present and c.power]

    def find(self, addr, addrsize):
        assert addrsize == 16
        found = [c for c in self.chips.values() if c.present and c.power and c.address == addr]
        if not found:
            raise OSError("NACK")
        assert len(found) == 1, "two sensors answered at the same address"
        return found[0]

    def writeto_mem(self, addr, reg, data, *, addrsize):
        chip = self.find(addr, addrsize)
        chip.reg[reg:reg + len(data)] = data
        if reg == 0x01:
            chip.address = data[0]
        if reg == 0x87:
            chip.reg[0x31] = int(data == b"\x40" and not chip.stalled)
        if reg == 0x86 and data == b"\x01":
            chip.reg[0x31] = 0

    def readfrom_mem(self, addr, reg, size, *, addrsize):
        return bytes(self.find(addr, addrsize).reg[reg:reg + size])


def driver(bus):
    def pin(number, mode, *, value):
        assert mode == pin.OPEN_DRAIN
        chip = bus.chips[number]
        chip.value(value)
        return chip

    pin.OPEN_DRAIN = "open-drain"
    path = Path(__file__).resolve().parents[1] / "ranging.py"
    spec = importlib.util.spec_from_file_location("bench_ranging", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"machine": SimpleNamespace(Pin=pin)}):
        spec.loader.exec_module(module)
    module.time = Clock()
    return module


class RangingTests(unittest.TestCase):
    cfg = SimpleNamespace(XSHUT_RIGHT=1, XSHUT_CENTER=2)

    def test_primary_initialization_and_calibration(self):
        bus = Bus()
        hw = driver(bus)
        sensors = hw.build_ranges("primary", bus, self.cfg)
        self.assertEqual({"R": 0x30, "C": 0x29}, {k: s.address for k, s in sensors.items()})
        # Reviewed Adafruit/ULD 91-byte default block, 0x002D through 0x0087.
        self.assertEqual(hashlib.sha256(hw._DEFAULTS).hexdigest(),
                         "112658eedbbaf3399bf7b057c4cc2a8a493a8a4684ac316cec913318e93053ea")
        for chip in bus.chips.values():
            self.assertEqual(chip.reg[0x5E:0x60], b"\x00\x60")
            self.assertEqual(chip.reg[0x61:0x63], b"\x00\x6e")
            self.assertEqual(int.from_bytes(chip.reg[0x6C:0x70], "big"), 2150)
            self.assertEqual(chip.reg[0x87], 0x40)
        sensors["R"].stop()
        self.assertEqual(bus.right.reg[0x87], 0)
        self.assertEqual(bus.center.reg[0x87], 0x40)

    def test_new_invalid_clipped_and_missing_frames(self):
        bus = Bus()
        bus.center.present = False  # Left arm has a single sensor.
        sensor = driver(bus).build_ranges("left", bus, self.cfg)["L"]
        for status, mm, expected in [(0xE9, 753, 753), (4, 400, 0), (7, 430, 0),
                                     (8, 0, 40), (9, 0, 40), (9, 4050, 4050)]:
            with self.subTest(status=status, mm=mm):
                bus.right.reading(status, mm)
                self.assertEqual(sensor.poll(), expected)
                self.assertIsNone(sensor.poll())
        bus.right.present = False
        with self.assertRaises(OSError):
            sensor.poll()

    def test_failed_sensor_isolated_and_other_zone_starts(self):
        for number, good_zone in [(1, "C"), (2, "R")]:
            for mode in ("missing", "stalled", "wrong_id"):
                with self.subTest(number=number, mode=mode):
                    bus = Bus()
                    chip = bus.chips[number]
                    if mode == "missing":
                        chip.present = False
                    elif mode == "stalled":
                        chip.stalled = True
                    else:
                        chip.reg[0x10F] = 0
                    hw = driver(bus)
                    with redirect_stdout(io.StringIO()):
                        sensors = hw.build_ranges("primary", bus, self.cfg)
                    self.assertEqual(set(sensors), {good_zone})
                    self.assertFalse(chip.power)
                    self.assertLess(hw.time.now, 600)

    def test_address_collision_prevents_mislabelling(self):
        bus = Bus()
        bus.chips[3] = Chip()  # Unexpected third responder, unaffected by XSHUT.
        with redirect_stdout(io.StringIO()):
            self.assertEqual(driver(bus).build_ranges("primary", bus, self.cfg), {})


if __name__ == "__main__":
    unittest.main()
