import asyncio
import shutil
from pathlib import Path

import pytest
from atlas_richie.persistence_core import PersistenceError
from atlas_richie.persistence_sqlalchemy import (
    AlembicMigrationRunner,
    ChangeLogRegistry,
    GuardedTable,
    SqlAlchemyPersistence,
    WriteConflict,
    sorted_page,
)
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    inspect,
    select,
)
from sqlalchemy.engine import make_url


@pytest.fixture(params=["sqlite", "pg"])
def database(request, tmp_path):
    if request.param == "sqlite":
        return (
            f"sqlite+aiosqlite:///{tmp_path}/data.db",
            f"sqlite:///{tmp_path}/data.db",
        )
    url = make_url(request.getfixturevalue("requires_pg"))
    # These tests use a fresh schema on the test server.
    from uuid import uuid4

    schema = "guard_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")

    def cleanup():
        try:
            with admin.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        finally:
            admin.dispose()

    request.addfinalizer(cleanup)
    scoped = url.update_query_dict({"options": f"-csearch_path={schema}"})
    return (
        scoped.set(drivername="postgresql+psycopg").render_as_string(
            hide_password=False
        ),
        scoped.render_as_string(hide_password=False),
    )


def test_guarded_writes_and_paging(database):
    async def scenario():
        metadata = MetaData()
        table = Table(
            "orders",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("label", String),
            Column("revision", Integer, nullable=False),
        )
        guarded = GuardedTable(table, max_rows=2)
        db = SqlAlchemyPersistence(database[0])
        try:
            async with db.engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
            async with db.unit_of_work() as session:
                await session.execute(
                    table.insert(),
                    [{"id": n, "label": str(n), "revision": 1} for n in range(1, 5)],
                )
                assert (
                    await guarded.update_versioned(
                        session, 1, "revision", 1, {"label": "new"}
                    )
                    == 2
                )
            with pytest.raises(WriteConflict):
                async with db.unit_of_work() as session:
                    await guarded.delete(session, [2])
                    await guarded.update_versioned(
                        session, 1, "revision", 1, {"label": "stale"}
                    )
            async with db.unit_of_work() as session:
                for keys in ([], [1, 2, 3]):
                    with pytest.raises(ValueError):
                        await guarded.delete(session, keys)
                    with pytest.raises(ValueError):
                        await guarded.update(session, keys, {"label": "invalid"})
                assert await guarded.update(session, [2, 3], {"label": "ok"}) == 2
                assert await guarded.delete(session, [4]) == 1
                fields = {"public_id": table.c.id}
                statement = select(table)
                with pytest.raises(ValueError):
                    sorted_page(statement, fields, "unknown", limit=1)
                page = sorted_page(
                    statement, fields, "public_id", descending=True, offset=1, limit=2
                )
                assert (await session.execute(page)).all() == [
                    (2, "ok", 1),
                    (1, "new", 2),
                ]
        finally:
            await db.dispose()

    asyncio.run(scenario())


def test_aggregate_preview_upgrade_resume(database, script_location, tmp_path):
    root = Path(script_location)
    first = root / "versions"
    extra = tmp_path / "plugin b" / "versions"
    extra.mkdir(parents=True)
    source = next(first.glob("*.py")).read_text()
    (extra / "0002_notes.py").write_text(
        source.replace("0001", "0002").replace("widgets", "notes")
    )
    registry = ChangeLogRegistry.discover(
        tmp_path, ["*/versions", "migrations/versions"]
    )
    assert len(registry.version_locations) == 2
    sync_url = database[1]
    engine = create_engine(sync_url)
    runner = AlembicMigrationRunner(script_location, sync_url, registry=registry)

    async def scenario():
        assert set(await runner.pending_revisions()) == {"0001", "0002"}
        sql = await runner.preview_sql()
        assert "CREATE TABLE widgets" in sql and "CREATE TABLE notes" in sql
        assert not {"widgets", "notes", "alembic_version"}.intersection(
            inspect(engine).get_table_names()
        )
        await runner.upgrade("0001")
        assert await runner.pending_revisions() == ("0002",)
        sql = await runner.preview_sql()
        assert "CREATE TABLE notes" in sql and "CREATE TABLE widgets" not in sql
        await runner.upgrade()
        assert set(await runner.current_heads()) == {"0001", "0002"}
        assert {"widgets", "notes"} <= set(inspect(engine).get_table_names())
        assert await runner.pending_revisions() == ()
        assert await runner.preview_sql() == ""
        await runner.upgrade()
        with pytest.raises(PersistenceError, match="multiple heads"):
            await runner.current_revision()

    try:
        asyncio.run(scenario())
    finally:
        engine.dispose()


def test_duplicate_revisions_rejected_before_any_migration(script_location, tmp_path):
    source = Path(script_location) / "versions"
    other = tmp_path / "other"
    shutil.copytree(source, other)
    runner = AlembicMigrationRunner(
        script_location,
        f"sqlite:///{tmp_path}/duplicate.db",
        registry=ChangeLogRegistry((source, other)),
    )
    with pytest.raises(PersistenceError, match="present more than once"):
        asyncio.run(runner.upgrade())
    assert not (tmp_path / "duplicate.db").exists()
    with pytest.raises(ValueError, match="no version directories"):
        ChangeLogRegistry.discover(tmp_path, ["absent/*"])


def test_concurrent_versioned_updates_have_one_winner(database):
    async def scenario():
        metadata = MetaData()
        table = Table(
            "versioned",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("label", String),
            Column("revision", Integer, nullable=False),
        )
        db = SqlAlchemyPersistence(database[0])
        writes = GuardedTable(table, max_rows=1)
        try:
            async with db.engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
                await conn.execute(
                    table.insert().values(id=1, label="initial", revision=1)
                )

            async def write(label):
                try:
                    async with db.unit_of_work() as session:
                        await writes.update_versioned(
                            session, 1, "revision", 1, {"label": label}
                        )
                except WriteConflict:
                    return None
                return label

            results = await asyncio.gather(write("left"), write("right"))
            winners = [label for label in results if label]
            assert len(winners) == 1
            async with db.unit_of_work() as session:
                assert (await session.execute(select(table))).one() == (
                    1,
                    winners[0],
                    2,
                )
        finally:
            await db.dispose()

    asyncio.run(scenario())
