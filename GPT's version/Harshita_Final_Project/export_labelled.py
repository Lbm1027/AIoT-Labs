"""Turn events recorded on the server into a labelled training file.

Workflow for collecting REAL training data (do this once the wristband is built):
  1. Record sessions on purpose: walk toward a wall, a door frame, a pole, a person, stairs/curb
     edges, and wave a hand/walk past clutter for "noise". One session = one continuous recording.
  2. Download them:   python -m Harshita_Final_Project.export_labelled fetch --url http://HOST:5001 \
                          --read-key KEY --label wall --session wall-hallway-1 --since-seq 120 >> data.jsonl
     (`--label` applies to every event fetched, so fetch each recording separately right after you
     make it. Use a NEW --session name for each recording, never reuse one.)
  3. Train:           python -m Harshita_Final_Project.train_classifier data.jsonl

Reading the key from an environment variable (WRISTBAND_READ_KEY) keeps it out of shell history.
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

VALID = ("obstacle", "wall", "drop_off", "noise")


def fetch(url, read_key, limit):
    req = urllib.request.Request("%s/events?limit=%d&window=1&key=%s" % (url.rstrip("/"), limit, urllib.parse.quote(read_key)))
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())["events"]


def to_rows(events, label, session, since_seq=0):
    rows = []
    for e in events:
        if e.get("window") and e.get("seq", 0) >= since_seq and e.get("kind") not in ("fault", "fall"):
            rows.append({"label": label, "session": session, "event": e})
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["fetch"])
    ap.add_argument("--url", required=True)
    ap.add_argument("--read-key", default=os.environ.get("WRISTBAND_READ_KEY"))
    ap.add_argument("--label", required=True, choices=VALID)
    ap.add_argument("--session", required=True)
    ap.add_argument("--since-seq", type=int, default=0)
    ap.add_argument("--limit", type=int, default=200)
    a = ap.parse_args()
    if not a.read_key:
        sys.exit("give --read-key or set WRISTBAND_READ_KEY")
    for row in to_rows(fetch(a.url, a.read_key, a.limit), a.label, a.session, a.since_seq):
        print(json.dumps(row, separators=(",", ":")))


if __name__ == "__main__":
    main()
