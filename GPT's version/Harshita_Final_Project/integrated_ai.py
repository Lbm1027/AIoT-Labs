"""Host-side command, classification and walk-summary adapters for the wristband."""

import math
import re

from .edge_classifier_and_voice import (
    DEFAULT_TRAINING_EXAMPLES, _euclidean_distance, _features_to_vector,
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


def classify_event(event):
    """Advisory local nearest-prototype label, or None for uncertain/sparse data.

    Each class currently has one hand-authored prototype. The ambiguity checks
    below are starting thresholds in normalized feature space, not accuracy scores.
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
    features = {
        "min_distance_mm": min(distances),
        "avg_distance_mm": sum(distances) / len(distances),
        "distance_spread_mm": max(distances) - min(distances),
        "closing_speed_mm_per_sec": (distances[0] - distances[-1]) * 1000 / (samples[-1][0] - samples[0][0]),
        "avg_tilt_deg": sum(tilts) / len(tilts) if tilts else 0,
    }
    query = _features_to_vector(features)
    if len(tilts) < 2:
        query = query[:-1]  # omit the unobserved tilt feature from every distance
    ranked = []
    for prototype, label in DEFAULT_TRAINING_EXAMPLES:
        if label == "drop_off":
            if len(tilts) < 2 or not (event.get("dropoff") or event.get("kind") == "dropoff"):
                continue
            # The starter drop prototype specified a minimum above its mean.
            # Center its synthetic spread on its mean to obtain a feasible minimum.
            prototype = dict(prototype)
            prototype["min_distance_mm"] = prototype["avg_distance_mm"] - prototype["distance_spread_mm"] / 2
        vector = _features_to_vector(prototype)[:len(query)]
        ranked.append((_euclidean_distance(query, vector), label))
    ranked.sort()
    distance, label = ranked[0]
    if distance > 3.0 or distance >= 0.85 * ranked[1][0]:
        return None
    return "possible_dropoff" if label == "drop_off" else label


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
