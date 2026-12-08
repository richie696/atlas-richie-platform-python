"""Bounded asynchronous projection of committed state-change events to SQL."""

from collections import deque
from copy import deepcopy
from itertools import islice
from math import isfinite
from threading import Condition, Thread
from typing import TYPE_CHECKING

from atlas_richie.statemachine_core import StateHistory
from atlas_richie.statemachine_core.engine import StateChangedEvent

if TYPE_CHECKING:
    from . import SqlAlchemyStateStorage


class BatchStateWriter:
    """Register submit as an engine listener when primary storage is authoritative.

    The replica receives each batch transactionally. Queue admission applies
    backpressure. flush waits for all events admitted before its call.
    """

    def __init__(self, storage: "SqlAlchemyStateStorage", *, batch_size: int = 100,
                 capacity: int = 1000, interval: float = 0.25) -> None:
        if batch_size < 1 or capacity < batch_size or not isfinite(interval) or interval <= 0:
            raise ValueError("invalid batch size, capacity or flush interval")
        self.storage = storage
        self._size = batch_size
        self._capacity = capacity
        self._interval = interval
        self._condition = Condition()
        self._pending: deque[StateHistory] = deque()
        self._accepted = self._written = self._requested = 0
        self._closing = False
        self._error: Exception | None = None
        self._thread = Thread(target=self._run, name="state-db-writer", daemon=True)
        self._thread.start()

    def submit(self, change: StateChangedEvent) -> None:
        ctx = change.context
        seq = ctx.get_attribute("seq")
        if type(seq) is not int or seq < 1 or ctx.current_state is None:
            raise ValueError("state projection needs a current state and positive sequence")
        attrs = deepcopy(ctx.attributes)
        history = StateHistory(change.state_machine_name, change.business_id, ctx.previous_state,
                               ctx.current_state, change.event, seq, attrs.get("operator"),
                               attrs.get("remark"), attrs, ctx.update_time)
        with self._condition:
            self._condition.wait_for(lambda: self._closing or len(self._pending) < self._capacity)
            if self._closing:
                raise RuntimeError("batch writer is closing")
            self._pending.append(history)
            self._accepted += 1
            self._condition.notify_all()

    def _run(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._pending or self._closing)
                if not self._pending:
                    return
                self._condition.wait_for(
                    lambda: len(self._pending) >= self._size or self._closing or self._requested > self._written,
                    timeout=self._interval,
                )
                batch = list(islice(self._pending, self._size))
            try:
                self.storage.project_batch(batch)
            except Exception as error:
                with self._condition:
                    self._error = error
                    self._condition.notify_all()
                    self._condition.wait_for(lambda: False, timeout=self._interval)
                continue
            with self._condition:
                for _ in batch:
                    self._pending.popleft()
                self._written += len(batch)
                self._error = None
                self._condition.notify_all()

    def flush(self, timeout: float = 10.0) -> None:
        with self._condition:
            target = self._accepted
            self._requested = target
            self._condition.notify_all()
            if not self._condition.wait_for(lambda: self._written >= target, timeout):
                raise TimeoutError("state projection has uncommitted events") from self._error

    def close(self, timeout: float = 10.0) -> None:
        with self._condition:
            self._closing = True
            self._condition.notify_all()
        self.flush(timeout)
        self._thread.join()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
