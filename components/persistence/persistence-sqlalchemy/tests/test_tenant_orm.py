import uuid

import pytest
from sqlalchemy import String, create_engine, delete, select
from sqlalchemy.orm import DeclarativeBase, Mapped, aliased, mapped_column

from atlas_richie.persistence_sqlalchemy import TenantRow, TenantSession
from atlas_richie.tenant_core import TenantContext, TenantPrincipal, TenantError


@pytest.fixture(params=["sqlite", "pg"])
def model(request, tmp_path):
    url = request.getfixturevalue("requires_pg") if request.param == "pg" else f"sqlite:///{tmp_path}/db"
    engine = create_engine(url)

    class Base(DeclarativeBase):
        pass

    class Note(TenantRow, Base):
        __tablename__ = "tenant_note_" + uuid.uuid4().hex
        id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
        name: Mapped[str] = mapped_column(String(20))

    Base.metadata.create_all(engine)
    try:
        yield engine, Note
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_isolated_orm_lifecycle(model):
    engine, note = model
    with pytest.raises(TenantError):
        TenantSession(engine)
    for tenant in [1, 2]:
        with TenantContext.bind(TenantPrincipal(tenant)), TenantSession(engine) as session:
            session.add(note(id=1, name=str(tenant)))
            session.commit()
    with TenantContext.bind(TenantPrincipal(1)), TenantSession(engine) as session:
        other = aliased(note)
        assert session.scalars(select(other.name)).all() == ["1"]
        current = session.scalars(select(note)).one()
        assert session.get(note, {"id": 1, "tenant_id": 2}) is None
        with TenantContext.bind(TenantPrincipal(2)), pytest.raises(ValueError, match="new session"):
            session.get(note, {"id": 1, "tenant_id": 1})
        current.name = "updated"
        session.commit()
        session.add(note(id=2, tenant_id=2, name="invalid"))
        with pytest.raises(ValueError, match="different tenant"):
            session.commit()
        session.rollback()
        with pytest.raises(ValueError, match="unit-of-work"):
            session.execute(delete(note))
        current.tenant_id = 2
        with pytest.raises(ValueError):
            session.flush()
        session.rollback()
        session.delete(current)
        session.commit()
    with TenantContext.bind(TenantPrincipal(2)), TenantSession(engine) as session:
        assert session.scalars(select(note.name)).all() == ["2"]
