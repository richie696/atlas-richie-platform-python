import base64
import json
import uuid

from atlas_richie.redis_streammq import RedisStreamBus, WireFormat


def test_mixed_producers_and_independent_reader(client):
    key = f"wire:{uuid.uuid4().hex}"
    java_bus = RedisStreamBus(client, wire_format=WireFormat.JAVA)
    native_bus = RedisStreamBus(client)
    try:
        java_bus.ensure_group(key, "reader", start_id="0")
        trace = {"traceparent": "00-" + "1"*32 + "-" + "2"*16 + "-01"}
        body = {"syncKey": "订单:7"}
        sent = java_bus.publish(key, body, trace_context=trace, business_id="batch-7")
        assert sent.success
        fields = client.xrange(key)[0][1]
        assert set(fields) == {"data"}
        decoded = json.loads(base64.b64decode(fields["data"]))
        assert decoded["payload"] == body and decoded["traceparent"] == trace["traceparent"]
        native_bus.publish(key, "native")
        client.xadd(key, {"data": base64.b64encode(b'{"payload":{"syncKey":"orders:9"},"sampled":true}')})
        client.xadd(key, {"data": "malformed"})
        messages = native_bus.read(key, "reader", "py")
        assert [m.body for m in messages[:3]] == [body, "native", {"syncKey": "orders:9"}]
        assert messages[0].business_id == "batch-7"
        assert messages[2].trace_context == {"sampled": "true"}
        assert messages[3].decode_error
        assert not java_bus.publish(key, 7).success
    finally:
        client.delete(key)


def test_admin_metrics_and_trace_propagation(client):
    import pytest
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from atlas_richie.redis_streammq import StreamTracing, ConsumerConfig, StreamConsumer

    key = f"trace:{uuid.uuid4().hex}"
    provider, exporter = TracerProvider(), InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    bus = RedisStreamBus(client, wire_format="java", tracing=StreamTracing(provider.get_tracer("test")))
    try:
        bus.ensure_group(key, "reader", start_id="0")
        assert bus.monitor.health().reachable
        assert bus.publish(key, {"syncKey":"one"}).success
        assert not bus.publish(key, 1).success
        consumer = StreamConsumer(bus, ConsumerConfig(key, "reader"), lambda message: None)
        assert consumer.poll_once().processed == 1
        group, = bus.monitor.groups(key)
        assert (group.name, group.pending, group.consumers) == ("reader", 0, 1)
        stats = bus.monitor.metrics()
        assert stats.published == stats.failures == 1 and stats.elapsed_seconds > 0
        sent, failed, received = exporter.get_finished_spans()
        assert failed.status.status_code.name == "ERROR"
        assert received.parent.span_id == sent.context.span_id
        assert received.context.trace_id == sent.context.trace_id
    finally:
        provider.shutdown()
        client.delete(key)
