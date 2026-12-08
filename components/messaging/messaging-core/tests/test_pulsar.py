import os
from time import monotonic
from uuid import uuid4

import pytest

from atlas_richie.messaging_core import DeliveryDeduplication, MemoryClaims, MessagePublisher


@pytest.mark.integration
def test_real_broker_delay_negative_ack_redelivery_and_deduplication():
    url = os.getenv("ATLAS_RICHIE_PULSAR_URL")
    if not url:
        pytest.skip("set ATLAS_RICHIE_PULSAR_URL to run Pulsar integration")
    import pulsar
    from atlas_richie.messaging_core.pulsar import PulsarBinder, consume_one

    topic = "persistent://public/default/atlas-test-" + uuid4().hex
    effects = []
    deduplication = DeliveryDeduplication(MemoryClaims())
    with PulsarBinder(url, operation_timeout_seconds=10) as binder:
        publisher = MessagePublisher({"pulsar": binder}, default="pulsar", topics={"orders": topic},
                                     envelope_topic_alias=True)
        with binder.subscribe(topic, "audit", negative_ack_redelivery_delay_ms=200) as consumer:
            start = monotonic()
            event = publisher.send("orders", {"id": 12}, delay_ms=2000, headers={"tenant": "12"})
            with pytest.raises(pulsar.Timeout):
                consumer.receive(timeout_millis=100)

            def fail(received, headers):
                assert received == event and received.value() == {"id": 12}
                assert headers["tenant"] == "12" and headers["x-delay"] == "2000"
                raise RuntimeError("retry")

            with pytest.raises(RuntimeError, match="retry"):
                consume_one(consumer, fail, timeout_ms=10000, deduplication=deduplication)
            assert monotonic() - start >= 1
            def apply(received, headers):
                effects.append(received.message_id)
            assert consume_one(consumer, apply, timeout_ms=10000, deduplication=deduplication) == "processed"
            publisher.republish(event)
            assert consume_one(consumer, apply, timeout_ms=10000, deduplication=deduplication) == "duplicate"
            assert effects == [event.message_id]
            consumer.unsubscribe()
    with pytest.raises(RuntimeError, match="closed"):
        binder(topic, b"", {})
