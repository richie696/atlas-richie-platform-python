# atlas-richie-mongodb

Bind `DocumentRepository` to a PyMongo collection, optionally passing tenant
and actor suppliers. Inserts set audit fields; reads, updates and deletes
scope by tenant and deletion state. Mutation methods reserve identity,
tenant and audit fields. Logical removal is the default. Page numbers start
at one and sorting uses the document ID as a tie-breaker. Compound indexes
can include a tenant prefix. Native MongoDB IDs are unique across a collection.

`count(criteria)` and `update_many(criteria, values=..., increments=..., unset=...)`
apply the same tenant and deletion filters. A bulk update requires a filter.
Create a single-field TTL index with
`ensure_index([("expiresAt", 1)], expireAfterSeconds=60)`. MongoDB applies
that expiry policy to the whole collection.

Use `repository.transaction(callback)` on a replica set or sharded cluster.
Pass the callback session to each operation and keep external side effects
outside it, since the driver retries transient transaction failures. Set
`ATLAS_MONGO_TEST_URI` to test against an isolated local replica set.

Pass `runtime=MongoRuntime(breaker=breaker, instrumentation=otel, slow_seconds=0.5)`
to monitor document operations. The platform Sentinel circuit breaker can reject
an operation before PyMongo sends it. Callers receive the rejection and can
choose a fallback. Slow warnings contain the operation name and elapsed time.
OpenTelemetry reports a fixed error description and timing even when tracing
is sampled out. A transaction callback may run multiple times; measurements
apply to the individual database operations performed in each attempt.

`MongoObjectCache(collection, tenant=..., runtime=...)` stores BSON values in
a dedicated collection. Call `put(key, value, ttl=timedelta(...))`,
`get(key, default=...)`, or `invalidate(key)`. Call `ensure_expiry_index()`
for server-side eviction. Reads check expiry immediately, including the
interval before MongoDB's TTL monitor removes the document.
