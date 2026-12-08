"""Primary-key scoped writes and public sort keys for application endpoints."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from atlas_richie.persistence_core import PersistenceError
from sqlalchemy import Column, Integer, Select, Table, bindparam, delete, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement


class WriteConflict(PersistenceError):
    """The requested row or expected version no longer exists."""


@dataclass(frozen=True, slots=True)
class GuardedTable:
    """Allow bounded writes to a table with a single-column primary key."""

    table: Table
    max_rows: int

    def __post_init__(self) -> None:
        if type(self.max_rows) is not int or self.max_rows < 1:
            raise ValueError("max_rows must be a positive integer")
        if len(self.table.primary_key.columns) != 1:
            raise ValueError("guarded writes require a single-column primary key")

    @property
    def _key(self) -> Column:
        return next(iter(self.table.primary_key.columns))

    def _selected(self, keys: Sequence[Any]) -> ColumnElement[bool]:
        if isinstance(keys, (str, bytes)) or not isinstance(keys, Sequence):
            raise TypeError("provide a sequence of primary keys")
        snapshot = tuple(keys)
        if not 1 <= len(snapshot) <= self.max_rows:
            raise ValueError("primary key count must be between one and max_rows")
        return self._key.in_(
            bindparam(None, snapshot, expanding=True, type_=self._key.type)
        )

    def _changes(self, values: Mapping[str, Any]) -> dict[str, Any]:
        changes = dict(values)
        if (
            not changes
            or self._key.key in changes
            or changes.keys() - set(self.table.c.keys())
        ):
            raise ValueError("provide writable non-key columns of the target table")
        return changes

    async def update(
        self, session: AsyncSession, keys: Sequence[Any], values: Mapping[str, Any]
    ) -> int:
        statement = update(self.table).where(self._selected(keys))
        result = await session.execute(statement.values(self._changes(values)))
        return result.rowcount

    async def delete(self, session: AsyncSession, keys: Sequence[Any]) -> int:
        result = await session.execute(delete(self.table).where(self._selected(keys)))
        return result.rowcount

    async def update_versioned(
        self,
        session: AsyncSession,
        key: Any,
        version_column: str,
        expected_version: int,
        values: Mapping[str, Any],
    ) -> int:
        """Compare and increment the integer version in the same UPDATE."""
        changes = self._changes(values)
        if version_column == self._key.key or version_column in changes:
            raise ValueError(
                "version must be a separate column managed by the guarded update"
            )
        version = self.table.c[version_column]
        if type(expected_version) is not int or not isinstance(version.type, Integer):
            raise ValueError("optimistic locking requires an integer version")
        changes[version_column] = version + 1
        statement = update(self.table).where(
            self._key == bindparam(None, key, type_=self._key.type),
            version == expected_version,
        )
        result = await session.execute(statement.values(changes))
        if result.rowcount != 1:
            raise WriteConflict("row or expected version no longer exists")
        return expected_version + 1


def sorted_page(
    statement: Select,
    columns: Mapping[str, Column],
    sort_by: str,
    *,
    descending: bool = False,
    offset: int = 0,
    limit: int,
) -> Select:
    """Map an external sort key to an application-supplied column."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
        raise ValueError("offset must be nonnegative and limit must be positive")
    if sort_by not in columns:
        raise ValueError("unsupported sort key")
    column = columns[sort_by]
    return (
        statement.order_by(column.desc() if descending else column.asc())
        .offset(offset)
        .limit(limit)
    )
