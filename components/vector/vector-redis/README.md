# atlas-richie-vector-redis

Use `RedisVectorStore(url, index, dimension)` with Redis Search, then call
`ensure_index()`. Each index owns a distinct HASH prefix. The adapter stores
precomputed FLOAT32 vectors and uses FLAT cosine KNN search. The result score
is 1 − cosine distance / 2. Tenant and ACL filters are applied in the KNN
query. Scalar membership and array overlap use separate typed TAG tokens.
Numeric range queries are unsupported and raise a capability error.

Set `ATLAS_RICHIE_REDISEARCH_URL` to run integration tests on Redis Stack.
Each run owns a unique index and drops its HASH keys on completion.
