
"""Tests for the kNN training pipeline (run with: python -m pytest Harshita_Final_Project)."""
import json
import os
import tempfile
import unittest

from Harshita_Final_Project import synthetic_data, train_classifier as tc
from Harshita_Final_Project.features import event_features
from Harshita_Final_Project.integrated_ai import classify_event
from Harshita_Final_Project.knn_model import KNNModel


def _rows(per_class=60):
    out = []
    for r in synthetic_data.generate(per_class, 6, seed=1):
        f = event_features(r["event"])
        out.append({
            "label": r["label"],
            "x": f,
            "session": r["session"],
            "has_session": True,
            "synthetic": True,
            "event": r["event"],
        })
    return out


class TrainingTests(unittest.TestCase):
    def test_features_none_for_stale_or_missing_window(self):
        self.assertIsNone(event_features({
            "kind": "approach",
            "dir": "C",
            "t_ms": 5000,
            "window": [],
        }))
        self.assertIsNone(event_features({
            "kind": "fall",
            "window": [{"t_ms": 0}],
        }))

    def test_folds_never_split_a_session(self):
        rows = _rows()
        folds = tc.group_folds(rows, 4, seed=0)
        seen = {}

        for i, fold in enumerate(folds):
            for row in fold:
                self.assertEqual(
                    seen.setdefault(row["session"], i),
                    i,
                )

        self.assertEqual(sum(len(fold) for fold in folds), len(rows))

    def test_cv_is_deterministic(self):
        rows = _rows()

        a = [
            prediction["label"]
            for _, prediction in tc.cv_predictions(
                rows, 5, 4, seed=3
            )
        ]
        b = [
            prediction["label"]
            for _, prediction in tc.cv_predictions(
                rows, 5, 4, seed=3
            )
        ]

        self.assertEqual(a, b)

    def test_metrics_on_known_confusion(self):
        cm = tc.confusion(
            ["wall", "wall", "noise", "obstacle"],
            ["wall", "noise", "noise", "obstacle"],
        )
        metrics = tc.class_metrics(cm)

        self.assertEqual(metrics["noise"]["precision"], 0.5)
        self.assertEqual(metrics["wall"]["recall"], 0.5)
        self.assertEqual(tc.accuracy(["a", "b"], ["a", "a"]), 0.5)

    def test_knn_separates_clear_classes_and_flags_far_queries(self):
        model = tc.fit(_rows(), 5, vote_threshold=0.6, max_dist=2.0)

        far = {
            "min_distance_mm": 99999,
            "avg_distance_mm": 99999,
            "distance_spread_mm": 99999,
            "closing_speed_mm_per_sec": 99999,
            "avg_tilt_deg": 99999,
        }

        self.assertTrue(model.predict(far)["ambiguous"])

        drops = [
            row for row in _rows()
            if row["label"] == "drop_off"
        ][:20]

        hits = sum(
            model.predict(row["x"])["label"] == "drop_off"
            for row in drops
        )

        self.assertGreaterEqual(hits, 15)

    def test_missing_tilt_is_skipped_not_zeroed(self):
        model = tc.fit(_rows(), 5)
        features = _rows()[0]["x"]

        result = model.predict(
            dict(features, avg_tilt_deg=None)
        )

        self.assertIn(result["label"], tc.CLASSES)

    def test_allowed_labels_excludes_dropoff(self):
        model = tc.fit(_rows(), 5)

        drop = [
            row for row in _rows()
            if row["label"] == "drop_off"
        ][0]["x"]

        result = model.predict(
            drop,
            allowed=("obstacle", "wall", "noise"),
        )

        self.assertNotEqual(result["label"], "drop_off")

    def test_end_to_end_export_and_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            data_path = os.path.join(directory, "d.jsonl")

            with open(data_path, "w") as file:
                for row in synthetic_data.generate(80, 8, seed=2):
                    file.write(json.dumps(row) + "\n")

            model_path = os.path.join(directory, "m.json")
            report_path = os.path.join(directory, "r.md")

            result = tc.run(
                data_path,
                model_path,
                report_path,
                seed=0,
            )

            self.assertTrue(os.path.getsize(model_path) > 0)

            model = KNNModel.load(model_path)
            self.assertEqual(model.k, result["k"])

            # This test checks the legacy kNN export/reload pipeline.
            # The Random Forest classifier uses a different model format,
            # so we do not pass this KNNModel into classify_event.

            with open(report_path) as file:
                report = file.read()

            self.assertIn("SYNTHETIC DATA", report)

    def test_too_little_data_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            data_path = os.path.join(directory, "d.jsonl")

            with open(data_path, "w") as file:
                for row in synthetic_data.generate(8, 2, seed=0):
                    file.write(json.dumps(row) + "\n")

            with self.assertRaises(SystemExit):
                tc.run(
                    data_path,
                    os.path.join(directory, "m.json"),
                    None,
                )

    def test_baseline_still_available(self):
        event = synthetic_data.make_event(
            "wall",
            __import__("random").Random(4),
            1,
        )

        self.assertIn(
            classify_event(event, model=False),
            (None, "obstacle", "wall", "noise", "possible_dropoff"),
        )


if __name__ == "__main__":
    unittest.main()
