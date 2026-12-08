# atlas-richie-nats

Use `await NatsBus.connect(servers, **options)` with nats-py authentication,
TLS and reconnect settings. Core NATS supports byte messages, headers,
queue subscriptions and request/reply. Provision streams through the
JetStream management client at `bus.jetstream`. Use `persist` for a broker
receipt and optional deduplication ID. Set up the source and dead-letter
streams before starting a durable pull consumer. Handlers are at-least-once.
The consumer acknowledges after handler success or confirmed transfer to the
dead-letter subject. `status()` returns broker-side pending and delivery
counts. Close consumers and drain the bus on shutdown.

Use `ack_wait` (seconds) and `max_ack_pending` to bound broker redelivery
and in-flight work. Rebinding a durable checks the stored filter and ACK
configuration. Its filter must exclude the dead-letter subject. A failed
dead-letter publish leaves the source pending for the broker to redeliver.

The integration suite requires a JetStream-enabled `ATLAS_NATS_TEST_URL`
and manages two unique streams for each run.

Pass a platform `Instrumentation` instance as `instrumentation=` when
connecting to create OpenTelemetry spans and metrics. Core publish/subscribe,
RPC and JetStream propagate W3C trace headers and the current request ID.
RPC handlers use SERVER spans. A failed durable handler and any resulting
dead-letter publish remain on the original trace. Failure spans carry the
fixed status description `NATS_OPERATION_FAILED`.

For consumer deduplication pass `deduplication=DeliveryDeduplication(store)`
to `consumer`, with a messaging-core `MemoryClaims` shared within one process
or `RedisClaims` shared across worker processes. Keys include stream, durable
and subject. The Java `nats-message-id` header takes precedence over
`Nats-Msg-Id`; the fallback is the JetStream sequence. A worker encountering
an active lease returns `busy` and requests redelivery. A confirmed completion
returns `duplicate` and acknowledges without calling the handler. On success
the completion marker is written before ACK, so a lost ACK replays safely.

Size the processing lease above the handler deadline and the completion
retention above the replay window. A crash after a business write and before
the completion marker can replay the write. Use an idempotency key accepted
by the business datastore when that write must occur exactly once. Set
`ATLAS_RICHIE_MESSAGING_REDIS_URL` alongside `ATLAS_NATS_TEST_URL` for the
two-connection Redis competition and lost-ACK tests.

Use `ensure_stream(bus.jetstream, name, subjects, max_age=..., storage=...)`
during deployment to create the stream or verify its declared settings. A
configuration mismatch raises before existing stream data or retention is changed.

To collect messages abandoned by a separate bounded-redelivery consumer,
bind `MaxDeliveryAdvisories.bind(bus, source=..., consumer=..., advisory_stream=...,
durable=..., target=..., subject=...)` before starting that consumer. The
advisory stream durably stores its MAX_DELIVERIES events. Call
`await forwarder.process_one()` in the worker loop. It retrieves the original
by stream sequence, forwards it with source metadata and a stable deduplication ID,
then acknowledges the advisory. A failed transfer is redelivered. Size the source
retention for recovery and the destination deduplication window for retries.
