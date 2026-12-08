"""Bounded in-process audit buffer with transactional, replayable flushes."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Sequence
from itertools import islice
from queue import Full
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import AccessLog


class BufferedAuditSink:
    """Buffer records until periodic, explicit or shutdown flush. Failed batches stay pending."""

    def __init__(self, write_batch: Callable[[Sequence[AccessLog]], None], *,
                 capacity: int = 1024, batch_size: int = 128, flush_interval: float | None = 60):
        if not 1 <= batch_size <= capacity:
            raise ValueError("batch_size must be between 1 and capacity")
        if flush_interval is not None and flush_interval <= 0:
            raise ValueError("flush_interval must be positive")
        self._write_batch = write_batch
        self._capacity = capacity
        self._batch_size = batch_size
        self._pending: deque[AccessLog] = deque()
        self._lock = Lock()
        self._flush_lock = Lock()
        self._closed = False
        self._stop = Event()
        self._worker = None
        if flush_interval is not None:
            self._worker = Thread(target=self._periodic, args=(flush_interval,),
                                  name="atlas-audit-flush", daemon=True)
            self._worker.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __call__(self, record: AccessLog) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("audit buffer is closed")
            if len(self._pending) >= self._capacity:
                raise Full("audit buffer is full")
            self._pending.append(record)

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def _periodic(self, interval: float) -> None:
        while not self._stop.wait(interval):
            try:
                self.flush()
            except Exception as exc:
                logging.getLogger(__name__).error("Audit flush failed (%s)", type(exc).__name__)

    def flush(self) -> int:
        """Persist all records present at entry. Concurrent arrivals may wait until the next flush."""
        with self._flush_lock:
            remaining = self.pending
            written = 0
            while remaining:
                with self._lock:
                    batch = tuple(islice(self._pending, min(remaining, self._batch_size)))
                self._write_batch(batch)
                with self._lock:
                    for _ in batch:
                        self._pending.popleft()
                written += len(batch)
                remaining -= len(batch)
            return written

    def close(self) -> None:
        """Stop accepting records, join the worker and drain; a failed close can be retried."""
        with self._lock:
            self._closed = True
        self._stop.set()
        if self._worker is not None:
            self._worker.join()
        self.flush()
