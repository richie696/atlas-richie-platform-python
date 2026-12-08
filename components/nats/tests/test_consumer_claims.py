import asyncio
import os
from uuid import uuid4

import pytest

from atlas_richie.messaging_core import DeliveryDeduplication, MemoryClaims, RedisClaims
from atlas_richie.nats_bus import NatsBus


@pytest.mark.integration
@pytest.mark.parametrize("backend", ["memory", "redis"])
def test_competing_workers_failure_and_lost_ack(backend):
    url = os.getenv("ATLAS_NATS_TEST_URL")
    redis_url = os.getenv("ATLAS_RICHIE_MESSAGING_REDIS_URL")
    if not url or (backend == "redis" and not redis_url):
        pytest.skip("set ATLAS_NATS_TEST_URL and ATLAS_RICHIE_MESSAGING_REDIS_URL")

    async def run():
        tag = uuid4().hex
        prefix = f"nats-it:{tag}:"
        clients = []
        if backend == "redis":
            from redis import Redis
            clients = [Redis.from_url(redis_url) for _ in range(2)]
            stores = [RedisClaims(client, prefix) for client in clients]
        else:
            stores = [MemoryClaims()] * 2
        a, b = await NatsBus.connect([url]), await NatsBus.connect([url])
        stream, topic, dead = "C" + tag, "in." + tag, "dead." + tag
        try:
            await a.jetstream.add_stream(name=stream, subjects=[topic])
            opts = dict(dead_letter_subject=dead, ack_wait=0.3, max_attempts=10)
            first = await a.consumer(stream, topic, "worker", deduplication=DeliveryDeduplication(stores[0]), **opts)
            second = await b.consumer(stream, topic, "worker", deduplication=DeliveryDeduplication(stores[1]), **opts)
            await a.persist(topic, b"work")
            entered, resume = asyncio.Event(), asyncio.Event()
            effects = []
            async def fail(event):
                entered.set()
                await resume.wait()
                raise LookupError("transient")
            active = asyncio.create_task(first.process_one(fail))
            await asyncio.wait_for(entered.wait(), timeout=2)
            # Redelivery while the first owner is still running must not ACK the original.
            assert await second.process_one(lambda e: pytest.fail(), timeout=3) == "busy"
            resume.set()
            assert await asyncio.wait_for(active, timeout=2) == "retry"
            async def succeed(event):
                effects.append(event.body)
                # Drop the processing client's connection after the side effect but before ACK.
                await a.connection.close()
            from nats.errors import ConnectionClosedError
            with pytest.raises(ConnectionClosedError):
                await first.process_one(succeed)
            assert await second.process_one(lambda e: pytest.fail(), timeout=3) == "duplicate"
            assert effects == [b"work"]
            assert (await second.status()).num_ack_pending == 0

            # Distinct stream sequences carrying the same application ID also share a completion.
            headers = {"nats-message-id": "invoice-123"}
            await b.persist(topic, b"again", headers=headers)
            await b.persist(topic, b"again", headers=headers)
            async def apply(event):
                effects.append(event.body)
            assert await second.process_one(apply) == "processed"
            assert await second.process_one(apply) == "duplicate"
            assert effects == [b"work", b"again"]
        finally:
            await b.jetstream.delete_stream(stream)
            await a.close()
            await b.close()
            if clients:
                for key in clients[0].scan_iter(match=prefix + "*"):
                    clients[0].delete(key)
            for client in clients:
                client.close()

    asyncio.run(run())
