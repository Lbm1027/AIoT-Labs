"""Desktop replay of the same warning engine used by both ESP32 boards."""

import argparse
import json
import math
import sys

import board_config
from warning_logic import Engine


def demo():
    """50 ms samples: clear, stationary left, closing right, posture + range, lost C."""
    for t in range(0, 10000, 50):
        row = {"t_ms": t, "L_mm": 3650, "C_mm": 3800, "R_mm": 3750, "tilt": 0}
        if 450 <= t < 3500:
            row["L_mm"] = 850
        if 1100 <= t < 3100:
            row["R_mm"] = int(2900 - (t - 1100) * 1.05)
        if 4000 <= t < 5150:
            row["C_mm"] = 1100
        if t >= 5150:
            row["C_mm"] = 3000
        if 5150 <= t < 7000:
            row["tilt"] = 25
        if 8000 <= t < 9150:
            del row["C_mm"]  # Simulate a sensor that stops producing samples.
        yield row


def json_lines(stream):
    for line_number, text in enumerate(stream, 1):
        if text.strip():
            try:
                row = json.loads(text)
            except ValueError as err:
                raise ValueError("line %d: %s" % (line_number, err)) from err
            if not isinstance(row, dict):
                raise ValueError("line %d: expected a JSON object" % line_number)
            yield row


def apply_row(engine, row, now):
    if "accel_g" in row:
        xyz = row["accel_g"]
        if xyz is not None and (not isinstance(xyz, list) or len(xyz) != 3):
            raise ValueError("accel_g must be [x, y, z] in g, or null")
        engine.update_motion(xyz, now)
    elif "tilt" in row:
        pitch = row["tilt"]
        if pitch is None:
            engine.update_motion(None, now)
        else:
            if (isinstance(pitch, bool) or not isinstance(pitch, (float, int))
                    or not math.isfinite(pitch) or not -90 <= pitch <= 90):
                raise ValueError("tilt must be pitch in degrees from -90 to 90, or null")
            # A pitch-only log cannot reproduce transient acceleration magnitude.
            theta = math.radians(pitch)
            axis = engine.cfg["motion_axis"]
            xyz = [0.0, 0.0, 0.0]
            xyz[axis] = math.sin(theta)
            xyz[(axis + 2) % 3] = math.cos(theta)
            engine.update_motion(xyz, now)
    for zone in engine.zones:
        field = zone + "_mm"
        if row.get(field) is not None:
            age = row.get("L_age_ms", 0) if zone == "L" else 0
            if type(age) is not int or age < 0:
                raise ValueError("L_age_ms must be a nonnegative integer")
            engine.update_zone(zone, row[field], max(0, now - age))


def transitions(rows, role):
    engine = Engine(role, board_config.engine_options())
    engine.set_range_mm(board_config.FAR_RANGE_MM)
    first = None
    previous_t = None
    previous_state = None
    # Remember each arm's latest one-shot per source, including across preemption.
    once_seen = {"left": {}, "right": {}}
    for index, row in enumerate(rows, 1):
        t = row.get("t_ms")
        if type(t) is not int or t < 0 or (previous_t is not None and t <= previous_t):
            raise ValueError("record %d: t_ms must be a strictly increasing nonnegative integer" % index)
        if first is None:
            first = t
        previous_t = t
        now = t - first
        try:
            apply_row(engine, row, now)
        except ValueError as err:
            raise ValueError("record %d: %s" % (index, err)) from err
        status = engine.evaluate(now)
        event = status["event"]
        once = {}
        for arm in once_seen:
            key = status["once_id_" + arm]
            if key:
                source = key.split(":", 1)[0]
                if once_seen[arm].get(source) != key:
                    once_seen[arm][source] = key
                    once[arm] = key
        state = (event and (event["kind"], event["dir"], event["priority"]),
                 status["nearest_dir"], status["recommendation"], status["dropoff"],
                 tuple(status["faults"]), status["haptic_left"], status["haptic_right"])
        if state != previous_state or once:
            yield {
                "t_ms": now, "event": event, "nearest_dir": status["nearest_dir"],
                "recommendation": status["recommendation"], "dropoff": status["dropoff"],
                "faults": status["faults"], "haptic_left": status["haptic_left"],
                "haptic_right": status["haptic_right"], "new_once": once,
            }
        previous_state = state
    if first is None:
        raise ValueError("trace has no readings")


def main():
    parser = argparse.ArgumentParser(
        description="Replay distance and orientation readings. Prints JSON state changes; "
                    "new_once lists each newly selected one-shot by arm and zone episode.",
        epilog='Example row: {"t_ms":50,"L_mm":800,"C_mm":3400,"R_mm":3200,"tilt":0}. '
               'Use accel_g:[x,y,z] instead of tilt when raw g is available. For ranges, '
               'null or a missing field means no new reading; 0 means invalid. Timestamps '
               'are monotonic milliseconds, normalized to the first row.')
    parser.add_argument("trace", nargs="?", help="JSONL file, or '-' for stdin; default runs a synthetic demo")
    parser.add_argument("--role", choices=("primary", "left"), default="primary")
    args = parser.parse_args()
    stream = None
    try:
        if args.trace is None:
            rows = demo()
        else:
            stream = sys.stdin if args.trace == "-" else open(args.trace, encoding="utf-8-sig")
            rows = json_lines(stream)
        for row in transitions(rows, args.role):
            print(json.dumps(row, separators=(",", ":")))
    except (OSError, ValueError) as err:
        parser.exit(2, "%s\n" % err)
    finally:
        if stream is not None and stream is not sys.stdin:
            stream.close()


if __name__ == "__main__":
    main()
