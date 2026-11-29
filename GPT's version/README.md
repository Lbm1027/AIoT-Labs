# Obstacle Warning Wristband

This project connects the two ESP32 wristbands, a dashboard, and voice control. When a real obstacle triggers a warning, the wristbands vibrate locally. The primary board also sends the warning and its sensor window to the dashboard. The dashboard stores the event, shows its direction and distance, and adds a classifier label when the sensor evidence supports one. A typed or spoken command goes through the same dashboard and changes the primary board's actual settings.

| Part | Where it runs | How it connects |
| --- | --- | --- |
| A · Sensing and haptics | Both ESP32 boards | The left arm measures the left zone. The right arm combines both arms' readings and handles the center and right zones. Center warnings can reach both motors over ESP-NOW. |
| B · Networking and dashboard | Right ESP32 and laptop | The right arm sends warning records in batches and accepts settings commands. Flask stores the records in SQLite and serves one dashboard. |
| C · Classification and voice | Same Python process as Flask | The classifier reads the window attached to each warning. Whisper can turn microphone recordings into text. The dashboard sends the parsed text as a command, then shows the board's response. |

## Run the full system with simulated sensors

In this directory, use a desktop Python environment with Flask installed. This run uses the same warning algorithm, command protocol, telemetry upload, database, classifier, and dashboard as the board version.

```powershell
python -m pip install -r .\cloud\server\requirements.txt
python run_demo.py
```

Open [the wristband dashboard](http://127.0.0.1:5000/system). The connection status identifies the simulated board. Watch the alert cue, event table, classification, and walk summary update on the same page. Enter `set range to 2 meters` and confirm that the reply and the primary board status both show **2000 mm**. Try `quiet mode on` and `quiet mode off` to view the setting change.

Press Ctrl+C in the simulator terminal before starting the real-board server on port 5000.

For microphone input, install `openai-whisper` on the same Python environment as Flask and make sure `ffmpeg -version` runs in that terminal. Open the page on `localhost` or `127.0.0.1`, grant the browser microphone access, record a short English command, then review the transcript and click **Send to board**. Whisper uses the local `tiny.en` model, which may download on its first run.

## Run the same dashboard with both wristbands

1. In [board_config.py](Beiming%27s%20part/board_config.py), fill in the actual `LEFT` and `PRIMARY` GPIO assignments. Verify the motor voltage and the ToF XSHUT wiring using [the Part A hardware instructions](Beiming%27s%20part/README.md). Enter the right board's station MAC in `LEFT_PEER_MAC` and the left board's station MAC in `PRIMARY_PEER_MAC`. Both boards and the Wi-Fi access point must use the same channel.
2. Connect the left board. Set `ROLE = "left"` in your local copy of `board_config.py`, replace `COM3` with the board's serial port, and upload these seven files to its root. Close the serial monitor first. This upload replaces the board's existing `main.py`.

```powershell
$port = "COM3"
$partA = "Beiming's part"
$files = @("main.py", "part_a.py", "board_config.py", "warning_logic.py", "ranging.py", "actuators.py", "arm_link.py") |
    ForEach-Object { Join-Path $partA $_ }
mpremote connect $port fs cp @files ":"
```

3. Connect the right board and change its local `ROLE` to `"primary"`. Copy `cloud/device/wristband_secrets_example.py` to `cloud/device/wristband_secrets.py`. Fill in your Wi-Fi settings and enter the **laptop's Wi-Fi IPv4 address** as `SERVER_IP`. On Windows, find this address with `ipconfig`. Choose an API key and a board command token. In the same PowerShell terminal as the left-board upload, run the command below to send all 15 files to the right board before pressing Reset.

```powershell
$port = "COM3"
$partB = "cloud/device"
$filesB = @("integrated_device.py", "integration_net.py", "wifi_manager.py", "timeutil.py", "settings.py", "command_server.py", "uplink.py", "wristband_secrets.py") |
    ForEach-Object { Join-Path $partB $_ }
mpremote connect $port fs cp @files @filesB ":"
```

4. Open the right board's serial monitor with `python -m serial.tools.miniterm COM3 115200`, replacing `COM3` with the right board's port. Press Reset on both boards. Put the **right board's IPv4 address** printed after `Wristband command IP:` in `BOARD_HOST` on the laptop. The laptop and right board need to be able to reach each other on the local network. Use the same port, API key, and token you entered in `wristband_secrets.py`.

```powershell
$env:HOST = "0.0.0.0"
$env:PORT = "5000"
$env:BOARD_HOST = "YOUR_RIGHT_BOARD_IP"
$env:BOARD_PORT = "8080"
$env:API_KEY = "YOUR_MATCHING_API_KEY"
$env:BOARD_TOKEN = "YOUR_MATCHING_COMMAND_TOKEN"
python -m cloud.server.integrated_app
```

5. On the laptop running Flask, open [the wristband dashboard](http://127.0.0.1:5000/system). The **Primary board** panel should show the board's live settings and three distances when available. The laptop uses its loopback address for the browser. The right board uses the laptop's LAN IPv4 address for telemetry.

Keep private credentials out of the repository. This version uses plain HTTP and TCP on the local network. The dashboard only permits control from the server's own browser by default. An explicitly configured `CONTROL_KEY` enables a separate browser operator. The board's command token stays on the server.

## Demonstrate the integrated flow

1. Start at the dashboard. With the boards paired, introduce a box in the center sensor's beam. Check the local vibration and the new **C** event row. The classifier's label appears on that row when the sample window is conclusive.
2. Enter or speak **set range to 2 meters**. Check the board reply and move the box between distances outside and inside the new range. Incoming range and quiet commands apply to the right arm. The left arm keeps its own settings and responds to center requests.
3. Stop Flask or temporarily disconnect the laptop from Wi-Fi. While the dashboard is unavailable, move the box and confirm the wristbands still warn. Restart Flask and check that queued records arrive without duplicates.
4. Watch the summary count the same warnings. Gait estimates require continuous measured tilt and are left blank when the available windows have gaps.

Warning decisions stay on the boards. The classifier is advisory and currently uses a small set of synthetic examples. Possible drop-off warnings are distinct from fall events. The primary stays awake during an integrated session so it can accept commands. The current configuration uses a bounded RAM upload queue and applies settings until the board restarts.

## Desktop verification

```powershell
python -m unittest discover -s "Beiming's part/test"
python -m unittest Harshita_Final_Project.test_integrated_ai
python -m unittest discover -s cloud/tests
```

The system tests exercise simulated sensor readings through the actual warning engine, command handler, HTTP framing, Flask routes, classifier, SQLite, and dashboard data. Flashing, radio pairing, motor behavior, and runtime sampling latency still need verification on the assembled boards.
