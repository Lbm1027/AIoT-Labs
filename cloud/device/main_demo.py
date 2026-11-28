"""Integration example for the ESP32 (primary / right-arm board). NOT the final firmware.

It shows the CONTRACT between the three parts. Part A replaces `read_nearest()` and the haptic
placeholder with the real sensing/warning code; Part C can call `uplink.enqueue()` with a `label`.

Upload to the board (flat, in the root directory): timeutil.py settings.py command_server.py
uplink.py http_transport.py wifi_manager.py secrets.py  and this file as main.py.

Rules this loop follows (these are the design requirements for Part B):
  1. The warning path (sensing -> haptics) runs first and never waits on the network.
  2. Everything network-related is polled with non-blocking calls: wifi.service(), server.poll(),
     uplink.service(idle=...).
  3. Uploads happen only when the user is NOT in a close-approach situation (idle=True).
"""
import utime

import secrets
from settings import Settings, SAFETY_FLOOR_MM
from command_server import CommandServer
from uplink import Uplink
from http_transport import make_post
from wifi_manager import WifiManager

SAMPLE_PERIOD_MS = 50          # 20 Hz; Part A owns the real timer-driven sampling

settings = Settings("settings.json")
settings.load()                # survives deep sleep / reboot
wifi = WifiManager(secrets.WIFI_SSID, secrets.WIFI_PASSWORD)
uplink = Uplink(make_post(secrets.SERVER_URL + "/telemetry", secrets.API_KEY),
                device_id=secrets.DEVICE_ID)


def status():
    """Extra fields for the get_status command. Part A can add sensor_ok, battery, etc."""
    return {"wifi_connected": wifi.connected, "wifi_ip": wifi.ip, "wifi_channel": wifi.channel(),
            "uplink": uplink.stats, "queue_len": len(uplink)}


server = CommandServer(settings, secrets.COMMAND_TOKEN, status_provider=status)


def read_nearest():
    """PLACEHOLDER for Part A: return (distance_mm, 'L'|'C'|'R') of the nearest obstacle."""
    return 4000, "C"


while True:
    t0 = utime.ticks_ms()

    # ---- Part A: warning path (must come first, must never block) ----
    dist_mm, direction = read_nearest()
    in_danger = dist_mm <= settings.range_mm
    # ... Part A: filter, pick haptic pattern. Use settings.quiet to soften NON-critical buzzes,
    #     but ALWAYS full strength when dist_mm <= SAFETY_FLOOR_MM.
    if in_danger:
        uplink.enqueue({"t_ms": utime.ticks_ms(), "dist_mm": dist_mm, "dir": direction,
                        "dropoff": False, "battery": 100, "kind": "approach"})

    # ---- Part B: network work, all non-blocking ----
    connected = wifi.service()
    if connected and not server.started:
        server.start()                       # bind only after the interface has an IP
    if connected:
        server.poll()                        # at most one short command per iteration
        uplink.service(idle=dist_mm > SAFETY_FLOOR_MM * 3)

    # keep a steady loop period
    wait = SAMPLE_PERIOD_MS - utime.ticks_diff(utime.ticks_ms(), t0)
    if wait > 0:
        utime.sleep_ms(wait)

# Before deep sleep (Part A): uplink.flush(2000) tries to send what is queued, because the RAM
# queue is lost when the ESP32 deep-sleeps.
