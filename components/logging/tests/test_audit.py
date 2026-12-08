import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from atlas_richie.logging import OperationLogger, Operator, SQLiteAuditSink, operator_context


def test_records_verified_identity_http_status_and_failed_operations(tmp_path):
    path = tmp_path / "audit.db"
    audit = OperationLogger(SQLiteAuditSink(path))

    @audit.trace("approve")
    async def approve():
        await asyncio.sleep(0)

    async def app(scope, receive, send):
        scope["route"] = SimpleNamespace(path="/{tenant}")
        await approve()
        await send({"type": "http.response.start", "status": 202})

    async def send(message):
        pass

    async def invoke(tenant):
        with operator_context(Operator(tenant, str(tenant), "human")):
            await audit.middleware(app)({"type": "http", "path": f"/{tenant}", "method": "POST",
                                         "query_string": b"token=private"}, None, send)

    async def run():
        await asyncio.gather(invoke(1), invoke(2))

    asyncio.run(run())

    @audit.trace("fail")
    def fail():
        raise LookupError("sensitive payload")

    with pytest.raises(LookupError):
        fail()
    con = sqlite3.connect(path)
    try:
        assert con.execute("SELECT tenant_id, url, status FROM atlas_access_log WHERE title='http.request' ORDER BY tenant_id").fetchall() == [
            (1, "/{tenant}", 202), (2, "/{tenant}", 202)]
        assert con.execute("SELECT tenant_id FROM atlas_access_log WHERE title='approve' ORDER BY tenant_id").fetchall() == [(1,), (2,)]
        assert con.execute("SELECT DISTINCT operator FROM atlas_access_log WHERE title='approve'").fetchall() == [("h****",)]
        assert con.execute("SELECT tenant_id,error_type FROM atlas_access_log WHERE title='fail'").fetchone() == (None, "LookupError")
    finally:
        con.close()


def test_sink_failure_preserves_original_exception(caplog):
    def broken_sink(record):
        raise OSError("raw-data-in-sink-error")

    @OperationLogger(broken_sink).trace("operation")
    def action():
        raise LookupError

    with pytest.raises(LookupError):
        action()
    assert "Could not persist" in caplog.text and "raw-data-in-sink-error" not in caplog.text


def test_unmatched_url_and_credentials_never_reach_default_log(caplog):
    caplog.set_level("INFO", logger="atlas_richie.audit")

    async def app(scope, receive, send):
        raise RuntimeError("secret-in-exception")

    with pytest.raises(RuntimeError):
        asyncio.run(OperationLogger().middleware(app)(
            {"type": "http", "method": "GET", "path": "/reset/secret-in-path",
             "query_string": b"token=secret-in-query", "headers": [(b"authorization", b"secret-in-header")]},
            None, None))
    assert '"error_type": "RuntimeError"' in caplog.text
    assert "secret-in-" not in caplog.text
