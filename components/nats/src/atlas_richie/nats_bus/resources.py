"""JetStream resource verification and broker-side max-delivery advisories."""

import json

from nats.js.api import AckPolicy, ConsumerConfig
from nats.js.errors import NotFoundError


async def ensure_stream(js, name, subjects, *, max_age=None, storage=None):
    """Create a stream or verify the explicitly declared settings on the existing stream."""
    subjects = tuple(subjects)
    if not name or not subjects or any(not s for s in subjects):
        raise ValueError("stream name and subjects are required")
    options = {
        k: v
        for k, v in {"max_age": max_age, "storage": storage}.items()
        if v is not None
    }
    try:
        info = await js.stream_info(name)
    except NotFoundError:
        info = await js.add_stream(name=name, subjects=list(subjects), **options)
    if set(info.config.subjects or ()) != set(subjects) or any(
        getattr(info.config, k) != v for k, v in options.items()
    ):
        raise ValueError(f"existing JetStream configuration differs for {name}")
    return info


class MaxDeliveryAdvisories:
    """Forward the original message after JetStream exhausts delivery attempts."""

    def __init__(self, bus, sub, source, consumer, target, subject):
        self.bus = bus
        self.subscription = sub
        self.source = source
        self.consumer = consumer
        self.target = target
        self.subject = subject

    @classmethod
    async def bind(
        cls, bus, *, source, consumer, advisory_stream, durable, target, subject
    ):
        if len({source, advisory_stream, target}) != 3:
            raise ValueError("use separate source, advisory and dead-letter streams")
        for token in (source, consumer, advisory_stream, durable, target):
            if not token or any(c.isspace() or c in ".*>/" for c in token):
                raise ValueError("stream and consumer names must be literal tokens")
        if not subject or any(c.isspace() or c in "*>" for c in subject):
            raise ValueError("a literal dead-letter subject is required")
        topic = f"$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.{source}.{consumer}"
        await ensure_stream(bus.jetstream, advisory_stream, [topic])
        sub = await bus.jetstream.pull_subscribe(
            topic,
            durable=durable,
            stream=advisory_stream,
            config=ConsumerConfig(
                durable_name=durable,
                filter_subject=topic,
                ack_policy=AckPolicy.EXPLICIT,
            ),
        )
        try:
            actual = (await sub.consumer_info()).config
            if (
                actual.filter_subject != topic
                or actual.ack_policy != AckPolicy.EXPLICIT
            ):
                raise ValueError("incompatible advisory consumer")
        except BaseException:
            await sub.unsubscribe()
            raise
        return cls(bus, sub, source, consumer, target, subject)

    async def process_one(self, *, timeout=2):
        (msg,) = await self.subscription.fetch(1, timeout=timeout)
        try:
            advisory = json.loads(msg.data)
            if (
                advisory["type"] != "io.nats.jetstream.advisory.v1.max_deliver"
                or advisory["stream"] != self.source
                or advisory["consumer"] != self.consumer
                or type(advisory["stream_seq"]) is not int
                or advisory["stream_seq"] < 1
            ):
                raise ValueError("invalid advisory")
            seq = advisory["stream_seq"]
        except (ValueError, UnicodeError, TypeError, KeyError):
            await msg.term()
            return "invalid"
        try:
            try:
                original = await self.bus.jetstream.get_msg(self.source, seq=seq)
            except NotFoundError:
                await msg.ack_sync()
                return "expired"
            headers = {
                k: v
                for k, v in (original.headers or {}).items()
                if not k.lower().startswith("nats-")
            }
            headers.update(
                {
                    "Atlas-Source-Stream": self.source,
                    "Atlas-Source-Consumer": self.consumer,
                    "Atlas-Source-Subject": original.subject,
                    "Atlas-Source-Sequence": str(seq),
                }
            )
            await self.bus.persist(
                self.subject,
                original.data or b"",
                headers=headers,
                expected_stream=self.target,
                message_id=f"advisory.{self.source}.{self.consumer}.{seq}",
            )
        except Exception:
            await msg.nak(delay=0.25)
            raise
        await msg.ack_sync()
        return "forwarded"

    async def close(self):
        await self.subscription.unsubscribe()
