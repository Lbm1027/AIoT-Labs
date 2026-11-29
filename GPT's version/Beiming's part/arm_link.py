"""Optional, best-effort arm-to-arm link. No router or cloud request in this path."""

import struct
import time

PATTERNS = ("off", "once", "slow", "medium", "fast", "continuous", "fault", "dropoff")
FORMAT = "<2s1sIHHH"  # format tag, source role, random boot id, seq, value, episode
PACKET_SIZE = struct.calcsize(FORMAT)
LINK_TTL_MS = 250
FULL_STRENGTH = 0x8000


class ArmLink:
    def __init__(self, role, peer, channel):
        import binascii
        import os
        import network
        import espnow

        self.role = role
        self.peer = binascii.unhexlify(peer.replace(":", "").replace("-", ""))
        if len(self.peer) != 6:
            raise ValueError("peer MAC must have six octets")
        sta = network.WLAN(network.WLAN.IF_STA)
        sta.active(True)
        if not sta.isconnected():
            sta.config(channel=channel)
        self.radio = espnow.ESPNow()
        self.radio.active(True)
        self.radio.add_peer(self.peer)
        # ESP32 recvinto also supplies RSSI and the packet's local arrival tick.
        self.rx_buffer = [None, bytearray(250), 0, 0]
        self.boot_id = int.from_bytes(os.urandom(4), "little")
        self.seq = 0
        self.rx_boot = None
        self.rx_seq = 0
        self.last_rx = None
        self.rejected = self.send_errors = 0
        self.remote = ("off", None)
        self.remote_full = False

    def send(self, value, episode=None, full_strength=False):
        # sync=False requests no peer acknowledgement from the sending loop.
        if self.role == "left":
            if value is None:
                return  # no new conversion; receiving arm will expire old data
            tag, token = b"L", 0
            number = value if 0 < value <= 4000 else 0
        else:
            tag, number = b"C", PATTERNS.index(value)
            if full_strength:
                number |= FULL_STRENGTH
            token = int(episode.split(":")[-1]) & 0xffff if episode else 0
        self.seq = (self.seq + 1) & 0xffff
        payload = struct.pack(FORMAT, b"A1", tag, self.boot_id, self.seq, number, token)
        try:
            self.radio.send(self.peer, payload, False)
        except OSError:
            self.send_errors += 1

    def receive(self, now):
        """Returns a new L reading on primary. Left caches fresh center commands."""
        latest = None
        for _ in range(4):  # bound work even after an interruption
            try:
                size = self.radio.recvinto(self.rx_buffer, 0)
            except OSError:
                break
            if not size:
                break
            mac, msg, _, arrived = self.rx_buffer
            age = time.ticks_diff(time.ticks_ms(), arrived)
            if mac != self.peer or size != PACKET_SIZE or not 0 <= age <= LINK_TTL_MS:
                self.rejected += 1
                continue
            magic, tag, boot, seq, value, token = struct.unpack_from(FORMAT, msg)
            is_range = self.role == "primary"
            number = value if is_range else value & ~FULL_STRENGTH
            if (magic != b"A1" or tag != (b"L" if is_range else b"C") or
                    number > (4000 if is_range else len(PATTERNS) - 1)):
                self.rejected += 1
                continue
            if self.rx_boot == boot:
                delta = (seq - self.rx_seq) & 0xffff
                if delta == 0 or (delta >= 0x8000 and self.connected(now)):
                    continue
            self.rx_boot, self.rx_seq, self.last_rx = boot, seq, now - age
            if is_range:
                latest = number
            else:
                name = PATTERNS[number]
                self.remote = (name, "C:%x:%d" % (boot, token) if name == "once" else None)
                self.remote_full = bool(value & FULL_STRENGTH)
        return latest

    def connected(self, now):
        return self.last_rx is not None and now - self.last_rx <= LINK_TTL_MS

    def center_request(self, now):
        return self.remote if self.connected(now) else ("off", None)

    def center_full_strength(self, now):
        return self.connected(now) and self.remote_full
