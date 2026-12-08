"""Application heartbeat and broker round-trip observations over the MQTT session."""

import json
from collections import deque
from dataclasses import dataclass
from threading import Event, Lock, Thread
from time import monotonic, time


@dataclass(frozen=True)
class Heartbeat:
    sequence: int
    timestamp_ms: int
    latency_ms: float | None


class HeartbeatMonitor:
    def __init__(self, bus, topic, *, interval, timeout, history_size=100):
        if interval <= 0 or timeout <= 0 or history_size < 1:
            raise ValueError("heartbeat interval, timeout and history size must be positive")
        self.bus, self.topic = bus, topic
        self.interval, self.timeout = interval, timeout
        self._history = deque(maxlen=history_size)
        self._lock, self._probe_lock = Lock(), Lock()
        self._stop = Event()
        self._attempts = self._successful = 0
        self._latency_sum = 0.0
        self._last_success = None
        self._thread = Thread(target=self._run, name="atlas-mqtt-heartbeat", daemon=True)

    def probe(self):
        with self._probe_lock:
            with self._lock:
                sequence = self._attempts + 1
            timestamp = int(time() * 1000)
            payload = json.dumps({"clientId": self.bus.client_id, "timestamp": timestamp, "count": sequence}).encode()
            start = monotonic()
            try:
                self.bus.publish(self.topic, payload, qos=1, timeout=self.timeout)
            except (OSError, RuntimeError):
                latency = None
            else:
                latency = (monotonic() - start) * 1000
            sample = Heartbeat(sequence, timestamp, latency)
            with self._lock:
                self._attempts += 1
                if latency is not None:
                    self._successful += 1
                    self._latency_sum += latency
                    self._last_success = monotonic()
                self._history.append(sample)
            return sample

    def snapshot(self):
        with self._lock:
            failures = self._attempts - self._successful
            return {
                "attempts": self._attempts, "successful": self._successful, "failed": failures,
                "failure_rate": failures / self._attempts if self._attempts else 0.0,
                "mean_ack_latency_ms": self._latency_sum / self._successful if self._successful else None,
                "healthy": self._last_success is not None and monotonic() - self._last_success <= 2 * self.interval
                           and bool(self._history and self._history[-1].latency_ms is not None),
                "recent": tuple(self._history),
            }

    def start(self):
        self._thread.start()

    @property
    def running(self):
        return self._thread.is_alive()

    def _run(self):
        while not self._stop.is_set():
            self.probe()
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        self._thread.join()
