# atlas-richie-logging

`OperationLogger` writes structured audit records for decorated sync and async
functions and ASGI requests. Records include the start time in UTC, elapsed
milliseconds, verified operator ID, masked display name, method, route template,
HTTP status and exception type. When the router supplies no template, the URL
field is empty. Concrete URL path values, bodies,
query strings, headers, function arguments and returned values are omitted.

```python
from atlas_richie.logging import OperationLogger, Operator, SQLiteAuditSink, operator_context

audit = OperationLogger(SQLiteAuditSink("audit.sqlite"))

@audit.trace("order.approve")
def approve(order_id):
    return order_id

with operator_context(Operator(tenant_id=42, operator_id="reviewer")):
    approve("order-1")
```

Install `audit.middleware(app)` inside the authenticated identity scope to capture
the verified operator. The default sink emits JSON at INFO through the standard
`atlas_richie.audit` logger. SQLite commits one transaction per record. Sink
calls execute synchronously. Sink exceptions are reported to the module logger
by type and the original operation result or exception propagates to the caller.
Tenant and operator identifiers are stored for audit attribution. Use stable
internal identifiers for these fields. Display names use the platform NAME rule
in the AUDIT scene before any sink receives a record.

For periodic batch writes, wrap `SQLiteAuditSink(path).write_batch` in
`BufferedAuditSink(write_batch, capacity=1024, batch_size=128, flush_interval=60)`.
Supply the buffer to `OperationLogger` and use it as a context manager so
shutdown drains accepted records. Call `flush()` for an explicit durability
boundary. A failed transaction stays pending for the next flush. Each record
has a unique ID, so repeating a batch after an uncertain commit is idempotent.
Existing SQLite audit tables are upgraded in place. The bound includes records
currently being written. A full buffer raises `queue.Full`; when used through
`OperationLogger`, this rejection is reported to the module logger. Pending
memory records are lost on process termination before a successful flush.
