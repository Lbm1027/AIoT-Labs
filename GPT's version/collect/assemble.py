#!/usr/bin/env python3
"""Turn event logs copied off the board into labelled training rows (data.jsonl format).

Each log file (ev_0001.jsonl, ...) is ONE battery connection / power-up. Record ONE class per
power-up (several recordings in a row, pausing at least --gap seconds between them) and tell this
script which class each file is. Recordings inside a file are split into separate sessions
wherever the board saw a pause longer than --gap seconds.

  python assemble.py --list logs/ev_*.jsonl
  python assemble.py logs/ev_0001.jsonl=wall logs/ev_0002.jsonl=obstacle >> data.jsonl
"""
import argparse
import json
import os
import sys

CLASSES = ("obstacle", "wall", "drop_off", "noise")


def read_rows(path):
    rows = []
    with open(path) as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                print("  skipped unreadable line %d in %s" % (n, path), file=sys.stderr)
                continue
            if row.get("kind") in ("fault", "fall") or not row.get("window"):
                continue
            rows.append(row)
    rows.sort(key=lambda r: r.get("t_ms", 0))
    return rows


def thin(rows, min_ms):
    """Keep an event only if it is at least min_ms after the last kept one (drops event floods)."""
    kept, last = [], None
    for row in rows:
        t = row.get("t_ms", 0)
        if last is None or t - last >= min_ms:
            kept.append(row)
            last = t
    return kept


def split_sessions(rows, gap_ms):
    sessions, current, last = [], [], None
    for row in rows:
        t = row.get("t_ms", 0)
        if current and last is not None and t - last > gap_ms:
            sessions.append(current)
            current = []
        current.append(row)
        last = t
    if current:
        sessions.append(current)
    return sessions


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("items", nargs="+", help="file=label pairs (or just files with --list)")
    ap.add_argument("--gap", type=float, default=12.0, help="pause (s) that starts a new session")
    ap.add_argument("--thin", type=float, default=1.0,
                    help="keep at most one event per this many seconds (0 = keep all)")
    ap.add_argument("--list", action="store_true", help="only summarize the files")
    a = ap.parse_args()
    total = 0
    for item in a.items:
        path, _, label = item.partition("=")
        if not os.path.exists(path):
            sys.exit("missing file: " + path)
        all_rows = read_rows(path)
        rows = thin(all_rows, int(a.thin * 1000)) if a.thin > 0 else all_rows
        sessions = split_sessions(rows, int(a.gap * 1000))
        stem = os.path.splitext(os.path.basename(path))[0].replace("_", "")
        if a.list or not label:
            dist = [r["dist_mm"] for r in rows if isinstance(r.get("dist_mm"), (int, float))]
            print("%s: %d events (%d before thinning), %d sessions%s" % (
                path, len(rows), len(all_rows), len(sessions),
                ", closest %d mm" % min(dist) if dist else ""), file=sys.stderr)
            continue
        if label not in CLASSES:
            sys.exit("label for %s must be one of %s, got %r" % (path, CLASSES, label))
        for k, sess in enumerate(sessions, 1):
            name = "%s-%s-%d" % (label, stem, k)
            for row in sess:
                print(json.dumps({"label": label, "session": name, "event": row}, separators=(",", ":")))
                total += 1
        print("%s -> %s: %d events (of %d) in %d sessions" % (path, label, len(rows), len(all_rows), len(sessions)), file=sys.stderr)
    if not a.list:
        print("wrote %d rows" % total, file=sys.stderr)


if __name__ == "__main__":
    main()
