# atlas-richie-persistence-sqlalchemy

SQLAlchemy 2 async adapter for `atlas-richie-persistence-core`, plus an Alembic
migration runner.

## Usage

```python
from atlas_richie.persistence_sqlalchemy import SqlAlchemyPersistence

persistence = SqlAlchemyPersistence("postgresql+psycopg://user:pass@host/db")

async with persistence.unit_of_work() as session:
    session.add(Order(...))
    await session.flush()
    ...
# commits here; rolls back if the block raised

await persistence.dispose()
```

`expire_on_commit=False` is the default, so ORM instances stay usable after the
block — the assumption the console stores already make. Override via
`expire_on_commit=True`, and pass `engine_kwargs` / `session_kwargs` for pool and
session tuning. `persistence.engine` is an escape hatch for DDL.

For SQLite in-memory, pass `engine_kwargs={"poolclass": StaticPool}`; otherwise
each pooled connection gets its own private database.

## Audit fields

`audit_columns()` wires the five audit/soft-delete columns with SQLAlchemy
defaults, so a row gets `createId` / `updateId` / `createTime` /
`updateTime` / `deleted` without the caller setting them — and an explicitly
provided value is never overwritten.

```python
from atlas_richie.persistence_core import AuditFieldPolicy
from atlas_richie.persistence_sqlalchemy import audit_columns

policy = AuditFieldPolicy()
table = Table(
    "orders",
    metadata,
    Column("id", Integer, primary_key=True),
    *audit_columns(policy, username_provider=current_username, clock=utc_now),
)
```

The decision logic is **not** duplicated here: every default delegates to
`AuditFieldPolicy.insert_value` / `update_value` in `persistence-core`, so the
core and the adapter cannot disagree. Disabling the policy keeps the columns but
stops the auto-fill — matching Java, where the entity always declares the fields
and only the handler stops.

## Bounded writes and pagination

Use `GuardedTable` for endpoints that edit or delete selected records. Configure
the maximum number of rows per operation at construction time. Each write requires
the primary keys of the target rows. Empty and oversized selections fail before
SQL execution. The helper supports tables with one primary-key column.

```python
from atlas_richie.persistence_sqlalchemy import GuardedTable, sorted_page
from sqlalchemy import select

orders = GuardedTable(order_table, max_rows=100)
async with persistence.unit_of_work() as session:
    revision = await orders.update_versioned(session, order_id, "revision", 3, {"status": "paid"})
    page = sorted_page(
        select(order_table), {"number": order_table.c.id}, "number",
        descending=True, offset=0, limit=20,
    )
    rows = (await session.execute(page)).all()
```

`update_versioned` checks and increments an integer version in a single statement.
A stale version or missing row raises `WriteConflict`. The surrounding unit of work
rolls back when the exception leaves its block. Use `orders.update` and `orders.delete`
for bounded bulk writes. These protections apply to calls through the helper.
The application supplies the public-to-column sort mapping and uses a unique
sort key or tiebreaker for stable paging.

## Migrations

```python
from atlas_richie.persistence_sqlalchemy import AlembicMigrationRunner

runner = AlembicMigrationRunner("path/to/migrations", "sqlite:///./app.db")
await runner.upgrade("head")
await runner.current_revision()
```

Alembic's command API is synchronous, so it runs in a worker thread. The migration
URL is a **sync** driver URL supplied explicitly — it is not derived from the async
URL, because rewriting `sqlite+aiosqlite://` to `sqlite://` is driver-specific
guesswork and a wrong guess would silently migrate a different database.

Alembic is an optional extra: `[migrations]`. Driver extras: `[sqlite]`,
`[postgres]`.

### Multiple components and startup preview

Register the version directories contributed by each component. Keep one application
`env.py` and the default shared `alembic_version` table. The registry resolves
directory globs, deduplicates directories and rejects unmatched patterns.
Alembic revision IDs must be unique across components. Declare cross-component
order with Alembic revision dependencies.

```python
from pathlib import Path
from atlas_richie.persistence_sqlalchemy import AlembicMigrationRunner, ChangeLogRegistry

registry = ChangeLogRegistry.discover(Path("plugins"), ["*/migrations/versions"])
runner = AlembicMigrationRunner("migrations", sync_database_url, registry=registry)
pending = await runner.pending_revisions()
sql = await runner.preview_sql()
# Apply at the deployment step.
await runner.upgrade()
heads = await runner.current_heads()
```

Preview reads the database's applied revisions, then renders pending revision
bodies with offline Alembic operations. The SQL includes revision labels.
Alembic owns version-table updates during the actual upgrade. Revision authors
should use offline-compatible `op` operations for previewable migrations.
Live data queries, custom `env.py` hooks and external side effects require separate
testing. With a registry, the default upgrade targets all heads. A second run at
the same heads has an empty plan.

## Tests

Run against SQLite (file-backed via `tmp_path`, and in-memory with `StaticPool`),
so no external database is needed and the suite runs offline in CI. Tests drive
coroutines with `asyncio.run` rather than depending on pytest-asyncio, so they
behave identically under standalone and aggregate pytest runs.

### ORM 行级租户隔离

列隔离模型继承 `TenantRow` 和应用自己的 DeclarativeBase。租户编号与业务主键
共同构成 ORM identity。在 `TenantContext.bind(principal)` 内创建新的
`TenantSession(engine)`，普通 ORM 查询（含别名）自动加入租户条件。
使用 add、flush、delete 和 commit 写入；新行自动填充租户编号。
原始 SQL、批量映射写入与租户切换应使用独立的管理路径。该机制面向应用 ORM 查询；
数据库角色、原生 SQL 访问与数据库行级策略由部署层管理。

## Tenant provisioning and migration

Create the control tables from the `TenantLifecycle` instance with `lifecycle.metadata.create_all(engine)` before starting the workers.
Use `TenantLifecycle.provision` or `migrate` to register the requested destination.
Workers call `pending()` and `reconcile(tenant_id)` to advance durable checkpoints.
Use `SqlTenantResources` with an ordered mapping of logical names to physical SQLAlchemy tables.
For database isolation, supply a URL resolver backed by your secret manager and provision the destination database first.
Before copying, drain in-flight writes and have application writers honor MIGRATING.
Reconciliation verifies the destination before changing the active route.
