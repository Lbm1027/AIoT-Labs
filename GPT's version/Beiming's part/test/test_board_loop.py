"""Run the ESP32 foreground loop and timer callback against simulated peripherals."""

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class Pin:
    IN, PULL_UP, IRQ_FALLING, IRQ_RISING = 1, 2, 4, 8

    def __init__(self, gpio, mode=None, pull=None):
        self.level = int(pull == self.PULL_UP)

    def value(self):
        return self.level

    def irq(self, handler=None, trigger=None):
        self.handler = handler

    def edge(self, value):
        self.level = value
        self.handler(self)


class BoardLoopTests(unittest.TestCase):
    def setUp(self):
        self.millis = 0
        self.hw = Mock(Pin=Pin)
        config_spec = importlib.util.spec_from_file_location('bench_config', ROOT / 'board_config.py')
        self.cfg = importlib.util.module_from_spec(config_spec)
        config_spec.loader.exec_module(self.cfg)
        self.cfg.LEFT = dict(self.cfg.LEFT, SDA=1, SCL=2, BTN_QUIET=4)
        self.cfg.PRIMARY = dict(self.cfg.PRIMARY, SDA=1, SCL=2, XSHUT_RIGHT=3,
                                XSHUT_CENTER=4, ADXL_INT1=33, ADXL_CS=5,
                                SPI_SCK=14, SPI_MOSI=15, SPI_MISO=34)
        self.cfg.PRIMARY_PEER_MAC = self.cfg.LEFT_PEER_MAC = '12:34:56:78:9a:bc'
        self.cfg.PRIMARY_OLED = self.cfg.LEFT_OLED = True
        self.sensors = {k: Mock() for k in 'LCR'}
        for sensor in self.sensors.values():
            sensor.poll.return_value = 3700
        ranges = SimpleNamespace(build_ranges=lambda role, i2c, pins: {
            k: self.sensors[k] for k in ('L' if role == 'left' else 'CR')})
        spec = importlib.util.spec_from_file_location('test_watch_firmware', ROOT / 'part_a.py')
        self.fw = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, machine=self.hw, board_config=self.cfg, ranging=ranges):
            spec.loader.exec_module(self.fw)
        self.fw.time = SimpleNamespace(ticks_ms=lambda: self.millis, ticks_diff=lambda a, b: a-b)
        self.fw.Haptics, self.fw.Panel, self.fw._motion, self.fw.ArmLink = (Mock() for _ in range(4))
        self.fw._motion.return_value.read_g.return_value = (0, 0, 1)
        self.radio = self.fw.ArmLink.return_value
        self.radio.connected.return_value = False
        self.radio.receive.return_value = None
        self.radio.center_request.return_value = ('off', None)
        quiet = patch('builtins.print')
        quiet.start()
        self.addCleanup(quiet.stop)

    def start(self, role):
        self.cfg.ROLE = role
        self.watch = self.fw.Watch()
        self.watch.enable()
        self.callback = self.watch.timer.init.call_args.kwargs['callback']

    def step(self, dt=50, ticks=1):
        self.millis += dt
        for _ in range(ticks):
            self.callback(self.watch.timer)
        self.watch.step()

    def test_left_warns_without_peer_and_watchdog_follows_samples(self):
        self.start('left')
        self.step(2, 0)
        self.watch.wdt.feed.assert_not_called()
        self.sensors['L'].poll.return_value = 800
        self.step(48, 2)
        self.watch.haptic.tick.assert_called_with('once', 'L:1', 50, False)
        self.radio.send.assert_called_with(800)
        self.assertEqual(self.watch.get_status()['missed_ticks'], 1)
        self.watch.wdt.feed.assert_called_once()
        self.step(2, 0)
        self.watch.wdt.feed.assert_called_once()

    def test_primary_center_alarm_and_fresh_classifier_frames(self):
        self.start('primary')
        self.sensors['C'].poll.side_effect = [750, None] + [None] * 8
        self.step()
        self.radio.send.assert_called_with('once', 'C:1')
        self.watch.haptic.tick.assert_called_with('once', 'C:1', 50, False)
        self.step()
        rows = self.watch.recent_readings(2)
        self.assertEqual([r['C_mm'] for r in rows], [750, None])
        self.assertEqual(self.watch.get_status()['distances']['C'], 750)
        for _ in range(8):
            self.step()
        self.assertIsNone(self.watch.get_status()['distances']['C'])
        self.assertEqual(self.watch.selected[0], 'fault')

    def test_remote_range_keeps_arrival_time_and_left_direction(self):
        self.start('primary')
        self.radio.receive.side_effect = [260, None]
        self.radio.last_rx = 25
        self.step()
        first = self.watch.recent_readings(1)[0]
        self.assertEqual((first['L_mm'], first['L_age_ms']), (260, 25))
        self.assertEqual(self.watch.telemetry('primary')['dir'], 'L')
        self.assertEqual(self.watch.selected, ('off', None))
        self.step()
        self.assertIsNone(self.watch.recent_readings(1)[0]['L_mm'])

    def test_near_center_cue_overrides_quiet_and_reaches_peer(self):
        self.start('primary')
        self.watch.set_quiet(True)
        self.sensors['C'].poll.return_value = 450
        self.step()
        self.watch.haptic.tick.assert_called_with('once', 'C:1', 50, False)
        self.radio.send.assert_called_with('once', 'C:1', full_strength=True)

    def test_motion_sleep_falls_back_to_local_operation_on_imu_fault(self):
        self.cfg.PRIMARY_MOTION_SLEEP = True
        self.fw._motion.side_effect = OSError('no IMU')
        self.start('primary')
        self.assertIsNone(self.watch.wake_pin)
        self.sensors['R'].poll.return_value = 320
        self.step()
        self.assertEqual(self.watch.selected, ('once', 'R:1'))
        for _ in range(10):
            self.step()
        self.assertIn('imu', self.watch.get_status()['faults'])
        self.assertEqual(self.watch.wdt.feed.call_count, 11)

    def test_stationary_primary_can_sleep_if_only_remote_arm_missing(self):
        self.cfg.PRIMARY_MOTION_SLEEP, self.cfg.IDLE_SLEEP_MS = True, 500
        self.start('primary')
        esp32, network = Mock(), Mock()
        sta, ap = Mock(), Mock()
        network.WLAN.IF_STA, network.WLAN.IF_AP = 0, 1
        network.WLAN.side_effect = lambda interface: (sta, ap)[interface]
        with patch.dict(sys.modules, esp32=esp32, network=network):
            for _ in range(11):
                self.step()
        self.assertEqual(self.watch.get_status()['faults'], ['L'])
        self.watch.imu.arm_wake.assert_called_once()
        esp32.wake_on_ext0.assert_called_once_with(pin=self.watch.wake_pin, level=esp32.WAKEUP_ANY_HIGH)
        self.watch.haptic.standby.assert_called_once()
        self.watch.panel.off.assert_called_once()
        self.radio.radio.active.assert_called_once_with(False)
        sta.active.assert_called_once_with(False)
        ap.active.assert_called_once_with(False)
        self.watch.timer.deinit.assert_called_once()
        self.hw.deepsleep.assert_called_once()

    def test_button_contact_bounce_and_hold_change_quiet_once(self):
        self.start('left')
        pin = dict(self.watch.buttons)['quiet'].pin
        for level in (0, 1, 0):
            pin.edge(level)
            self.step(2, 0)
        self.assertFalse(self.watch.quiet)
        self.step(35, 0)
        self.assertTrue(self.watch.quiet)
        self.step(50)
        self.assertTrue(self.watch.quiet)
        pin.edge(1)
        self.step(2, 0)
        self.step(35, 0)
        self.assertTrue(self.watch.quiet)
