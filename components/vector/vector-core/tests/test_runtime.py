from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from atlas_richie.vector_core import (
    VectorCapability,
    VectorStoreCapabilities,
    VectorStoreDefinition,
    VectorStoreId,
    VectorTopologyInitializationError,
    VectorTopologyRuntime,
)


@dataclass
class Resource:
    name: str
    events: list[str]
    closed: bool = False


@contextmanager
def open_connection(name, events):
    resource = Resource(name, events)
    events.append(f"open {name}")
    try:
        yield resource
    finally:
        resource.closed = True
        events.append(f"close {name}")


class Store:
    def __init__(self, name, resource):
        self.store_id = VectorStoreId(name)
        self.resource = resource

    def capabilities(self):
        return VectorStoreCapabilities.of(VectorCapability.ACL_FILTER)

    def close(self):
        assert not self.resource.closed
        self.resource.events.append(f"close {self.store_id}")


def test_routes_by_name_and_shares_connections_until_runtime_closes():
    events = []
    with VectorTopologyRuntime.start(
        connections={
            "db": lambda: open_connection("db", events),
            "archive-db": lambda: open_connection("archive-db", events),
        },
        stores=[
            VectorStoreDefinition(
                "products", "db", lambda conn: Store("products", conn)
            ),
            VectorStoreDefinition("manuals", "db", lambda conn: Store("manuals", conn)),
            VectorStoreDefinition(
                "archive", "archive-db", lambda conn: Store("archive", conn)
            ),
        ],
    ) as runtime:
        assert tuple(map(str, runtime.store_ids())) == (
            "products",
            "manuals",
            "archive",
        )
        products = runtime.require_store("products")
        assert (
            products.resource
            is runtime.require_store(VectorStoreId("manuals")).resource
        )
        assert products.resource is not runtime.require_store("archive").resource
        with pytest.raises(KeyError):
            runtime.require_store("missing")
    runtime.close()
    with pytest.raises(RuntimeError, match="closed"):
        runtime.require_store("products")
    assert events == [
        "open db",
        "open archive-db",
        "close archive",
        "close manuals",
        "close products",
        "close archive-db",
        "close db",
    ]


@pytest.mark.parametrize("required", [True, False])
def test_capability_mismatch_closes_failed_engine_and_unused_connection(required):
    events = []
    connections = {
        "primary": lambda: open_connection("primary", events),
        "secondary": lambda: open_connection("secondary", events),
    }
    stores = [
        VectorStoreDefinition("ready", "primary", lambda conn: Store("ready", conn)),
        VectorStoreDefinition(
            "invalid",
            "secondary",
            lambda conn: Store("invalid", conn),
            required=required,
            required_capabilities=("CANDIDATE_VECTOR",),
        ),
    ]
    if required:
        with pytest.raises(VectorTopologyInitializationError) as raised:
            VectorTopologyRuntime.start(connections=connections, stores=stores)
        failure = raised.value.failure
    else:
        with VectorTopologyRuntime.start(
            connections=connections, stores=stores
        ) as runtime:
            assert runtime.store_ids() == (VectorStoreId("ready"),)
            assert events[-2:] == ["close invalid", "close secondary"]
            (failure,) = runtime.degraded_stores
    assert failure.store_id == VectorStoreId("invalid")
    assert failure.phase == "store_validation"
    assert sorted(events) == sorted(
        [
            "open primary",
            "open secondary",
            "close invalid",
            "close ready",
            "close secondary",
            "close primary",
        ]
    )


def test_invalid_configuration_opens_no_connections():
    events = []
    definition = VectorStoreDefinition("ready", "db", lambda conn: Store("ready", conn))
    with pytest.raises(ValueError, match="duplicate vector store id"):
        VectorTopologyRuntime.start(
            connections={"db": lambda: open_connection("db", events)},
            stores=[definition, definition],
        )
    assert events == []


def test_connection_failure_is_shared_and_reports_only_failure_type():
    attempts = []

    @contextmanager
    def unavailable():
        attempts.append("attempted")
        raise ConnectionError("driver error containing private connection details")
        yield

    with VectorTopologyRuntime.start(
        connections={"db": unavailable},
        stores=[
            VectorStoreDefinition(
                name, "db", lambda conn, name=name: Store(name, conn), required=False
            )
            for name in ("products", "manuals")
        ],
    ) as runtime:
        assert runtime.store_ids() == ()
        assert attempts == ["attempted"]
        assert [
            (str(failure.store_id), failure.phase, failure.error_type)
            for failure in runtime.degraded_stores
        ] == [
            ("products", "connection", "ConnectionError"),
            ("manuals", "connection", "ConnectionError"),
        ]


def test_diagnostics_reports_probe_failure_startup_failure_and_unknown():
    from atlas_richie.vector_core import (
        VectorErrorCategory,
        VectorProviderUnavailableError,
        VectorStoreDiagnostics,
        VectorStoreHealthStatus,
    )

    def unreachable(engine):
        raise VectorProviderUnavailableError("private driver error")

    def optional_failure(connection):
        raise RuntimeError("private initialization error")

    with VectorTopologyRuntime.start(
        connections={"db": lambda: open_connection("db", [])},
        stores=[
            VectorStoreDefinition("healthy", "db", lambda conn: Store("healthy", conn)),
            VectorStoreDefinition(
                "unreachable", "db", lambda conn: Store("unreachable", conn)
            ),
            VectorStoreDefinition("unknown", "db", lambda conn: Store("unknown", conn)),
            VectorStoreDefinition("degraded", "db", optional_failure, required=False),
        ],
    ) as runtime:
        diagnostics = VectorStoreDiagnostics(
            runtime, {"healthy": lambda engine: True, "unreachable": unreachable}
        )
        report = diagnostics.check_all()
        assert report.status is VectorStoreHealthStatus.DEGRADED
        assert [
            (str(store.store_id), store.status, store.error_category)
            for store in report.stores
        ] == [
            ("healthy", VectorStoreHealthStatus.UP, VectorErrorCategory.NONE),
            (
                "unreachable",
                VectorStoreHealthStatus.DOWN,
                VectorErrorCategory.PROVIDER_UNAVAILABLE,
            ),
            ("unknown", VectorStoreHealthStatus.UNKNOWN, VectorErrorCategory.NONE),
            (
                "degraded",
                VectorStoreHealthStatus.DOWN,
                VectorErrorCategory.STARTUP_FAILURE,
            ),
        ]
        assert (
            diagnostics.check("missing").error_category
            is VectorErrorCategory.ROUTE_NOT_FOUND
        )
        assert "private" not in repr(report)
