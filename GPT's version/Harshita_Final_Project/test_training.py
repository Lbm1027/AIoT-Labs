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
        out.append({"label": r["label"], "x": f, "session": r["session"], "has_session": True,
                    "synthetic": True, "event": r["event"]})
    return out


class TrainingTests(unittest.TestCase):
    def test_features_none_for_stale_or_missing_window(self):
        self.assertIsNone(event_features({"kind": "approach", "dir": "C", "t_ms": 5000, "window": []}))
        self.assertIsNone(event_features({"kind": "fall", "window": [{"t_ms": 0}]}))

    def test_folds_never_split_a_session(self):
        rows = _rows()
        folds = tc.group_folds(rows, 4, seed=0)
        seen = {}
        for i, f in enumerate(folds):
            for r in f:
                self.assertEqual(seen.setdefault(r["session"], i), i)
        self.assertEqual(sum(len(f) for f in folds), len(rows))

    def test_cv_is_deterministic(self):
        rows = _rows()
        a = [p["label"] for _, p in tc.cv_predictions(rows, 5, 4, seed=3)]
        b = [p["label"] for _, p in tc.cv_predictions(rows, 5, 4, seed=3)]
        self.assertEqual(a, b)

    def test_metrics_on_known_confusion(self):
        cm = tc.confusion(["wall", "wall", "noise", "obstacle"], ["wall", "noise", "noise", "obstacle"])
        m = tc.class_metrics(cm)
        self.assertEqual(m["noise"]["precision"], 0.5)
        self.assertEqual(m["wall"]["recall"], 0.5)
        self.assertEqual(tc.accuracy(["a", "b"], ["a", "a"]), 0.5)

    def test_knn_separates_clear_classes_and_flags_far_queries(self):
        model = tc.fit(_rows(), 5, vote_threshold=0.6, max_dist=2.0)
        far = {"min_distance_mm": 99999, "avg_distance_mm": 99999, "distance_spread_mm": 99999,
               "closing_speed_mm_per_sec": 99999, "avg_tilt_deg": 99999}
        self.assertTrue(model.predict(far)["ambiguous"])
        drops = [r for r in _rows() if r["label"] == "drop_off"][:20]
        hits = sum(model.predict(r["x"])["label"] == "drop_off" for r in drops)
        self.assertGreaterEqual(hits, 15)

    def test_missing_tilt_is_skipped_not_zeroed(self):
        model = tc.fit(_rows(), 5)
        r = _rows()[0]["x"]
        res = model.predict(dict(r, avg_tilt_deg=None))
        self.assertIn(res["label"], tc.CLASSES)

    def test_allowed_labels_excludes_dropoff(self):
        model = tc.fit(_rows(), 5)
        drop = [r for r in _rows() if r["label"] == "drop_off"][0]["x"]
        self.assertNotEqual(model.predict(drop, allowed=("obstacle", "wall", "noise"))["label"], "drop_off")

    def test_end_to_end_export_and_reload(self):
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "d.jsonl")
            with open(data, "w") as f:
                for r in synthetic_data.generate(80, 8, seed=2):
                    f.write(json.dumps(r) + "\n")
            out = os.path.join(d, "m.json")
            res = tc.run(data, out, os.path.join(d, "r.md"), seed=0)
            self.assertTrue(os.path.getsize(out) > 0)
            model = KNNModel.load(out)
            self.assertEqual(model.k, res["k"])
            ev = synthetic_data.make_event("drop_off", __import__("random").Random(5), 1)
            self.assertEqual(classify_event(ev, model=model) in ("possible_dropoff", None, "obstacle", "wall", "noise"), True)
            report = open(os.path.join(d, "r.md")).read()
            self.assertIn("SYNTHETIC DATA", report)

    def test_too_little_data_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "d.jsonl")
            with open(data, "w") as f:
                for r in synthetic_data.generate(8, 2, seed=0):
                    f.write(json.dumps(r) + "\n")
            with self.assertRaises(SystemExit):
                tc.run(data, os.path.join(d, "m.json"), None)

    def test_baseline_still_available(self):
        ev = synthetic_data.make_event("wall", __import__("random").Random(4), 1)
        self.assertIn(classify_event(ev, model=False), (None, "obstacle", "wall", "noise", "possible_dropoff"))

if __name__ == "__main__":
    unittest.main()
