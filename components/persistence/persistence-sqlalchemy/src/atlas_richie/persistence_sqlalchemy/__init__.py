"""SQLAlchemy 2 async adapter for the persistence contracts.

Owns the engine and session factory so callers stop hand-rolling
`async_sessionmaker(engine, expire_on_commit=False)` — the pattern duplicated
across 13 sentinel-console stores.

`unit_of_work()` yields an `AsyncSession` inside a transaction: commit on clean
exit, rollback on exception, session closed either way. `expire_on_commit=False`
is the default so ORM instances remain usable after the block, which is what the
console stores already assume.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import warnings
import time
from contextlib import asynccontextmanager, contextmanager
from io import StringIO
from threading import Lock
from typing import Any, AsyncIterator

from sqlalchemy import NullPool
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from atlas_richie.persistence_core import PersistenceError

from .changelog import ChangeLogRegistry
from .guardrails import GuardedTable, WriteConflict, sorted_page


class SqlAlchemyPersistence:
    """Engine + session factory owner implementing the `Persistence` contract."""

    def __init__(
        self,
        url: str,
        *,
        expire_on_commit: bool = False,
        echo: bool = False,
        engine_kwargs: dict[str, Any] | None = None,
        session_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self._url = url
        self._engine: AsyncEngine = create_async_engine(
            url, echo=echo, **(engine_kwargs or {})
        )
        self._sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self._engine, expire_on_commit=expire_on_commit, **(session_kwargs or {})
        )
        self._disposed = False

    @property
    def engine(self) -> AsyncEngine:
        """Escape hatch for DDL/advanced use; prefer `unit_of_work` for data access."""
        return self._engine

    @property
    def url(self) -> str:
        return self._url

    @asynccontextmanager
    async def unit_of_work(self) -> AsyncIterator[AsyncSession]:
        if self._disposed:
            raise PersistenceError("persistence已dispose，不能继续开启工作单元")
        async with self._sessions() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        await self._engine.dispose()


# Alembic installs process-wide op/context proxies while executing migration code.
_alembic_command_lock = Lock()


class AlembicMigrationRunner:
    """Runs Alembic migrations against a **sync** driver URL.

    Alembic's command API is synchronous, so it is driven in a worker thread. The
    migration URL is supplied explicitly rather than derived from the async URL:
    rewriting `sqlite+aiosqlite://` to `sqlite://` is driver-specific guesswork,
    and a wrong guess would silently migrate a different database.

    Alembic is an optional extra (`pip install atlas-richie-persistence-sqlalchemy[migrations]`).
    """

    def __init__(
        self,
        script_location: str,
        url: str,
        *,
        config_kwargs: dict[str, Any] | None = None,
        lock_timeout_seconds: float | None = 300.0,
        registry: ChangeLogRegistry | None = None,
    ) -> None:
        self._script_location = script_location
        self._url = url
        self._config_kwargs = dict(config_kwargs or {})
        self._lock_timeout = lock_timeout_seconds
        self._registry = registry

    def _config(self):
        try:
            from alembic.config import Config
        except ImportError as error:  # pragma: no cover - optional extra
            raise PersistenceError(
                "alembic is not installed; install the 'migrations' extra"
            ) from error
        config = Config()
        config.set_main_option("script_location", self._script_location)
        # Alembic stores main options in a `configparser` section, and
        # `BasicInterpolation` reads `%` as an interpolation marker — a
        # percent-encoded password (`p%40ss` style) would raise
        # "invalid interpolation syntax" on the first read. Doubling
        # `%` is the documented escape; configparser un-escapes it back
        # to a single `%` when the option is read.
        config.set_main_option("sqlalchemy.url", self._url.replace("%", "%%"))
        for key, value in self._config_kwargs.items():
            config.set_main_option(key, str(value))
        if self._registry is not None:
            paths = [str(path) for path in self._registry.version_locations]
            if any(os.pathsep in path for path in paths):
                raise ValueError("version directory contains the configured path separator")
            config.set_main_option("version_path_separator", "os")
            config.set_main_option("path_separator", "os")
            config.set_main_option("version_locations", os.pathsep.join(paths).replace("%", "%%"))
        return config

    async def upgrade(self, revision: str | None = None) -> None:
        from alembic import command

        config = self._config()
        target = revision if revision is not None else ("heads" if self._registry else "head")
        await asyncio.to_thread(self._run_locked, command.upgrade, config, target)

    async def downgrade(self, revision: str) -> None:
        from alembic import command

        config = self._config()
        await asyncio.to_thread(self._run_locked, command.downgrade, config, revision)

    def _run_locked(self, action, config, revision) -> None:
        """Run a migration command under a cross-process advisory lock.

        Alembic has no cross-process lock: two nodes upgrading concurrently
        race on the alembic_version table. Liquibase guards with a
        DATABASECHANGELOGLOCK row; the PostgreSQL equivalent is an advisory
        lock held on a dedicated connection for the duration of the command.
        Non-PostgreSQL URLs (SQLite etc.) are single-writer or single-process
        already, so the lock degrades to a no-op there.
        """
        if self._registry is not None:
            self._revision_graph(config)
        if self._lock_timeout is None or not self._url.startswith(
            ("postgresql://", "postgresql+")
        ):
            with _alembic_command_lock:
                action(config, revision)
            return
        with _advisory_lock(self._url, self.lock_key, self._lock_timeout), _alembic_command_lock:
            action(config, revision)

    @property
    def lock_key(self) -> int:
        """Stable 63-bit advisory-lock key derived from the script location.

        Different applications get different keys, so an app upgrading its own
        schema does not serialize against unrelated apps; nodes of the SAME
        app derive the same key and serialize against each other.
        """
        digest = hashlib.sha256(self._script_location.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % (2**62)

    @staticmethod
    def _revision_graph(config):
        from alembic.script import ScriptDirectory

        script = ScriptDirectory.from_config(config)
        with warnings.catch_warnings():
            warnings.filterwarnings("error", message=r"Revision .* is present more than once")
            try:
                script.get_heads()
            except UserWarning as error:
                raise PersistenceError(str(error)) from error
        return script

    def _current_heads(self) -> tuple[str, ...]:
        from alembic.migration import MigrationContext
        from sqlalchemy import create_engine

        engine = create_engine(self._url)
        try:
            with engine.connect() as connection:
                return MigrationContext.configure(connection).get_current_heads()
        finally:
            engine.dispose()

    async def current_heads(self) -> tuple[str, ...]:
        """All revisions recorded in the database, including independent branches."""
        return await asyncio.to_thread(self._current_heads)

    async def current_revision(self) -> str | None:
        heads = await self.current_heads()
        if len(heads) > 1:
            raise PersistenceError("database has multiple heads; use current_heads()")
        return heads[0] if heads else None

    def _pending_scripts(self):
        script = self._revision_graph(self._config())
        pending = script.iterate_revisions("heads", self._current_heads(), implicit_base=True)
        return list(reversed(list(pending)))

    async def pending_revisions(self) -> tuple[str, ...]:
        """Preview upgrades to all heads without running env.py or any upgrade."""
        def plan() -> tuple[str, ...]:
            return tuple(item.revision for item in self._pending_scripts())

        return await asyncio.to_thread(plan)

    async def preview_sql(self) -> str:
        """Render pending revision bodies with offline op.* operations."""
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        def render() -> str:
            output = StringIO()
            scripts = self._pending_scripts()
            context = MigrationContext.configure(
                url=self._url, opts={"as_sql": True, "output_buffer": output, "literal_binds": True}
            )
            with _alembic_command_lock, Operations.context(context):
                for item in scripts:
                    output.write(f"-- revision {item.revision}\n")
                    item.module.upgrade()
            return output.getvalue()

        return await asyncio.to_thread(render)


@contextmanager
def _advisory_lock(url: str, key: int, timeout_seconds: float):
    """Hold a PostgreSQL advisory lock on a dedicated connection.

    Uses `pg_try_advisory_lock` with polling rather than the blocking form so
    a stuck holder surfaces as a `PersistenceError` after `timeout_seconds`
    instead of hanging the startup forever. The lock is session-scoped:
    releasing (or the connection dying) frees it, so a crashed migrator does
    not leave the schema permanently locked.
    """
    from sqlalchemy import create_engine, text

    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            deadline = time.monotonic() + timeout_seconds
            while True:
                acquired = connection.execute(
                    text("SELECT pg_try_advisory_lock(:k)"), {"k": key}
                ).scalar()
                if acquired:
                    break
                if time.monotonic() > deadline:
                    raise PersistenceError(
                        f"could not acquire the migration lock {key} within "
                        f"{timeout_seconds}s; another process may be migrating "
                        "or holding a stale lock"
                    )
                time.sleep(0.5)
            try:
                yield
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                connection.commit()
    finally:
        engine.dispose()


from .audit import audit_columns, utc_now
from .outbox import OutboxEvent, OutboxRelay, OutboxStore, RelayReport
from .tenant import TenantInterceptor
from .tenant_orm import TenantRow, TenantSession

__all__ = [
    "AlembicMigrationRunner",
    "ChangeLogRegistry",
    "GuardedTable",
    "WriteConflict",
    "sorted_page",
    "SqlAlchemyPersistence",
    "OutboxEvent",
    "OutboxStore",
    "OutboxRelay",
    "RelayReport",
    "TenantInterceptor",
    "TenantRow",
    "TenantSession",
    "audit_columns",
    "utc_now",
]
