"""Message codecs for native and Java-compatible Redis Stream entries."""

import base64
import binascii
import json
from enum import StrEnum
from typing import Any

from .model import StreamMessage


class WireFormat(StrEnum):
    NATIVE = "native"
    JAVA = "java"


_TRACE_FIELDS = {"traceparent", "tracestate", "traceId", "spanId", "sampled"}


def encode(wire: WireFormat, body: Any, business_id: str | None, priority: str | None,
           trace_context: dict[str, str] | None) -> dict[str, str]:
    trace = trace_context or {}
    if any(key not in _TRACE_FIELDS or not isinstance(value, str) for key, value in trace.items()):
        raise ValueError("invalid stream trace context")
    extra = {}
    if business_id is not None:
        extra["business_id"] = business_id
    if priority is not None:
        extra["priority"] = priority
    if wire is WireFormat.JAVA:
        if not isinstance(body, dict):
            raise ValueError("Java stream consumers require an object payload")
        envelope = {"payload": body, "sampled": False, **trace, **extra}
        raw = json.dumps(envelope, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return {"data": base64.b64encode(raw).decode("ascii")}
    return {"body": json.dumps(body, ensure_ascii=False), "type": type(body).__name__, **extra, **trace}


def decode(stream: str, record_id: str, fields: dict[str, str]) -> StreamMessage:
    if "data" in fields and "body" not in fields:
        try:
            envelope = json.loads(base64.b64decode(fields["data"], validate=True))
            if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), dict):
                raise ValueError("missing object payload")
            body = envelope["payload"]
        except (ValueError, binascii.Error, RecursionError):
            return StreamMessage(stream, record_id, fields["data"], decode_error="invalid Java stream entry")
        values = envelope
    else:
        values = fields
        body = fields.get("body")
        if body is not None:
            try:
                body = json.loads(body)
            except ValueError:
                pass
    trace = {key: str(values[key]).lower() if isinstance(values[key], bool) else values[key]
             for key in _TRACE_FIELDS if isinstance(values.get(key), (str, bool))}
    business = values.get("business_id")
    priority = values.get("priority")
    return StreamMessage(stream, record_id, body, fields.get("type"),
                         business if isinstance(business, str) else None,
                         priority if isinstance(priority, str) else None, trace)
