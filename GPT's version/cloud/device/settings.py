"""User-configurable settings for the wristband, with every value clamped to a safe range.

Part B (cloud/networking) owns this module; Part A (sensing/warning core) READS it each loop.

Design decisions (worth stating in the report):
  * Safety first. The slide-5 requirement is that "the board clamps every argument so the safety
    loop can't be disabled". We therefore (a) clamp numeric inputs instead of rejecting them, and
    report back what was actually applied, and (b) expose SAFETY_FLOOR_MM as a module constant that
    NO command can change. Part A must always warn at full strength inside SAFETY_FLOOR_MM, even in
    quiet mode. "Quiet mode" may only lower intensity of non-critical warnings.
  * Settings are persisted to flash. The board deep-sleeps (RAM is lost on wake), so without
    persistence a user's preference would silently reset on every wake-up.
  * Flash wear: we write only when something changed, and write atomically (tmp file then rename)
    so a power loss mid-write cannot corrupt the settings file.
  * Pure Python, no `machine` import, so it runs unchanged in desktop unit tests.

Assumptions:
  * VL53L1X long-distance mode reaches about 4 m, so RANGE_MAX_MM = 4000.
  * Below 1 m a "range" setting makes no sense (warnings would arrive too late), so RANGE_MIN_MM = 1000.
"""
import json

RANGE_MIN_MM = 1000        # the user cannot shorten the warning range below this
RANGE_MAX_MM = 4000        # sensor limit (VL53L1X long mode)
DEFAULT_RANGE_MM = 3000
SAFETY_FLOOR_MM = 500      # fixed: warnings inside this distance can never be muted or reduced
SIDES = ("left", "center", "right")


class SettingError(ValueError):
    """Raised for values that cannot be interpreted at all (wrong type, NaN, unknown side)."""


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _to_bool(v):
    """Accept the spellings a voice/LLM front end or a person is likely to send."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("on", "true", "yes", "1"):
            return True
        if s in ("off", "false", "no", "0"):
            return False
    raise SettingError("expected on/off (true/false)")


class Settings:
    def __init__(self, path=None):
        self.path = path
        self.range_mm = DEFAULT_RANGE_MM
        self.quiet = False
        self.prefer_side = "center"   # where the user prefers to walk; Part A uses it as a tie-break
        self._dirty = False

    # ---- setters: each returns the value that was actually applied --------------------------
    def set_range_m(self, meters):
        """Set the warning range in meters. Returns (applied_mm, was_clamped)."""
        if isinstance(meters, bool) or not isinstance(meters, (int, float)):
            raise SettingError("range must be a number of meters")
        if meters != meters:                      # NaN: json.loads accepts the token NaN
            raise SettingError("range is not a number")
        # Clamp BEFORE converting so +/-infinity cannot overflow int().
        m = _clamp(meters, RANGE_MIN_MM / 1000.0, RANGE_MAX_MM / 1000.0)
        mm = int(round(m * 1000))
        if mm != self.range_mm:
            self.range_mm = mm
            self._dirty = True
        return mm, (m != meters)

    def set_quiet(self, value):
        q = _to_bool(value)
        if q != self.quiet:
            self.quiet = q
            self._dirty = True
        return q

    def set_prefer_side(self, side):
        if not isinstance(side, str) or side.strip().lower() not in SIDES:
            raise SettingError("side must be one of: left, center, right")
        s = side.strip().lower()
        if s != self.prefer_side:
            self.prefer_side = s
            self._dirty = True
        return s

    # ---- views ------------------------------------------------------------------------------
    def to_dict(self):
        return {"range_mm": self.range_mm, "quiet": self.quiet,
                "prefer_side": self.prefer_side, "safety_floor_mm": SAFETY_FLOOR_MM}

    # ---- persistence ------------------------------------------------------------------------
    def load(self):
        """Load saved settings. A missing or corrupt file silently falls back to defaults."""
        if not self.path:
            return
        try:
            with open(self.path) as f:
                d = json.loads(f.read())
            self.set_range_m(d.get("range_mm", DEFAULT_RANGE_MM) / 1000.0)
            self.set_quiet(d.get("quiet", False))
            self.set_prefer_side(d.get("prefer_side", "center"))
        except Exception:
            # Never let a bad file stop the warning system from booting.
            self.range_mm, self.quiet, self.prefer_side = DEFAULT_RANGE_MM, False, "center"
        self._dirty = False

    def save_if_dirty(self):
        """Write to flash only when something changed. Returns True if a write happened."""
        if not self.path or not self._dirty:
            return False
        import os
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            f.write(json.dumps({"range_mm": self.range_mm, "quiet": self.quiet,
                                "prefer_side": self.prefer_side}))
        try:
            os.remove(self.path)          # needed where rename will not overwrite (e.g. Windows)
        except OSError:
            pass
        os.rename(tmp, self.path)
        self._dirty = False
        return True
