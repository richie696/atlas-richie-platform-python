"""Opt-in SQLAlchemy ORM session for column-isolated tenant rows."""

from sqlalchemy import BigInteger, event, inspect
from sqlalchemy.orm import Mapped, Session, mapped_column, with_loader_criteria

from atlas_richie.tenant_core import TenantContext


class TenantRow:
    """Include the tenant in ORM identity and in UPDATE/DELETE primary-key predicates."""

    tenant_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)


class TenantSession(Session):
    """Request-scoped ORM session, bound to the current tenant for its entire lifetime."""

    def __init__(self, *args, **kwargs):
        self._bound_tenant = TenantContext.require_tenant_id()
        super().__init__(*args, **kwargs)

    def _check_tenant(self) -> int:
        if TenantContext.require_tenant_id() != self._bound_tenant:
            raise ValueError("open a new session when changing tenants")
        return self._bound_tenant

    def get(self, *args, **kwargs):
        self._check_tenant()  # Even an identity-map hit must check the active tenant.
        return super().get(*args, **kwargs)

    def bulk_save_objects(self, *args, **kwargs):
        raise ValueError("use the tenant session unit of work for writes")

    def bulk_insert_mappings(self, *args, **kwargs):
        raise ValueError("use the tenant session unit of work for writes")

    def bulk_update_mappings(self, *args, **kwargs):
        raise ValueError("use the tenant session unit of work for writes")


@event.listens_for(TenantSession, "do_orm_execute")
def _scope_select(state):
    tenant_id = state.session._check_tenant()
    if not state.is_orm_statement or not state.is_select or state.is_from_statement:
        raise ValueError("use ORM selects and unit-of-work writes in a tenant session")
    state.statement = state.statement.options(
        with_loader_criteria(TenantRow, lambda row: row.tenant_id == tenant_id, include_aliases=True)
    )


@event.listens_for(TenantSession, "before_flush")
def _scope_flush(session, flush_context, instances):
    tenant_id = session._check_tenant()
    for row in session.new | session.dirty | session.deleted:
        if not isinstance(row, TenantRow):
            raise ValueError("tenant session writes require a TenantRow model")
        if row in session.new and row.tenant_id is None:
            row.tenant_id = tenant_id
        if row.tenant_id != tenant_id:
            raise ValueError("row belongs to a different tenant")
        state = inspect(row)
        if state.has_identity and state.attrs.tenant_id.history.has_changes():
            raise ValueError("tenant ownership cannot change")
