"""Apache Pulsar transport. Install the messaging-core pulsar extra to use it."""

from contextlib import contextmanager
from datetime import timedelta
from threading import Lock

import pulsar

from . import MessageEvent


class PulsarBinder:
    """A synchronous binder owning one SDK client and one producer per destination."""

    def __init__(self, service_url: str, **client_options):
        self._client = pulsar.Client(service_url, **client_options)
        self._producers = {}
        self._lock = Lock()
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with self._lock:
            if not self._closed:
                self._client.close()
                self._closed = True
                self._producers.clear()

    def __call__(self, topic: str, body: bytes, headers: dict[str, str]):
        delay_ms = int(headers.get("x-delay", 0))
        if delay_ms < 0:
            raise ValueError("negative Pulsar delivery delay")
        delay = timedelta(milliseconds=delay_ms) if delay_ms else None
        with self._lock:
            if self._closed:
                raise RuntimeError("Pulsar binder is closed")
            producer = self._producers.get(topic)
            if producer is None:
                producer = self._client.create_producer(topic)
                self._producers[topic] = producer
            return producer.send(body, properties=headers, deliver_after=delay)

    @contextmanager
    def subscribe(self, topic: str, group: str, **options):
        """Open a shared subscription; exit closes the consumer and retains its cursor."""
        options.setdefault("consumer_type", pulsar.ConsumerType.Shared)
        with self._lock:
            if self._closed:
                raise RuntimeError("Pulsar binder is closed")
            consumer = self._client.subscribe(topic, group, **options)
        try:
            yield consumer
        finally:
            consumer.close()


def consume_one(consumer, apply, *, timeout_ms: int, deduplication=None):
    """Acknowledge after successful processing; nack failures or a busy processing lease."""
    message = consumer.receive(timeout_millis=timeout_ms)
    claim = None
    try:
        event = MessageEvent.decode(message.data())
        if deduplication is not None:
            claim = deduplication.begin(consumer.topic(), consumer.subscription_name(), event.topic, event.message_id)
        if claim is not None and claim.state == "busy":
            consumer.negative_acknowledge(message)
            return "busy"
        if claim is None or claim.state == "acquired":
            apply(event, message.properties())
            if claim is not None:
                claim.complete()
            outcome = "processed"
        else:
            outcome = "duplicate"
    except BaseException:
        try:
            if claim is not None and claim.state == "acquired":
                claim.release()
        finally:
            consumer.negative_acknowledge(message)
        raise
    consumer.acknowledge(message)
    return outcome
