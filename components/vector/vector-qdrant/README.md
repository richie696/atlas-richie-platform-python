# atlas-richie-vector-qdrant

Call `QdrantStore(endpoint, collection, dimension, api_key=...)`, then
`ensure_collection()` to create or verify an unnamed dense cosine collection.
Use one dedicated collection per store. The adapter stores text records with
precomputed vectors, preserves application IDs and converts cosine scores to
the normalized interval [0, 1]. Set query filters through the vector-core API.

Scalar equality, membership, array overlap, numeric ranges, existence and
boolean composition are evaluated by Qdrant during retrieval. Each upsert
maintains typed filter fields together with the payload. This layout requires
records written by this adapter. Read-after-delete counts reflect the IDs
observed immediately before deletion.

Set `ATLAS_RICHIE_QDRANT_URL` to run integration tests. The tests create and
remove their own collection. To use a protected instance, also set
`ATLAS_RICHIE_QDRANT_API_KEY`.
