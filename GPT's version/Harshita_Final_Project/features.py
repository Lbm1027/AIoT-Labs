"""Feature extraction shared by training (laptop) and inference (laptop or ESP32).

Why this is its own module: a model is only valid if the features it was TRAINED on are computed
exactly the way they are at INFERENCE time. Putting the one implementation here, with no imports
beyond `math`, lets the training script, the Flask server and the board all use the same code.
MicroPython-safe: no typing, dataclasses or third-party imports.
"""
import math

FEATURE_NAMES = ("min_distance_mm", "avg_distance_mm", "distance_spread_mm",
                 "closing_speed_mm_per_sec", "avg_tilt_deg")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _pitch(row):
    value = row.get("tilt")
    return value if _number(value) and -90 <= value <= 90 else None


ZONES = ("L", "C", "R")
MAX_GAP_MS = 350  # same age budget used for Part A's sensor readings


def _window(event):
    raw = event.get("window")
    if not isinstance(raw, (list, tuple)):
        return []
    by_time = {}
    for row in raw[-40:]:
        if isinstance(row, dict) and _number(row.get("t_ms")) and row["t_ms"] >= 0:
            by_time[row["t_ms"]] = row
    return [by_time[t] for t in sorted(by_time)]


def _newest_run(rows, zones):
    run = []
    for row in rows:
        ranges = [row.get(z + "_mm") for z in zones]
        if not all(_number(d) and 0 < d <= 4000 for d in ranges):
            continue
        if run and row["t_ms"] - run[-1][0] > MAX_GAP_MS:
            run.clear()
        run.append((row["t_ms"], min(ranges), _pitch(row)))
    if len(run) >= 3 and run[-1][0] - run[0][0] >= 100:
        if rows[-1]["t_ms"] - run[-1][0] <= MAX_GAP_MS:
            return run
    return []


def event_features(event):
    """Turn one warning event (with its sensor window) into the 5 classifier features.

    Returns a dict keyed by FEATURE_NAMES, or None when the window is missing, stale or too sparse
    to classify. `avg_tilt_deg` is None when fewer than 2 valid tilt samples exist; the classifier
    then ignores that dimension instead of pretending the arm was level.
    """
    if not isinstance(event, dict) or event.get("kind") in ("fault", "fall", "clear", "status"):
        return None
    rows = _window(event)
    if not rows:
        return None
    now = event.get("t_ms")
    if _number(now) and abs(now - rows[-1]["t_ms"]) > MAX_GAP_MS:
        return None
    # Classify the triggering beam, even if a different beam saw a closer object.
    zone = event.get("dir")
    zones = (zone,) if zone in ZONES else ZONES
    after = [row for row in rows if _number(now) and row["t_ms"] >= now]
    samples = _newest_run(after, zones) or _newest_run(rows, zones)
    if not samples:
        return None
    distances = [p[1] for p in samples]
    tilts = [p[2] for p in samples if p[2] is not None]
    return {
        "min_distance_mm": min(distances),
        "avg_distance_mm": sum(distances) / len(distances),
        "distance_spread_mm": max(distances) - min(distances),
        "closing_speed_mm_per_sec": (distances[0] - distances[-1]) * 1000 / (samples[-1][0] - samples[0][0]),
        "avg_tilt_deg": (sum(tilts) / len(tilts)) if len(tilts) >= 2 else None,
    }
