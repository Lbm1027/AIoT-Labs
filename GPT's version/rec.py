import sys, json, urllib.request
URL = "http://127.0.0.1:5001/events?limit=1000&window=1"
def get():
    return json.load(urllib.request.urlopen(URL, timeout=10))["events"]
label, session = sys.argv[1], sys.argv[2]
start = max([e.get("id", 0) for e in get()], default=0)
input("Baseline set. Do the '%s' recording, then press Enter... " % label)
rows = [{"label": label, "session": session, "event": e} for e in get()
        if e.get("id", 0) > start and e.get("window") and e.get("kind") not in ("fault", "fall")]
with open("data.jsonl", "a") as f:
    for r in rows:
        f.write(json.dumps(r, separators=(",", ":")) + "\n")
print("saved %d events for %s / %s" % (len(rows), label, session))
