"""Offline-first telemetry queue (Part B).

The slide-5 requirement: "the warning loop never waits on the network". So Part A calls
enqueue() (instant, memory only) and the network work happens later, in service(), only when the
caller says the system is idle.

Design decisions:
  * Bounded RAM queue. ESP32 heap is small, so the queue is capped (default 100 events). When full
    we drop the OLDEST event and count it: for a safety device the newest data matters most.
  * Batching + exponential backoff with jitter. While Wi-Fi/server is down we retry at 2 s, 4 s, ...
    up to 60 s instead of hammering the radio, which saves battery.
  * Exactly-once on the server despite at-least-once delivery. If the server stored a batch but
    its ACK got lost, we resend it. Every event carries (device, boot, seq) and the server ignores
    duplicates (UNIQUE constraint). `boot` is a random number per power-up, because `seq` restarts
    at 0 after every reboot/deep sleep and would otherwise collide with old rows.
  * Three transport results: ACK (delete from queue), RETRY (keep, back off) and DROP (the server
    permanently rejected the batch with a 4xx, so retrying forever would block the queue behind a
    poison batch).
  * Urgent events (e.g. a fall) jump the queue, ignore idle-gating and the backoff timer ONCE.
  * The queue is in RAM only. Deep sleep would lose it, so call flush() with a short deadline
    before sleeping. Persisting to flash on every event would wear the flash; we state this
    trade-off instead of hiding it.

Pure Python: runs unchanged on MicroPython and in desktop tests.
"""
import random

from timeutil import now_ms, ms_diff, ms_add

ACK, RETRY, DROP = "ack", "retry", "drop"


class Uplink:
    def __init__(self, post, device_id, boot_id=None, max_queue=100, batch_size=10,
                 base_backoff_ms=2000, max_backoff_ms=60000, clock=now_ms):
        """post(list_of_event_dicts) -> ACK | RETRY | DROP (see http_transport.make_post)."""
        self._post = post
        self.device_id = device_id
        self.boot_id = boot_id if boot_id is not None else random.getrandbits(30)
        self._max_queue = max_queue
        self._batch = batch_size
        self._base = base_backoff_ms
        self._max = max_backoff_ms
        self._clock = clock
        self._q = []
        self._seq = 0
        self._failures = 0
        self._due = clock()
        self._urgent = False
        self._inflight = None
        self.stats = {"queued": 0, "sent": 0, "dropped_overflow": 0,
                      "dropped_rejected": 0, "failures": 0}

    def __len__(self):
        return len(self._q)

    def enqueue(self, event, urgent=False):
        """Add an event. Instant and never touches the network. Returns its sequence number."""
        e = dict(event)
        e["device"], e["boot"], e["seq"] = self.device_id, self.boot_id, self._seq
        self._seq += 1
        if urgent:
            self._q.insert(0, e)
            self._urgent = True
        else:
            self._q.append(e)
        while len(self._q) > self._max_queue:
            # Oldest event is at the tail if we just inserted an urgent one at the head,
            # otherwise at the head.
            if urgent:
                self._q.pop()
            else:
                self._q.pop(0)
            self.stats["dropped_overflow"] += 1
        self.stats["queued"] = len(self._q)
        return e["seq"]

    def service(self, idle=True):
        """Try to send one batch. Returns the number of events removed from the queue.

        idle=False means "the warning system is busy": we skip the network unless an urgent
        event is waiting."""
        if not self._q:
            return 0
        if not self._urgent:
            if not idle or ms_diff(self._clock(), self._due) < 0:
                return 0
        self._urgent = False                 # urgent bypass applies to one attempt only
        batch = self._q[:self._batch]
        try:
            result = self._post(batch)
        except Exception:                    # transport bugs must not crash the warning loop
            result = RETRY
        n = len(batch)
        if result == ACK:
            del self._q[:n]
            self.stats["sent"] += n
            self._failures = 0
            self._due = self._clock()
        elif result == DROP:
            del self._q[:n]
            self.stats["dropped_rejected"] += n
            self._failures = 0
            self._due = self._clock()
        else:
            self._backoff()
            n = 0
        self.stats["queued"] = len(self._q)
        return n

    def _backoff(self):
        self._failures += 1
        self.stats["failures"] += 1
        delay = min(self._max, self._base * (2 ** min(self._failures - 1, 10)))
        self._due = ms_add(self._clock(), int(delay * (0.75 + 0.5 * random.random())))

    def service_async(self, transport, connected=True):
        """Advance a socket exchange by one step while the warning loop keeps running."""
        if not connected:
            if self._inflight is not None:
                transport.close()
                self._inflight = None
                self._backoff()
            return
        if self._inflight is None:
            if self._q and (self._urgent or ms_diff(self._clock(), self._due) >= 0):
                batch = self._q[:self._batch]
                try:
                    started = transport.start(batch)
                except MemoryError:
                    print("UP MemoryError")
                    import gc
                    gc.collect()
                    self._backoff()
                    return
                if started:
                    self._urgent = False
                    self._inflight = tuple(row["seq"] for row in batch)
            return
        outcome = transport.poll()
        if outcome is None:
            return
        ids, self._inflight = self._inflight, None
        action, reply = outcome
        if action == RETRY:
            print("UP retry:", reply)
            self._backoff()
            return
        # New events may be enqueued and older ones evicted during this request.
        # Remove only the events explicitly covered by this response.
        self._q[:] = [row for row in self._q if row["seq"] not in ids]
        if action == ACK:
            self.stats["sent"] += reply["accepted"] + reply["duplicates"]
            self.stats["dropped_rejected"] += len(reply["rejected"])
        else:
            self.stats["dropped_rejected"] += len(ids)
        self._failures = 0
        self._due = ms_add(self._clock(), 2000)
        self.stats["queued"] = len(self._q)

    def flush(self, timeout_ms=3000):
        """Best-effort drain before deep sleep. Ignores backoff; stops at the deadline."""
        t0 = self._clock()
        while self._q and ms_diff(self._clock(), t0) < timeout_ms:
            self._urgent = True
            if self.service() == 0 and self._failures:
                break                        # network is down: do not burn battery waiting
        return len(self._q)
