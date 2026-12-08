"""gRPC interceptors for unary and streaming calls on synchronous servers."""

from collections import namedtuple
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar, copy_context

import grpc
from opentelemetry.trace import SpanKind, Status, StatusCode

from atlas_richie.observability import inject_headers

from .discovery import DiscoveredChannelPool, DiscoveryChannels, ServiceInstance

_principal = ContextVar("atlas_grpc_principal", default=None)


def current_principal():
    return _principal.get()


class ServerInterceptor(grpc.ServerInterceptor):
    def __init__(
        self, *, authenticate=None, admit=None, instrumentation=None, service="grpc"
    ):
        self.authenticate, self.admit = authenticate, admit
        self.instrumentation, self.service = instrumentation, service

    @contextmanager
    def _call(self, method, context):
        metadata = dict(context.invocation_metadata())

        def failed():
            return context.code() not in (None, grpc.StatusCode.OK)

        operation = (
            self.instrumentation.operation(
                self.service,
                method,
                kind=SpanKind.SERVER,
                headers=metadata,
                is_error=failed,
                error_description="RPC failed",
            )
            if self.instrumentation
            else nullcontext()
        )
        with operation as span:
            principal = None
            if self.authenticate is not None:
                principal = self.authenticate(metadata)
                if principal is None:
                    context.abort(
                        grpc.StatusCode.UNAUTHENTICATED, "credentials required"
                    )
            if self.admit is not None and not self.admit(method, principal):
                context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "request rejected")
            token = _principal.set(principal)
            try:
                yield
            finally:
                _principal.reset(token)
                if span is not None and failed():
                    span.set_status(Status(StatusCode.ERROR, "RPC failed"))

    def intercept_service(self, continuation, handler_call_details):
        handler = continuation(handler_call_details)
        if handler is None:
            return None
        shape = (
            ("stream" if handler.request_streaming else "unary")
            + "_"
            + ("stream" if handler.response_streaming else "unary")
        )
        target = getattr(handler, shape)
        method = handler_call_details.method

        def unary(request, context):
            with self._call(method, context):
                return target(request, context)

        def stream(request, context):
            with self._call(method, context):
                yield from target(request, context)

        factory = getattr(grpc, shape + "_rpc_method_handler")
        return factory(
            stream if handler.response_streaming else unary,
            request_deserializer=handler.request_deserializer,
            response_serializer=handler.response_serializer,
        )


class _CallDetails(
    namedtuple(
        "_Fields", "method timeout metadata credentials wait_for_ready compression"
    ),
    grpc.ClientCallDetails,
):
    pass


class ClientInterceptor(
    grpc.UnaryUnaryClientInterceptor,
    grpc.UnaryStreamClientInterceptor,
    grpc.StreamUnaryClientInterceptor,
    grpc.StreamStreamClientInterceptor,
):
    """Preserve explicit per-call metadata and add configured correlation metadata."""

    def __init__(
        self, headers=inject_headers, *, instrumentation=None, service="grpc.client"
    ):
        self.headers = headers
        self.instrumentation = instrumentation
        self.service = service

    def _outgoing_details(self, details):
        metadata = list(details.metadata or ())
        names = {k for k, _ in metadata}
        metadata.extend(
            (k.lower(), v) for k, v in self.headers().items() if k.lower() not in names
        )
        return _CallDetails(
            details.method,
            details.timeout,
            metadata,
            details.credentials,
            details.wait_for_ready,
            details.compression,
        )

    def _intercept(self, continuation, details, request):
        if self.instrumentation is None:
            return continuation(self._outgoing_details(details), request)

        # A streaming RPC can complete on a grpcio worker after the initiating
        # thread has started another RPC. Keep this span's tokens in its own context.
        context = copy_context()
        stack = ExitStack()
        failed = False
        span = context.run(
            stack.enter_context,
            self.instrumentation.operation(
                self.service,
                details.method,
                kind=SpanKind.CLIENT,
                is_error=lambda: failed,
                error_description="RPC failed",
            ),
        )
        try:
            outcome = continuation(
                context.run(self._outgoing_details, details), request
            )
        except BaseException:
            import sys

            context.run(stack.__exit__, *sys.exc_info())
            raise

        def done():
            nonlocal failed
            try:
                status = outcome.code()
                failed = status != grpc.StatusCode.OK
                if status is not None:
                    span.set_attribute("rpc.grpc.status_code", status.value[0])
                if failed:
                    span.set_status(Status(StatusCode.ERROR, "RPC failed"))
            finally:
                context.run(stack.close)

        # add_callback returns False when grpcio has already finished the call.
        if not outcome.add_callback(done):
            done()
        return outcome

    intercept_unary_unary = _intercept
    intercept_unary_stream = _intercept
    intercept_stream_unary = _intercept
    intercept_stream_stream = _intercept


@contextmanager
def serving(server, *, register=None, unregister=None, grace=5):
    """Start a bound server, register its endpoint and drain in-flight RPCs on exit."""
    if (register is None) != (unregister is None):
        raise ValueError("registration requires both lifecycle callbacks")
    server.start()
    try:
        registration = register() if register else None
        try:
            yield server
        finally:
            if unregister:
                unregister(registration)
    finally:
        server.stop(grace).wait()
