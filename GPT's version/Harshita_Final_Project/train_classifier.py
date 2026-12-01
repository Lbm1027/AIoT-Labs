"""Train, evaluate and export the obstacle classifier (kNN) from labelled wristband events.

    python -m Harshita_Final_Project.train_classifier data.jsonl --out knn_model.json --report report.md

Input: one JSON object per line: {"label": "wall", "session": "wall-hallway-1", "event": {...}}
where `event` is exactly what the wristband uploads (dir, t_ms, kind, dropoff, window[...]).
`session` identifies one continuous recording; it is optional but strongly recommended (see below).
Labels: obstacle, wall, drop_off, noise.

What this script does, and why (these are the design decisions to explain in the report):

  1. Features come from features.event_features(), the same function used at inference.
  2. Grouped splits. Consecutive windows from one recording are near-duplicates. If they land in
     both the training and the test fold, accuracy is inflated (leakage). All windows of a session
     therefore stay together in the same fold. Without `session` fields every window is its own
     group and the script warns that results are optimistic.
  3. A held-out test set (about 25% of sessions) is set aside FIRST and scored exactly once, at the
     end. k and the abstention thresholds are chosen using cross-validation on the remaining data
     only, so the reported test accuracy is not tuned on the test set.
  4. Abstention is part of the model. "Ambiguous" cases are the ones sent to the cloud LLM. The
     thresholds (vote share, nearest-neighbour distance) are calibrated so that the cases the model
     DOES answer reach a target accuracy, and the report states what fraction gets escalated.
  5. Baseline. The old hand-authored one-prototype-per-class classifier is scored on the same
     held-out set, so the benefit of training is measured, not assumed.
  6. Export. The final model is refit on ALL data with the chosen settings and written to JSON.
     knn_model.json is loaded by knn_model.KNNModel on the laptop and on the board.

Pure Python (standard library only), deterministic for a given --seed.
"""
import argparse
import json
import math
import random
import time

from .features import FEATURE_NAMES, event_features
from .knn_model import KNNModel

CLASSES = ("obstacle", "wall", "drop_off", "noise")
K_CHOICES = (1, 3, 5, 7, 9)
VOTE_GRID = (0.0, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)


# ----------------------------------------------------------------------------- data
def load_dataset(path):
    """Read labelled events and compute features. Returns (rows, skipped_count)."""
    rows, skipped = [], 0
    with open(path) as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            label = rec.get("label")
            if label == "possible_dropoff":
                label = "drop_off"
            if label not in CLASSES:
                raise ValueError("line %d: label must be one of %s, got %r" % (n, CLASSES, label))
            feats = event_features(rec.get("event"))
            if feats is None:                     # stale / sparse window: unusable for training too
                skipped += 1
                continue
            rows.append({"label": label, "x": feats, "session": rec.get("session") or "row-%d" % n,
                         "has_session": bool(rec.get("session")), "synthetic": bool(rec.get("synthetic")),
                         "event": rec["event"]})
    return rows, skipped


def group_folds(rows, n_folds, seed):
    """Split rows into n_folds lists, keeping every session whole and balancing classes."""
    rng = random.Random(seed)
    groups = {}
    for r in rows:
        groups.setdefault(r["session"], []).append(r)
    items = list(groups.values())
    rng.shuffle(items)
    items.sort(key=len, reverse=True)
    folds = [[] for _ in range(n_folds)]
    per_class = [dict() for _ in range(n_folds)]
    for g in items:
        label = max(set(r["label"] for r in g), key=[r["label"] for r in g].count)
        # place the group in the fold that has the fewest of its class so far (then fewest rows)
        i = min(range(n_folds), key=lambda j: (per_class[j].get(label, 0), len(folds[j])))
        folds[i].extend(g)
        per_class[i][label] = per_class[i].get(label, 0) + len(g)
    return folds


# ----------------------------------------------------------------------------- model
def fit(rows, k, vote_threshold=0.0, max_dist=1e9, meta=None):
    """Build a KNNModel dict from rows (z-score with training statistics)."""
    mean, std = [], []
    for name in FEATURE_NAMES:
        vals = [r["x"][name] for r in rows if r["x"].get(name) is not None]
        m = sum(vals) / len(vals) if vals else 0.0
        var = sum((v - m) ** 2 for v in vals) / len(vals) if vals else 1.0
        mean.append(m)
        std.append(max(math.sqrt(var), 1e-6))
    X = []
    for r in rows:
        # A missing tilt is imputed with the training mean (z-score 0) for the stored example.
        X.append([round(0.0 if r["x"].get(n) is None else (r["x"][n] - mean[i]) / std[i], 4)
                  for i, n in enumerate(FEATURE_NAMES)])
    return KNNModel({"version": 1, "k": min(k, len(rows)), "features": list(FEATURE_NAMES),
                     "mean": mean, "std": std, "X": X, "y": [r["label"] for r in rows],
                     "vote_threshold": vote_threshold, "max_dist": max_dist, "meta": meta or {}})


def predict_rows(model, rows):
    """Raw predictions (abstention NOT applied). Drop-off examples are only allowed when the
    device reported drop-off evidence, exactly as at inference."""
    out = []
    for r in rows:
        ev = r["event"]
        evidence = r["x"].get("avg_tilt_deg") is not None and bool(ev.get("dropoff") or ev.get("kind") == "dropoff")
        allowed = None if evidence else ("obstacle", "wall", "noise")
        out.append(model.predict(r["x"], allowed=allowed))
    return out


# ----------------------------------------------------------------------------- metrics
def confusion(truth, pred, labels=CLASSES):
    m = {t: {p: 0 for p in labels} for t in labels}
    for t, p in zip(truth, pred):
        if p in m[t]:
            m[t][p] += 1
    return m


def class_metrics(cm, labels=CLASSES):
    out = {}
    for c in labels:
        tp = cm[c][c]
        fp = sum(cm[t][c] for t in labels if t != c)
        fn = sum(cm[c][p] for p in labels if p != c)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        out[c] = {"precision": prec, "recall": rec, "f1": f1, "support": sum(cm[c].values())}
    return out


def accuracy(truth, pred):
    return sum(t == p for t, p in zip(truth, pred)) / len(truth) if truth else 0.0


def macro_f1(truth, pred):
    present = [c for c in CLASSES if c in truth]
    cm = confusion(truth, pred)
    return sum(class_metrics(cm)[c]["f1"] for c in present) / len(present)


# ----------------------------------------------------------------------------- selection
def cv_predictions(rows, k, n_folds, seed):
    """Out-of-fold raw predictions for every row (each row predicted by a model that never saw
    its session)."""
    folds = group_folds(rows, n_folds, seed)
    preds = []
    for i, test in enumerate(folds):
        train = [r for j, f in enumerate(folds) if j != i for r in f]
        if not test or not train:
            continue
        for r, p in zip(test, predict_rows(fit(train, k), test)):
            preds.append((r, p))
    return preds


def choose_k(rows, n_folds, seed):
    table = {}
    for k in K_CHOICES:
        preds = cv_predictions(rows, k, n_folds, seed)
        truth = [r["label"] for r, _ in preds]
        guess = [p["label"] for _, p in preds]
        table[k] = {"accuracy": accuracy(truth, guess), "macro_f1": macro_f1(truth, guess)}
    best = max(K_CHOICES, key=lambda k: (round(table[k]["macro_f1"], 6), -k))   # tie -> smaller k
    return best, table


def calibrate(preds, target_acc):
    """Pick (vote_threshold, max_dist) so the answered cases reach target_acc with maximum coverage.
    Returns (vote_threshold, max_dist, tradeoff_rows)."""
    nearest = sorted(p["nearest"] for _, p in preds)
    dists = sorted(set([nearest[int(q * (len(nearest) - 1))] for q in (0.7, 0.8, 0.9, 0.95, 1.0)]))
    rows = []
    for vt in VOTE_GRID:
        for md in dists:
            kept = [(r, p) for r, p in preds if p["confidence"] >= vt and p["nearest"] <= md]
            cov = len(kept) / len(preds)
            acc = accuracy([r["label"] for r, _ in kept], [p["label"] for _, p in kept]) if kept else 0.0
            rows.append({"vote_threshold": vt, "max_dist": md, "coverage": cov, "accuracy": acc})
    ok = [t for t in rows if t["accuracy"] >= target_acc and t["coverage"] > 0]
    if ok:
        best = max(ok, key=lambda t: (t["coverage"], t["accuracy"]))
    else:   # target unreachable: take the most accurate setting that still answers half the cases
        pool = [t for t in rows if t["coverage"] >= 0.5] or rows
        best = max(pool, key=lambda t: (t["accuracy"], t["coverage"]))
    return best["vote_threshold"], best["max_dist"], rows, bool(ok)


def baseline_predict(rows):
    """The original hand-authored prototype classifier (abstains with None)."""
    from .integrated_ai import classify_event     # imported here: it pulls in the Flask-side code
    out = []
    for r in rows:
        label = classify_event(r["event"], model=False)
        out.append({"possible_dropoff": "drop_off"}.get(label, label))
    return out


def score_with_abstention(truth, pred):
    """pred entries may be None (= abstained/escalated)."""
    answered = [(t, p) for t, p in zip(truth, pred) if p is not None]
    return {"coverage": len(answered) / len(truth) if truth else 0.0,
            "accuracy_on_answered": accuracy([t for t, _ in answered], [p for _, p in answered]),
            "accuracy_overall_abstain_wrong": accuracy(truth, pred)}


# ----------------------------------------------------------------------------- report
def fmt_cm(cm):
    head = "| true \\ predicted | " + " | ".join(CLASSES) + " |\n|---|" + "---|" * len(CLASSES) + "\n"
    return head + "".join("| %s | %s |\n" % (t, " | ".join(str(cm[t][p]) for p in CLASSES)) for t in CLASSES)


def run(path, out_model, out_report, seed=0, target_acc=0.95, holdout_folds=4, cv_folds=5):
    rows, skipped = load_dataset(path)
    counts = {c: sum(r["label"] == c for r in rows) for c in CLASSES}
    sessions = {c: len(set(r["session"] for r in rows if r["label"] == c)) for c in CLASSES}
    synthetic = bool(rows) and all(r["synthetic"] for r in rows)
    grouped = all(r["has_session"] for r in rows)
    lines = ["# Classifier training report\n"]
    if synthetic:
        lines.append("> **SYNTHETIC DATA.** These numbers validate the pipeline only; they say nothing about "
                     "real-world accuracy. Re-run on recordings from the real wristband.\n")
    if not grouped:
        lines.append("> **Warning:** rows have no `session` field, so near-duplicate windows can sit in both "
                     "training and test folds. Reported accuracy is optimistic.\n")
    lines.append("Data: %d usable events (%d skipped as stale/sparse). Per class: %s. Sessions per class: %s.\n"
                 % (len(rows), skipped, counts, sessions))
    missing = [c for c in CLASSES if counts[c] < 6 or sessions[c] < 3]
    if missing:
        raise SystemExit("Need at least 6 events and 3 sessions per class; too few for: %s. "
                         "Collect more data (see TRAINING.md)." % ", ".join(missing))

    # 1) hold out a test set first, 2) choose k and thresholds on the rest only
    folds = group_folds(rows, holdout_folds, seed)
    test = folds[0]
    dev = [r for f in folds[1:] for r in f]
    k, k_table = choose_k(dev, cv_folds, seed)
    preds = cv_predictions(dev, k, cv_folds, seed)
    vt, md, tradeoff, reached = calibrate(preds, target_acc)

    lines.append("## Model selection (cross-validation on the %d development events, sessions kept whole)\n" % len(dev))
    lines.append("| k | CV accuracy | CV macro-F1 |\n|---|---|---|\n" +
                 "".join("| %d%s | %.3f | %.3f |\n" % (kk, " (chosen)" if kk == k else "", v["accuracy"], v["macro_f1"])
                         for kk, v in k_table.items()))
    lines.append("Abstention thresholds: vote share >= %.2f and nearest-neighbour distance <= %.2f "
                 "(target accuracy on answered cases %.0f%%, %s).\n"
                 % (vt, md, 100 * target_acc, "reached" if reached else "NOT reached; best available"))

    # 3) score the held-out test set once
    final_dev = fit(dev, k, vt, md)
    tp = predict_rows(final_dev, test)
    truth = [r["label"] for r in test]
    raw = [p["label"] for p in tp]
    answered = [None if p["ambiguous"] else p["label"] for p in tp]
    cm = confusion(truth, raw)
    cmx = class_metrics(cm)
    ab = score_with_abstention(truth, answered)
    base = baseline_predict(test)
    bab = score_with_abstention(truth, base)
    lines.append("## Held-out test set (%d events from sessions never used for training or tuning)\n" % len(test))
    lines.append("| | trained kNN | hand-authored prototypes (old) |\n|---|---|---|\n"
                 "| accuracy, always answering | %.3f | n/a (it abstains) |\n"
                 "| macro-F1, always answering | %.3f | n/a |\n"
                 "| answered (not escalated) | %.1f%% | %.1f%% |\n"
                 "| accuracy on answered cases | %.3f | %.3f |\n"
                 "| accuracy counting abstentions as wrong | %.3f | %.3f |\n"
                 % (accuracy(truth, raw), macro_f1(truth, raw), 100 * ab["coverage"], 100 * bab["coverage"],
                    ab["accuracy_on_answered"], bab["accuracy_on_answered"],
                    ab["accuracy_overall_abstain_wrong"], bab["accuracy_overall_abstain_wrong"]))
    lines.append("Confusion matrix (trained kNN, always answering):\n\n" + fmt_cm(cm))
    lines.append("| class | precision | recall | F1 | support |\n|---|---|---|---|---|\n" +
                 "".join("| %s | %.3f | %.3f | %.3f | %d |\n" % (c, m["precision"], m["recall"], m["f1"], m["support"])
                         for c, m in cmx.items()))
    esc = 1 - ab["coverage"]
    lines.append("The %.1f%% of test events the model abstains on are the ones that would be escalated to the cloud LLM.\n" % (100 * esc))
    lines.append("Caveat: the test set is small, so each percentage point is only a few events; treat differences "
                 "of a few points as noise.\n")

    # 4) refit on all data with the chosen settings and export
    meta = {"trained_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), "n": len(rows), "class_counts": counts,
            "k": k, "target_accuracy": target_acc, "synthetic": synthetic, "seed": seed,
            "heldout_accuracy": round(accuracy(truth, raw), 4), "heldout_coverage": round(ab["coverage"], 4)}
    model = fit(rows, k, vt, md, meta)
    with open(out_model, "w") as f:
        json.dump({"version": 1, "k": model.k, "features": model.names, "mean": model.mean, "std": model.std,
                   "X": model.X, "y": model.y, "vote_threshold": vt, "max_dist": md, "meta": meta},
                  f, separators=(",", ":"))
    lines.append("Exported `%s`: %d stored examples, k=%d.\n" % (out_model, len(rows), model.k))
    text = "\n".join(lines)
    if out_report:
        with open(out_report, "w") as f:
            f.write(text)
    print(text)
    return {"k": k, "vote_threshold": vt, "max_dist": md, "heldout_accuracy": accuracy(truth, raw),
            "coverage": ab["coverage"], "accuracy_on_answered": ab["accuracy_on_answered"],
            "baseline_accuracy_on_answered": bab["accuracy_on_answered"], "baseline_coverage": bab["coverage"]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data", help="labelled events, one JSON per line")
    ap.add_argument("--out", default="knn_model.json")
    ap.add_argument("--report", default="training_report.md")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--target-accuracy", type=float, default=0.95,
                    help="accuracy wanted on the cases the model answers itself (the rest are escalated)")
    a = ap.parse_args()
    run(a.data, a.out, a.report, a.seed, a.target_accuracy)


if __name__ == "__main__":
    main()
