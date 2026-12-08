"""Store health snapshots with stable error categories."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from .engine import (
    VectorCapabilityMismatchError,
    VectorProviderUnavailableError,
    VectorStoreAccessDeniedError,
    VectorStoreEngine,
    VectorStoreNotExistsError,
)
from .query import VectorQueryValidationException
from .runtime import VectorTopologyRuntime
from .topology import VectorStoreId


class VectorStoreHealthStatus(StrEnum):
    UP = "up"
    DOWN = "down"
    DEGRADED = "degraded"
    UNKNOWN = "unknown"


class VectorErrorCategory(StrEnum):
    NONE = "none"
    ROUTE_NOT_FOUND = "route_not_found"
    CAPABILITY_MISMATCH = "capability_mismatch"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    ACCESS_DENIED = "access_denied"
    STORE_NOT_FOUND = "store_not_found"
    HEALTH_CHECK_FAILED = "health_check_failed"
    STARTUP_FAILURE = "startup_failure"
    QUERY_REJECTED = "query_rejected"
    OPERATION_FAILED = "operation_failed"


@dataclass(frozen=True, slots=True)
class VectorStoreHealthSnapshot:
    store_id: VectorStoreId
    status: VectorStoreHealthStatus
    error_category: VectorErrorCategory = VectorErrorCategory.NONE


@dataclass(frozen=True, slots=True)
class VectorHealthReport:
    status: VectorStoreHealthStatus
    stores: tuple[VectorStoreHealthSnapshot, ...]


def _category(error: Exception) -> VectorErrorCategory:
    categories = (
        (VectorProviderUnavailableError, VectorErrorCategory.PROVIDER_UNAVAILABLE),
        (VectorStoreAccessDeniedError, VectorErrorCategory.ACCESS_DENIED),
        (VectorStoreNotExistsError, VectorErrorCategory.STORE_NOT_FOUND),
        (VectorCapabilityMismatchError, VectorErrorCategory.CAPABILITY_MISMATCH),
        (VectorQueryValidationException, VectorErrorCategory.QUERY_REJECTED),
    )
    return next(
        (
            category
            for error_type, category in categories
            if isinstance(error, error_type)
        ),
        VectorErrorCategory.OPERATION_FAILED,
    )


class VectorStoreDiagnostics:
    """Probe named stores on demand using application-supplied checks."""

    def __init__(
        self,
        runtime: VectorTopologyRuntime,
        probes: Mapping[str, Callable[[VectorStoreEngine], bool]],
    ) -> None:
        self._runtime = runtime
        self._probes = {VectorStoreId.of(name): probe for name, probe in probes.items()}
        self._degraded = frozenset(
            failure.store_id for failure in runtime.degraded_stores
        )

    def check(self, store_id: str | VectorStoreId) -> VectorStoreHealthSnapshot:
        key = VectorStoreId.of(store_id) if isinstance(store_id, str) else store_id
        try:
            engine = self._runtime.require_store(key)
        except KeyError:
            category = (
                VectorErrorCategory.STARTUP_FAILURE
                if key in self._degraded
                else VectorErrorCategory.ROUTE_NOT_FOUND
            )
            return VectorStoreHealthSnapshot(
                key, VectorStoreHealthStatus.DOWN, category
            )
        probe = self._probes.get(key)
        if probe is None:
            return VectorStoreHealthSnapshot(key, VectorStoreHealthStatus.UNKNOWN)
        try:
            if probe(engine):
                return VectorStoreHealthSnapshot(key, VectorStoreHealthStatus.UP)
        except Exception as error:  # noqa: BLE001 - probe boundary
            return VectorStoreHealthSnapshot(
                key, VectorStoreHealthStatus.DOWN, _category(error)
            )
        return VectorStoreHealthSnapshot(
            key, VectorStoreHealthStatus.DOWN, VectorErrorCategory.HEALTH_CHECK_FAILED
        )

    def check_all(self) -> VectorHealthReport:
        ids = self._runtime.store_ids()
        degraded_ids = tuple(
            failure.store_id for failure in self._runtime.degraded_stores
        )
        snapshots = tuple(self.check(store_id) for store_id in (*ids, *degraded_ids))
        statuses = {snapshot.status for snapshot in snapshots}
        if len(statuses) > 1:
            status = VectorStoreHealthStatus.DEGRADED
        else:
            status = next(iter(statuses), VectorStoreHealthStatus.UNKNOWN)
        return VectorHealthReport(status, snapshots)
