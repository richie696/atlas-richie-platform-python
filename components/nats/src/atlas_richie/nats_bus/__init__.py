"""Async NATS and JetStream operations with broker-confirmed acknowledgements."""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass

import nats
from nats.js.api import AckPolicy, ConsumerConfig
from opentelemetry.trace import SpanKind, Status, StatusCode

from atlas_richie.messaging_core import DeliveryDeduplication
from atlas_richie.observability import inject_headers

from .resources import MaxDeliveryAdvisories, ensure_stream


def _matches_subject(pattern, subject):
    tokens = subject.split(".")
    parts = pattern.split(".")
    for index, part in enumerate(parts):
        if index >= len(tokens):
            return False
        if part == ">":
            return True
        if part not in ("*", tokens[index]):
            return False
    return len(parts) == len(tokens)


@dataclass(frozen=True)
class Delivery:
    subject: str
    body: bytes
    headers: dict[str, str]
    attempt: int


class NatsBus:
    def __init__(self, connection, *, instrumentation=None):
        self.connection = connection
        self.jetstream = connection.jetstream()
        self.instrumentation = instrumentation

    @classmethod
    async def connect(cls, servers, *, instrumentation=None, **options):
        return cls(await nats.connect(servers=servers, **options), instrumentation=instrumentation)

    @contextmanager
    def _operation(self, operation, kind, subject, *, incoming=None, is_error=None):
        if self.instrumentation is None:
            yield None
            return
        with self.instrumentation.operation(
            "nats", operation, kind=kind, headers=incoming, is_error=is_error, error_description="NATS_OPERATION_FAILED"
        ) as span:
            span.set_attribute("messaging.system", "nats")
            span.set_attribute("messaging.destination.name", subject)
            span.set_attribute("messaging.operation", operation)
            yield span

    def _outgoing(self, headers):
        if self.instrumentation is None:
            return headers
        propagated = inject_headers()
        # Explicit business request IDs win. Trace context comes from the active producer span.
        if any(key.lower() == "x-request-id" for key in (headers or {})):
            propagated.pop("x-request-id", None)
        carrier = {key: value for key, value in (headers or {}).items() if key.lower() not in propagated}
        carrier.update(propagated)
        return carrier

    async def publish(self, subject, body, *, headers=None):
        with self._operation("publish", SpanKind.PRODUCER, subject):
            await self.connection.publish(subject, body, headers=self._outgoing(headers))
            await self.connection.flush()

    async def request(self, subject, body, *, timeout=2, headers=None):
        with self._operation("request", SpanKind.CLIENT, subject):
            return (await self.connection.request(subject, body, timeout=timeout, headers=self._outgoing(headers))).data

    async def subscribe(self, subject, handler, *, queue=""):
        async def deliver(message):
            operation, kind = ("handle", SpanKind.SERVER) if message.reply else ("receive", SpanKind.CONSUMER)
            with self._operation(operation, kind, message.subject, incoming=message.headers or {}):
                await handler(message)

        return await self.connection.subscribe(subject, queue=queue, cb=deliver)

    async def persist(self, subject, body, *, message_id=None, headers=None, expected_stream=None):
        carrier = dict(headers or {})
        if message_id:
            carrier["Nats-Msg-Id"] = message_id
        with self._operation("publish", SpanKind.PRODUCER, subject):
            return await self.jetstream.publish(subject, body, headers=self._outgoing(carrier), stream=expected_stream)

    async def consumer(self, stream, subject, durable, *, dead_letter_subject, max_attempts=3,
                       retry_delay=0, ack_wait=None, max_ack_pending=None,
                       deduplication: DeliveryDeduplication | None = None):
        if (max_attempts < 1 or retry_delay < 0 or not dead_letter_subject or not durable
                or any(char.isspace() or char in "*>" for char in dead_letter_subject)
                or "" in dead_letter_subject.split(".") or _matches_subject(subject, dead_letter_subject)):
            raise ValueError("invalid retry or dead-letter settings")
        if (ack_wait is not None and ack_wait <= 0) or (max_ack_pending is not None and max_ack_pending < 1):
            raise ValueError("ack_wait and max_ack_pending must be positive")
        # Broker redelivery stays enabled if transfer to the dead-letter stream fails.
        config = ConsumerConfig(durable_name=durable, ack_policy=AckPolicy.EXPLICIT, max_deliver=-1,
                                ack_wait=ack_wait, max_ack_pending=max_ack_pending)
        sub = await self.jetstream.pull_subscribe(subject, durable=durable, stream=stream, config=config)
        try:
            actual = (await sub.consumer_info()).config
            if (actual.filter_subject != subject or actual.filter_subjects or actual.max_deliver != -1
                    or actual.ack_policy != AckPolicy.EXPLICIT
                    or (ack_wait is not None and actual.ack_wait != ack_wait)
                    or (max_ack_pending is not None and actual.max_ack_pending != max_ack_pending)):
                raise ValueError("existing durable consumer has incompatible filter or acknowledgement settings")
        except BaseException:
            await sub.unsubscribe()
            raise
        return DurableConsumer(self, sub, dead_letter_subject, max_attempts, retry_delay, deduplication)

    async def close(self):
        if not self.connection.is_closed:
            await self.connection.drain()


class DurableConsumer:
    def __init__(self, bus, subscription, dead_letter_subject, max_attempts, retry_delay, deduplication=None):
        self.bus = bus
        self.subscription = subscription
        self.dead_letter_subject = dead_letter_subject
        self.max_attempts = max_attempts
        self.retry_delay = retry_delay
        self.deduplication = deduplication

    async def process_one(self, handler, *, timeout=2):
        message, = await self.subscription.fetch(1, timeout=timeout)
        meta = message.metadata
        event = Delivery(message.subject, message.data, dict(message.headers or {}), meta.num_delivered)
        claim = None
        if self.deduplication is not None:
            headers = {key.lower(): value for key, value in event.headers.items()}
            explicit_id = headers.get("nats-message-id") or headers.get("nats-msg-id")
            identity = ("id", explicit_id) if explicit_id else ("sequence", meta.sequence.stream)
            claim = await asyncio.to_thread(self.deduplication.begin, "nats", meta.stream, meta.consumer,
                                            event.subject, *identity)
            if claim.state == "completed":
                await message.ack_sync()
                return "duplicate"
            if claim.state == "busy":
                await message.nak(delay=max(0.1, self.retry_delay))
                return "busy"
        try:
            outcome = await self._apply(event, meta, handler)
            if claim is not None:
                await asyncio.to_thread(claim.release if outcome == "retry" else claim.complete)
        except BaseException:
            if claim is not None:
                await asyncio.to_thread(claim.release)
            raise
        if outcome == "retry":
            await message.nak(delay=self.retry_delay)
        else:
            await message.ack_sync()
        return outcome

    async def _apply(self, event, meta, handler):
        handler_failed = False
        with self.bus._operation("receive", SpanKind.CONSUMER, event.subject,
                                 incoming=event.headers, is_error=lambda: handler_failed) as span:
            try:
                await handler(event)
            except Exception as exc:
                handler_failed = True
                if span is not None:
                    span.set_status(Status(StatusCode.ERROR, "NATS_OPERATION_FAILED"))
                if event.attempt < self.max_attempts:
                    return "retry"
                marker = f"{meta.stream}:{meta.consumer}:{meta.sequence.stream}"
                await self.bus.persist(self.dead_letter_subject, event.body, message_id=marker,
                                       headers={"Atlas-Original-Subject": event.subject,
                                                "Atlas-Error-Type": type(exc).__name__})
                return "dead_letter"
            return "processed"

    async def status(self):
        return await self.subscription.consumer_info()

    async def close(self):
        await self.subscription.unsubscribe()
