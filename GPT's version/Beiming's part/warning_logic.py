"""Part A decision logic. Distances are mm, acceleration is g, elapsed time is ms.

Use a monotonically increasing elapsed time on both hardware and desktop. Each
zone receives a new observation only when its sensor has finished a measurement.
"""

import math


DEFAULTS = {
    "range_mm": 3000, "max_valid_mm": 4000, "near_mm": 500, "mid_mm": 1500,
    "release_margin_mm": 120, "stale_ms": 350, "fault_after_ms": 400,
    "speed_window_ms": 350, "speed_min_ms": 150, "moving_mm_s": 100,
    "rapid_mm_s": 550, "rapid_release_mm_s": 370,
    "motion_axis": 0, "mount_pitch_deg": 0, "tilt_change_deg": 18,
    "guidance_max_pitch_deg": 35,
    "motion_window_ms": 400, "range_jump_mm": 450, "evidence_ms": 650,
    "drop_hold_ms": 1000,
}


def _append_window(items, sample, window_ms):
    # Bound memory independently of the sample rate.
    items.append(sample)
    while items and (sample[0] - items[0][0] > window_ms or len(items) > 32):
        items.pop(0)


def _finite(value):
    return isinstance(value, (int, float)) and -1.0e12 < value < 1.0e12


PATTERN_RANK = {"off": 0, "fault": 30, "once": 20, "slow": 41, "medium": 42,
                "fast": 43, "continuous": 60, "dropoff": 90}


def choose_pattern(local_pattern, local_id, remote_pattern, remote_id):
    """Combine L and a fresh center command on the left motor; ties stay local."""
    if PATTERN_RANK[remote_pattern] > PATTERN_RANK[local_pattern]:
        return remote_pattern, remote_id
    return local_pattern, local_id


class _Zone:
    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg
        self.episode = 0
        self.seen = -1
        self.last = -1
        self.invalid_count = 0
        self.clear()

    def clear(self):
        self.raw = []
        self.medians = []
        self.history = []
        self.distance = None
        self.speed = None
        self.active = False
        self.rapid = False

    def fresh(self, now):
        return (self.distance is not None and self.invalid_count < 3
                and now - self.last <= self.cfg["stale_ms"])

    def update(self, value, now):
        if now <= self.seen:
            return False
        self.seen = now
        if not _finite(value) or not 0 < value <= self.cfg["max_valid_mm"]:
            self.invalid_count += 1
            if self.invalid_count == 3:
                self.clear()
            return False
        if not self.fresh(now):
            self.clear()
        self.last = now
        self.invalid_count = 0
        self.raw.append(int(value))
        if len(self.raw) > 3:
            self.raw.pop(0)
        ordered = sorted(self.raw)
        median = (ordered[0] + ordered[1]) // 2 if len(ordered) == 2 else ordered[len(ordered) // 2]
        self.medians.append(median)
        if len(self.medians) > 3:
            self.medians.pop(0)
        self.distance = sum(self.medians) // len(self.medians)
        _append_window(self.history, (now, self.distance, int(value)), self.cfg["speed_window_ms"])
        first_time, first_distance, _ = self.history[0]
        dt = now - first_time
        self.speed = None
        if len(self.history) >= 3 and dt >= self.cfg["speed_min_ms"]:
            filtered_speed = int((first_distance - self.distance) * 1000 / dt)
            self.speed = self._confirmed_speed(filtered_speed)
        if self.active:
            if self.distance > self.cfg["range_mm"] + self.cfg["release_margin_mm"]:
                self.active = False
        elif self.distance <= self.cfg["range_mm"]:
            self.active = True
            self.episode += 1
        threshold = self.cfg["rapid_release_mm_s"] if self.rapid else self.cfg["rapid_mm_s"]
        self.rapid = self.active and self.speed is not None and self.speed >= threshold
        return True

    def _confirmed_speed(self, filtered_speed):
        # A new object crossing into the beam gives one raw step. The smoother
        # spreads that step over several samples, creating a false approach.
        # Require motion in multiple raw increments even after omitting the
        # largest increment in the proposed direction and its elapsed time.
        sign = 1 if filtered_speed > 0 else -1
        previous_t, _, first_raw = self.history[0]
        previous_raw = first_raw
        biggest = biggest_dt = agreeing = 0
        for t, _, raw in self.history[1:]:
            step = sign * (previous_raw - raw)
            if step > 0:
                agreeing += 1
                if step > biggest:
                    biggest, biggest_dt = step, t - previous_t
            previous_t, previous_raw = t, raw
        dt = previous_t - self.history[0][0] - biggest_dt
        if agreeing < 3 or dt <= 0:
            return 0
        net = sign * (first_raw - previous_raw) - biggest
        supported = max(0, int(net * 1000 / dt))
        return sign * min(abs(filtered_speed), supported)

    def warning(self, now):
        if not self.fresh(now) or not self.active:
            return None
        distance = self.distance
        if distance <= self.cfg["near_mm"]:
            band, rank = "fast", 3
        elif distance <= self.cfg["mid_mm"]:
            band, rank = "medium", 2
        else:
            band, rank = "slow", 1
        if self.rapid:
            kind, pattern, rank = "approaching", "continuous", 60 + rank
        elif self.speed is None:
            # Warn on first sight, without claiming a speed before we measured it.
            kind, pattern, rank = "obstacle", "once", 20 + rank
        elif self.speed >= self.cfg["moving_mm_s"]:
            kind, pattern, rank = "closing", band, 40 + rank
        else:
            kind = "receding" if self.speed <= -self.cfg["moving_mm_s"] else "static"
            pattern, rank = "once", 20 + rank
        return (_event(now, self.name, distance, self.speed, kind, rank),
                pattern, "%s:%d" % (self.name, self.episode))


def _event(now, direction, distance, speed, kind, priority):
    return {"t_ms": now, "dir": direction, "dist_mm": distance,
            "closing_mm_s": speed, "kind": kind, "priority": priority}


def _winner(candidates):
    best = None
    for candidate in candidates:
        if candidate is None:
            continue
        event = candidate[0]
        if best is None or event["priority"] > best[0]["priority"]:
            best = candidate
        elif event["priority"] == best[0]["priority"]:
            distance = event["dist_mm"]
            other = best[0]["dist_mm"]
            if distance is not None and (other is None or distance < other):
                best = candidate
    return best


class Engine:
    """On primary, L is a peer reading and C/R are local. Left tracks only L."""

    def __init__(self, role="primary", settings=None):
        if role not in ("primary", "right", "left"):
            raise ValueError("role must be primary, right or left")
        self.role = "primary" if role == "right" else role
        self.cfg = DEFAULTS.copy()
        if settings:
            self.cfg.update(settings)
        self.zones = {name: _Zone(name, self.cfg) for name in
                      (("L",) if self.role == "left" else ("C", "R", "L"))}
        self.tilt = None
        self.motion_seen = -1
        self.motion_received = -1
        self.motion_last = -1
        self.motion_history = []
        self.tilt_hits = 0
        self.turn_time = None
        self.range_history = []
        self.range_hits = 0
        self.jump_time = None
        self.drop_until = -1

    def set_range_mm(self, value):
        """Set the active alert radius without dropping the existing sensor history."""
        if isinstance(value, bool) or not _finite(value):
            raise ValueError("range_mm must be a finite number")
        applied = max(500, min(3500, int(value)))
        self.cfg["range_mm"] = applied
        return applied

    def update_zone(self, direction, mm, now):
        track = self.zones[direction]
        if now <= track.seen:
            return
        was_fresh = track.fresh(now)
        valid = track.update(mm, now)
        if direction != "C":
            return
        if not valid or not self._motion_fresh(now):
            self.range_hits = 0
            self.range_history = []
            self.jump_time = None
            return
        if not was_fresh:
            self.range_history = []
            self.range_hits = 0
            self.jump_time = None
        # Horizontal projection suppresses apparent range increases caused by
        # pitching the beam. A forward beam still cannot see the ground ahead.
        pitch = self.tilt + self.cfg["mount_pitch_deg"]
        if abs(pitch) > 60:
            self.range_history = []
            self.range_hits = 0
            self.jump_time = None
            return
        projected = int(track.distance * math.cos(math.radians(pitch)))
        _append_window(self.range_history, (now, projected), self.cfg["evidence_ms"])
        # Require a baseline from prior samples and two increases against it.
        baseline = self.range_history[0]
        if (len(self.range_history) >= 4 and now - baseline[0] >= self.cfg["speed_min_ms"]
                and baseline[1] <= self.cfg["range_mm"]
                and projected - baseline[1] >= self.cfg["range_jump_mm"]):
            self.range_hits += 1
            if self.range_hits >= 2:
                self.jump_time = now
        else:
            self.range_hits = 0

    def _motion_fresh(self, now):
        return self.tilt is not None and now - self.motion_last <= self.cfg["stale_ms"]

    def update_motion(self, xyz, now):
        """Use the configured forward axis (0=X, 1=Y, 2=Z) to measure pitch."""
        if now <= self.motion_seen:
            return
        self.motion_seen = now
        if xyz is None or len(xyz) != 3 or not all(_finite(v) for v in xyz):
            self._clear_motion()
            return
        # A moving arm can deliver valid acceleration while pitch is unusable.
        # Only loss of sensor data should produce the IMU fault haptic.
        self.motion_received = now
        length = math.sqrt(sum(v * v for v in xyz))
        if not 0.75 <= length <= 1.25:
            # Dynamic acceleration cannot be interpreted as gravity/attitude.
            self._clear_motion()
            return
        if not self._motion_fresh(now):
            self._clear_motion()
        self.motion_last = now
        forward = xyz[self.cfg["motion_axis"]] / length
        self.tilt = math.degrees(math.asin(max(-1, min(1, forward))))
        _append_window(self.motion_history, (now, self.tilt), self.cfg["motion_window_ms"])
        if len(self.motion_history) < 4:
            return
        origin_time, origin = self.motion_history[0]
        if (now - origin_time >= self.cfg["speed_min_ms"]
                and abs(self.tilt - origin) >= self.cfg["tilt_change_deg"]):
            self.tilt_hits += 1
            if self.tilt_hits >= 2:
                self.turn_time = now
        else:
            self.tilt_hits = 0

    def _clear_motion(self):
        self.tilt = None
        self.motion_history = []
        self.tilt_hits = 0
        self.turn_time = None
        self.jump_time = None
        self.range_history = []
        self.range_hits = 0

    def evaluate(self, now):
        distances, warnings, faults = {}, {}, []
        for zone, track in self.zones.items():
            fresh = track.fresh(now)
            distances[zone] = track.distance if fresh else None
            warnings[zone] = track.warning(now)
            if not fresh and (track.invalid_count >= 3 or now >= self.cfg["fault_after_ms"]):
                faults.append(zone)
                if zone == "L" and self.role == "primary":
                    # A missing remote packet doesn't prove the left sensor failed.
                    warnings[zone] = (_event(now, zone, None, None, "left_unavailable", 10),
                                      "off", None)
                else:
                    warnings[zone] = (_event(now, zone, None, None, "sensor_fault", 30),
                                      "fault", None)
        if self.role == "primary":
            motion_ok = self._motion_fresh(now)
            if (now >= self.cfg["fault_after_ms"] and
                    (self.motion_received < 0 or now - self.motion_received > self.cfg["stale_ms"])):
                faults.append("imu")
            imu_fault = None
            if "imu" in faults:
                imu_fault = (_event(now, "C", None, None, "imu_fault", 30), "fault", None)
            if (motion_ok and distances["C"] is not None and self.zones["C"].invalid_count == 0
                    and self.turn_time is not None and self.jump_time is not None
                    and now - min(self.turn_time, self.jump_time) <= self.cfg["evidence_ms"]):
                self.drop_until = max(self.turn_time, self.jump_time) + self.cfg["drop_hold_ms"]
            drop = now < self.drop_until
            center = warnings["C"]
            if drop:
                center = (_event(now, "C", distances["C"], self.zones["C"].speed,
                                 "possible_dropoff", 90), "dropoff", None)
            left = _winner((center, warnings["L"]))
            right = _winner((center, warnings["R"], imu_fault))
            forward = motion_ok and abs(self.tilt + self.cfg["mount_pitch_deg"]) <= self.cfg["guidance_max_pitch_deg"]
            recommend = (not drop and forward and all(
                distances[z] is not None and self.zones[z].invalid_count == 0
                for z in self.zones) and not self.zones["C"].active
                and distances["C"] > self.cfg["range_mm"] + self.cfg["release_margin_mm"]
                and (self.zones["R"].active or self.zones["L"].active))
        else:
            left, right, center = warnings["L"], None, None
            drop, recommend = False, False
        highest = _winner((right, left))
        nearest = None
        for zone, distance in distances.items():
            if distance is not None and (nearest is None or distance < distances[nearest]):
                nearest = zone
        return {
            "event": highest[0] if highest else None, "distances": distances,
            "nearest_dir": nearest, "dropoff": drop, "faults": faults,
            "recommendation": "walk_center" if recommend else None,
            "tilt": self.tilt if self._motion_fresh(now) else None,
            "haptic_left": left[1] if left else "off",
            "haptic_right": right[1] if right else "off",
            "once_id_left": left[2] if left and left[1] == "once" else None,
            "once_id_right": right[2] if right and right[1] == "once" else None,
            "center_pattern": center[1] if center else "off",
            "center_once_id": center[2] if center and center[1] == "once" else None,
        }
