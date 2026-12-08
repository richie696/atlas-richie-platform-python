# atlas-richie-vector-milvus

Use `MilvusStore(url, collection, dimension, token=..., database=...)` and
`ensure_collection()` with Milvus REST v2. The collection uses a VarChar
application ID, dense cosine vectors and dynamic fields for text payloads
and exact-match metadata tokens. Boolean tenant/ACL predicates run inside
the vector search. Unsupported metadata operators raise a capability error.
Read operations request strong consistency.

Set `ATLAS_RICHIE_MILVUS_URL` (and optionally `ATLAS_RICHIE_MILVUS_TOKEN`)
to run the isolated collection lifecycle test.
