# Obstacle Warning Wristbands — Part A (Sensing and Haptic Warnings)

Two Feather HUZZAH32 boards running MicroPython 1.26 use three forward-facing VL53L1X distance sensors to detect obstacles to the left, center, and right of the wearer. Each arm drives its own vibration motor. A stationary obstacle triggers one short buzz. A sustained approach produces pulses or continuous vibration, depending on how quickly the distance closes.

[Chinese README](README.zh-CN.md)

| Board | What it does |
| --- | --- |
| Left arm, `ROLE = "left"` | Reads the left sensor, warns the wearer locally, and sends fresh left readings to the right arm over ESP-NOW. It keeps warning if the right board goes offline. |
| Right arm, `ROLE = "primary"` | Reads the center and right sensors and the ADXL345 accelerometer, combines available readings, and drives the right motor and OLED. For a center warning, it also sends a vibration request to the left arm. |

## Run the demo on a computer

Open a terminal in this directory. The replay and tests use only the Python standard library.

```powershell
python replay.py
python -m unittest discover -s tests -v
```

In the default replay, the left target enters the warning range at 500 ms. The first `new_once` entry marks the single buzz. The same target is still present at 600 ms, and `new_once` is empty. At 1300 ms, a target approaching on the right triggers continuous vibration. The replay also includes a possible drop-off and a center sensor that stops returning data.

All 33 desktop tests pass with simulated readings and peripherals. Physical detection range, vibration strength, wireless performance, and motion wake still require bench testing on the assembled boards.

## Files

Copy these **seven Python files** to the root of **each** board. Pressing Reset runs `main.py`, which calls `part_a.start()`. That function starts the sampling loop and uses the other modules as needed.

| Board file | Purpose |
| --- | --- |
| [main.py](main.py) | Starts Part A on boot. |
| [part_a.py](part_a.py) | Runs sampling, decisions, buttons, display updates, the watchdog, and sleep. |
| [board_config.py](board_config.py) | Defines the board role, GPIO assignments, radio settings, and motor voltage limit. |
| [ranging.py](ranging.py) | Starts the VL53L1X sensors, assigns their addresses, and reads distances in millimeters. |
| [warning_logic.py](warning_logic.py) | Filters readings, estimates closing speed, ranks warnings, and selects a vibration pattern. |
| [actuators.py](actuators.py) | Drives the DRV2605L motor controller and SSD1306 OLED and reads the ADXL345 over SPI. |
| [arm_link.py](arm_link.py) | Exchanges left-side measurements and center vibration requests over ESP-NOW. |

Keep [replay.py](replay.py) and the [tests](tests/) directory on the computer.

## Configure and upload each board

1. Open `board_config.py`. Set `ROLE` to `"left"` or `"primary"` for the board connected by USB. Fill in the corresponding `LEFT` or `PRIMARY` pin table with the GPIO numbers from the final wiring. The template leaves every GPIO unassigned.
2. Fill in `SDA` and `SCL` for each board's I²C bus. On the primary, assign separate output pins to `XSHUT_RIGHT` and `XSHUT_CENTER`. At each boot the driver holds both sensors in reset, releases the right sensor and assigns it address `0x30`, then releases the center sensor at `0x29`. The single left sensor can use `0x29` on its own board.
3. For the primary accelerometer, fill in `SPI_SCK`, `SPI_MOSI`, `SPI_MISO`, and `ADXL_CS`. Set `MOTION_FORWARD_AXIS` to the axis pointing forward when worn and `MOUNT_PITCH_DEG` to the measured mounting offset. Each arm's ERM motor connects to its DRV2605L outputs. Set `HAPTIC_MAX_MV` at or below the motor's continuous rated voltage. The default is 2000 mV. The primary OLED defaults to 128 × 32 at `0x3C`.
4. If you plan to pair the arms, record both station MAC addresses before uploading, as described below. Close any serial monitor using the port. Uploading replaces the board's existing `main.py`. To save an earlier lab entry point first, run `mpremote connect COM3 fs cp :main.py old_main_left.py` for the left board and use `old_main_primary.py` for the right. From this directory, upload the seven files using the connected board's port.

```powershell
mpremote connect COM3 fs cp board_config.py warning_logic.py ranging.py actuators.py arm_link.py part_a.py main.py :
```

5. To see startup messages, open `python -m serial.tools.miniterm COM3 115200`, then press Reset on the board. Exit miniterm with `Ctrl+]` before uploading to the other arm. Change `ROLE` to match the second board and repeat. For single-arm tests, leave both peer MAC settings at `None`.

### Pair the arms

At each board's MicroPython prompt, read its Wi-Fi station MAC address. You can do this before uploading the application.

```python
import binascii, network
sta = network.WLAN(network.WLAN.IF_STA)
sta.active(True)
print(binascii.hexlify(sta.config("mac"), ":").decode())
```

Set `LEFT_PEER_MAC` to the **right board's MAC** and `PRIMARY_PEER_MAC` to the **left board's MAC**. Use the same `ESPNOW_CHANNEL` on both arms, upload the updated configuration to each board with its own role selected, and press Reset. If Part B later connects the primary to Wi-Fi, match the left arm's channel to that access point. [MicroPython ESP-NOW guide](https://docs.micropython.org/en/v1.26.0/library/espnow.html)

## Check the warning behavior

The timer targets one sample every 50 ms (20 Hz). The firmware applies a three-sample median, then averages the last three medians. Positive closing speed means the relative distance is shrinking. The nearest obstacle and the highest-priority warning are tracked separately, so a fast approach on one side can take priority over a closer stationary object.

| Bench test | Expected behavior with default settings |
| --- | --- |
| Place a box on one side, hold it still, remove it, then reintroduce it. | One short buzz on that arm per encounter. |
| Move a target steadily toward the sensor. | From roughly 100 mm/s closing speed, pulses repeat every 1000, 400, or 150 ms as distance crosses 1.5 m and 0.5 m. Sustained closing at roughly 550 mm/s triggers continuous vibration. |
| Place a target directly ahead with both arms paired. Then power down the primary and present a target on the left. | A center warning can reach both arms. The left arm still responds independently after the primary goes offline. |
| Place a target to one side with a distant center target, valid readings in all three directions, and the board level. | The OLED can show `Walk center` when the center clears the warning range and its release margin. |
| On a bench, reveal a farther center target while changing wrist pitch. Repeat each action on its own. | A sustained increase in tilt-corrected center distance and an abrupt pitch change within the same short window can trigger `possible_dropoff`. All three sensors point forward, so a real step can remain outside their beams. |
| Interrupt a local sensor's readings. | A persistent sensor fault produces a repeating three-buzz pattern when it has priority. A missing motor driver appears as `MOTOR FAULT` on the OLED or serial output. |

The optional range button switches that arm between 1.5 m and 3 m. The quiet button reduces routine vibration strength while preserving urgent and fault cues. Both buttons use active-low inputs with debounce.

To measure the actual sample rate, take two readings of `watch.get_status()["samples"]` and divide the difference by elapsed seconds. The default 8-second watchdog is fed after a timer tick and a completed sensing and decision cycle.

Motion wake is disabled by default. To test it on an arm, wire that arm's ADXL345 INT1 to a wake-capable RTC GPIO, set `ADXL_INT1`, keep the accelerometer powered during sleep, and enable the corresponding `*_MOTION_SLEEP` setting. With clear valid readings and no active warnings, keep the board still for the default 120 seconds, then move it and check that sampling restarts.

## Data for Parts B and C

The main loop exposes these methods on the running `Watch` instance. Cloud uploads and classification can consume snapshots while the foreground loop continues to call `watch.step()`.

| Method | Data or action |
| --- | --- |
| `watch.get_status()` | Filtered distances, nearest direction, warning event, faults, link state, and sampling statistics. Each warning includes `t_ms`, `dir`, `dist_mm`, `closing_mm_s`, `kind`, and `priority`. |
| `watch.telemetry(device)` | A dictionary with `device`, `t` (milliseconds since startup), `dist` and `dir` for the nearest valid zone, `dropoff`, and `battery` (volts if configured). |
| `watch.recent_readings(n)` | Up to 40 samples for a classifier or a recorded replay. |
| `watch.set_range_mm(mm)`, `watch.set_quiet(enabled)` | Adjust the local arm. Warning range is clamped to 500–3500 mm. |

To replay a recorded walk, run `python replay.py my_walk.jsonl`. Store one JSON object per line with strictly increasing `t_ms`. Distance is in millimeters and pitch is in degrees. A missing or `null` distance means that zone produced no new sample on this tick. A zero means it produced an invalid sample. If present, `accel_g` supplies the three acceleration axes in g for pitch estimation.

```json
{"t_ms":1000,"L_mm":850,"C_mm":3700,"R_mm":3650,"tilt":0,"accel_g":[0,0,1]}
```

## Storage on the lab board

The seven board files total about 52 KiB. One lab board reported a 6144 KiB filesystem with 5948 KiB free. At the MicroPython prompt, `gc.mem_free()` reported 142 KiB of free Python heap after garbage collection. This was a prompt-time reading. Runtime headroom with both arms paired still needs to be measured.
