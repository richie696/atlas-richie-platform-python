# atlas-richie-vector-weaviate

Pass a connected Weaviate v4 client, capitalized collection name and dimension
to `WeaviateStore`. The caller configures transport, authentication and query
timeouts on the client. Use `ensure_collection()` to create the adapter schema
with self-provided dense vectors and cosine distance. Writes use stable UUIDs
derived from application IDs. ACL predicates run in the gRPC near-vector query.
The client remains caller-owned unless constructed with `own_client=True`.

The integration test needs `ATLAS_RICHIE_WEAVIATE_HOST`, with optional
`ATLAS_RICHIE_WEAVIATE_HTTP_PORT` and `ATLAS_RICHIE_WEAVIATE_GRPC_PORT` for
a local test service. Each run removes its own uniquely named collection.
