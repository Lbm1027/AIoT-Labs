"""Register-level tests; these do not measure actual vibration or OLED output."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from actuators import Haptics, Motion, Panel


class MotorBus:
    def __init__(self):
        self.registers = {0x00: 0xE0}
        self.writes = []

    def readfrom_mem(self, addr, reg, n):
        return bytes((self.registers.get(reg, 0),))

    def writeto_mem(self, addr, reg, data):
        assert addr == 0x5A
        self.registers[reg] = data[0]
        self.writes.append((reg, data[0]))


class HapticTests(unittest.TestCase):
    def setUp(self):
        self.bus = MotorBus()
        self.h = Haptics(self.bus, {'HAPTIC_MAX_MV': 2000})

    def test_once_after_interrupt_and_new_encounter(self):
        h = self.h
        h.tick('once', 'L:1', 0)
        self.assertEqual(self.bus.registers[h.GO], 1)
        h.tick('once', 'L:1', 180)
        self.assertEqual(self.bus.registers[h.GO], 0)
        h.tick('once', 'C:1', 200)
        h.tick('fault', None, 250)
        h.tick('once', 'L:1', 350)
        self.assertEqual(self.bus.registers[h.GO], 0)
        h.tick('once', 'L:2', 400)
        self.assertEqual(self.bus.registers[h.GO], 1)

    def test_finite_effect_renewed_for_approach(self):
        h = self.h
        self.assertEqual((self.bus.registers[4], self.bus.registers[5]), (15, 0))
        h.tick('continuous', None, 0, True)
        h.tick('continuous', None, 700, True)
        self.assertEqual(self.bus.writes.count((h.GO, 1)), 1)
        self.bus.registers[h.GO] = 0  # End of hardware sequence.
        h.tick('continuous', None, 751, True)
        self.assertEqual(self.bus.writes.count((h.GO, 1)), 2)
        self.assertEqual(self.bus.registers[h.OD_CLAMP], 92)
        h.standby()
        self.assertEqual(self.bus.registers[h.GO], 0)
        self.assertEqual(self.bus.registers[h.MODE], 0x40)

    def test_repetition_and_fault_codes(self):
        h = self.h
        for pattern, end, period in [('fast', 80, 150), ('medium', 120, 400), ('slow', 150, 1000)]:
            h.tick(pattern, None, 0, True)
            self.assertEqual(self.bus.registers[h.GO], 1)
            self.assertLess(self.bus.registers[h.OD_CLAMP], h.full_scale)
            h.tick(pattern, None, end, True)
            self.assertEqual(self.bus.registers[h.GO], 0)
            h.tick(pattern, None, period, True)
            self.assertEqual(self.bus.registers[h.GO], 1)
        h.tick('fault', None, 1000, True)
        self.assertEqual(self.bus.registers[h.OD_CLAMP], h.full_scale)
        h.tick('fault', None, 1130)
        self.assertEqual(self.bus.registers[h.GO], 0)
        h.tick('fault', None, 1250)
        self.assertEqual(self.bus.registers[h.GO], 1)

    def test_fault_status_and_invalid_hardware_id(self):
        self.bus.registers[0] |= 1
        with self.assertRaises(OSError):
            self.h.tick('dropoff', None, 200)
        self.assertEqual(self.bus.registers[self.h.GO], 0)
        self.bus.registers[0] = 0
        with self.assertRaises(OSError):
            Haptics(self.bus, {})


class MotionTests(unittest.TestCase):
    def test_spi_data_and_interrupts(self):
        spi, cs = Mock(), Mock()
        spi.read.side_effect = [b'\xe5', b'\x00', b'\x00\x01\x00\xff\x80\x00', b'\x00']
        motion = Motion(spi, cs)
        self.assertEqual(motion.read_g(), (1.0, -1.0, 0.5))
        spi.write.assert_called_with(b'\xf2')
        spi.write.reset_mock()
        motion.arm_wake()
        self.assertEqual([call.args[0] for call in spi.write.call_args_list],
                         [b'\x2e\x00', b'\x24\x04', b'\x27\xf0', b'\x2f\x00', b'\xb0', b'\x2e\x10'])
        cs.value.assert_called_with(1)

    def test_unplugged_sensor_and_cs_released_on_exception(self):
        spi, cs = Mock(), Mock()
        spi.read.side_effect = [b'\xe5', b'\x00', b'\xff' * 6, b'\xff', OSError('bad bus')]
        motion = Motion(spi, cs)
        with self.assertRaisesRegex(OSError, 'no longer answers'):
            motion.read_g()
        with self.assertRaisesRegex(OSError, 'bad bus'):
            motion.read_g()
        cs.value.assert_called_with(1)


class PanelTests(unittest.TestCase):
    def test_legacy_oled_size_rows_and_refresh(self):
        framebuf, i2c = Mock(), Mock()
        with patch.dict(sys.modules, framebuf=framebuf):
            screen = Panel(i2c, {'OLED_HEIGHT': 32})
        screen.show(['0123456789ABCDEFG', 'R 880 mm', '1', '2', 'cropped'])
        fb = framebuf.FrameBuffer.return_value
        fb.text.assert_any_call('0123456789ABCDEF', 0, 0, 1)
        self.assertEqual(fb.text.call_count, 4)
        self.assertEqual(len(i2c.writeto.call_args.args[1]), 1 + 128 * 4)
        screen.off()
        i2c.writeto.assert_called_with(0x3C, b'\x00\xae')
        screen.on()
        i2c.writeto.assert_called_with(0x3C, b'\x00\xaf')


if __name__ == '__main__':
    unittest.main()
