"""SQL resource steps for column, table, schema and database isolation."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from itertools import zip_longest

from sqlalchemy import Table, create_engine, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection
from sqlalchemy.schema import CreateSchema

from atlas_richie.tenant_core import IsolationMode, TenantInfo


class SqlTenantResources:
    """Application-supplied tables are ordered by FK dependency.

    resolve_url is a deployment-owned mapping from logical datasource name to
    a database URL. It may read a SecretReference via VaultSecretClient.get().
    Only the logical name is persisted by TenantLifecycle.
    """

    def __init__(self, tables: Callable[[TenantInfo], Mapping[str, Table]], *,
                 resolve_url: Callable[[str], str] | None = None, batch_size: int = 256):
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self.tables = tables
        self.resolve_url = resolve_url
        self.batch_size = batch_size

    @contextmanager
    def _connection(self, control: Connection, tenant: TenantInfo) -> Iterator[Connection]:
        if tenant.mode != IsolationMode.DATABASE:
            yield control
            return
        if self.resolve_url is None or not tenant.data_source_name:
            raise ValueError("database-isolated tenant needs a bound datasource")
        engine = create_engine(self.resolve_url(tenant.data_source_name), hide_parameters=True)
        try:
            with engine.begin() as connection:
                yield connection
        finally:
            engine.dispose()

    def _bindings(self, tenant: TenantInfo) -> Mapping[str, Table]:
        tables = self.tables(tenant)
        if not tables:
            raise ValueError("no tables configured for tenant")
        for table in tables.values():
            if not len(table.primary_key):
                raise ValueError("tenant migration requires a stable primary key")
            if tenant.mode == IsolationMode.COLUMN and "tenant_id" not in table.c:
                raise ValueError("shared tables require a tenant_id column")
            if tenant.mode == IsolationMode.TABLE and not table.name.endswith("_" + tenant.table_suffix):
                raise ValueError("table suffix differs from the tenant binding")
            if tenant.mode == IsolationMode.SCHEMA and table.schema != tenant.schema_name:
                raise ValueError("table schema differs from the tenant binding")
        return tables

    def prepare(self, connection: Connection, target: TenantInfo) -> None:
        tables = self._bindings(target)
        with self._connection(connection, target) as dest:
            if target.mode == IsolationMode.SCHEMA:
                dest.execute(CreateSchema(target.schema_name, if_not_exists=True))
            for table in tables.values():
                table.create(dest, checkfirst=True)

    @staticmethod
    def _rows(table: Table, tenant: TenantInfo):
        query = select(table).order_by(*table.primary_key)
        if tenant.mode == IsolationMode.COLUMN:
            query = query.where(table.c.tenant_id == tenant.tenant_id)
        return query

    def _pairs(self, source: TenantInfo, target: TenantInfo):
        origins, targets = self._bindings(source), self._bindings(target)
        if origins.keys() != targets.keys():
            raise ValueError("tenant table sets differ")
        for logical, dest in targets.items():
            origin = origins[logical]
            if set(origin.c.keys()) != set(dest.c.keys()) or origin.primary_key.columns.keys() != dest.primary_key.columns.keys():
                raise ValueError(f"tenant table columns or primary key differ: {logical}")
            yield origin, dest

    def copy(self, connection: Connection, source: TenantInfo, target: TenantInfo) -> None:
        with self._connection(connection, source) as src, self._connection(connection, target) as dst:
            insert = {"postgresql": pg_insert, "sqlite": sqlite_insert}[dst.dialect.name]
            for origin, dest in self._pairs(source, target):
                # A remote commit can precede the durable checkpoint. On replay,
                # retained rows are checked against the source by verify().
                statement = insert(dest).on_conflict_do_nothing(index_elements=list(dest.primary_key))
                with src.execute(self._rows(origin, source).execution_options(yield_per=self.batch_size)) as rows:
                    for batch in rows.mappings().partitions(self.batch_size):
                        dst.execute(statement, [dict(row) for row in batch])

    def verify(self, connection: Connection, source: TenantInfo | None, target: TenantInfo) -> None:
        with self._connection(connection, target) as dst:
            if source is None:
                for dest in self._bindings(target).values():
                    if dst.execute(self._rows(dest, target).limit(1)).first() is not None:
                        raise ValueError("new tenant destination already contains rows")
                return
            with self._connection(connection, source) as src:
                for origin, dest in self._pairs(source, target):
                    with src.execute(self._rows(origin, source).execution_options(yield_per=self.batch_size)) as before, \
                         dst.execute(self._rows(dest, target).execution_options(yield_per=self.batch_size)) as after:
                        for left, right in zip_longest(before.mappings(), after.mappings()):
                            if left != right:
                                raise ValueError(f"tenant data verification failed for {dest.name}")
