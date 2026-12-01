"""Synthetic labelled events, ONLY for developing and testing the training pipeline.

!! Results measured on this data say nothing about real-world accuracy. They show that the
!! pipeline (features -> grouped cross-validation -> calibration -> model file -> inference) works.
!! The numbers in the report must come from windows recorded with the real wristband.

The generator is deliberately imperfect so the classes overlap (a small static obstacle looks like
a wall; some drop-offs happen with a level wrist) and there are per-session offsets, so
windows from the same session are correlated like real recordings are. That makes the evaluation
code face the same traps (leakage between near-duplicate windows) it will face with real data.

Usage:
    python -m Harshita_Final_Project.synthetic_data --out synthetic.jsonl --per-class 80
"""
import argparse
import json
import random

STEP_MS = 50
ROWS = 30
EVENT_ROW = ROWS - 3                 # the warning fires near the END of the trailing window (as the board sends it)
ZONES = ("L", "C", "R")
CLASSES = ("obstacle", "wall", "drop_off", "noise")


def _clip(v, lo=150, hi=3900):
    return int(max(lo, min(hi, v)))


def _distance_series(label, rng, bias):
    """Distance (mm) of the triggering beam at each of the ROWS time steps."""
    t = [i * STEP_MS / 1000.0 for i in range(ROWS)]
    if label == "obstacle":
        if rng.random() < 0.15:                                   # small static obstacle: looks like a wall
            v, d0, sigma = rng.uniform(-80, 120), rng.uniform(700, 2200), rng.uniform(15, 35)
        else:                                                     # something approaching
            v, d0, sigma = rng.uniform(250, 1400) * bias, rng.uniform(1200, 2800), rng.uniform(15, 40)
        return [_clip(d0 - v * ti + rng.gauss(0, sigma)) for ti in t]
    if label == "wall":
        v = rng.uniform(0, 350) if rng.random() < 0.9 else rng.uniform(350, 550)   # walking toward it
        d0, sigma = rng.uniform(500, 2000), rng.uniform(8, 25)
        return [_clip(d0 - v * ti + rng.gauss(0, sigma)) for ti in t]
    if label == "drop_off":
        ground, jump = rng.uniform(900, 1500), rng.uniform(900, 2500)
        j = rng.randint(12, 16)                                  # the ground disappears here
        out = []
        for i in range(ROWS):
            ramp = min(1.0, max(0.0, (i - j) / 3.0))
            out.append(_clip(ground + jump * ramp + rng.gauss(0, 30)))
        return out
    base = rng.uniform(600, 2500)                                 # noise: baseline with random spikes
    return [_clip(rng.uniform(200, 3800) if rng.random() < 0.35 else base + rng.gauss(0, 40))
            for _ in range(ROWS)]


def make_event(label, rng, seq, bias=1.0, tilt_bias=0.0):
    zone = rng.choice(ZONES)
    series = _distance_series(label, rng, bias)
    if label == "drop_off":
        tilt_mean = rng.uniform(5, 18) if rng.random() < 0.8 else rng.uniform(-3, 5)
    else:
        tilt_mean = rng.uniform(-4, 4)
    window = []
    for i, d in enumerate(series):
        row = {"t_ms": i * STEP_MS, "tilt": round(tilt_mean + tilt_bias + rng.gauss(0, 1.5), 2)}
        for z in ZONES:
            row[z + "_mm"] = d if z == zone else _clip(rng.uniform(2800, 4000))
        window.append(row)
    dropoff = label == "drop_off"
    return {"device": "primary", "boot": "synthetic", "seq": seq, "t_ms": window[EVENT_ROW]["t_ms"],
            "dir": zone, "dist_mm": min(series), "kind": "dropoff" if dropoff else "approach",
            "dropoff": dropoff, "window": window}


def generate(per_class=80, sessions=8, seed=0):
    rng = random.Random(seed)
    rows, seq = [], 0
    for label in CLASSES:
        for s in range(sessions):
            bias = rng.uniform(0.8, 1.2)                          # per-session walking-speed habit
            tilt_bias = rng.uniform(-2, 2)                        # per-session wrist posture
            n = per_class // sessions + (1 if s < per_class % sessions else 0)
            for _ in range(n):
                rows.append({"label": label, "session": "synthetic-%s-%d" % (label, s),
                             "synthetic": True, "event": make_event(label, rng, seq, bias, tilt_bias)})
                seq += 1
    rng.shuffle(rows)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="synthetic.jsonl")
    ap.add_argument("--per-class", type=int, default=80)
    ap.add_argument("--sessions", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    rows = generate(a.per_class, a.sessions, a.seed)
    with open(a.out, "w") as f:
        for r in rows:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")
    print("wrote %d labelled events to %s (SYNTHETIC: pipeline testing only)" % (len(rows), a.out))


if __name__ == "__main__":
    main()
