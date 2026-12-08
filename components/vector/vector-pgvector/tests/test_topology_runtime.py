from contextlib import nullcontext
from uuid import uuid4

import psycopg
from atlas_richie.vector_core import (
    VectorErrorCategory,
    VectorQueryRequest,
    VectorQueryResolver,
    VectorRecord,
    VectorStoreDefinition,
    VectorStoreDiagnostics,
    VectorStoreHealthStatus,
    VectorTopologyRuntime,
)
from atlas_richie.vector_pgvector import PgVectorProperties, PgVectorStore
from psycopg import sql


def test_named_stores_route_writes_and_searches_to_distinct_tables(pg_dsn, table_name):
    archive_table = f"vt_{uuid4().hex[:12]}"

    def create_store(name, table, dsn):
        store = PgVectorStore(
            PgVectorProperties(dsn=dsn, table=table, dimension=3, index_type="none"),
            store_id=name,
        )
        try:
            store.ensure_schema()
        except BaseException:
            store.close()
            raise
        return store

    try:
        with VectorTopologyRuntime.start(
            connections={"postgres": lambda: nullcontext(pg_dsn)},
            stores=[
                VectorStoreDefinition(
                    "products",
                    "postgres",
                    lambda dsn: create_store("products", table_name, dsn),
                ),
                VectorStoreDefinition(
                    "archive",
                    "postgres",
                    lambda dsn: create_store("archive", archive_table, dsn),
                ),
            ],
        ) as runtime:
            diagnostics = VectorStoreDiagnostics(
                runtime,
                {
                    "products": PgVectorStore.health_check,
                    "archive": PgVectorStore.health_check,
                },
            )
            assert diagnostics.check_all().status is VectorStoreHealthStatus.UP
            for name in ("products", "archive"):
                store = runtime.require_store(name)
                store.upsert(
                    [VectorRecord.text("kb", name, id=name, vector=(1.0, 0.0, 0.0))]
                )
            for name in ("products", "archive"):
                store = runtime.require_store(name)
                query = VectorQueryResolver(
                    score_semantics=store.score_semantics()
                ).resolve(VectorQueryRequest.of("lookup"))
                assert [
                    result.id for result in store.search((1.0, 0.0, 0.0), query)
                ] == [name]
            with psycopg.connect(pg_dsn) as conn:
                conn.execute(
                    sql.SQL("DROP TABLE {}").format(sql.Identifier(archive_table))
                )
            report = diagnostics.check_all()
            assert report.status is VectorStoreHealthStatus.DEGRADED
            assert (
                report.stores[1].error_category is VectorErrorCategory.STORE_NOT_FOUND
            )
    finally:
        with psycopg.connect(pg_dsn) as conn:
            conn.execute(
                sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(archive_table))
            )
