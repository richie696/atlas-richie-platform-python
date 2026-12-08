"""Optional conformance assertions for the platform vector SPI."""


def assert_text_store_contract(store, *, numeric_ranges=False):
    """Run with an empty disposable store owned by the caller."""
    from atlas_richie.vector_core import VectorDiversificationOptions, VectorQueryRequest, VectorQueryResolver, VectorRecord
    from atlas_richie.vector_core.filters import and_, contains_any, eq, exists, in_, not_, or_, range_

    def record(key, vec, **metadata):
        return VectorRecord.text("idx", key, id=key, vector=vec, metadata=metadata)

    assert store.upsert([record("denied", (1, 0), tenant=2, teams=["ops"]),
                         record("malformed", (1, 0), tenant=[1], teams="ops"),
                         record("allowed", (0, 1), tenant=1, teams=["ops"], optional=None)]) == 3
    resolver = VectorQueryResolver(score_semantics=store.score_semantics())
    def search(filter, min_score=0):
        query = resolver.resolve(VectorQueryRequest(query="test", top_k=1, candidate_limit=1,
                                                    filter=filter, min_score=min_score))
        return store.search((1, 0), query)
    acl = and_(eq("tenant", 1), contains_any("teams", ["ops"]))
    assert search(acl)[0].id == "allowed"
    assert search(acl)[0].score == 0.5
    assert search(acl, 0.6) == []
    assert search(and_(in_("tenant", [1]), exists("optional")))[0].id == "allowed"
    if numeric_ranges:
        assert search(range_("tenant", 1, 1))[0].id == "allowed"
    with_vectors = resolver.resolve(VectorQueryRequest(query="test", filter=acl,
                                     diversification=VectorDiversificationOptions(include_vectors=True)))
    assert store.search((1, 0), with_vectors)[0].vector == (0., 1.)
    assert search(and_(not_(exists("optional")), or_(eq("tenant", 2), eq("tenant", 5))))[0].id == "denied"
    assert store.upsert([record("allowed", (1, 0), tenant=1, teams=["dev"])]) == 1
    assert not search(acl)
    assert store.delete(["allowed", "allowed", "absent"]) == 1
    assert store.delete(["allowed"]) == 0


def assert_eventually_consistent_text_store(store, *, timeout=90):
    """Probe a provisioned, two-dimensional cosine store using unique IDs.

    A per-run metadata value scopes every search. Poll until committed writes
    become searchable, check ACL revocation, and delete only this run's IDs.
    The caller owns the collection and the connection.
    """
    import math
    import time
    from uuid import uuid4

    from atlas_richie.vector_core import (
        VectorDiversificationOptions, VectorQueryRequest, VectorQueryResolver, VectorRecord,
    )
    from atlas_richie.vector_core.filters import and_, contains_any, eq

    run = uuid4().hex
    hidden, visible = run + "-h", run + "-v"
    resolver = VectorQueryResolver(score_semantics=store.score_semantics())
    scope = eq("run", run)
    acl = and_(scope, eq("tenant", 1), contains_any("teams", ["ops"]))

    def record(key, vector, tenant, team):
        return VectorRecord.text("test", key, id=key, vector=vector,
                                 metadata={"run": run, "tenant": tenant, "teams": [team]})

    def query(predicate, min_score=0):
        return resolver.resolve(VectorQueryRequest(
            "test", top_k=1, candidate_limit=1, min_score=min_score, filter=predicate,
            diversification=VectorDiversificationOptions(include_vectors=True),
        ))

    def await_ids(search, expected):
        deadline = time.monotonic() + timeout
        while True:
            hits = store.search((1., 0.), search)
            ids = [hit.id for hit in hits]
            if ids == expected:
                return hits
            if time.monotonic() >= deadline:
                raise AssertionError(f"expected {expected}, last received {ids}")
            time.sleep(.5)

    try:
        assert store.upsert([record(hidden, (1., 0.), 2, "ops"),
                             record(visible, (0., 1.), 1, "ops")]) == 2
        await_ids(query(scope), [hidden])
        hit, = await_ids(query(acl), [visible])
        assert math.isclose(hit.score, .5, abs_tol=.001)
        assert hit.vector == (0., 1.)
        assert store.search((1., 0.), query(acl, .75)) == []

        assert store.upsert([record(visible, (0., 1.), 1, "dev")]) == 1
        await_ids(query(and_(scope, contains_any("teams", ["dev"]))), [visible])
        await_ids(query(acl), [])
        assert store.delete([hidden, hidden, visible]) == 2
        await_ids(query(scope), [])
    finally:
        store.delete([hidden, visible])
