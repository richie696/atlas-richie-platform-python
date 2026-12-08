import asyncio
import os
from uuid import uuid4

import pytest
from nats.js.api import ConsumerConfig
from nats.errors import TimeoutError as FetchTimeout

from atlas_richie.nats_bus import NatsBus, MaxDeliveryAdvisories, ensure_stream


def test_broker_max_delivery_replays_advisory_until_forwarded():
    url = os.environ.get("ATLAS_NATS_TEST_URL")
    if not url:
        pytest.skip("ATLAS_NATS_TEST_URL is unset")

    async def run():
        bus = await NatsBus.connect([url])
        tag = uuid4().hex
        source, advisories, target = ("src" + tag, "adv" + tag, "dead" + tag)
        topic, dead = "src." + tag, "dead." + tag
        owned = []
        try:
            await ensure_stream(bus.jetstream, source, [topic], max_age=600)
            owned.append(source)
            await ensure_stream(bus.jetstream, source, [topic], max_age=600)
            with pytest.raises(ValueError, match="differs"):
                await ensure_stream(bus.jetstream, source, [topic], max_age=1)
            forward = await MaxDeliveryAdvisories.bind(
                bus,
                source=source,
                consumer="work",
                advisory_stream=advisories,
                durable="forward",
                target=target,
                subject=dead,
            )
            owned.append(advisories)
            sub = await bus.jetstream.pull_subscribe(
                topic,
                durable="work",
                stream=source,
                config=ConsumerConfig(
                    durable_name="work",
                    max_deliver=1,
                    ack_wait=0.1,
                    filter_subject=topic,
                ),
            )
            await bus.persist(
                topic, b"payload", headers={"event": "demo"}, expected_stream=source
            )
            (m,) = await sub.fetch(1, timeout=2)
            await m.nak()
            with pytest.raises(FetchTimeout):
                await sub.fetch(1, timeout=0.5)
            from nats.js.errors import NoStreamResponseError

            with pytest.raises(NoStreamResponseError):
                await forward.process_one()
            await ensure_stream(bus.jetstream, target, [dead])
            owned.append(target)
            assert await forward.process_one() == "forwarded"
            got = await bus.jetstream.get_last_msg(target, dead)
            assert (
                got.data == b"payload"
                and got.headers["event"] == "demo"
                and got.headers["Atlas-Source-Sequence"] == "1"
            )
            await sub.unsubscribe()
            await forward.close()
        finally:
            for name in reversed(owned):
                await bus.jetstream.delete_stream(name)
            await bus.close()

    asyncio.run(run())
