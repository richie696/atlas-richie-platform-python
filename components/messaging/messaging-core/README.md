# atlas-richie-messaging-core

Register application-owned binder callables with `MessagePublisher`. A binder
receives a resolved topic, serialized event bytes and headers, and raises on
failure. Topic aliases, explicit binders and delayed-message headers are
supported. The actual transport must implement delayed delivery. Republishing
preserves identity and increments the retry count. Event contents are JSON
encoded and represented in the envelope as Base64.

`MessageHandler` applies canary selection before acquiring a per-consumer-group
claim. Choose `MemoryClaims` or inject a Redis client into `RedisClaims` for
shared claims. Set the TTL longer than the maximum processing time. Handler
failure releases only its own claim, so the broker can redeliver the event.

For a Java Messaging consumer, set `envelope_topic_alias=True` to put the
binding alias in `MessageEvent.topic` while sending to the resolved destination.
`send(..., content_class_name="java.util.LinkedHashMap")` sets optional Java
type metadata, which survives decoding and republishing. `RedisClaims` uses
Redis SET NX with expiry and owner-checked deletion. Run its two-client test by
setting `ATLAS_RICHIE_MESSAGING_REDIS_URL` to a disposable Redis database.

`DeliveryDeduplication(store, lease=120, retention=86400)` supports transports
that need to distinguish a competing worker from a previously completed
delivery. `begin(*identity)` reports `acquired`, `busy` or `completed`.
The acquired owner calls `complete()` before ACK, or `release()` before retry.
Expired owners cannot finalize or release a successor's lease. Lease and
retention values are in seconds.

### Apache Pulsar

Install `atlas-richie-messaging-core[pulsar]` for the native SDK transport.
The binder owns its client and caches one producer per destination. Synchronous
publishing returns after broker acknowledgement. Use a shared subscription
for broker-side delayed delivery.

```python
from atlas_richie.messaging_core import DeliveryDeduplication, MemoryClaims, MessagePublisher
from atlas_richie.messaging_core.pulsar import PulsarBinder, consume_one

with PulsarBinder("pulsar://localhost:6650") as binder:
    topic = "persistent://public/default/orders"
    publisher = MessagePublisher({"pulsar": binder}, default="pulsar")
    with binder.subscribe(topic, "billing") as consumer:
        publisher.send(topic, {"id": 12}, delay_ms=1000)
        consume_one(consumer, lambda event, props: print(event.value()),
                    timeout_ms=10000, deduplication=DeliveryDeduplication(MemoryClaims()))
```

The adapter sends headers as Pulsar string properties and translates `x-delay`
into the SDK's delivery deadline. A handler failure requests redelivery; success
is acknowledged after the optional completion marker is stored. Share Redis
claims across instances when using that marker. The application owns business
side-effect idempotency if it can fail between applying an effect and recording
completion. Set `ATLAS_RICHIE_PULSAR_URL` to run the real broker test.

Local acceptance used Apache Pulsar 4.0.7 with BookKeeper and Python SDK 3.13.0.
The broker delayed a persistent message, redelivered its original envelope
after negative acknowledgement and retained the subscription until unsubscribe.
