LOCAL DATA COLLECTION (no Wi-Fi, no server)

Files
  integrated_device.py  -> replace cloud/device/integrated_device.py with this (and upload to the right board)
  assemble.py           -> run on the laptop to turn board logs into data.jsonl
  pull_logs.py          -> run on the laptop to copy the board's logs into ./logs

Board setup (once)
  1. Add this line to wristband_secrets.py (on your laptop, then re-upload that file to the right board):
         COLLECT_LOCAL = True
  2. Upload integrated_device.py and wristband_secrets.py to the right board (watchdog-safe sequence).
  3. After reset the board prints: COLLECT: logging events to ev_0001.jsonl (Wi-Fi off)

Recording
  One class per battery connection. Connect the battery, wait 5 s, do 8-10 recordings of ONE class,
  pausing at least 15 s between recordings, then unplug. Write down which class each connection was.

After recording
  python pull_logs.py /dev/cu.usbserial-5C671819531
  python assemble.py --list logs/ev_*.jsonl
  python assemble.py logs/ev_0001.jsonl=wall logs/ev_0002.jsonl=obstacle >> data.jsonl

To go back to Wi-Fi uploads later: set COLLECT_LOCAL = False (or delete the line) and re-upload.
