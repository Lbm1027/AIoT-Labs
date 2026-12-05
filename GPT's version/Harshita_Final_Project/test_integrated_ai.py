
import unittest
from unittest.mock import patch

from Harshita_Final_Project.integrated_ai import (
    classify_event,
    parse_control,
    walk_summary,
)


class LowConfidenceEstimator:
    """A predictable model used to test the classifier's abstention behavior."""

    classes_ = [
        "wall",
        "stationary_obstacle",
        "moving_obstacle",
        "noise",
    ]

    def predict_proba(self, features):
        return [[0.25, 0.25, 0.25, 0.25]]


LOW_CONFIDENCE_MODEL = {
    "model": LowConfidenceEstimator(),
    "feature_columns": [],
    "classes": [
        "wall",
        "stationary_obstacle",
        "moving_obstacle",
        "noise",
    ],
}


def reading(t, mm=1100, tilt=1):
    return {
        "t_ms": t,
        "L_mm": mm,
        "C_mm": mm,
        "R_mm": mm,
        "tilt": tilt,
    }


def event(window, seq=1, kind="approach", distance=1100):
    return {
        "device": "primary",
        "boot": "example",
        "seq": seq,
        "t_ms": window[-1]["t_ms"] if window else 0,
        "dir": "C",
        "dist_mm": distance,
        "kind": kind,
        "dropoff": kind == "dropoff",
        "window": window,
    }


class IntegratedAITests(unittest.TestCase):

    def setUp(self):
        # Make classifier tests independent of whether the trained model
        # artifact is installed on the computer running the tests.
        self.model_patcher = patch(
            "Harshita_Final_Project.integrated_ai._default_model",
            return_value=LOW_CONFIDENCE_MODEL,
        )
        self.model_patcher.start()

    def tearDown(self):
        self.model_patcher.stop()

    def test_commands_match_the_board_protocol(self):
        for phrase in (
            "set range to two meters",
            "range 2000 mm",
            "range 200 cm",
        ):
            self.assertEqual(
                parse_control(phrase),
                {"name": "set_range", "args": [2.0]},
            )

        self.assertEqual(
            parse_control("quiet mode on")["args"],
            [True],
        )
        self.assertEqual(
            parse_control("turn off quiet mode")["args"],
            [False],
        )
        self.assertEqual(
            parse_control("prefer right")["args"],
            ["right"],
        )
        self.assertEqual(
            parse_control("get status")["args"],
            [],
        )

        for bad_phrase in (
            "set range to 200",
            "disable safety alerts",
            "",
            "hello",
            "set range to -2m",
        ):
            with self.assertRaises(ValueError):
                parse_control(bad_phrase)

    def test_unavailable_axes_do_not_become_close_obstacles(self):
        rows = [
            dict(reading(t), L_mm=None, R_mm=0, tilt=None)
            for t in range(0, 400, 50)
        ]

        # The test model has low confidence, so the classifier abstains.
        self.assertIsNone(classify_event(event(rows)))

        for row in rows:
            row["C_mm"] = 0

        self.assertIsNone(classify_event(event(rows)))

    def test_far_flat_data_and_expired_windows_do_not_imply_a_drop(self):
        far = event([
            reading(t, 3900)
            for t in range(0, 400, 50)
        ])

        self.assertIsNone(classify_event(far))

        fresh = event([
            reading(t)
            for t in range(0, 400, 50)
        ])

        self.assertIsNone(classify_event(fresh))

        fresh["t_ms"] += 1000
        self.assertIsNone(classify_event(fresh))

    def test_drop_prototype_only_advises_possible_drop_with_device_evidence(self):
        rows = [
            reading(i * 125, 1750 + i * 50, 12)
            for i in range(19)
        ]

        # Drop-off was not one of the four Random Forest training classes.
        self.assertIsNone(
            classify_event(event(rows, kind="dropoff"))
        )

        self.assertIsNone(classify_event(event(rows)))

    def test_summary_deduplicates_records_and_overlapping_windows(self):
        rows = [
            reading(i * 100, tilt=(0, 2, 0, -2)[i % 4])
            for i in range(34)
        ]

        a = event(rows[:23])
        b = event(rows[11:], seq=2, kind="dropoff", distance=580)

        summary = walk_summary([
            b,
            a,
            b,
            dict(a, kind="fault", seq=3),
        ])

        self.assertEqual(summary["total_warning_events"], 2)
        self.assertEqual(summary["dropoff_flags"], 1)
        self.assertEqual(summary["closest_obstacle_mm"], 580)
        self.assertEqual(summary["average_warning_distance_mm"], 840)
        self.assertEqual(summary["walk_duration_sec"], 3.3)
        self.assertEqual(summary["estimated_steps"], 8)
        self.assertIsNotNone(summary["cadence_steps_per_min"])

    def test_summary_without_raw_coverage_retains_only_actual_telemetry_metrics(self):
        rows = [
            reading(i * 100, tilt=i % 2)
            for i in range(20)
        ]

        first = event(rows)
        last = event([], seq=2)
        last["t_ms"] = 64000

        for events in ([], [event([])], [first, last]):
            summary = walk_summary(events)

            self.assertIsNone(summary["estimated_steps"])
            self.assertIsNone(summary["cadence_steps_per_min"])
            self.assertEqual(
                summary["walking_pace"],
                "insufficient_data",
            )


if __name__ == "__main__":
    unittest.main()
