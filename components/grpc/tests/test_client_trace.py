from concurrent.futures import ThreadPoolExecutor
from threading import Event

import grpc
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from atlas_richie.grpc_support import ClientInterceptor, ServerInterceptor, serving
from atlas_richie.observability import Instrumentation


def test_client_spans_cover_stream_lifetime_and_propagate_root():
    spans = InMemorySpanExporter()
    trace = TracerProvider()
    trace.add_span_processor(SimpleSpanProcessor(spans))
    meter = MeterProvider()
    telemetry = Instrumentation(trace.get_tracer("test"), meter.get_meter("test"))
    release = Event()

    def stream(request, context):
        yield b"first"
        if release.wait(3):
            yield b"last"

    try:
        with ThreadPoolExecutor(2) as pool:
            server = grpc.server(
                pool, interceptors=[ServerInterceptor(instrumentation=telemetry)]
            )
            server.add_generic_rpc_handlers(
                (
                    grpc.method_handlers_generic_handler(
                        "it.Service",
                        {
                            "stream": grpc.unary_stream_rpc_method_handler(stream),
                        },
                    ),
                )
            )
            port = server.add_insecure_port("127.0.0.1:0")
            with serving(server), grpc.insecure_channel(f"127.0.0.1:{port}") as raw:
                channel = grpc.intercept_channel(
                    raw, ClientInterceptor(instrumentation=telemetry)
                )
                with telemetry.operation("test", "outer"):
                    replies = channel.unary_stream("/it.Service/stream")(b"", timeout=3)
                    assert next(replies) == b"first" and not spans.get_finished_spans()
                    release.set()
                    assert list(replies) == [b"last"]
                    missing = channel.unary_unary("/it.Service/missing").future(
                        b"", timeout=2
                    )
                    assert missing.code() == grpc.StatusCode.UNIMPLEMENTED
        finished = spans.get_finished_spans()
        outer = next(s for s in finished if s.name == "outer")
        outbound = next(
            s
            for s in finished
            if s.kind == SpanKind.CLIENT and s.name.endswith("/stream")
        )
        inbound = next(s for s in finished if s.kind == SpanKind.SERVER)
        assert (
            inbound.parent.span_id == outbound.context.span_id
            and outbound.parent.span_id == outer.context.span_id
        )
        failed = next(s for s in finished if s.name.endswith("/missing"))
        assert failed.status.status_code == StatusCode.ERROR
    finally:
        release.set()
        trace.shutdown()
        meter.shutdown()


def test_discovered_pool_reuses_connections_and_drains_removed_instance():
    from contextlib import ExitStack
    from atlas_richie.grpc_support import DiscoveredChannelPool, ServiceInstance

    with ExitStack() as services:
        instances = []
        for label in (b"first", b"second"):
            workers = services.enter_context(ThreadPoolExecutor(1))
            server = grpc.server(workers)
            server.add_generic_rpc_handlers(
                (
                    grpc.method_handlers_generic_handler(
                        "it.Service",
                        {
                            "node": grpc.unary_unary_rpc_method_handler(
                                lambda req, ctx, label=label: label
                            )
                        },
                    ),
                )
            )
            port = server.add_insecure_port("127.0.0.1:0")
            services.enter_context(serving(server))
            instances.append(ServiceInstance("127.0.0.1", port))
        live = instances[:1]
        with DiscoveredChannelPool(lambda service: live[:], "orders") as pool:
            with pool.open() as active:
                with pool.open() as reused:
                    assert reused is active
                live[:] = [instances[1]]
                with pool.open() as replacement:
                    assert (
                        replacement.unary_unary("/it.Service/node")(b"", timeout=2)
                        == b"second"
                    )
                assert (
                    active.unary_unary("/it.Service/node")(b"", timeout=2) == b"first"
                )
            live.clear()
            import pytest

            with pytest.raises(LookupError), pool.open():
                pass
