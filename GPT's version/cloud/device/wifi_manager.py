"""Non-blocking Wi-Fi (re)connection for the ESP32 (MicroPython only: imports `network`).

Design decisions:
  * service() is a small state machine called once per main-loop iteration. It never sleeps in a
    retry loop, so the warning loop is never held up while the network is down.
  * Retries are spaced out (retry_ms) to save battery.
  * Lab experience: after repeated connect() attempts the ESP32 can get stuck with
    "Wifi Internal Error: sta is connecting". The documented fix is to power-cycle the radio
    (active(False)/active(True)), so we do exactly that after RESET_AFTER failed attempts.
  * channel(): ESP-NOW (the link between the two arm boards) must use the same radio channel as the
    access point while the Wi-Fi station is in use. Exposed here so whoever owns ESP-NOW can read it.
  * Credentials live in secrets.py (git-ignored), never in source files.
"""
import network
import utime

from timeutil import now_ms, ms_diff, ms_add

CONNECT_TIMEOUT_MS = 10000
RESET_AFTER = 3


class WifiManager:
    def __init__(self, ssid, password, retry_ms=15000, coexist_espnow=False):
        self._ssid, self._password, self._retry_ms = ssid, password, retry_ms
        self._coexist = coexist_espnow
        self._wlan = network.WLAN(network.WLAN.IF_STA)
        self._wlan.active(True)
        if self._coexist:
            self._wlan.config(pm=self._wlan.PM_NONE)
        self._attempt_started = None
        self._next_try = now_ms()
        self._failed_attempts = 0

    @property
    def connected(self):
        return self._wlan.isconnected()

    @property
    def ip(self):
        return self._wlan.ifconfig()[0] if self.connected else None

    def channel(self):
        try:
            return self._wlan.config("channel")
        except Exception:
            return None

    def service(self):
        """Advance the state machine. Returns True when connected."""
        if self._wlan.isconnected():
            self._attempt_started, self._failed_attempts = None, 0
            return True
        now = now_ms()
        if self._attempt_started is not None:
            if ms_diff(now, self._attempt_started) < CONNECT_TIMEOUT_MS:
                return False                         # still waiting for this attempt
            self._attempt_started = None             # attempt timed out
            self._failed_attempts += 1
            self._next_try = ms_add(now, self._retry_ms)
        if ms_diff(now, self._next_try) < 0:
            return False
        if self._failed_attempts >= RESET_AFTER:     # radio is probably wedged: power-cycle it
            if self._coexist:
                # Keep the station interface alive for ESP-NOW.
                self._wlan.disconnect()
                self._next_try = ms_add(now, self._retry_ms)
                self._failed_attempts = 0
                return False
            else:
                self._wlan.active(False)
                utime.sleep_ms(100)                 # legacy standalone demo
                self._wlan.active(True)
            self._failed_attempts = 0
        try:
            self._wlan.connect(self._ssid, self._password)
        except OSError:
            self._next_try = ms_add(now, self._retry_ms)
            self._failed_attempts += 1
            return False
        self._attempt_started = now
        return False
