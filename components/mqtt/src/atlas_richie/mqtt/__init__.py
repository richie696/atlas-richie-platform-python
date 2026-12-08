"""Thread-safe MQTT publish and subscribe lifecycle using Paho's network loop."""

from dataclasses import dataclass
from hashlib import sha256
from queue import Full, Queue
from threading import Condition
from uuid import uuid4

from paho.mqtt import client as mqtt
from atlas_richie.messaging_core import DeliveryDeduplication

from .monitor import HeartbeatMonitor


@dataclass(frozen=True)
class Received:
    topic: str
    payload: bytes
    qos: int
    retained: bool
    duplicate: bool
    message_id: int
    generation: int
    receiver_id: str = ""
    properties: mqtt.Properties | None = None


@dataclass(frozen=True)
class Will:
    topic: str
    payload: bytes
    qos: int = 1
    retain: bool = False


class MqttBus:
    def __init__(self, *, client_id=None, version=5, username=None, password=None, tls_context=None,
                 queue_size=1000, will: Will | None = None):
        if version not in (5, 311) or queue_size < 1:
            raise ValueError("expected MQTT 5 or 311 and a positive queue size")
        self.client_id = client_id or uuid4().hex
        self.version = version
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id,
                                  protocol=mqtt.MQTTv5 if version == 5 else mqtt.MQTTv311, manual_ack=True)
        if username is not None:
            self.client.username_pw_set(username, password)
        if tls_context:
            self.client.tls_set_context(tls_context)
        if will is not None:
            self.client.will_set(will.topic, will.payload, will.qos, will.retain)
        self._receiver_id = uuid4().hex
        self._condition = Condition()
        self._queue = Queue(queue_size)
        self._subscriptions = {}
        self._pending = set()
        self._results = {}
        self._connected = False
        self._error = None
        self._generation = 0
        self._received = self._dropped = self._reconnections = 0
        self._monitor = None
        self._publish_failures = {}
        self.client.on_connect = self._on_connect
        self.client.on_connect_fail = self._on_connect_fail
        self.client.on_disconnect = self._on_disconnect
        self.client.on_subscribe = self._on_subscription_ack
        self.client.on_unsubscribe = self._on_subscription_ack
        self.client.on_message = self._on_message
        self.client.on_publish = self._on_publish

    def _on_publish(self, client, userdata, mid, reason_code, properties):
        with self._condition:
            if reason_code.is_failure:
                self._publish_failures[mid] = str(reason_code)
            else:
                self._publish_failures.pop(mid, None)

    def connect(self, host, port=1883, *, timeout=10, keepalive=60,
                clean_start=mqtt.MQTT_CLEAN_START_FIRST_ONLY, properties=None):
        with self._condition:
            if self._connected:
                raise RuntimeError("MQTT client is already connected")
            self._error = None
        self.client.connect_timeout = timeout
        self.client.connect(host, port, keepalive, clean_start=clean_start, properties=properties)
        self.client.loop_start()
        try:
            with self._condition:
                if not self._condition.wait_for(lambda: self._connected or self._error, timeout):
                    raise TimeoutError("MQTT connection acknowledgement timed out")
                if self._error:
                    raise ConnectionError(str(self._error))
        except BaseException:
            self.close()
            raise

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        with self._condition:
            self._connected = not reason_code.is_failure
            self._error = str(reason_code) if reason_code.is_failure else None
            if self._connected:
                self._reconnections += int(self._generation > 0)
                self._generation += 1
                if not flags.session_present:
                    for topic, qos in self._subscriptions.items():
                        client.subscribe(topic, qos)
            self._condition.notify_all()

    def _on_connect_fail(self, client, userdata):
        with self._condition:
            self._error = "MQTT connection failed"
            self._condition.notify_all()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        with self._condition:
            self._connected = False
            self._condition.notify_all()

    def _on_subscription_ack(self, client, userdata, mid, reason_codes, properties):
        with self._condition:
            if mid in self._pending:
                self._results[mid] = all(not code.is_failure for code in reason_codes)
                self._condition.notify_all()

    def _on_message(self, client, userdata, msg):
        with self._condition:
            delivery = Received(msg.topic, msg.payload, msg.qos, msg.retain, msg.dup, msg.mid,
                                self._generation, self._receiver_id, getattr(msg, "properties", None))
            try:
                self._queue.put_nowait(delivery)
                self._received += 1
            except Full:
                self._dropped += 1
                # QoS 1/2 stays unacknowledged. The application can observe saturation.
                return

    def subscribe(self, topic, qos=1, *, timeout=10):
        with self._condition:
            self._wait_for_subscription_ack(self.client.subscribe(topic, qos), timeout)
            self._subscriptions[topic] = qos

    def unsubscribe(self, topic, *, timeout=10):
        with self._condition:
            self._wait_for_subscription_ack(self.client.unsubscribe(topic), timeout)
            self._subscriptions.pop(topic, None)

    def _wait_for_subscription_ack(self, request, timeout):
        rc, mid = request
        if rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError("MQTT subscription change could not be queued")
        generation = self._generation
        self._pending.add(mid)
        try:
            if not self._condition.wait_for(
                lambda: mid in self._results or not self._connected or generation != self._generation, timeout
            ):
                raise TimeoutError("MQTT subscription acknowledgement timed out")
            if generation != self._generation or not self._results.get(mid, False):
                raise ConnectionError("MQTT subscription change was not confirmed")
        finally:
            self._pending.discard(mid)
            self._results.pop(mid, None)

    def publish(self, topic, payload, *, qos=1, retain=False, timeout=10, properties=None):
        if self.version != 5 and properties is not None:
            raise ValueError("PUBLISH properties require MQTT 5")
        with self._condition:
            if not self._connected:
                raise ConnectionError("MQTT client is disconnected")
        info = self.client.publish(topic, payload, qos=qos, retain=retain, properties=properties)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError("MQTT publish failed")
        info.wait_for_publish(timeout=timeout)
        if not info.is_published():
            raise TimeoutError("MQTT publish did not complete before deadline")
        with self._condition:
            failure = self._publish_failures.pop(info.mid, None)
        if failure:
            raise ConnectionError(f"MQTT publish rejected by broker: {failure}")
        return info.mid

    def receive(self, timeout=None):
        return self._queue.get(timeout=timeout)

    def process(self, delivery, handler, *, group, deduplication: DeliveryDeduplication, identity=None):
        """Apply the handler and acknowledge; return busy for an owned delivery that should be retried."""
        if not group:
            raise ValueError("deduplication requires a consumer group")
        self._check_delivery(delivery)
        identifier = identity(delivery) if identity is not None else sha256(delivery.payload).hexdigest()
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("a delivery identity must be a non-empty string")
        claim = deduplication.begin("mqtt", group, delivery.topic, identifier)
        if claim.state == "busy":
            return "busy"
        if claim.state == "completed":
            self.ack(delivery)
            return "duplicate"
        try:
            handler(delivery)
            claim.complete()
        except BaseException:
            claim.release()
            raise
        self.ack(delivery)
        return "processed"

    def ack(self, delivery):
        with self._condition:
            self._check_delivery(delivery)
            if delivery.qos and self.client.ack(delivery.message_id, delivery.qos) != mqtt.MQTT_ERR_SUCCESS:
                raise ConnectionError("MQTT acknowledgement failed")

    def _check_delivery(self, delivery):
        with self._condition:
            if (not self._connected or delivery.generation != self._generation
                    or delivery.receiver_id != self._receiver_id):
                raise ConnectionError("delivery belongs to a different connection")

    def start_heartbeat(self, *, topic=None, interval=30, timeout=5, history_size=100):
        monitor = HeartbeatMonitor(self, topic or "$heartbeat/" + self.client_id, interval=interval,
                                   timeout=timeout, history_size=history_size)
        with self._condition:
            if self._monitor is not None and self._monitor.running:
                raise RuntimeError("heartbeat monitor already started")
            self._monitor = monitor
            monitor.start()
        return monitor

    def status(self):
        with self._condition:
            return {"connected": self._connected, "received": self._received, "overflow": self._dropped,
                    "queued": self._queue.qsize(), "reconnections": self._reconnections}

    def close(self):
        with self._condition:
            monitor = self._monitor
            self._monitor = None
        if monitor is not None:
            monitor.stop()
        self.client.disconnect()
        self.client.loop_stop()
