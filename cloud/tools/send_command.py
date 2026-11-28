"""Send one JSON command to the wristband's on-device server (same LAN).

    python tools/send_command.py 192.168.0.22 set_range 2.5 --token YOUR_TOKEN
    python tools/send_command.py 192.168.0.22 quiet_mode on --token YOUR_TOKEN
    python tools/send_command.py 192.168.0.22 prefer_side left --token YOUR_TOKEN
    python tools/send_command.py 192.168.0.22 get_status --token YOUR_TOKEN

Arguments are parsed as JSON when possible (2.5 -> number, true -> boolean), else sent as text.
"""
import argparse
import json
import socket


def parse(a):
    try:
        return json.loads(a)
    except ValueError:
        return a


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("name")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--token", required=True)
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    req = {"token": a.token, "name": a.name, "args": [parse(x) for x in a.args]}
    with socket.create_connection((a.host, a.port), timeout=5) as s:
        s.sendall(json.dumps(req).encode())
        chunks = []
        while True:
            d = s.recv(1024)
            if not d:
                break
            chunks.append(d)
    print(json.dumps(json.loads(b"".join(chunks).decode()), indent=2))


if __name__ == "__main__":
    main()
