from typing import Any, Dict, List


def estimate_gait_from_readings(sensor_readings: List[Dict[str, float]]) -> Dict[str, Any]:
    """
    Estimates basic walking pace and stride/step cadence from logged readings.
    Looks for rhythmic tilt/distance waves as the person walks.
    """
    if len(sensor_readings) < 2:
        return {
            "duration_sec": 0.0,
            "estimated_steps": 0,
            "cadence_steps_per_min": 0.0,
            "walking_pace": "stationary",
        }

    start_ms = sensor_readings[0]["t_ms"]
    end_ms = sensor_readings[-1]["t_ms"]
    duration_sec = max((end_ms - start_ms) / 1000.0, 0.001)

    # Count zero-crossings / directional reversals in wrist tilt as a simple step proxy
    tilts = [r.get("tilt", 0.0) for r in sensor_readings]
    reversals = 0
    for i in range(1, len(tilts) - 1):
        prev_diff = tilts[i] - tilts[i - 1]
        next_diff = tilts[i + 1] - tilts[i]
        if prev_diff * next_diff < 0:
            reversals += 1

    # Roughly two arm swing reversals correspond to one step
    estimated_steps = max(0, reversals // 2)
    cadence_spm = (estimated_steps / duration_sec) * 60.0

    if cadence_spm < 10:
        pace = "stationary_or_slow"
    elif cadence_spm < 90:
        pace = "steady_walk"
    else:
        pace = "brisk_walk"

    return {
        "duration_sec": round(duration_sec, 2),
        "estimated_steps": estimated_steps,
        "cadence_steps_per_min": round(cadence_spm, 1),
        "walking_pace": pace,
    }


def build_walk_summary(
    telemetry_events: List[Dict[str, Any]],
    sensor_readings: List[Dict[str, float]],
) -> Dict[str, Any]:
    """
    Creates a human-friendly walk summary from logged telemetry events:
      {"device": ..., "t": ..., "dist": ..., "dir": ..., "dropoff": ..., "battery": ...}
    and raw sensor readings.
    """
    gait = estimate_gait_from_readings(sensor_readings)

    total_events = len(telemetry_events)
    dropoff_count = sum(1 for ev in telemetry_events if ev.get("dropoff"))

    direction_counts: Dict[str, int] = {"L": 0, "C": 0, "R": 0}
    distances_mm: List[float] = []

    for ev in telemetry_events:
        d = str(ev.get("dir", "")).upper()
        if d in direction_counts:
            direction_counts[d] += 1
        if "dist" in ev and ev["dist"] is not None:
            distances_mm.append(float(ev["dist"]))

    closest_encounter_mm = min(distances_mm) if distances_mm else None
    avg_alert_distance_mm = (
        round(sum(distances_mm) / len(distances_mm), 1) if distances_mm else None
    )

    return {
        "walk_duration_sec": gait["duration_sec"],
        "estimated_steps": gait["estimated_steps"],
        "cadence_steps_per_min": gait["cadence_steps_per_min"],
        "walking_pace": gait["walking_pace"],
        "total_warning_events": total_events,
        "dropoff_flags": dropoff_count,
        "warnings_by_direction": direction_counts,
        "closest_obstacle_mm": closest_encounter_mm,
        "average_warning_distance_mm": avg_alert_distance_mm,
    }


if __name__ == "__main__":
    sample_readings = [
        {"t_ms": 0, "L_mm": 1500, "C_mm": 1600, "R_mm": 1550, "tilt": 2.0},
        {"t_ms": 250, "L_mm": 1480, "C_mm": 1500, "R_mm": 1520, "tilt": -3.5},
        {"t_ms": 500, "L_mm": 1450, "C_mm": 1350, "R_mm": 1490, "tilt": 3.0},
        {"t_ms": 750, "L_mm": 1420, "C_mm": 1100, "R_mm": 1460, "tilt": -2.8},
        {"t_ms": 1000, "L_mm": 1400, "C_mm": 850, "R_mm": 1430, "tilt": 2.5},
    ]

    sample_telemetry = [
        {"device": "right_arm_primary", "t": 750, "dist": 1100, "dir": "C", "dropoff": False, "battery": 88},
        {"device": "right_arm_primary", "t": 1000, "dist": 850, "dir": "C", "dropoff": False, "battery": 88},
    ]

    print("Walk Summary:", build_walk_summary(sample_telemetry, sample_readings))