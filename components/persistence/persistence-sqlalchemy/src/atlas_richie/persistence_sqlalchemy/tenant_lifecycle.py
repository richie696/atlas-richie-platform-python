"""Durable tenant routing changes and restartable resource reconciliation."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from sqlalchemy import BigInteger, Column, Integer, MetaData, String, Table, insert, select, update
from sqlalchemy.engine import Connection, Engine

from atlas_richie.tenant_core import IsolationMode, TenancyRouter, TenantInfo, TenantStatus


class TenantPhase(StrEnum):
    PREPARE = "prepare"
    COPY = "copy"
    VERIFY = "verify"
    ACTIVE = "active"


_LEVEL = (IsolationMode.COLUMN, IsolationMode.TABLE, IsolationMode.SCHEMA, IsolationMode.DATABASE)


@dataclass(frozen=True, slots=True)
class TenantDestination:
    mode: IsolationMode
    name: str | None = None

    def info(self, tenant_id: int, status: TenantStatus) -> TenantInfo:
        if self.mode == IsolationMode.COLUMN and self.name is not None:
            raise ValueError("column isolation uses the shared datasource")
        info = TenantInfo(
            tenant_id, self.mode, status=status,
            table_suffix=self.name if self.mode == IsolationMode.TABLE else None,
            schema_name=self.name if self.mode == IsolationMode.SCHEMA else None,
            data_source_name=self.name if self.mode == IsolationMode.DATABASE else None,
        )
        TenancyRouter().resolve(info)
        return info


class TenantResources(Protocol):
    """Idempotent application DDL/data operations. Resolve logical datasource names at execution."""

    def prepare(self, connection: Connection, target: TenantInfo) -> None: ...
    def copy(self, connection: Connection, source: TenantInfo, target: TenantInfo) -> None: ...
    def verify(self, connection: Connection, source: TenantInfo | None, target: TenantInfo) -> None: ...


class TenantLifecycle:
    """SQL-backed TenantInfoProvider. Each reconcile call commits one checkpoint."""

    def __init__(self, engine: Engine, resources: TenantResources) -> None:
        self.engine = engine
        self.resources = resources
        self.metadata = MetaData()
        self.tenants = Table(
            "tenant_lifecycle", self.metadata,
            Column("tenant_id", BigInteger, primary_key=True, autoincrement=False),
            Column("mode", String(16)), Column("name", String(128)),
            Column("target_mode", String(16), nullable=False), Column("target_name", String(128)),
            Column("phase", String(16), nullable=False), Column("revision", Integer, nullable=False),
        )
        self.reservations = Table(
            "tenant_route_reservation", self.metadata,
            Column("mode", String(16), primary_key=True),
            Column("name", String(128), primary_key=True), Column("tenant_id", BigInteger, nullable=False),
        )

    def _reserve(self, connection: Connection, tenant_id: int, target: TenantDestination) -> None:
        if target.mode != IsolationMode.COLUMN:
            connection.execute(insert(self.reservations).values(
                mode=target.mode, name=target.name, tenant_id=tenant_id))

    def provision(self, tenant_id: int, target: TenantDestination) -> None:
        target.info(tenant_id, TenantStatus.PROVISIONING)
        with self.engine.begin() as conn:
            conn.execute(insert(self.tenants).values(
                tenant_id=tenant_id, target_mode=target.mode, target_name=target.name,
                phase=TenantPhase.PREPARE, revision=0))
            self._reserve(conn, tenant_id, target)

    def migrate(self, tenant_id: int, target: TenantDestination) -> None:
        target.info(tenant_id, TenantStatus.MIGRATING)
        lower_modes = _LEVEL[:_LEVEL.index(target.mode)]
        table = self.tenants
        with self.engine.begin() as conn:
            changed = conn.execute(update(table).where(
                table.c.tenant_id == tenant_id, table.c.phase == TenantPhase.ACTIVE,
                table.c.mode.in_(lower_modes),
            ).values(target_mode=target.mode, target_name=target.name, phase=TenantPhase.PREPARE,
                     revision=table.c.revision + 1))
            if changed.rowcount != 1:
                raise ValueError("migration requires an active tenant and a higher isolation level")
            self._reserve(conn, tenant_id, target)

    def get_tenant_info(self, tenant_id: int) -> TenantInfo | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(self.tenants).where(self.tenants.c.tenant_id == tenant_id)).mappings().one_or_none()
        if row is None:
            return None
        if row["mode"] is None:
            return TenantDestination(IsolationMode(row["target_mode"]), row["target_name"]).info(
                tenant_id, TenantStatus.PROVISIONING)
        status = TenantStatus.ACTIVE if row["phase"] == TenantPhase.ACTIVE else TenantStatus.MIGRATING
        return TenantDestination(IsolationMode(row["mode"]), row["name"]).info(tenant_id, status)

    def exists(self, tenant_id: int) -> bool:
        return self.get_tenant_info(tenant_id) is not None

    def pending(self) -> tuple[int, ...]:
        tenants = self.tenants.c
        with self.engine.connect() as conn:
            return tuple(conn.scalars(select(tenants.tenant_id).where(
                tenants.phase != TenantPhase.ACTIVE).order_by(tenants.tenant_id)))

    def reconcile(self, tenant_id: int) -> TenantPhase:
        table = self.tenants
        match = table.c.tenant_id == tenant_id
        with self.engine.begin() as conn:
            # Acquire the write lock before reading the checkpoint (SQLite and PostgreSQL).
            row = conn.execute(update(table).where(match, table.c.phase != TenantPhase.ACTIVE)
                               .values(revision=table.c.revision + 1).returning(*table.c)).mappings().one_or_none()
            if row is None:
                if conn.scalar(select(table.c.phase).where(match)) is None:
                    raise KeyError(tenant_id)
                return TenantPhase.ACTIVE
            target = TenantDestination(IsolationMode(row["target_mode"]), row["target_name"]).info(
                tenant_id, TenantStatus.PROVISIONING if row["mode"] is None else TenantStatus.MIGRATING)
            source = None
            if row["mode"] is not None:
                source = TenantDestination(IsolationMode(row["mode"]), row["name"]).info(
                    tenant_id, TenantStatus.MIGRATING)
            phase = TenantPhase(row["phase"])
            if phase == TenantPhase.PREPARE:
                self.resources.prepare(conn, target)
                following = TenantPhase.VERIFY if source is None else TenantPhase.COPY
            elif phase == TenantPhase.COPY and source is not None:
                self.resources.copy(conn, source, target)
                following = TenantPhase.VERIFY
            elif phase == TenantPhase.VERIFY:
                self.resources.verify(conn, source, target)
                following = TenantPhase.ACTIVE
            else:
                raise ValueError("invalid tenant checkpoint")
            values = {"phase": following}
            if following == TenantPhase.ACTIVE:
                values.update(mode=row["target_mode"], name=row["target_name"])
            conn.execute(update(table).where(match).values(**values))
            return following
