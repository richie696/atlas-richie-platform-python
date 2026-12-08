import asyncio
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from atlas_richie.observability import CorrelationIds, Instrumentation, ObservabilityMiddleware, inject_headers


def test_http_trace_metrics_and_context_exit():
    spans, reader = InMemorySpanExporter(), InMemoryMetricReader()
    tracer, meter = TracerProvider(), MeterProvider(metric_readers=[reader])
    tracer.add_span_processor(SimpleSpanProcessor(spans))
    telemetry = Instrumentation(tracer.get_tracer("test"), meter.get_meter("test"))
    sent = []
    async def app(scope, receive, send):
        assert CorrelationIds.current().request_id == "req"
        with telemetry.operation("db", "read"):
            assert len(inject_headers()["traceparent"]) == 55
        await send({"type":"http.response.start","status":503})
    async def send(msg):
        sent.append(msg)
    try:
        asyncio.run(ObservabilityMiddleware(app,telemetry,service="orders")(
            {"type":"http","headers":[(b"x-request-id",b"req")],"method":"GET"},None,send))
        child, parent = spans.get_finished_spans()
        assert child.parent.span_id == parent.context.span_id
        assert parent.status.status_code.name == "ERROR"
        assert dict(sent[0]["headers"])[b"x-request-id"] == b"req" and not CorrelationIds.current().trace_id
        metrics = reader.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics
        assert {m.name for m in metrics} == {"atlas.operation.calls", "atlas.operation.duration"}
    finally:
        tracer.shutdown()
        meter.shutdown()


def test_sampled_out_requests_still_record_status_and_exception_outcomes():
    from opentelemetry.sdk.trace.sampling import ALWAYS_OFF

    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    tracer = TracerProvider(sampler=ALWAYS_OFF)
    telemetry = Instrumentation(tracer.get_tracer("test"), provider.get_meter("test"))

    async def app(scope, receive, send):
        if scope["status"] is None:
            raise LookupError
        await send({"type": "http.response.start", "status": scope["status"]})

    async def send(message):
        pass

    async def requests():
        middleware = ObservabilityMiddleware(app, telemetry, service="orders")
        for status in (200, 404, 503, None):
            try:
                await middleware({"type": "http", "headers": [], "method": "GET", "status": status}, None, send)
            except LookupError:
                assert status is None
            assert CorrelationIds.current().request_id == ""

    try:
        asyncio.run(requests())
        metrics = reader.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics
        for metric in metrics:
            counts = {
                point.attributes["atlas.outcome"]: getattr(point, "value", getattr(point, "count", None))
                for point in metric.data.data_points
            }
            assert counts == {"ok": 2, "error": 2}
    finally:
        provider.shutdown()
        tracer.shutdown()


def test_constant_error_description_keeps_exception_out_of_spans():
    import pytest

    spans, reader = InMemorySpanExporter(), InMemoryMetricReader()
    tracer, meter = TracerProvider(), MeterProvider(metric_readers=[reader])
    tracer.add_span_processor(SimpleSpanProcessor(spans))
    telemetry = Instrumentation(tracer.get_tracer("test"), meter.get_meter("test"))
    error = RuntimeError("raw-provider-message")
    try:
        with pytest.raises(RuntimeError) as raised:
            with telemetry.operation("broker", "publish", error_description="publish failed"):
                raise error
        assert raised.value is error
        span, = spans.get_finished_spans()
        assert not span.events and span.status.description == "publish failed"
        assert span.status.status_code.name == "ERROR"
        for metric in reader.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics:
            point, = metric.data.data_points
            assert point.attributes["atlas.outcome"] == "error"
    finally:
        tracer.shutdown()
        meter.shutdown()
