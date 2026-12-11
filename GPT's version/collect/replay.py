"""Replay recorded wristband events into the dashboard server (for demos).

Sends events from collect/data.jsonl to POST /telemetry, as the board would, so the dashboard
fills in and the server labels them with the trained model. This is a REPLAY of real recorded
events, not a live board; say so in the video.

    python replay.py data.jsonl --key YOUR_API_KEY [--url http://localhost:5001]
                     [--per-class 10] [--classes wall,obstacle] [--delay 0.7] [--device right-arm-replay]
"""
import argparse
import itertools
import json
import sys
import time
import urllib.request


def pick(rows, n):
    """n events spread evenly across the list."""
    if n >= len(rows):
        return rows
    step = len(rows) / n
    return [rows[int(i * step)] for i in range(n)]


def post(url, key, events):
    req = urllib.request.Request(url.rstrip("/") + "/telemetry", method="POST",
                                 data=json.dumps({"events": events}).encode(),
                                 headers={"Content-Type": "application/json", "X-API-Key": key})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data")
    ap.add_argument("--key", required=True)
    ap.add_argument("--url", default="http://localhost:5001")
    ap.add_argument("--per-class", type=int, default=10)
    ap.add_argument("--classes", default="wall,obstacle,noise,drop_off")
    ap.add_argument("--delay", type=float, default=0.7)
    ap.add_argument("--device", default="right-arm-replay")
    ap.add_argument("--boot", type=int, default=None, help="default: current time, so each replay is a new session")
    a = ap.parse_args()
    boot = a.boot if a.boot is not None else int(time.time()) % 2_000_000_000
    by_label = {}
    for line in open(a.data):
        if line.strip():
            r = json.loads(line)
            by_label.setdefault(r["label"], []).append(r["event"])
    chosen = []
    for label in a.classes.split(","):
        rows = pick(by_label.get(label, []), a.per_class)
        if not rows:
            sys.exit("no events with label %r in %s" % (label, a.data))
        chosen.append(rows)
    # interleave classes (round-robin) so the dashboard shows variety
    mixed = [e for group in itertools.zip_longest(*chosen) for e in group if e is not None]
    sent = 0
    for seq, ev in enumerate(mixed):
        row = dict(ev, device=a.device, boot=boot, seq=seq)
        try:
            out = post(a.url, a.key, [row])
        except Exception as exc:
            sys.exit("could not post to %s: %s" % (a.url, exc))
        sent += out.get("accepted", 0)
        print("sent %d/%d  %s %s %s mm  accepted=%s rejected=%s" % (
            seq + 1, len(mixed), row.get("dir"), row.get("kind"), row.get("dist_mm"),
            out.get("accepted"), out.get("rejected")))
        time.sleep(a.delay)
    print("done: %d events accepted" % sent)


if __name__ == "__main__":
    main()
