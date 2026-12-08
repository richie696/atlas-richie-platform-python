import asyncio
import os
from uuid import uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from atlas_richie.nats_bus import NatsBus
from atlas_richie.observability import CorrelationIds, Instrumentation


@pytest.mark.integration
def test_rpc_jetstream_and_dead_letter_share_the_trace_across_connections():
    url = os.environ.get("ATLAS_NATS_TEST_URL")
    if not url:
        pytest.skip("ATLAS_NATS_TEST_URL is unset")
    traces = InMemorySpanExporter()
    metrics = InMemoryMetricReader()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(traces))
    meter = MeterProvider(metric_readers=[metrics])
    telemetry = Instrumentation(tracer.get_tracer("nats-it"), meter.get_meter("nats-it"))

    async def run():
        publisher = await NatsBus.connect([url], instrumentation=telemetry)
        worker = await NatsBus.connect([url], instrumentation=telemetry)
        tag = uuid4().hex
        stream, dlq = "S" + tag, "D" + tag
        topic, dead, rpc = "in." + tag, "dead." + tag, "rpc." + tag
        created = []
        try:
            for name, subject in ((stream, topic), (dlq, dead)):
                await worker.jetstream.add_stream(name=name, subjects=[subject])
                created.append(name)

            seen = []
            async def respond(message):
                seen.append(CorrelationIds.current())
                await message.respond(b"ok")

            await worker.subscribe(rpc, respond)
            await worker.connection.flush()
            headers = {"x-request-id": "integration-request"}
            with telemetry.operation("ingress", "test-request", headers=headers):
                assert await publisher.request(rpc, b"private-payload") == b"ok"
                await publisher.persist(topic, b"private-payload")
            assert not CorrelationIds.current().trace_id
            consumer = await worker.consumer(stream, topic, "worker", dead_letter_subject=dead, max_attempts=1)
            async def fail(delivery):
                seen.append(CorrelationIds.current())
                raise RuntimeError("private-exception")
            assert await consumer.process_one(fail) == "dead_letter"
            assert not CorrelationIds.current().request_id
            await consumer.close()
            assert [context.request_id for context in seen] == ["integration-request"] * 2
            assert seen[0].trace_id == seen[1].trace_id

            spans = traces.get_finished_spans()
            root, = [s for s in spans if s.name == "test-request"]
            client, = [s for s in spans if s.kind == SpanKind.CLIENT]
            server, = [s for s in spans if s.kind == SpanKind.SERVER]
            recv, = [s for s in spans if s.kind == SpanKind.CONSUMER]
            producers = {s.attributes["messaging.destination.name"]: s for s in spans if s.kind == SpanKind.PRODUCER}
            assert client.parent.span_id == producers[topic].parent.span_id == root.context.span_id
            assert server.parent.span_id == client.context.span_id
            assert recv.parent.span_id == producers[topic].context.span_id
            assert producers[dead].parent.span_id == recv.context.span_id
            assert recv.status.status_code == StatusCode.ERROR
            assert recv.status.description == "NATS_OPERATION_FAILED"
            assert all("private-" not in s.to_json() for s in spans)
            counts = metrics.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics
            calls, = [m for m in counts if m.name == "atlas.operation.calls"]
            assert any(p.value == 1 and p.attributes["atlas.operation"] == "receive"
                       and p.attributes["atlas.outcome"] == "error" for p in calls.data.data_points)
        finally:
            for name in created:
                await worker.jetstream.delete_stream(name)
            await worker.close()
            await publisher.close()

    try:
        asyncio.run(run())
    finally:
        meter.shutdown()
        tracer.shutdown()
