"""OpenTelemetry instrumentation. The application owns SDK providers and exporters."""

import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_request_id = ContextVar("atlas_request_id", default="")
_propagator = TraceContextTextMapPropagator()


@dataclass(frozen=True)
class CorrelationIds:
    request_id: str
    trace_id: str
    span_id: str

    @classmethod
    def current(cls):
        ctx = trace.get_current_span().get_span_context()
        return cls(_request_id.get(), format(ctx.trace_id, "032x") if ctx.is_valid else "",
                   format(ctx.span_id, "016x") if ctx.is_valid else "")


class CorrelationFilter(logging.Filter):
    def filter(self, record):
        ids = CorrelationIds.current()
        record.trace_id, record.span_id, record.request_id = ids.trace_id, ids.span_id, ids.request_id
        return True


def inject_headers():
    carrier = {}
    _propagator.inject(carrier)
    if request_id := _request_id.get():
        carrier["x-request-id"] = request_id
    return carrier


class Instrumentation:
    def __init__(self, tracer, meter):
        self.tracer = tracer
        self.calls = meter.create_counter("atlas.operation.calls")
        self.duration = meter.create_histogram("atlas.operation.duration", unit="s")

    @contextmanager
    def operation(self, component, operation, *, kind=SpanKind.INTERNAL, headers=None,
                  is_error=None, error_description: str | None = None):
        start = monotonic()
        attributes = {"atlas.component": component, "atlas.operation": operation}
        carrier = {k.lower(): v for k, v in headers.items()} if headers is not None else {}
        parent = _propagator.extract(carrier) if headers is not None else None
        token = None
        if headers is not None:
            incoming = carrier.get("x-request-id", "")
            token = _request_id.set(incoming if re.fullmatch(r"[A-Za-z0-9._-]{1,128}", incoming) else uuid4().hex)
        outcome = "error"
        try:
            with self.tracer.start_as_current_span(
                operation, kind=kind, context=parent, attributes=attributes,
                record_exception=error_description is None, set_status_on_exception=error_description is None,
            ) as span:
                try:
                    yield span
                except BaseException:
                    if error_description is not None:
                        span.set_status(Status(StatusCode.ERROR, error_description))
                    raise
                status = getattr(span, "status", None)
                failed = (status and status.status_code == StatusCode.ERROR) or (is_error and is_error())
                outcome = "error" if failed else "ok"
        finally:
            if token is not None:
                _request_id.reset(token)
            labels = {**attributes, "atlas.outcome": outcome}
            self.calls.add(1, labels)
            self.duration.record(monotonic() - start, labels)


class ObservabilityMiddleware:
    def __init__(self, app, instrumentation, *, service):
        self.app, self.instrumentation, self.service = app, instrumentation, service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        status_code = 0
        with self.instrumentation.operation(
            self.service, "http.server.request", kind=SpanKind.SERVER, headers=headers,
            is_error=lambda: status_code >= 500,
        ) as span:
            span.set_attribute("http.request.method", scope["method"])
            async def reply(msg):
                nonlocal status_code
                if msg["type"] == "http.response.start":
                    status_code = msg["status"]
                    span.set_attribute("http.response.status_code", msg["status"])
                    if msg["status"] >= 500:
                        span.set_status(Status(StatusCode.ERROR))
                    original = msg.get("headers", ())
                    if not any(k.lower() == b"x-request-id" for k, _ in original):
                        msg = {**msg, "headers": [*original, (b"x-request-id", _request_id.get().encode())]}
                await send(msg)
            await self.app(scope, receive, reply)
