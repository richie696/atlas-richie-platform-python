"""Operation audit records for Python callables and ASGI applications."""

import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from functools import wraps
from inspect import iscoroutinefunction
from pathlib import Path
from time import monotonic_ns
from uuid import uuid4

from atlas_richie.desensitize_core import DefaultMaskingService, MaskScene, MaskType, MaskingService

from .batch import BufferedAuditSink


@dataclass(frozen=True, slots=True)
class Operator:
    tenant_id: int | None = None
    operator_id: str | None = None
    name: str | None = None


_operator = ContextVar("atlas_audit_operator", default=Operator())


@contextmanager
def operator_context(operator: Operator) -> Iterator[None]:
    """Bind an identity already verified by the application."""
    token = _operator.set(operator)
    try:
        yield
    finally:
        _operator.reset(token)


@dataclass(frozen=True, slots=True)
class AccessLog:
    title: str
    operate_time: str
    elapsed_ms: int
    operator: Operator
    method: str | None = None
    url: str | None = None
    status: int | None = None
    error_type: str | None = None
    event_id: str = field(default_factory=lambda: uuid4().hex)

    def __post_init__(self):
        if not isinstance(self.event_id, str) or not self.event_id.strip():
            raise ValueError("audit record requires a non-empty event ID")


def log_record(record: AccessLog) -> None:
    logging.getLogger("atlas_richie.audit").info("%s", json.dumps(asdict(record), ensure_ascii=False))


class SQLiteAuditSink:
    """Store each completed record in a separate transaction in a file-backed database."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path in ("", ":memory:"):
            raise ValueError("audit persistence requires a database file")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS atlas_access_log (
                    id INTEGER PRIMARY KEY, title TEXT NOT NULL, operate_time TEXT NOT NULL,
                    elapsed_ms INTEGER NOT NULL, tenant_id INTEGER, operator_id TEXT, operator TEXT,
                    method TEXT, url TEXT, status INTEGER, error_type TEXT, event_id TEXT
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(atlas_access_log)")}
            if "event_id" not in columns:
                db.execute("ALTER TABLE atlas_access_log ADD COLUMN event_id TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS atlas_access_log_event_id ON atlas_access_log(event_id)")

    def __call__(self, record: AccessLog) -> None:
        self.write_batch((record,))

    def write_batch(self, records) -> None:
        """Commit the complete batch or roll back; replayed event IDs leave existing rows intact."""
        rows = [
            (r.title, r.operate_time, r.elapsed_ms, r.operator.tenant_id, r.operator.operator_id,
             r.operator.name, r.method, r.url, r.status, r.error_type, r.event_id)
            for r in records
        ]
        if rows:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.executemany("""
                    INSERT INTO atlas_access_log
                    (title, operate_time, elapsed_ms, tenant_id, operator_id, operator,
                     method, url, status, error_type, event_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(event_id) DO NOTHING
                """, rows)


class OperationLogger:
    def __init__(self, sink: Callable[[AccessLog], None] = log_record, *, masking: MaskingService | None = None):
        self.sink = sink
        self.masking = masking if masking is not None else DefaultMaskingService()

    @contextmanager
    def _record(self, title, *, method=None, url=None, status=None):
        identity = _operator.get()
        started = datetime.now(UTC).isoformat()
        start = monotonic_ns()
        error = None
        try:
            yield
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            try:
                masked = replace(identity, name=self.masking.mask(identity.name, MaskType.NAME, MaskScene.AUDIT))
                record = AccessLog(title, started, (monotonic_ns() - start) // 1_000_000,
                                   masked, method, url() if url else None, status() if status else None, error)
                self.sink(record)
            except Exception as exc:
                logging.getLogger(__name__).error("Could not persist an operation audit record (%s)", type(exc).__name__)

    def trace(self, title: str):
        """Record completion, including exceptions, without logging inputs or results."""
        def decorate(function):
            if iscoroutinefunction(function):
                @wraps(function)
                async def traced_async(*args, **kwargs):
                    with self._record(title):
                        return await function(*args, **kwargs)
                return traced_async

            @wraps(function)
            def traced(*args, **kwargs):
                with self._record(title):
                    return function(*args, **kwargs)
            return traced
        return decorate

    def middleware(self, app):
        async def wrapped(scope, receive, send):
            if scope["type"] != "http":
                return await app(scope, receive, send)
            response_status = None

            async def capture(message):
                nonlocal response_status
                if message["type"] == "http.response.start":
                    response_status = message["status"]
                await send(message)

            with self._record("http.request", method=scope["method"],
                              url=lambda: getattr(scope.get("route"), "path", None),
                              status=lambda: response_status):
                await app(scope, receive, capture)

        return wrapped
