from datetime import datetime, timedelta, timezone
import logging
import os
from uuid import uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pymongo import MongoClient

from atlas_richie.mongodb import DocumentRepository, MongoObjectCache, MongoRuntime
from atlas_richie.observability import Instrumentation
from atlas_richie.sentinel.errors import CircuitOpen
from atlas_richie.sentinel.primitives.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerConfig,
)


def test_scalar_tenant_required():
    repo = DocumentRepository(None, tenant=lambda: {})
    with pytest.raises(ValueError, match="tenant identifier"):
        repo._scope()


def test_cache_expiry_and_circuit_telemetry(caplog):
    uri = os.getenv("ATLAS_MONGO_TEST_URI")
    if not uri:
        pytest.skip("ATLAS_MONGO_TEST_URI is unset")
    tracer, reader = TracerProvider(), InMemoryMetricReader()
    meter, spans = MeterProvider(metric_readers=[reader]), InMemorySpanExporter()
    tracer.add_span_processor(SimpleSpanProcessor(spans))
    cb = CircuitBreaker(CircuitBreakerConfig())
    runtime = MongoRuntime(
        breaker=cb,
        instrumentation=Instrumentation(
            tracer.get_tracer("test"), meter.get_meter("test")
        ),
        slow_seconds=0,
    )
    with MongoClient(uri) as client:
        db = client["atlas_it_" + uuid4().hex]
        try:
            repository = DocumentRepository(db.docs, runtime=runtime)
            cache = MongoObjectCache(db.cache, tenant=lambda: 1, runtime=runtime)
            other = MongoObjectCache(db.cache, tenant=lambda: 2, runtime=runtime)
            cache.ensure_expiry_index()
            cache.put("private-name", {"value": 1}, ttl=timedelta(hours=2))
            other.put("private-name", "private-value")
            assert cache.get("private-name") == {"value": 1}
            db.cache.update_one(
                {"_id.tenant": 1},
                {
                    "$set": {
                        "expiresAt": datetime.now(timezone.utc) - timedelta(minutes=1)
                    }
                },
            )
            assert cache.get("private-name", default="expired") == "expired"
            assert other.get("private-name") == "private-value"
            cache.put("private-name", "replacement")
            assert cache.invalidate("private-name") and not cache.invalidate(
                "private-name"
            )
            with caplog.at_level(logging.WARNING):
                cb.force_open()
                with pytest.raises(CircuitOpen):
                    repository.insert({"_id": "private-name"})
            assert db.docs.count_documents({}) == 0
            final = spans.get_finished_spans()[-1]
            assert (
                final.status.description == "MONGODB_OPERATION_FAILED"
                and not final.events
            )
            assert (
                "Slow MongoDB operation insert" in caplog.text
                and "private-" not in caplog.text
            )
            metrics = (
                reader.get_metrics_data().resource_metrics[0].scope_metrics[0].metrics
            )
            calls = next(m for m in metrics if m.name == "atlas.operation.calls")
            assert any(
                p.attributes["atlas.outcome"] == "error" and p.value == 1
                for p in calls.data.data_points
            )
        finally:
            client.drop_database(db.name)
            tracer.shutdown()
            meter.shutdown()
