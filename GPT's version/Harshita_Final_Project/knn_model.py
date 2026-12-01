"""k-nearest-neighbour inference for the obstacle classifier (laptop AND ESP32).

This file is the ONLY inference code. The training script evaluates with it, the Flask server
loads the same model file, and the board can load it too, so what we report is what runs.
MicroPython-safe: pure Python, `json` and `math` only, no typing/dataclasses/numpy.

Model file (knn_model.json), produced by train_classifier.py:
    {"version": 1, "k": 5,
     "features": [...names...], "mean": [...], "std": [...],      # z-score parameters (training set)
     "X": [[...], ...], "y": ["wall", ...],                       # the stored training examples
     "vote_threshold": 0.6, "max_dist": 2.5,                      # ambiguity thresholds (calibrated)
     "meta": {...}}                                               # provenance: n, date, metrics

Design decisions:
  * Features are z-scored with the TRAINING mean/std. Raw millimetres and degrees have wildly
    different scales, and the old hand-picked divisors (500, 300, 250, 15) were guesses.
  * A missing feature (tilt is None when the accelerometer gave < 2 samples) is skipped in the
    distance, and the distance is the root-MEAN square over the dimensions that remain so it stays
    comparable whether 4 or 5 dimensions were available.
  * "Ambiguous" means the classifier should NOT answer on its own and the case should go to the
    cloud LLM: either the vote is split (top-class share < vote_threshold) or the nearest stored
    example is far away (out of distribution, > max_dist). Both thresholds are calibrated on
    held-out data by train_classifier.py, not hand-set.
  * Memory: a model is N x 5 floats, about 60 bytes per example as JSON. Hundreds of examples
    fit comfortably in ESP32 flash/RAM.
"""
import json
import math


class KNNModel:
    def __init__(self, data):
        self.k = int(data["k"])
        self.names = list(data["features"])
        self.mean = list(data["mean"])
        self.std = list(data["std"])
        self.X = data["X"]
        self.y = data["y"]
        self.vote_threshold = float(data["vote_threshold"])
        self.max_dist = float(data["max_dist"])
        self.meta = data.get("meta", {})
        if not self.X or len(self.X) != len(self.y):
            raise ValueError("model has no training examples")

    @classmethod
    def load(cls, path):
        with open(path) as f:
            return cls(json.loads(f.read()))

    def vector(self, features):
        """dict of features -> z-scored list, with None for a missing feature."""
        out = []
        for i in range(len(self.names)):
            v = features.get(self.names[i])
            out.append(None if v is None else (v - self.mean[i]) / self.std[i])
        return out

    def predict(self, features, allowed=None):
        """Classify one feature dict.

        allowed: optional collection of labels the answer may be chosen from. Training examples of
                 other labels are ignored (used to exclude "drop_off" when the device gave no
                 drop-off evidence).
        Returns {"label", "confidence" (vote share), "nearest" (distance), "ambiguous"}.
        """
        q = self.vector(features)
        dims = [i for i in range(len(q)) if q[i] is not None]
        if not dims:
            raise ValueError("no usable features")
        scored = []
        for row, label in zip(self.X, self.y):
            if allowed is not None and label not in allowed:
                continue
            s = 0.0
            for i in dims:
                d = q[i] - row[i]
                s += d * d
            scored.append((math.sqrt(s / len(dims)), label))
        if not scored:
            raise ValueError("no training examples for the allowed labels")
        scored.sort()
        top = scored[:self.k]
        votes = {}
        for _, label in top:
            votes[label] = votes.get(label, 0) + 1
        best = max(votes.values())
        # Tie between labels: the one that owns the single nearest neighbour wins.
        label = [lab for _, lab in top if votes[lab] == best][0]
        confidence = best / len(top)
        nearest = top[0][0]
        return {"label": label, "confidence": confidence, "nearest": nearest,
                "ambiguous": confidence < self.vote_threshold or nearest > self.max_dist}
