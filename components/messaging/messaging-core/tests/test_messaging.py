import pytest
from atlas_richie.messaging_core import CanaryPolicy, MemoryClaims, MessageEvent, MessageHandler, MessagePublisher


def test_publish_replay_filter_and_retry():
    records = []
    pub = MessagePublisher({"bus":lambda *args: records.append(args)}, default="bus", topics={"order":"orders.v1"})
    event = pub.send("order", {"id":3}, delay_ms=50)
    replay = pub.republish(event)
    assert records[0][2] == {"x-delay":"50"}
    assert MessageEvent.decode(records[0][1]).value() == {"id":3}
    assert replay.retry_count == 1 and replay.message_id == event.message_id
    handler = MessageHandler("billing", MemoryClaims(), canary=CanaryPolicy(frozenset({"test"}), True))
    assert handler.handle(event, {}, lambda e: pytest.fail()) == "filtered"
    def fails(event):
        raise RuntimeError()
    with pytest.raises(RuntimeError):
        handler.handle(event, {"X-Canary-ID":"test"}, fails)
    assert handler.handle(replay, {"x-canary-id":"test"}, lambda e: None) == "processed"
    assert handler.handle(event, {"x-canary-id":"test"}, lambda e: pytest.fail()) == "duplicate"


@pytest.mark.integration
def test_redis_claims_coordinate_independent_consumers_and_release_only_owned_claims():
    import os
    from uuid import uuid4

    import redis
    from atlas_richie.messaging_core import RedisClaims

    url = os.getenv("ATLAS_RICHIE_MESSAGING_REDIS_URL")
    if not url:
        pytest.skip("set ATLAS_RICHIE_MESSAGING_REDIS_URL to run the Redis integration")
    prefix = f"atlas:messaging:test:{uuid4().hex}:"
    with redis.Redis.from_url(url) as first, redis.Redis.from_url(url) as second:
        left, right = RedisClaims(first, prefix), RedisClaims(second, prefix)
        try:
            assert left.acquire("lease", "old", 10)
            assert not right.acquire("lease", "new", 10)
            first.pexpire(prefix + "lease", 0)
            assert right.acquire("lease", "new", 10)
            left.release("lease", "old")
            assert second.get(prefix + "lease") == b"new"
            event = MessageEvent.create("order", {"id": 12})
            a = MessageHandler("billing", left)
            b = MessageHandler("billing", right)
            with pytest.raises(RuntimeError):
                a.handle(event, {}, lambda _: (_ for _ in ()).throw(RuntimeError()))
            assert b.handle(event, {}, lambda _: None) == "processed"
            assert a.handle(event, {}, lambda _: pytest.fail()) == "duplicate"
        finally:
            for key in first.scan_iter(match=prefix + "*"):
                first.delete(key)


def test_java_topic_alias_dispatch_and_preservation_on_republish():
    sent = []
    publisher = MessagePublisher({"local": lambda *args: sent.append(args)}, default="local",
                                 topics={"order": "orders.v1"}, envelope_topic_alias=True)
    event = publisher.send("order", {"id": 12}, content_class_name="java.util.LinkedHashMap")
    replay = publisher.republish(MessageEvent.decode(sent[0][1]))
    assert [destination for destination, _, _ in sent] == ["orders.v1", "orders.v1"]
    assert replay.topic == event.topic == "order"
    assert replay.content_class_name == event.content_class_name == "java.util.LinkedHashMap"
    assert replay.retry_count == 1
