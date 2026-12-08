import asyncio
import os
from uuid import uuid4

import pytest
from atlas_richie.nats_bus import NatsBus


def test_real_pubsub_rpc_and_durable_retry():
    url = os.environ.get("ATLAS_NATS_TEST_URL")
    if not url:
        pytest.skip("ATLAS_NATS_TEST_URL is unset")
    async def run():
        bus = await NatsBus.connect([url])
        tag = uuid4().hex
        stream, dlq = "S"+tag, "D"+tag
        topic, dead, rpc = "atlas."+tag, "dead."+tag, "rpc."+tag
        created = []
        try:
            for name, subject in ((stream, topic), (dlq, dead)):
                await bus.jetstream.add_stream(name=name, subjects=[subject])
                created.append(name)
            async def reply(msg):
                await msg.respond(msg.data.upper())
            await bus.subscribe(rpc, reply)
            assert await bus.request(rpc, b"hello") == b"HELLO"
            first = await bus.persist(topic, b"order", message_id="order", expected_stream=stream)
            second = await bus.persist(topic, b"order", message_id="order")
            assert second.duplicate and second.seq == first.seq
            consumer = await bus.consumer(stream, topic, "worker", dead_letter_subject=dead,
                                          max_attempts=2, ack_wait=0.4)
            with pytest.raises(ValueError, match="incompatible"):
                await bus.consumer(stream, topic + ".other", "worker", dead_letter_subject=dead)
            with pytest.raises(ValueError, match="dead-letter"):
                await bus.consumer(stream, "atlas.>", "loop", dead_letter_subject=topic)
            attempts = []
            async def broken(event):
                attempts.append(event.attempt)
                raise RuntimeError()
            assert await consumer.process_one(broken) == "retry"
            assert await consumer.process_one(broken) == "dead_letter"
            assert attempts == [1, 2]
            assert (await bus.jetstream.get_last_msg(dlq, dead)).data == b"order"
            assert (await consumer.status()).num_ack_pending == 0
            await consumer.close()
            await bus.persist(topic, b"next-order")
            resumed = await bus.consumer(stream, topic, "worker", dead_letter_subject=dead)
            bodies = []
            async def success(event):
                bodies.append(event.body)
            assert await resumed.process_one(success) == "processed"
            assert bodies == [b"next-order"]
            await resumed.close()
            # If DLQ is temporarily unavailable the original must survive until transfer succeeds.
            await bus.jetstream.delete_stream(dlq)
            created.remove(dlq)
            await bus.persist(topic, b"deferred-transfer")
            recovery = await bus.consumer(stream, topic, "worker", dead_letter_subject=dead,
                                          ack_wait=0.4, max_attempts=1)
            from nats.js.errors import NoStreamResponseError
            with pytest.raises(NoStreamResponseError):
                await recovery.process_one(broken)
            assert (await recovery.status()).num_ack_pending
            await bus.jetstream.add_stream(name=dlq, subjects=[dead])
            created.append(dlq)
            assert await recovery.process_one(broken) == "dead_letter"
            assert (await bus.jetstream.get_last_msg(dlq, dead)).data == b"deferred-transfer"
            await recovery.close()
        finally:
            for name in created:
                await bus.jetstream.delete_stream(name)
            await bus.close()
    asyncio.run(run())
