#!/usr/bin/env python3
"""Copy the event logs off the right board into ./logs, then put the program back.

  python pull_logs.py /dev/cu.usbserial-XXXX [path/to/main.py] [--clear]

--clear deletes each log from the board after it has been copied (frees flash for new recordings).

Why it removes main.py first: the board's hardware watchdog resets it whenever a tool interrupts
the program, which kills file transfers half-way. With main.py removed the board sits idle while
the logs are copied; main.py is uploaded again at the end and the board restarts.
Log files stay on the board (delete them yourself with: mpremote connect PORT fs rm :ev_0001.jsonl).
"""
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MAIN = os.path.join(HERE, "..", "Beiming's part", "main.py")


def mp(port, *args, timeout=25):
    try:
        return subprocess.run(["mpremote", "connect", port, *args], capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "timed out")


def retry(port, *args, tries=12, timeout=25):
    r = None
    for _ in range(tries):
        r = mp(port, *args, timeout=timeout)
        if r.returncode == 0:
            return r
        time.sleep(1.5)
    return r


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    clear = "--clear" in sys.argv
    args = [a for a in sys.argv[1:] if a != "--clear"]
    if not args:
        sys.exit(__doc__)
    port = args[0]
    main_py = os.path.abspath(args[1] if len(args) > 1 else DEFAULT_MAIN)
    if not os.path.exists(main_py):
        sys.exit("cannot find main.py at %s (pass its path as the second argument)" % main_py)
    os.makedirs("logs", exist_ok=True)

    print("stopping the program on the board ...")
    r = retry(port, "fs", "rm", ":main.py")
    if r.returncode != 0 and "ENOENT" not in (r.stderr or ""):
        print("note: could not remove main.py (%s); continuing" % (r.stderr or "").strip()[:80])
    time.sleep(2)

    r = retry(port, "fs", "ls", ":")
    if r.returncode != 0:
        sys.exit("COULD NOT REACH THE BOARD: %s\nCheck the USB cable and close other mpremote sessions. "
                 "Nothing was changed." % (r.stderr or "").strip()[:120])
    names = sorted(set(re.findall(r"(ev_\d+\.jsonl)", r.stdout or "")))
    failed = False
    if not names:
        print("the board is reachable but has no ev_*.jsonl files (no events were recorded)")
    for name in names:
        dest = os.path.join("logs", name)
        r = retry(port, "fs", "cp", ":" + name, dest, tries=3, timeout=400)
        if r.returncode == 0:
            print("copied", name, os.path.getsize(dest), "bytes")
            if clear and os.path.getsize(dest) > 0:
                retry(port, "fs", "rm", ":" + name)
        else:
            failed = True
            print("FAILED", name, (r.stderr or "").strip()[:100])

    print("restoring the program on the board ...")
    retry(port, "fs", "cp", main_py, ":main.py")
    mp(port, "reset")
    print("done" + (" (some files failed: run again)" if failed else ""))


if __name__ == "__main__":
    main()
