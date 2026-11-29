"""Millisecond clock helpers that behave the same on MicroPython and on desktop CPython.

Design decision: MicroPython's time.ticks_ms() wraps around (about every 12 days on ESP32), so
timestamps must never be compared with plain "<" or "-". ticks_diff()/ticks_add() handle the wrap.
On CPython (used for unit tests and the simulators) we fall back to time.monotonic().
"""
import time

try:
    _ticks_ms = time.ticks_ms
    _ticks_diff = time.ticks_diff
    _ticks_add = time.ticks_add

    def now_ms():
        return _ticks_ms()

    def ms_diff(a, b):
        """a - b in milliseconds, correct across tick wrap-around."""
        return _ticks_diff(a, b)

    def ms_add(a, b):
        """a + b in milliseconds, wrapped into the valid tick range."""
        return _ticks_add(a, b)

except AttributeError:  # desktop CPython

    def now_ms():
        return int(time.monotonic() * 1000)

    def ms_diff(a, b):
        return a - b

    def ms_add(a, b):
        return a + b
