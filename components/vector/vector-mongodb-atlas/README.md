# atlas-richie-vector-mongodb-atlas

Pass a dedicated PyMongo collection and vector dimension to `AtlasVectorStore`.
The backend must support Atlas Vector Search with exact nearest-neighbour
queries. `ensure_index()` creates a cosine index and its ACL filter field
and waits until the service reports it queryable. Search is eventually
consistent after writes. The caller owns client connection and credentials.

The integration test creates a temporary collection in
`ATLAS_RICHIE_ATLAS_TEST_DATABASE` on `ATLAS_RICHIE_ATLAS_URL` and drops it
on exit. The database must permit search index management.
