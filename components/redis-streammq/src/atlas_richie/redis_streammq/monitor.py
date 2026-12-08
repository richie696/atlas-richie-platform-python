"""Read-only Redis administration, process-local publishing metrics and trace propagation."""

from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from time import perf_counter

from redis.exceptions import RedisError


@dataclass(frozen=True, slots=True)
class PublishMetrics:
    published: int
    failures: int
    elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class StreamHealth:
    reachable: bool
    latency_seconds: float
    error_type: str | None = None


@dataclass(frozen=True, slots=True)
class GroupStatus:
    name: str
    consumers: int
    pending: int
    lag: int | None


class StreamMonitor:
    def __init__(self, client):
        self.client = client
        self._lock = Lock()
        self._published = self._failures = 0
        self._elapsed = 0.0

    def record_publish(self, success: bool, elapsed: float) -> None:
        with self._lock:
            if success:
                self._published += 1
            else:
                self._failures += 1
            self._elapsed += elapsed

    def metrics(self) -> PublishMetrics:
        with self._lock:
            return PublishMetrics(self._published, self._failures, self._elapsed)

    def health(self) -> StreamHealth:
        start = perf_counter()
        try:
            ok = bool(self.client.ping())
        except RedisError as error:
            return StreamHealth(False, perf_counter() - start, type(error).__name__)
        return StreamHealth(ok, perf_counter() - start)

    def groups(self, stream: str) -> tuple[GroupStatus, ...]:
        groups = []
        for item in self.client.xinfo_groups(stream):
            name = item["name"]
            groups.append(GroupStatus(name.decode() if isinstance(name, bytes) else name,
                                      item["consumers"], item["pending"], item.get("lag")))
        return tuple(groups)


class StreamTracing:
    """Inject the application's OpenTelemetry tracer. The application owns export."""

    def __init__(self, tracer):
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
        self.tracer = tracer
        self.propagator = TraceContextTextMapPropagator()

    @contextmanager
    def producer(self, stream, context):
        from opentelemetry.trace import SpanKind
        parent = self.propagator.extract(context) if context else None
        with self.tracer.start_as_current_span("stream.publish", context=parent, kind=SpanKind.PRODUCER,
                                               attributes={"messaging.destination.name": stream}) as span:
            carrier = dict(context or {})
            self.propagator.inject(carrier)
            yield carrier, span

    def consumer(self, message):
        from opentelemetry.trace import SpanKind
        return self.tracer.start_as_current_span(
            "stream.process", context=self.propagator.extract(message.trace_context),
            kind=SpanKind.CONSUMER, attributes={"messaging.destination.name": message.stream,
                                               "messaging.message.id": message.id},
        )
