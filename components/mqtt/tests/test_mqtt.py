import os
import socket
import subprocess
import sys
from queue import Empty
from uuid import uuid4

import pytest
from atlas_richie.mqtt import MqttBus


@pytest.mark.parametrize("version,qos", [(311, 1), (5, 2)])
def test_mqtt_broker(version, qos):
    host = os.getenv("ATLAS_MQTT_TEST_HOST")
    if not host:
        pytest.skip("ATLAS_MQTT_TEST_HOST is unset")
    bus = MqttBus(version=version)
    publisher = MqttBus(version=version)
    topic = "atlas/it/" + uuid4().hex
    port = int(os.getenv("ATLAS_MQTT_TEST_PORT", "1883"))
    try:
        bus.connect(host, port)
        publisher.connect(host, port)
        bus.subscribe(topic, qos)
        publisher.publish(topic, b"payload", qos=qos)
        delivery = bus.receive(timeout=5)
        assert delivery.topic == topic and delivery.payload == b"payload" and delivery.qos == qos
        with pytest.raises(ConnectionError):
            publisher.ack(delivery)
        bus.ack(delivery)
        assert bus.status()["received"] == 1
        bus.unsubscribe(topic)
        publisher.publish(topic, b"after unsubscribe", qos=qos)
        with pytest.raises(Empty):
            bus.receive(timeout=0.25)
    finally:
        publisher.close()
        bus.close()


def test_broker_delivers_offline_will():
    host = os.getenv("ATLAS_MQTT_TEST_HOST")
    if not host:
        pytest.skip("ATLAS_MQTT_TEST_HOST is unset")
    port = int(os.getenv("ATLAS_MQTT_TEST_PORT", "1883"))
    topic = "atlas/it/" + uuid4().hex
    subscriber = MqttBus()
    try:
        subscriber.connect(host, port)
        subscriber.subscribe(topic)
        # An abrupt device exit causes the broker to publish the registered will.
        script = """
import os
import sys
from atlas_richie.mqtt import MqttBus, Will
device = MqttBus(will=Will(sys.argv[3], b"offline"))
device.connect(sys.argv[1], int(sys.argv[2]))
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, host, str(port), topic], check=True, timeout=20)
        delivery = subscriber.receive(timeout=5)
        assert (delivery.topic, delivery.payload) == (topic, b"offline")
        subscriber.ack(delivery)
    finally:
        subscriber.close()


def test_retained_delivery_after_network_reconnect():
    host = os.getenv("ATLAS_MQTT_TEST_HOST")
    if not host:
        pytest.skip("ATLAS_MQTT_TEST_HOST is unset")
    port = int(os.getenv("ATLAS_MQTT_TEST_PORT", "1883"))
    topic = "atlas/it/" + uuid4().hex
    publisher, subscriber = MqttBus(), MqttBus()
    try:
        publisher.connect(host, port)
        subscriber.connect(host, port)
        publisher.publish(topic, b"ready", retain=True)
        subscriber.subscribe(topic)
        original = subscriber.receive(timeout=5)
        assert original.retained
        subscriber.ack(original)
        # Interrupt just this client's TCP connection, leaving the real broker running.
        subscriber.client.socket().shutdown(socket.SHUT_RDWR)
        resumed = subscriber.receive(timeout=10)
        assert resumed.generation > original.generation
        assert (resumed.payload, resumed.retained) == (b"ready", True)
        assert subscriber.status()["reconnections"] >= 1
        with pytest.raises(ConnectionError):
            subscriber.ack(original)
        subscriber.ack(resumed)
    finally:
        try:
            if publisher.status()["connected"]:
                publisher.publish(topic, b"", retain=True)
        finally:
            subscriber.close()
            publisher.close()


def test_mqtt5_session_recovery_and_publish_properties():
    from paho.mqtt import client as mqtt

    host = os.getenv("ATLAS_MQTT_TEST_HOST")
    if not host:
        pytest.skip("ATLAS_MQTT_TEST_HOST is unset")
    port = int(os.getenv("ATLAS_MQTT_TEST_PORT", "1883"))
    client_id = uuid4().hex
    topic = "atlas/it/" + client_id
    session = mqtt.Properties(mqtt.PacketTypes.CONNECT)
    session.SessionExpiryInterval = 30
    props = mqtt.Properties(mqtt.PacketTypes.PUBLISH)
    props.MessageExpiryInterval = 20
    props.UserProperty = ("source", "device")
    props.CorrelationData = b"ref-123"
    props.ResponseTopic = topic + "/reply"
    first, resumed, sender = MqttBus(client_id=client_id), MqttBus(client_id=client_id), MqttBus()
    try:
        first.connect(host, port, clean_start=True, properties=session)
        first.subscribe(topic)
        first.close()
        sender.connect(host, port)
        sender.publish(topic, b"offline message", properties=props)
        resumed.connect(host, port, clean_start=False, properties=session)
        item = resumed.receive(timeout=5)
        assert item.payload == b"offline message"
        assert item.properties.UserProperty == [("source", "device")]
        assert item.properties.CorrelationData == b"ref-123" and item.properties.ResponseTopic == props.ResponseTopic
        assert 0 < item.properties.MessageExpiryInterval <= 20
        resumed.ack(item)
    finally:
        first.close()
        resumed.close()
        sender.close()
        # Clean start and zero expiry delete just this generated client session.
        reset = MqttBus(client_id=client_id)
        try:
            reset.connect(host, port, clean_start=True)
        finally:
            reset.close()
