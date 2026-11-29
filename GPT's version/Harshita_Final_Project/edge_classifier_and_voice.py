import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple



# 1. FEATURE EXTRACTION (Turns raw sensor windows into clear numbers)


def extract_window_features(sensor_readings: List[Dict[str, float]]) -> Dict[str, float]:
    """
    Takes a recent list of sensor readings like:
      {"t_ms": 1000, "L_mm": 1200, "C_mm": 850, "R_mm": 1400, "tilt": 2.0}
    and computes simple summary numbers for classification.
    """
    if not sensor_readings:
        return {
            "min_distance_mm": 9999.0,
            "avg_distance_mm": 9999.0,
            "distance_spread_mm": 0.0,
            "closing_speed_mm_per_sec": 0.0,
            "avg_tilt_deg": 0.0,
        }

    # Look at the closest distance seen across Left, Center, and Right at each timestamp
    closest_per_reading = [
        min(r["L_mm"], r["C_mm"], r["R_mm"]) for r in sensor_readings
    ]
    min_dist = min(closest_per_reading)
    max_dist = max(closest_per_reading)
    avg_dist = sum(closest_per_reading) / len(closest_per_reading)
    spread = max_dist - min_dist

    # Estimate how fast distance is shrinking (positive = moving closer)
    first = sensor_readings[0]
    last = sensor_readings[-1]
    time_diff_sec = max((last["t_ms"] - first["t_ms"]) / 1000.0, 0.001)
    first_closest = min(first["L_mm"], first["C_mm"], first["R_mm"])
    last_closest = min(last["L_mm"], last["C_mm"], last["R_mm"])
    closing_speed = (first_closest - last_closest) / time_diff_sec

    avg_tilt = sum(r.get("tilt", 0.0) for r in sensor_readings) / len(sensor_readings)

    return {
        "min_distance_mm": round(min_dist, 2),
        "avg_distance_mm": round(avg_dist, 2),
        "distance_spread_mm": round(spread, 2),
        "closing_speed_mm_per_sec": round(closing_speed, 2),
        "avg_tilt_deg": round(avg_tilt, 2),
    }


def _features_to_vector(features: Dict[str, float]) -> List[float]:
    """Converts feature dictionary into a scaled numeric list for kNN distance."""
    return [
        features["min_distance_mm"] / 500.0,
        features["avg_distance_mm"] / 500.0,
        features["distance_spread_mm"] / 300.0,
        features["closing_speed_mm_per_sec"] / 250.0,
        features["avg_tilt_deg"] / 15.0,
    ]


def _euclidean_distance(vec_a: List[float], vec_b: List[float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(vec_a, vec_b)))


# 2. EDGE kNN CLASSIFIER + AMBIGUITY CHECK FOR GEMINI ESCALATION

# Starter training examples: (feature_dict, label)
# Labels match your proposal: "obstacle", "wall", "drop_off", "noise"
DEFAULT_TRAINING_EXAMPLES: List[Tuple[Dict[str, float], str]] = [
    # Moving/localized object in front or to the side
    (
        {
            "min_distance_mm": 650.0,
            "avg_distance_mm": 900.0,
            "distance_spread_mm": 450.0,
            "closing_speed_mm_per_sec": 350.0,
            "avg_tilt_deg": 1.0,
        },
        "obstacle",
    ),
    # Flat/steady nearby surface across time
    (
        {
            "min_distance_mm": 1100.0,
            "avg_distance_mm": 1150.0,
            "distance_spread_mm": 80.0,
            "closing_speed_mm_per_sec": 10.0,
            "avg_tilt_deg": 0.5,
        },
        "wall",
    ),
    # Sudden jump to far distance / ground drop-off after tilt check
    (
        {
            "min_distance_mm": 2400.0,
            "avg_distance_mm": 2200.0,
            "distance_spread_mm": 900.0,
            "closing_speed_mm_per_sec": -400.0,
            "avg_tilt_deg": 12.0,
        },
        "drop_off",
    ),
    # Single-point erratic jump with no clear trend
    (
        {
            "min_distance_mm": 300.0,
            "avg_distance_mm": 1600.0,
            "distance_spread_mm": 1500.0,
            "closing_speed_mm_per_sec": 5.0,
            "avg_tilt_deg": 1.0,
        },
        "noise",
    ),
]


class EdgeKNNClassifier:
    """
    Lightweight k-Nearest Neighbors classifier that runs locally on-device/desktop.
    Calculates confidence from neighbor votes and flags ambiguous windows.
    """

    def __init__(
        self,
        k: int = 3,
        ambiguity_confidence_threshold: float = 0.67,
        training_data: Optional[List[Tuple[Dict[str, float], str]]] = None,
    ):
        self.k = k
        self.ambiguity_confidence_threshold = ambiguity_confidence_threshold
        examples = training_data if training_data is not None else DEFAULT_TRAINING_EXAMPLES
        self.labeled_vectors: List[Tuple[List[float], str]] = [
            (_features_to_vector(feat), label) for feat, label in examples
        ]

    def add_training_example(self, features: Dict[str, float], label: str) -> None:
        """Adds a verified example so the classifier improves with real test data."""
        self.labeled_vectors.append((_features_to_vector(features), label))

    def classify_window(self, sensor_readings: List[Dict[str, float]]) -> Dict[str, Any]:
        """
        Classifies the last N sensor readings.
        Returns:
          {
            "label": "obstacle" | "wall" | "drop_off" | "noise",
            "confidence": 0.0 to 1.0,
            "is_ambiguous": True/False,
            "features": {...}
          }
        """
        features = extract_window_features(sensor_readings)
        query_vec = _features_to_vector(features)

        # Sort all saved examples by similarity (smallest distance = closest match)
        ranked = sorted(
            self.labeled_vectors,
            key=lambda item: _euclidean_distance(query_vec, item[0]),
        )
        nearest_k = ranked[: min(self.k, len(ranked))]

        votes: Dict[str, int] = {}
        for _, label in nearest_k:
            votes[label] = votes.get(label, 0) + 1

        best_label = max(votes, key=lambda lbl: votes[lbl])
        confidence = votes[best_label] / max(len(nearest_k), 1)
        is_ambiguous = confidence < self.ambiguity_confidence_threshold

        return {
            "label": best_label,
            "confidence": round(confidence, 2),
            "is_ambiguous": is_ambiguous,
            "features": features,
        }


def escalate_ambiguous_window_to_gemini(
    sensor_readings: List[Dict[str, float]],
    knn_result: Dict[str, Any],
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Only called when `knn_result["is_ambiguous"]` is True.
    Uses Gemini if GEMINI_API_KEY is set; otherwise returns a safe local fallback
    so offline/no-key tests still run cleanly.
    """
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        return {
            "label": knn_result["label"],
            "source": "local_fallback_no_api_key",
            "reason": "GEMINI_API_KEY not set; kept local kNN label.",
        }

    try:
        from google import genai  # type: ignore

        client = genai.Client(api_key=key)
        prompt = (
            "You are assisting a wearable obstacle-awareness system.\n"
            "Classify this sensor window into strictly one label: "
            "obstacle, wall, drop_off, or noise.\n"
            f"Local kNN guess: {json.dumps(knn_result)}\n"
            f"Recent readings (last {len(sensor_readings)}): {json.dumps(sensor_readings[-10:])}\n"
            'Respond ONLY with JSON: {"label": "...", "reason": "short explanation"}'
        )
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = (response.text or "").strip()
        # Strip optional ```json fences if present
        if text.startswith("```"):
            text = text.strip("`").replace("json", "", 1).strip()
        parsed = json.loads(text)
        valid_labels = {"obstacle", "wall", "drop_off", "noise"}
        chosen_label = parsed.get("label", knn_result["label"])
        if chosen_label not in valid_labels:
            chosen_label = knn_result["label"]

        return {
            "label": chosen_label,
            "source": "gemini",
            "reason": parsed.get("reason", "Escalated ambiguous window."),
        }
    except Exception as exc:
        return {
            "label": knn_result["label"],
            "source": "gemini_error_fallback",
            "reason": f"Fell back to local kNN due to error: {exc}",
        }


 
# 3. VOICE COMMAND PARSING + SAFE ARGUMENT CLAMPING

# Safe boundaries so voice/LLM commands can never turn off safety alerts
SAFE_LIMITS = {
    "min_range_mm": 300,
    "max_range_mm": 4000,
    "allowed_sides": {"left", "center", "right", "auto"},
}


def clamp_command_args(command_name: str, args: List[Any]) -> Dict[str, Any]:
    """
    Validates and clamps command arguments to safe ranges.
    Output matches your B -> A command format: {"name": ..., "args": [...]}.
    """
    if command_name == "set_range":
        raw_mm = args[0] if args else 1500
        try:
            value_mm = int(float(raw_mm))
        except (TypeError, ValueError):
            value_mm = 1500
        clamped_mm = max(
            SAFE_LIMITS["min_range_mm"],
            min(SAFE_LIMITS["max_range_mm"], value_mm),
        )
        return {"name": "set_range", "args": [clamped_mm]}

    if command_name == "quiet_mode":
        # Even if user asks to disable warnings completely, quiet mode only
        # lowers volume/non-critical chatter—it never disables critical proximity alerts.
        raw_enabled = args[0] if args else False
        if isinstance(raw_enabled, str):
            enabled = raw_enabled.strip().lower() in {"1", "true", "yes", "on"}
        else:
            enabled = bool(raw_enabled)
        return {"name": "quiet_mode", "args": [enabled, "keep_critical_alerts_active"]}

    if command_name == "prefer_side":
        raw_side = str(args[0]).strip().lower() if args else "auto"
        side = raw_side if raw_side in SAFE_LIMITS["allowed_sides"] else "auto"
        return {"name": "prefer_side", "args": [side]}

    if command_name == "get_status":
        return {"name": "get_status", "args": []}

    # Unknown commands default safely to status check
    return {"name": "get_status", "args": []}


def parse_spoken_command_to_json(spoken_text: str) -> Dict[str, Any]:
    """
    Simple rule-based parser for offline/testing use that converts spoken text
    into a clamped {"name": ..., "args": [...]} command.
    (Can be paired with Whisper + LLM output in Part B/C.)
    """
    text = spoken_text.lower().strip()

    if "range" in text or "meter" in text or "mm" in text or "distance" in text:
        # Extract any number mentioned
        digits = "".join(ch if (ch.isdigit() or ch == ".") else " " for ch in text)
        numbers = [float(tok) for tok in digits.split() if tok]
        if numbers:
            num = numbers[0]
            # If someone says "2 meters" or "2.5", convert meters to mm
            range_mm = int(num * 1000) if num <= 10 else int(num)
            return clamp_command_args("set_range", [range_mm])
        return clamp_command_args("set_range", [1500])

    if "quiet" in text or "silent" in text or "turn off alerts" in text:
        off_requested = "off" in text or "disable" in text or "stop" in text
        # Note: even "turn off alerts" is clamped so critical safety stays active
        return clamp_command_args("quiet_mode", [not off_requested])

    if "left" in text:
        return clamp_command_args("prefer_side", ["left"])
    if "right" in text:
        return clamp_command_args("prefer_side", ["right"])
    if "center" in text or "middle" in text:
        return clamp_command_args("prefer_side", ["center"])

    return clamp_command_args("get_status", [])


if __name__ == "__main__":
    sample_window = [
        {"t_ms": 0, "L_mm": 1800, "C_mm": 1400, "R_mm": 1900, "tilt": 1.0},
        {"t_ms": 100, "L_mm": 1750, "C_mm": 1150, "R_mm": 1850, "tilt": 1.2},
        {"t_ms": 200, "L_mm": 1700, "C_mm": 900, "R_mm": 1800, "tilt": 0.8},
        {"t_ms": 300, "L_mm": 1650, "C_mm": 680, "R_mm": 1750, "tilt": 1.1},
    ]

    classifier = EdgeKNNClassifier(k=3)
    result = classifier.classify_window(sample_window)
    print("kNN Result:", result)

    if result["is_ambiguous"]:
        escalation = escalate_ambiguous_window_to_gemini(sample_window, result)
        print("Escalated Result:", escalation)

    print("Voice -> Command:", parse_spoken_command_to_json("set range to 10 meters"))
    print("Voice -> Command:", parse_spoken_command_to_json("turn off all alerts"))