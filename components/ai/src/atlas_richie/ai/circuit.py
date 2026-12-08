"""Consecutive model failures, timed opening and one recovery probe per model."""

import math
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from atlas_richie.http import HttpDecodeError, HttpStatusError, HttpTransportError

from .endpoint import ModelProtocolError


class ModelCircuitOpen(RuntimeError):
    """The selected model is temporarily unavailable or already running a recovery probe."""


@dataclass(frozen=True, slots=True)
class ModelCircuitPolicy:
    failure_threshold: int = 3
    open_seconds: float = 60.0
    clock: Callable[[], float] = monotonic

    def __post_init__(self):
        if type(self.failure_threshold) is not int or self.failure_threshold < 1:
            raise ValueError("failure_threshold must be a positive integer")
        if not math.isfinite(self.open_seconds) or self.open_seconds <= 0:
            raise ValueError("open_seconds must be finite and positive")


@dataclass(slots=True)
class _State:
    failures: int = 0
    open_until: float | None = None
    probing: bool = False
    generation: int = 0


class ModelCircuitBreaker:
    def __init__(self, policy: ModelCircuitPolicy):
        self._policy = policy
        self._states: dict[str, _State] = {}
        self._lock = Lock()

    def available(self, name: str) -> bool:
        with self._lock:
            state = self._states.get(name)
            return state is None or (not state.probing and (
                state.open_until is None or self._policy.clock() >= state.open_until))

    @contextmanager
    def attempt(self, name: str):
        with self._lock:
            state = self._states.setdefault(name, _State())
            if state.probing or (state.open_until is not None and self._policy.clock() < state.open_until):
                raise ModelCircuitOpen(f"model circuit is open for {name}")
            state.probing = state.open_until is not None
            generation = state.generation

        outcome = None
        try:
            yield
            outcome = True
        except (HttpDecodeError, HttpTransportError, ModelProtocolError):
            outcome = False
            raise
        except HttpStatusError as exc:
            if exc.status_code == 429 or 500 <= exc.status_code < 600:
                outcome = False
            raise
        finally:
            self._finish(state, generation, outcome)

    def _finish(self, state, generation, outcome):
        with self._lock:
            if state.generation != generation:
                return
            probe = state.probing
            state.probing = False
            if outcome is None:
                return
            if outcome:
                state.failures = 0
                state.open_until = None
            else:
                state.failures += 1
                if probe or state.failures >= self._policy.failure_threshold:
                    state.open_until = self._policy.clock() + self._policy.open_seconds
                    state.generation += 1
