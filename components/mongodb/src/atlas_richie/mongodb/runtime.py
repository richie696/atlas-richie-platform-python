"""Optional Sentinel and OpenTelemetry instrumentation for MongoDB operations."""

import logging
from contextlib import nullcontext
from functools import wraps
from math import isfinite
from time import monotonic

_logger = logging.getLogger(__name__)


class MongoRuntime:
    """Bound to one repository. Breakers and instrumentation belong to the application."""

    def __init__(self, *, breaker=None, instrumentation=None, slow_seconds=None):
        if slow_seconds is not None and (
            not isfinite(slow_seconds) or slow_seconds < 0
        ):
            raise ValueError("slow_seconds must be finite and non-negative")
        self.breaker = breaker
        self.instrumentation = instrumentation
        self.slow_seconds = slow_seconds

    def call(self, operation, callback):
        observation = (
            self.instrumentation.operation(
                "mongodb", operation, error_description="MONGODB_OPERATION_FAILED"
            )
            if self.instrumentation is not None
            else nullcontext()
        )
        with observation:
            start = monotonic()
            try:
                if self.breaker is None:
                    return callback()
                return self.breaker.execute(callback)
            finally:
                elapsed = monotonic() - start
                if self.slow_seconds is not None and elapsed >= self.slow_seconds:
                    _logger.warning(
                        "Slow MongoDB operation %s (%.1f ms)", operation, elapsed * 1000
                    )


def monitored(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        if self.runtime is None:
            return method(self, *args, **kwargs)
        return self.runtime.call(method.__name__, lambda: method(self, *args, **kwargs))

    return wrapped
