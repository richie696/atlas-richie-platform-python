# atlas-richie-vector-neo4j

Give `Neo4jStore` a driver, an adapter-owned node label, a fixed embedding
dimension and a database. Call `ensure_index()` to create a uniqueness
constraint on application IDs. Exact search applies the complete ACL predicate
in Cypher before ranking visible nodes by native cosine similarity. Query cost
therefore grows with the number of visible vectors. Requires Neo4j 5.18+.

Set `ATLAS_RICHIE_NEO4J_URL` and optionally `ATLAS_RICHIE_NEO4J_USER` and
`ATLAS_RICHIE_NEO4J_PASSWORD` for the isolated integration test.
