from concurrent.futures import ThreadPoolExecutor

import uuid

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateSchema, DropSchema

from atlas_richie.persistence_sqlalchemy.tenant_lifecycle import TenantDestination, TenantLifecycle, TenantPhase
from atlas_richie.tenant_core import IsolationMode, TenantStatus


@pytest.mark.parametrize("backend", ["sqlite", "pg"])
def test_migration_failure_restart_and_concurrent_workers(tmp_path, request, backend):
    engine = create_engine(request.getfixturevalue("requires_pg") if backend == "pg" else f"sqlite:///{tmp_path}/db")
    schema = "lifecycle_" + uuid.uuid4().hex
    if backend == "pg":
        with engine.begin() as conn:
            conn.execute(CreateSchema(schema))
        engine = engine.execution_options(schema_translate_map={None: schema})
    metadata = MetaData()
    shared = Table("tenant_test_source", metadata, Column("tenant", Integer), Column("value", Integer))
    target = Table("tenant_test_target", MetaData(), Column("value", Integer, primary_key=True))
    class Resources:
        fail = True

        def prepare(self, conn, info):
            if info.mode == IsolationMode.TABLE:
                target.create(conn, checkfirst=True)

        def copy(self, conn, old, new):
            for row in conn.scalars(select(shared.c.value).where(shared.c.tenant == old.tenant_id)):
                conn.execute(insert(target).values(value=row))
            if self.fail:
                raise RuntimeError("copy interrupted")

        def verify(self, conn, old, new):
            if old:
                assert conn.scalars(select(target.c.value)).all() == [71]
    res = Resources()
    registry = TenantLifecycle(engine, res)
    try:
        registry.metadata.create_all(engine)
        metadata.create_all(engine)
        registry.provision(7, TenantDestination(IsolationMode.COLUMN))
        assert registry.get_tenant_info(7).status == TenantStatus.PROVISIONING
        assert registry.reconcile(7) == TenantPhase.VERIFY
        assert registry.reconcile(7) == TenantPhase.ACTIVE
        with engine.begin() as conn:
            conn.execute(insert(shared), [{"tenant": 7, "value": 71}, {"tenant": 8, "value": 81}])
        dest = TenantDestination(IsolationMode.TABLE, "orders_7")
        registry.migrate(7, dest)
        assert registry.get_tenant_info(7).status == TenantStatus.MIGRATING
        with pytest.raises(IntegrityError):
            registry.provision(8, dest)
        assert not registry.exists(8)
        assert registry.reconcile(7) == TenantPhase.COPY
        with pytest.raises(RuntimeError):
            registry.reconcile(7)
        with engine.connect() as conn:
            assert not conn.scalars(select(target.c.value)).all()
        resumed = TenantLifecycle(engine, res)
        assert resumed.pending() == (7,)
        res.fail = False
        with ThreadPoolExecutor(2) as pool:
            phases = list(pool.map(resumed.reconcile, [7, 7]))
        assert set(phases) == {TenantPhase.VERIFY, TenantPhase.ACTIVE}
        assert resumed.get_tenant_info(7) == dest.info(7, TenantStatus.ACTIVE)
        with pytest.raises(ValueError):
            resumed.migrate(7, TenantDestination(IsolationMode.COLUMN))
    finally:
        target.metadata.drop_all(engine)
        metadata.drop_all(engine)
        registry.metadata.drop_all(engine)
        if backend == "pg":
            with engine.begin() as conn:
                conn.execute(DropSchema(schema))
        engine.dispose()


def test_sql_resource_replay_and_database_cutover(tmp_path):
    from atlas_richie.persistence_sqlalchemy.tenant_resources import SqlTenantResources
    from sqlalchemy import update

    def table(name):
        return Table(name, MetaData(), Column("tenant_id", Integer, primary_key=True),
                     Column("id", Integer, primary_key=True), Column("value", Integer))

    shared, split, dedicated = table("docs"), table("docs_t7"), table("docs")
    db_url = f"sqlite:///{tmp_path}/dedicated"
    control = create_engine(f"sqlite:///{tmp_path}/control")
    dest = create_engine(db_url)
    bindings = {IsolationMode.COLUMN: shared, IsolationMode.TABLE: split, IsolationMode.DATABASE: dedicated}
    resources = SqlTenantResources(lambda info: {"docs": bindings[info.mode]},
                                   resolve_url=lambda key: { "tenant7": db_url }[key], batch_size=1)
    lifecycle = TenantLifecycle(control, resources)
    lifecycle.metadata.create_all(control)
    try:
        lifecycle.provision(7, TenantDestination(IsolationMode.COLUMN))
        lifecycle.reconcile(7)
        lifecycle.reconcile(7)
        with control.begin() as conn:
            conn.execute(insert(shared), [{"tenant_id": 7, "id": 3, "value": 5},
                                          {"tenant_id": 8, "id": 3, "value": 99}])
        for target in (TenantDestination(IsolationMode.TABLE, "t7"), TenantDestination(IsolationMode.DATABASE, "tenant7")):
            lifecycle.migrate(7, target)
            lifecycle.reconcile(7)
            lifecycle.reconcile(7)
            # Replaying a copy after an ambiguous remote commit must be harmless.
            with control.begin() as conn:
                resources.copy(conn, lifecycle.get_tenant_info(7), target.info(7, TenantStatus.MIGRATING))
            if target.mode == IsolationMode.DATABASE:
                with dest.begin() as conn:
                    conn.execute(update(dedicated).values(value=6))
                with pytest.raises(ValueError, match="verification"):
                    lifecycle.reconcile(7)
                assert lifecycle.get_tenant_info(7).mode == IsolationMode.TABLE
                with dest.begin() as conn:
                    conn.execute(update(dedicated).values(value=5))
            assert lifecycle.reconcile(7) == TenantPhase.ACTIVE
        with dest.connect() as conn:
            assert conn.execute(select(dedicated)).all() == [(7, 3, 5)]
        with control.connect() as conn:
            assert len(conn.execute(select(shared)).all()) == 2
    finally:
        control.dispose()
        dest.dispose()
