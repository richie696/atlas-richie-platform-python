import json
import os
from uuid import uuid4

import pytest

from atlas_richie.messaging_core import DeliveryDeduplication, RedisClaims
from atlas_richie.mqtt import MqttBus


@pytest.mark.integration
def test_periodic_heartbeat_reaches_subscriber_and_reports_round_trip():
    host = os.getenv("ATLAS_MQTT_TEST_HOST")
    if not host:
        pytest.skip("ATLAS_MQTT_TEST_HOST is unset")
    port = int(os.getenv("ATLAS_MQTT_TEST_PORT", "1883"))
    device, watcher = MqttBus(), MqttBus()
    topic = "atlas/heartbeat/" + uuid4().hex
    try:
        device.connect(host, port)
        watcher.connect(host, port)
        watcher.subscribe(topic)
        monitor = device.start_heartbeat(topic=topic, interval=0.2, timeout=1, history_size=2)
        for seq in range(1, 4):
            msg = watcher.receive(timeout=3)
            data = json.loads(msg.payload)
            assert (data["count"], data["clientId"]) == (seq, device.client_id)
            watcher.ack(msg)
        monitor.stop()
        good = monitor.snapshot()
        assert good["successful"] >= 3 and good["healthy"]
        assert good["mean_ack_latency_ms"] >= 0 and len(good["recent"]) == 2
        device.close()
        assert monitor.probe().latency_ms is None
        bad = monitor.snapshot()
        assert bad["failed"] == 1 and not bad["healthy"] and bad["failure_rate"] > 0
    finally:
        device.close()
        watcher.close()


@pytest.mark.integration
def test_redis_payload_filter_across_clients():
    host, url = os.getenv("ATLAS_MQTT_TEST_HOST"), os.getenv("ATLAS_RICHIE_MESSAGING_REDIS_URL")
    if not host or not url:
        pytest.skip("set ATLAS_MQTT_TEST_HOST and ATLAS_RICHIE_MESSAGING_REDIS_URL")
    from redis import Redis
    port = int(os.getenv("ATLAS_MQTT_TEST_PORT", "1883"))
    a, b = MqttBus(), MqttBus()
    tag = uuid4().hex
    prefix, topic = "mqtt-it:" + tag + ":", "atlas/it/" + tag
    with Redis.from_url(url) as left, Redis.from_url(url) as right:
        policy_a = DeliveryDeduplication(RedisClaims(left, prefix))
        policy_b = DeliveryDeduplication(RedisClaims(right, prefix))
        try:
            a.connect(host, port)
            b.connect(host, port)
            a.subscribe(topic)
            b.subscribe(topic)
            a.publish(topic, b"order-123")
            first, second = a.receive(timeout=5), b.receive(timeout=5)
            effects = []
            def broken(msg):
                assert b.process(second, lambda _: pytest.fail(), group="billing", deduplication=policy_b) == "busy"
                raise RuntimeError
            with pytest.raises(RuntimeError):
                a.process(first, broken, group="billing", deduplication=policy_a)
            assert b.process(second, effects.append, group="billing", deduplication=policy_b) == "processed"
            assert a.process(first, effects.append, group="billing", deduplication=policy_a) == "duplicate"
            assert [d.payload for d in effects] == [b"order-123"]
        finally:
            a.close()
            b.close()
            for key in left.scan_iter(match=prefix + "*"):
                left.delete(key)
