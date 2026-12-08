from concurrent.futures import ThreadPoolExecutor
import grpc
import pytest

from atlas_richie.grpc_support import (
    ClientInterceptor,
    ServerInterceptor,
    current_principal,
    serving,
)


def test_real_rpc_auth_stream_context_and_registration():
    registered = []
    server = grpc.server(
        ThreadPoolExecutor(2),
        interceptors=[
            ServerInterceptor(
                authenticate=lambda md: (
                    "user" if md.get("test-identity") == "ok" else None
                ),
                admit=lambda method, actor: not method.endswith("reject"),
            )
        ],
    )

    def echo(request, context):
        return current_principal().encode() + request

    def stream(request, context):
        for value in request:
            yield echo(value, context)

    server.add_generic_rpc_handlers(
        (
            grpc.method_handlers_generic_handler(
                "example.Service",
                {
                    "echo": grpc.unary_unary_rpc_method_handler(echo),
                    "reject": grpc.unary_unary_rpc_method_handler(echo),
                    "stream": grpc.stream_stream_rpc_method_handler(stream),
                },
            ),
        )
    )
    port = server.add_insecure_port("127.0.0.1:0")
    with serving(server, register=lambda: port, unregister=registered.append):
        with grpc.insecure_channel(f"127.0.0.1:{port}") as raw:
            with pytest.raises(grpc.RpcError) as denied:
                raw.unary_unary("/example.Service/echo")(b"a", timeout=2)
            assert denied.value.code() == grpc.StatusCode.UNAUTHENTICATED
            ok = grpc.intercept_channel(
                raw, ClientInterceptor(lambda: {"test-identity": "ok"})
            )
            assert ok.unary_unary("/example.Service/echo")(b"a", timeout=2) == b"usera"
            assert list(
                ok.stream_stream("/example.Service/stream")(
                    iter([b"b", b"c"]), timeout=2
                )
            ) == [b"userb", b"userc"]
            with pytest.raises(grpc.RpcError) as rejected:
                ok.unary_unary("/example.Service/reject")(b"", timeout=2)
            assert rejected.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED
    assert registered == [port] and current_principal() is None


def test_discovered_grpc_ports_and_registry_refresh_through_real_calls():
    from contextlib import ExitStack

    from atlas_richie.grpc_support import DiscoveryChannels, ServiceInstance

    instances = []
    with ExitStack() as stack:
        for label in ("a", "b"):
            pool = stack.enter_context(ThreadPoolExecutor(1))
            server = grpc.server(pool)
            server.add_generic_rpc_handlers(
                (
                    grpc.method_handlers_generic_handler(
                        "test.Rpc",
                        {
                            "node": grpc.unary_unary_rpc_method_handler(
                                lambda req, ctx, node=label: node.encode()
                            )
                        },
                    ),
                )
            )
            port = server.add_insecure_port("127.0.0.1:0")
            stack.enter_context(serving(server))
            instances.append(ServiceInstance("127.0.0.1", 1, {"grpc-port": str(port)}))
        channels = DiscoveryChannels(lambda name: list(instances))

        def node():
            with channels.open("orders") as channel:
                return channel.unary_unary("/test.Rpc/node")(b"", timeout=2)

        assert [node(), node()] == [b"a", b"b"]
        instances.pop(0)
        assert node() == b"b"
        instances.clear()
        with pytest.raises(LookupError):
            node()
    assert (
        ServiceInstance("::1", 9999, {"grpc-port": "bad"}).grpc_target() == "[::1]:9999"
    )


def test_unary_stream_and_stream_unary_keep_verified_actor_until_completion():
    with ThreadPoolExecutor(1) as pool:
        server = grpc.server(
            pool, interceptors=[ServerInterceptor(authenticate=lambda _: "actor")]
        )

        def fanout(payload, ctx):
            for byte in payload:
                yield current_principal().encode() + bytes([byte])

        def collect(payloads, ctx):
            return current_principal().encode() + b"".join(payloads)

        server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler(
                    "test.Stream",
                    {
                        "fanout": grpc.unary_stream_rpc_method_handler(fanout),
                        "collect": grpc.stream_unary_rpc_method_handler(collect),
                    },
                ),
            )
        )
        port = server.add_insecure_port("127.0.0.1:0")
        with serving(server), grpc.insecure_channel(f"127.0.0.1:{port}") as raw:
            channel = grpc.intercept_channel(raw, ClientInterceptor())
            assert list(
                channel.unary_stream("/test.Stream/fanout")(b"ab", timeout=2)
            ) == [b"actora", b"actorb"]
            assert (
                channel.stream_unary("/test.Stream/collect")(
                    iter([b"a", b"b"]), timeout=2
                )
                == b"actorab"
            )


def test_nonexception_status_counts_as_error_without_sampling():
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.sampling import ALWAYS_OFF

    from atlas_richie.observability import Instrumentation

    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader])
    tracer = TracerProvider(sampler=ALWAYS_OFF)
    telemetry = Instrumentation(tracer.get_tracer("test"), meter.get_meter("test"))

    def missing(request, context):
        context.set_code(grpc.StatusCode.NOT_FOUND)
        return b""

    try:
        with ThreadPoolExecutor(1) as pool:
            server = grpc.server(
                pool, interceptors=[ServerInterceptor(instrumentation=telemetry)]
            )
            server.add_generic_rpc_handlers(
                (
                    grpc.method_handlers_generic_handler(
                        "example.Status",
                        {"lookup": grpc.unary_unary_rpc_method_handler(missing)},
                    ),
                )
            )
            port = server.add_insecure_port("127.0.0.1:0")
            with serving(server), grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                with pytest.raises(grpc.RpcError) as error:
                    channel.unary_unary("/example.Status/lookup")(b"", timeout=2)
                assert error.value.code() == grpc.StatusCode.NOT_FOUND
        for metric in (
            reader.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics
        ):
            (point,) = metric.data.data_points
            assert point.attributes["atlas.outcome"] == "error"
    finally:
        tracer.shutdown()
        meter.shutdown()
