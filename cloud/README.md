# Part B: Cloud and networking (obstacle-warning wristband)

```
device/   MicroPython modules that run on the ESP32 (flat copy to the board's root)
server/   Flask telemetry server + dashboard (runs on a laptop or the cloud VM)
tools/    desktop simulators/clients so nothing needs hardware to develop or demo
tests/    pytest suite (90 tests; run with `python -m pytest tests -q`)
```

## Run it (no hardware needed)
```
pip install flask pytest
python -m pytest tests -q                                   # unit tests
API_KEY=demo-key python server/app.py                       # terminal 1 -> http://localhost:5000/dashboard
python tools/fake_esp32.py --key demo-key --outage-s 5      # terminal 2: offline first, then flush
python tools/local_command_server.py --token demo           # terminal 3: on-device command server
python tools/send_command.py localhost set_range 2.5 --token demo   # terminal 4
```

## Run it on the board
1. `cp device/secrets_example.py device/secrets.py` and fill in Wi-Fi, SERVER_URL, API_KEY, COMMAND_TOKEN.
2. Copy to the board root: `timeutil.py settings.py command_server.py uplink.py http_transport.py
   wifi_manager.py secrets.py`, and `main_demo.py` as `main.py` Part A replaces `read_nearest()`.
3. Check the board with `python tools/send_command.py <board-ip> get_status --token <COMMAND_TOKEN>`.

## Interfaces other parts rely on
* Part A calls `uplink.enqueue({t_ms, dist_mm, dir, dropoff, battery, kind[, label]})` and reads
  `settings.range_mm / quiet / prefer_side`. `settings.SAFETY_FLOOR_MM` (500 mm) can never be changed by
  a command: Part A must always warn at full strength inside it, even in quiet mode.
* Part C (voice) sends the commands `set_range`, `quiet_mode`, `prefer_side`, `get_status`; the board clamps
  every argument. Part C's classifier can attach `label` to events.

## Assumptions and limits
* Plain HTTP and plain TCP. API key and command token are not encrypted in transit; would use HTTPS/TLS for a real product.
* The telemetry queue lives in RAM (bounded, drops oldest) and is lost on deep sleep unless `uplink.flush()` runs first.
* ESP-NOW (between the two arm boards) must use the access point's radio channel while Wi-Fi is in use; read it from `WifiManager.channel()`.
* ESP32 modules were tested on desktop Python (pure logic and real sockets), not yet on hardware.
