"""Desktop replay tests for the same warning engine installed on the ESP32."""

import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from warning_logic import Engine, choose_pattern


def frame(engine, t, left=3700, center=3700, right=3700, pitch=0):
    angle = math.radians(pitch)
    engine.update_motion((math.sin(angle), 0, math.cos(angle)), t)
    for direction, mm in (("L", left), ("C", center), ("R", right)):
        engine.update_zone(direction, mm, t)
    return engine.evaluate(t)


class DecisionTests(unittest.TestCase):
    def test_filter_rejects_isolated_close_reading(self):
        engine = Engine("left")
        for i, value in enumerate([3800] * 6 + [160] + [3800] * 5):
            t = i * 50
            engine.update_zone("L", value, t)
            result = engine.evaluate(t)
            self.assertIsNone(result["event"])
            self.assertEqual(result["distances"]["L"], 3800)

    def test_single_steady_encounter_and_rearm(self):
        engine = Engine("left")
        ids = set()
        for t in range(0, 1000, 50):
            engine.update_zone("L", 400, t)
            result = engine.evaluate(t)
            ids.add(result["once_id_left"])
        self.assertEqual(result["haptic_left"], "once")
        self.assertEqual(result["event"]["kind"], "static")
        self.assertEqual(result["event"]["closing_mm_s"], 0)
        self.assertEqual(len(ids), 1)
        for t in range(1000, 1600, 50):
            engine.update_zone("L", 3500, t)
        self.assertEqual(engine.evaluate(1550)["haptic_left"], "off")
        for t in range(1600, 2400, 50):
            engine.update_zone("L", 400, t)
        self.assertNotIn(engine.evaluate(2350)["once_id_left"], ids)

    def test_stationary_object_entering_beam_does_not_create_a_false_approach(self):
        for settled in ([850] * 18, [853, 845, 850, 841, 850, 854] * 3):
            e = Engine("left")
            ids = set()
            patterns = set()
            for index, distance in enumerate([3700] * 12 + settled):
                t = index * 50
                e.update_zone("L", distance, t)
                status = e.evaluate(t)
                patterns.add(status["haptic_left"])
                if status["once_id_left"]:
                    ids.add(status["once_id_left"])
            self.assertEqual(patterns, {"off", "once"})
            self.assertEqual(len(ids), 1)

    def test_timed_relative_approach_and_distance_bands(self):
        for start, change, expected in [(2700, 12, "slow"), (1250, 12, "medium"),
                                        (490, 10, "fast"), (1700, 50, "continuous")]:
            with self.subTest(expected=expected):
                engine = Engine("left")
                for i in range(15):
                    engine.update_zone("L", start - i * change, i * 50)
                result = engine.evaluate(700)
                self.assertEqual(result["haptic_left"], expected)
                self.assertAlmostEqual(result["event"]["closing_mm_s"], change * 20, delta=2)

    def test_receding_is_not_an_approach(self):
        engine = Engine("left")
        for i in range(15):
            engine.update_zone("L", 500 + i * 30, i * 50)
        result = engine.evaluate(700)
        self.assertEqual(result["event"]["kind"], "receding")
        self.assertLess(result["event"]["closing_mm_s"], 0)

    def test_stale_and_invalid_recovery_starts_new_speed_history(self):
        engine = Engine("left")
        for t in range(0, 400, 50):
            engine.update_zone("L", 500, t)
        self.assertEqual(engine.evaluate(800)["haptic_left"], "fault")
        engine.update_zone("L", 210, 850)
        self.assertIsNone(engine.evaluate(850)["event"]["closing_mm_s"])
        for i, bad in enumerate((0, None, float("nan"))):
            engine.update_zone("L", bad, 900 + 50 * i)
        result = engine.evaluate(1000)
        self.assertEqual(result["faults"], ["L"])
        self.assertIsNone(result["distances"]["L"])
        engine.update_zone("L", 5000, 1050)
        self.assertEqual(engine.evaluate(1050)["haptic_left"], "fault")

    def test_directions_recommendation_and_priority(self):
        engine = Engine("primary")
        for i in range(15):
            result = frame(engine, i * 50, left=350, right=2500-i*50)
        self.assertEqual(result["nearest_dir"], "L")
        self.assertEqual(result["recommendation"], "walk_center")
        self.assertEqual(result["event"]["dir"], "R")
        self.assertEqual(result["haptic_right"], "continuous")
        self.assertEqual(result["haptic_left"], "once")
        # A transient bad center reading alone suppresses guidance.
        result = frame(engine, 750, left=350, center=None)
        self.assertIsNone(result["recommendation"])
        # The center beam is no longer sampling ahead when the arm points up.
        result = frame(engine, 800, left=350, pitch=70)
        self.assertIsNone(result["recommendation"])

    def test_center_notifies_both_arms_and_link_loss_keeps_right_local(self):
        e = Engine()
        for t in range(0, 500, 50):
            result = frame(e, t, center=430)
        self.assertEqual(result["once_id_left"], result["once_id_right"])
        self.assertEqual(result["center_pattern"], "once")
        for t in range(500, 1300, 50):
            e.update_motion((0, 0, 1), t)
            e.update_zone("R", 400, t)
            e.update_zone("C", 3700, t)
        result = e.evaluate(1250)
        self.assertEqual(result["faults"], ["L"])
        self.assertEqual(result["haptic_right"], "once")
        self.assertEqual(result["event"]["dir"], "R")
        self.assertIsNone(result["recommendation"])
        self.assertEqual(choose_pattern("continuous", None, "once", "C:3"),
                         ("continuous", None))
        self.assertEqual(choose_pattern("off", None, "once", "C:3"), ("once", "C:3"))

    def test_possible_dropoff_requires_coincident_tilt_and_valid_range_change(self):
        for new_pitch, new_mm, expected in [
                (25, 3100, True), (25, 1100, False), (0, 3100, False), (25, 0, False)]:
            with self.subTest(pitch=new_pitch, distance=new_mm):
                engine = Engine()
                for t in range(0, 550, 50):
                    frame(engine, t, center=1100)
                states = [frame(engine, t, center=new_mm, pitch=new_pitch)
                          for t in range(550, 1150, 50)]
                events = [s for s in states if s["dropoff"]]
                self.assertEqual(bool(events), expected)
                if events:
                    self.assertEqual(events[0]["event"]["kind"], "possible_dropoff")
                    self.assertEqual(events[0]["haptic_left"], "dropoff")
                    self.assertEqual(events[0]["haptic_right"], "dropoff")
                for t in range(1200, 3200, 50):
                    result = frame(engine, t, center=3200)
                self.assertFalse(result["dropoff"])

    def test_stale_motion_and_invalid_acceleration(self):
        engine = Engine()
        for t in range(0, 500, 50):
            frame(engine, t)
        engine.update_motion((3, 0, 1), 500)
        result = engine.evaluate(500)
        self.assertIsNone(result["tilt"])
        self.assertNotIn("imu", result["faults"])
        self.assertEqual(result["haptic_right"], "off")
        for t in range(550, 950, 50):
            for zone in ("L", "C", "R"):
                engine.update_zone(zone, 3700, t)
            engine.update_motion(None, t)
        result = engine.evaluate(900)
        self.assertIn("imu", result["faults"])
        self.assertEqual(result["haptic_right"], "fault")
        self.assertNotIn("imu", Engine("left").evaluate(900)["faults"])

    def test_fault_remains_tactile_alongside_steady_obstacle(self):
        engine = Engine()
        for t in range(0, 850, 50):
            result = frame(engine, t, center=0, right=550)
        self.assertEqual(result["event"]["kind"], "sensor_fault")
        self.assertEqual(result["haptic_right"], "fault")
        self.assertEqual(choose_pattern("once", "L:4", "fault", None), ("fault", None))

    def test_change_range_preserves_active_history(self):
        e = Engine("left")
        for t in range(0, 400, 50):
            e.update_zone("L", 1000, t)
        self.assertEqual(e.set_range_mm(0), 500)
        e.update_zone("L", 1000, 400)
        self.assertEqual(e.evaluate(400)["haptic_left"], "off")
        self.assertEqual(e.set_range_mm(20000), 3500)
        e.update_zone("L", 1000, 450)
        self.assertEqual(e.evaluate(450)["event"]["closing_mm_s"], 0)
        with self.assertRaises(ValueError):
            e.set_range_mm(float("inf"))


if __name__ == "__main__":
    unittest.main()
