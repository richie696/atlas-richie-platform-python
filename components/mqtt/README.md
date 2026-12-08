# atlas-richie-mqtt

Construct `MqttBus(version=5)` or use `version=311` for MQTT 3.1.1. Supply a
TLS context and credentials if required. `connect`, `subscribe` and `publish`
wait for the protocol stage appropriate for their QoS. Subscriptions are restored
on reconnection. Read bounded deliveries with `receive`, acknowledge after
processing with `ack` and release the network thread with `close`. Monitor
queue overflow with `status()`. Durability across process restarts depends on
broker sessions and client configuration.

Use `unsubscribe(topic)` to wait for UNSUBACK and remove the topic from
reconnection subscriptions. A delivery can be acknowledged only through its
receiving client and connection generation. Supply `will=Will(topic, payload,
qos=1, retain=False)` to register a broker-published offline message on CONNECT.

Set `ATLAS_MQTT_TEST_HOST` and optionally `ATLAS_MQTT_TEST_PORT` to run the
integration suite against a local broker.

Call `monitor = bus.start_heartbeat(topic="devices/heartbeat", interval=30)`
to publish periodic QoS 1 heartbeats containing client ID, time and sequence.
`monitor.snapshot()` contains a bounded sample history, confirmed broker ACK
latency, failed probe rate and health. The default topic is `$heartbeat/<client-id>`.
These samples measure the MQTT session including broker processing time.
`bus.close()` joins the monitor thread.

To filter repeated deliveries across consumers, use
`bus.process(delivery, handler, group="workers", deduplication=policy)`.
Build `policy` with messaging-core `DeliveryDeduplication(MemoryClaims())`
for one process or `DeliveryDeduplication(RedisClaims(client))` for a shared
group. By default the identity combines group, topic and SHA-256 of the
payload; pass `identity=lambda delivery: ...` when equal payloads can
represent separate business events. A `busy` result keeps the message
unacknowledged; retain the delivery and retry it after the owner finishes.
Handler failure releases its claim. Size the lease above the handler deadline.

For a persistent MQTT 5 session use a stable client ID, `clean_start=False`
and Paho CONNECT `properties` with a positive `SessionExpiryInterval`.
`publish(properties=...)` accepts Paho PUBLISH properties including message
expiry, correlation data, response topic and user properties; the receiving
application reads them from `delivery.properties`. Set
`ATLAS_RICHIE_MESSAGING_REDIS_URL` for the cross-client Redis filter test.
