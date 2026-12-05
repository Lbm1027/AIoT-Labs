import math
import os
import re

import joblib
import pandas as pd

from .edge_classifier_and_voice import (
    DEFAULT_TRAINING_EXAMPLES, _euclidean_distance, _features_to_vector,
)
from .features import (
    MAX_GAP_MS, ZONES, _newest_run, _number, _pitch, _window, event_features,
)
from .gate_and_walk_summary import estimate_gait_from_readings


def parse_control(text):
    """Translate a supported phrase to the command server's wire units."""
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 200:
        raise ValueError("Enter a short command.")
    text = " ".join(text.lower().strip(" .!?\t\r\n").split())
    text = re.sub(r"^please\s+|\s+please$", "", text)
    if text in ("status", "get status", "get watch status", "show status", "watch status"):
        return {"name": "get_status", "args": []}
    match = re.fullmatch(r"(?:(?:turn|set) )?quiet(?: mode)?(?: to)? (on|off)", text)
    if not match:
        match = re.fullmatch(r"turn (on|off) quiet(?: mode)?", text)
    if match:
        return {"name": "quiet_mode", "args": [match[1] == "on"]}
    match = re.fullmatch(r"(?:prefer(?: the)? |set (?:preferred )?side to )(left|center|centre|right)(?: side)?", text)
    if match:
        side = "center" if match[1] == "centre" else match[1]
        return {"name": "prefer_side", "args": [side]}
    # The wire protocol expects meters. An omitted unit is ambiguous in transcripts.
    match = re.fullmatch(
        r"(?:(?:set|change) (?:the )?)?(?:warning )?range(?: to)? "
        r"(\d+(?:\.\d+)?|one|two|three|four)\s*"
        r"(m|meters?|metres?|mm|millimeters?|millimetres?|cm|centimeters?|centimetres?)",
        text,
    )
    if match:
        words = {"one": 1, "two": 2, "three": 3, "four": 4}
        number = words[match[1]] if match[1] in words else float(match[1])
        if match[2].startswith(("mm", "milli")):
            number /= 1000
        elif match[2].startswith(("cm", "centi")):
            number /= 100
        # The integrated device also enforces the effective limits at application time.
        return {"name": "set_range", "args": [max(1.0, min(4.0, number))]}
    raise ValueError("Try 'get status', 'set range to 2 meters', or 'quiet mode on'.")


# Random Forest confidence threshold.
# This is a conservative starting threshold, not a calibrated probability.
MIN_RF_CONFIDENCE = 0.55


def _random_forest_features(event):
    """Recreate the exact 36 features used during Random Forest training."""

    window = event.get("window") or []
    features = {}

    # Overall event distance
    value = event.get("dist_mm")

    try:
        features["dist_mm"] = (
            float(value) if value is not None else math.nan
        )
    except (TypeError, ValueError):
        features["dist_mm"] = math.nan

    features["dropoff_flag"] = float(
        bool(event.get("dropoff", False))
    )

    # Sensor statistics
    for sensor in ("R_mm", "L_mm", "C_mm", "tilt"):
        values = []

        for item in window:
            if not isinstance(item, dict):
                continue

            value = item.get(sensor)

            if value is None:
                continue

            try:
                value = float(value)
            except (TypeError, ValueError):
                continue

            if math.isfinite(value):
                values.append(value)

        names = (
            "mean", "std", "min", "max",
            "first", "last", "range",
        )

        for name in names:
            features[f"{sensor}_{name}"] = math.nan

        if values:
            mean = sum(values) / len(values)

            features[f"{sensor}_mean"] = mean
            features[f"{sensor}_std"] = math.sqrt(
                sum((v - mean) ** 2 for v in values) / len(values)
            )
            features[f"{sensor}_min"] = min(values)
            features[f"{sensor}_max"] = max(values)
            features[f"{sensor}_first"] = values[0]
            features[f"{sensor}_last"] = values[-1]
            features[f"{sensor}_range"] = max(values) - min(values)

    # Direction indicators
    direction = str(event.get("dir", "unknown"))

    for category in ("L", "C", "R"):
        features[f"dir_{category}"] = float(
            direction == category
        )

    # Event kind indicators
    kind = str(event.get("kind", "unknown"))

    for category in ("approach", "obstacle"):
        features[f"kind_{category}"] = float(
            kind == category
        )

    features["window_length"] = len(window)

    return features


def classify_event(event, model=None):
    """Classify an event using the trained Random Forest."""

    if model is None:
        model = _default_model()

    # Use the trained Random Forest when available.
    if model:
        estimator = model["model"]
        feature_columns = model["feature_columns"]

        feature_values = _random_forest_features(event)

        # Keep the existing drop-off evidence restriction.
        old_features = event_features(event)

        has_tilt = (
            old_features is not None
            and old_features["avg_tilt_deg"] is not None
        )

        has_drop_evidence = (
            has_tilt
            and bool(event.get("dropoff") or event.get("kind") == "dropoff")
        )

        # Preserve the exact training feature order.
        X = pd.DataFrame(
            [{
                column: feature_values.get(column, math.nan)
                for column in feature_columns
            }],
            columns=feature_columns,
        )

        probabilities = estimator.predict_proba(X)[0]
        classes = list(estimator.classes_)

        # Never predict drop_off without the required evidence.
        if not has_drop_evidence:
            probabilities = [
                probability if label != "drop_off" else 0.0
                for label, probability in zip(classes, probabilities)
            ]

        total = sum(probabilities)

        if total <= 0:
            return None

        probabilities = [p / total for p in probabilities]

        best_index = max(
            range(len(probabilities)),
            key=lambda index: probabilities[index],
        )

        confidence = float(probabilities[best_index])
        label = classes[best_index]

        # Return None when the model is uncertain.
        if confidence < MIN_RF_CONFIDENCE:
            return None

        # Convert model labels to the dashboard's labels.
        if label in ("stationary_obstacle", "moving_obstacle"):
            return "obstacle"

        if label == "drop_off":
            return "possible_dropoff"

        if label == "wall":
            return "wall"

        return None

    # Original hand-authored fallback if the model cannot be loaded.
    features = event_features(event)

    if features is None:
        return None

    has_tilt = features["avg_tilt_deg"] is not None

    has_drop_evidence = (
        has_tilt
        and bool(event.get("dropoff") or event.get("kind") == "dropoff")
    )

    query = _features_to_vector(
        dict(features, avg_tilt_deg=features["avg_tilt_deg"] or 0)
    )

    if not has_tilt:
        query = query[:-1]

    ranked = []

    for prototype, label in DEFAULT_TRAINING_EXAMPLES:
        if label == "drop_off":
            if not has_drop_evidence:
                continue

            prototype = dict(prototype)
            prototype["min_distance_mm"] = (
                prototype["avg_distance_mm"]
                - prototype["distance_spread_mm"] / 2
            )

        vector = _features_to_vector(prototype)[:len(query)]

        ranked.append((
            _euclidean_distance(query, vector),
            label,
        ))

    ranked.sort()

    if len(ranked) < 2:
        return None

    distance, label = ranked[0]

    if distance > 3.0 or distance >= 0.85 * ranked[1][0]:
        return None

    return "possible_dropoff" if label == "drop_off" else label


# Load the trained Random Forest once from this folder.
_MODEL = []


def _default_model():
    if not _MODEL:
        model_path = os.path.join(
            os.path.dirname(__file__),
            "hazard_model_augmented.joblib",
        )

        try:
            _MODEL.append(joblib.load(model_path))

        except Exception as exc:
            print(f"Could not load Random Forest model: {exc}")
            _MODEL.append(None)

    return _MODEL[0]


def walk_summary(events):
    """Summarize observed telemetry. Gait needs continuous tilt coverage per boot."""
    warnings = []
    sessions = {}
    ids = set()
    for event in events:
        if not isinstance(event, dict):
            continue
        session = (event.get("device"), event.get("boot"))
        if type(event.get("seq")) is int:
            identity = session + (event["seq"],)
            if identity in ids:
                continue
            ids.add(identity)
        if event.get("kind") in ("approach", "approaching", "closing", "static", "obstacle",
                                 "receding", "dropoff", "possible_dropoff", "fall"):
            warnings.append(event)
        bounds = sessions.setdefault(session, {"times": [], "tilts": {}})
        if _number(event.get("t_ms")):
            bounds["times"].append(event["t_ms"])
        for row in _window(event):
            t = row["t_ms"]
            bounds["times"].append(t)
            pitch = _pitch(row)
            if pitch is not None:
                bounds["tilts"][t] = pitch  # adjacent event windows can overlap

    directions = {z: 0 for z in ZONES}
    distances = []
    for event in warnings:
        if event.get("dir") in ZONES:
            directions[event["dir"]] += 1
        mm = event.get("dist_mm")
        if _number(mm) and 0 < mm <= 4000:
            distances.append(mm)
    duration = 0
    steps = 0
    gait_seconds = 0
    sufficient = bool(sessions)
    has_time_span = False
    for bounds in sessions.values():
        if not bounds["times"]:
            sufficient = False
            continue
        first, last = min(bounds["times"]), max(bounds["times"])
        duration += (last - first) / 1000
        has_time_span |= last > first
        stamps = sorted(bounds["tilts"])
        if (len(stamps) < 12 or stamps[-1] - stamps[0] < 1500 or
                stamps[0] - first > MAX_GAP_MS or last - stamps[-1] > MAX_GAP_MS or
                any(b - a > MAX_GAP_MS for a, b in zip(stamps, stamps[1:]))):
            sufficient = False
            continue
        readings = [{"t_ms": t, "tilt": bounds["tilts"][t]} for t in stamps]
        gait = estimate_gait_from_readings(readings)
        steps += gait["estimated_steps"]
        gait_seconds += (stamps[-1] - stamps[0]) / 1000
    cadence = round(60 * steps / gait_seconds, 1) if sufficient and gait_seconds else None
    pace = "insufficient_data"
    if cadence is not None:
        pace = "stationary_or_slow" if cadence < 10 else "steady_walk" if cadence < 90 else "brisk_walk"
    return {
        "walk_duration_sec": round(duration, 2) if has_time_span else None,
        "estimated_steps": steps if sufficient else None, "cadence_steps_per_min": cadence,
        "walking_pace": pace, "total_warning_events": len(warnings),
        "dropoff_flags": sum(bool(e.get("dropoff")) or e.get("kind") in ("dropoff", "possible_dropoff") for e in warnings),
        "warnings_by_direction": directions, "closest_obstacle_mm": min(distances) if distances else None,
        "average_warning_distance_mm": round(sum(distances) / len(distances), 1) if distances else None,
    }
